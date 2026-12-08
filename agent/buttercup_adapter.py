"""Adapter allowing Buttercup by B) checkpoints (e.g. buttercup-e8.pt) to run
on top of SONDE_PROPRE's cr_reader probe and light_bridge.py.

Credit: Buttercup by B) (see buttercup/LICENSE).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import torch

HERE = Path(__file__).resolve().parent
SONDE = HERE.parent
BUTTERCUP_DIR = SONDE / "buttercup"
for p in (SONDE, BUTTERCUP_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

TICK_MS = 50
RUN_DELAY_MS = 1000
THRESHOLD_WINDOW_MS = 2000


@dataclass
class ButtercupLoaded:
    model: Any
    tensor: Any
    metadata: dict[str, Any]
    window_ms: int
    device: str
    checkpoint_sha256: str
    is_buttercup: bool = True


def is_buttercup_checkpoint(checkpoint_path: str | Path) -> bool:
    """Fast (< 5 ms) check for Buttercup v3 checkpoint."""
    try:
        with zipfile.ZipFile(str(checkpoint_path), "r") as zf:
            for name in zf.namelist():
                if name.endswith("data.pkl"):
                    blob = zf.read(name)
                    return b"gate_window_ms" in blob and b"gate_actions" in blob
    except Exception:
        pass
    return False


def load_buttercup_checkpoint(checkpoint_path: str | Path, device: str = "cpu") -> ButtercupLoaded:
    from live_bot.buttercup_model_v3 import from_payload_v3
    from live_bot.spatial_decision_policy_v2 import fast_tensorizer

    path = Path(checkpoint_path)
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    payload = torch.load(str(path), map_location="cpu", weights_only=False)
    dev = torch.device(device)
    model = from_payload_v3(payload).eval().to(dev)
    tensor = fast_tensorizer(model.spatial.spec)
    metadata = payload.get("metadata") or {}
    window_ms = int(metadata.get("gate_window_ms") or 500)
    return ButtercupLoaded(
        model=model,
        tensor=tensor,
        metadata=metadata,
        window_ms=window_ms,
        device=device,
        checkpoint_sha256=sha256,
    )


def _xy(pos: Any) -> tuple[float, float]:
    if pos is None:
        return 0.0, 0.0
    if hasattr(pos, "x") and hasattr(pos, "y"):
        return float(pos.x), float(pos.y)
    return float(pos[0]), float(pos[1])


def _form_int(raw_form: Any) -> int:
    if not raw_form:
        return 0
    s = str(raw_form).lower()
    if "evo" in s:
        return 1
    if "hero" in s or "champ" in s:
        return 2
    return 0


def _build_id_to_name() -> dict[int, str]:
    id_to_name: dict[int, str] = {}
    specs_path = SONDE / "native_runner" / "data" / "competitive" / "card_specs.json.gz"
    if specs_path.exists():
        raw = json.loads(gzip.open(specs_path, "rb").read())
        for c in raw.get("specs", []):
            cid = c.get("card_id")
            name = c.get("name")
            if cid is not None and name:
                id_to_name[int(cid)] = str(name)
    return id_to_name


def _masked_battle(context: dict) -> dict:
    return {
        "schema": "battle_observation_v2",
        "action_schema": "battle_action_v2",
        "elapsed_ms": context["decision_ms"],
        "own": {
            "deck": [dict(r) for r in context["own_deck"]],
            "hand": [{"slot": i, "card": None, "cost": None, "legal": False} for i in range(4)],
            "next_card": None,
            "elixir": None,
            "cycle": None,
            "cycle_known": False,
            "evolutions": None,
            "abilities": None,
        },
        "opponent": {"deck": [None] * 8, "hand": None, "cycle": None, "elixir": None},
        "public": {
            "clock_ms_remaining": None,
            "phase": "battle",
            "elixir_rate": None,
            "entities": [],
            "effects": None,
            "projectiles": None,
            "plays": None,
        },
        "legal": {"wait": True, "positions": [[False] * 576 for _ in range(4)], "abilities": []},
    }


class ButtercupSession:
    """Drop-in replacement for PolicySessionV4 using Buttercup by B)."""

    def __init__(
        self,
        loaded: ButtercupLoaded,
        owner: int,
        sample: bool = False,
        threshold: float = 0.45,
    ) -> None:
        from cr_ai.env import masks as M_cr
        from cr_ai.env import tables as T_cr
        from live_bot.unit_facts import catalog

        self.loaded = loaded
        self.owner = int(owner)
        self.sample = bool(sample)
        self.dev = torch.device(loaded.device)
        self.id_to_name = _build_id_to_name()
        self.costs = catalog()["costs"]
        self.place_flat, self.card_cls = M_cr.all_masks()
        self._cr_card_id = T_cr.card_id

        w = loaded.window_ms
        self.threshold = threshold if w == THRESHOLD_WINDOW_MS else 1.0 - (1.0 - threshold) ** (w / THRESHOLD_WINDOW_MS)
        self.deck: list[dict] = []
        self.forms: dict[str, int] = {}
        self.events: list[dict] = []
        self.seen_opp_oids: set[int] = set()
        self.last_play_ms: int | None = None

    def _resolve_name(self, card_id: Any, fallback: str | None = None) -> str:
        if card_id is not None:
            try:
                nm = self.id_to_name.get(int(card_id))
                if nm:
                    return nm
            except Exception:
                pass
        return fallback or ""

    def start_episode(self, obs: Any, initial_elixir: dict[int, float] | None = None) -> None:
        me = next(pl for pl in obs.players if int(pl.owner) == self.owner)
        deck_raw = list(getattr(me, "deck", ()) or ())[:8]
        self.deck = []
        self.forms = {}
        for cid in deck_raw:
            nm = self._resolve_name(cid)
            if nm:
                self.deck.append({"card": nm, "form": 0})
                self.forms[nm] = 0
        # Populate forms from initial hand if present
        hand_rt = (getattr(me, "metadata", None) or {}).get("hand_runtime_by_slot") or {}
        for idx, slot in enumerate(list(getattr(me, "hand", ()) or ())[:4]):
            cid = slot if isinstance(slot, int) else getattr(slot, "card_id", None)
            nm = self._resolve_name(cid)
            fc = (hand_rt.get(str(idx)) or {}).get("form_code", 0)
            fm = int(fc) if fc in (1, 2) else _form_int(getattr(slot, "form", None))
            if nm and fm:
                self.forms[nm] = fm
                for d in self.deck:
                    if d["card"] == nm:
                        d["form"] = fm
        self.events.clear()
        self.seen_opp_oids.clear()
        self.last_play_ms = None

    def end_episode(self) -> None:
        self.events.clear()
        self.seen_opp_oids.clear()

    def _add_event(self, event: dict) -> None:
        i = len(self.events)
        while i and self.events[i - 1]["elapsed_ms"] > event["elapsed_ms"]:
            i -= 1
        self.events.insert(i, event)

    def _tower_state(self, obs: Any) -> int:
        el = er = ol = orr = False
        for t in obs.towers:
            if getattr(t, "tower_kind", "") == "king":
                continue
            if int(getattr(t, "hitpoints", 0) or 0) <= 0:
                continue
            tx, _ = _xy(getattr(t, "position", None))
            left = tx < 9000.0
            own = int(t.owner) == self.owner
            if own and left:
                ol = True
            elif own and not left:
                orr = True
            elif not own and left:
                el = True
            else:
                er = True
        return int(not el) + 2 * int(not er) + 4 * int(not ol) + 8 * int(not orr)

    def _build_entities(self, obs: Any, now_ms: int) -> list[dict]:
        from live_bot.unit_facts import trained_form

        out: list[dict] = []
        p = self.owner
        for t in obs.towers:
            hp = int(getattr(t, "hitpoints", 0) or 0)
            if hp <= 0:
                continue
            mhp = int(getattr(t, "max_hitpoints", hp) or max(1, hp))
            tx, ty = _xy(getattr(t, "position", None))
            y_view = ty if p == 0 else (32000.0 - ty)
            tname = "KingTower" if getattr(t, "tower_kind", "") == "king" else "PrincessTower"
            out.append({
                "track": int(getattr(t, "entity_id", 0) or 0),
                "type": tname,
                "owner": "self" if int(t.owner) == p else "opponent",
                "x": float(tx / 18000.0),
                "y": float(1.0 - y_view / 32000.0),
                "hp": hp,
                "max_hp": mhp,
                **dict.fromkeys(("kind", "radius", "flying", "deploy_ms", "stun_ms", "knockback_ms",
                                 "status_flags", "shield", "target")),
                "level": 14,
            })

        for e in obs.entities:
            oid = int(getattr(e, "entity_id", 0) or 0)
            own = int(e.owner)
            kind = str(getattr(e, "entity_kind", "troop") or "troop").lower()
            if "tower" in kind or "king" in kind or "proj" in kind:
                continue
            gid = getattr(e, "card_id", None) or getattr(e, "native_data_global_id", None)
            raw_name = self._resolve_name(gid, kind)
            name = trained_form(raw_name) if raw_name else None
            if name is None:
                continue
            ex, ey = _xy(getattr(e, "position", None))
            y_view = ey if p == 0 else (32000.0 - ey)
            hp = int(getattr(e, "hitpoints", 0) or 0)
            mhp = int(getattr(e, "max_hitpoints", hp) or max(1, hp))
            out.append({
                "track": oid,
                "type": name,
                "owner": "self" if own == p else "opponent",
                "x": float(ex / 18000.0),
                "y": float(1.0 - y_view / 32000.0),
                "hp": hp,
                "max_hp": mhp,
                **dict.fromkeys(("kind", "radius", "flying", "deploy_ms", "stun_ms", "knockback_ms",
                                 "status_flags", "shield", "target")),
                "level": 14,
            })

            if own != p and oid not in self.seen_opp_oids:
                self.seen_opp_oids.add(oid)
                cname = self._resolve_name(getattr(e, "card_id", None) or gid)
                if cname in self.costs:
                    self._add_event({
                        "elapsed_ms": max(0, now_ms),
                        "owner": "opponent",
                        "kind": "play_card",
                        "card": cname,
                        "position_source_units": {"x": ex, "y": (1.0 - y_view / 32000.0) * 32000.0},
                        "form_at_play": 0,
                        "level": None,
                    })
        return out

    def decide(self, obs: Any, force_act: bool = False) -> Any:
        from live_bot.buttercup_format_v2 import fill_battle, public_state
        from live_bot.causal_spatial_context import deployment_context
        from live_bot.recurrent_policy_v2 import collate
        from live_bot.spatial_decision_policy import SCHEMA
        from live_bot.spatial_decision_policy_v2 import gate_inputs
        from native_runner.contracts import ActionKind, ActionV1, TargetKind

        t0 = time.monotonic()
        p = self.owner
        now_ms = int(obs.tick) * TICK_MS
        entities = self._build_entities(obs, now_ms)

        if now_ms < 2000:
            ms = (time.monotonic() - t0) * 1000.0
            return SimpleNamespace(inference_ms=ms, decoded=SimpleNamespace(actions=[ActionV1(owner=p, kind=ActionKind.WAIT)]))

        me = next(pl for pl in obs.players if int(pl.owner) == p)
        elixir = min(10.0, float(getattr(me, "elixir_exact", None) or 0.0))
        eff_elixir = float(obs.action_mask.reasons.get("effective_elixir", elixir))

        hand: list[str | None] = [None, None, None, None]
        playable = [bool(x) for x in (obs.action_mask.hand_slots or (False, False, False, False))[:4]]
        hand_rt = (getattr(me, "metadata", None) or {}).get("hand_runtime_by_slot") or {}
        for idx, slot in enumerate(list(getattr(me, "hand", ()) or ())[:4]):
            cid = slot if isinstance(slot, int) else getattr(slot, "card_id", None)
            nm = self._resolve_name(cid)
            hand[idx] = nm or None
            if nm and nm not in self.forms:
                fc = (hand_rt.get(str(idx)) or {}).get("form_code", 0)
                fm = int(fc) if fc in (1, 2) else _form_int(getattr(slot, "form", None))
                self.forms[nm] = fm
                if len(self.deck) < 8 and all(d["card"] != nm for d in self.deck):
                    self.deck.append({"card": nm, "form": fm})
            if nm and self.costs.get(nm, 99) > eff_elixir:
                playable[idx] = False

        upcoming = self._resolve_name(getattr(me, "next_card", None)) or None
        hud_hand = hand if all(c is not None and c in self.costs for c in hand) else None

        # Legal positions [4, 576] in Buttercup tile order (row 0 = enemy back line)
        tstate = self._tower_state(obs)
        positions = np.zeros((4, 576), dtype=bool)
        for idx in range(4):
            c = hand[idx]
            if playable[idx] and c:
                cid = self._cr_card_id(c)
                if cid > 0:
                    m2d = self.place_flat[self.card_cls[cid], p, tstate].reshape(32, 18)
                    positions[idx] = m2d[::-1, :].reshape(576)

        lag = 100
        prior = [e for e in self.events if e["elapsed_ms"] < now_ms]
        watermark = max(0, now_ms - lag)
        context = deployment_context(
            [{**e, "available_at_ms": e["elapsed_ms"]} for e in prior],
            decision_ms=now_ms,
            observed_until_ms=watermark,
            history_status="recorded_prefix",
            own_deck=self.deck,
            actor="team",
            owner_evidence={"self": "recorded_prefix", "opponent": "recorded_prefix"},
        )
        battle = _masked_battle(context)
        battle["public"]["entities"] = entities
        state_pub = public_state(
            [{k: e.get(k) for k in ("elapsed_ms", "owner", "kind", "card", "form_at_play")} for e in prior],
            own_deck=[c["card"] for c in self.deck],
            own_forms=self.forms,
            at_ms=now_ms,
            opponent_until_ms=watermark,
        )
        filled = fill_battle(battle, state_pub, elixir_override=elixir, hand_override=hud_hand, next_override=upcoming)
        l_age = min(now_ms, lag)
        evidence = {
            "status": "estimated",
            "age_ms": l_age,
            "confidence": 0.0,
            "observation_lag_ms": l_age,
            "true_age_ms": l_age,
        }
        observation = {"schema": SCHEMA, "history": context, "battle": filled, "arena_evidence": evidence}

        encoded = self.loaded.tensor.encode(observation)
        g = gate_inputs(observation["battle"])
        m = self.loaded.model

        with torch.inference_mode():
            packed = {k: (v.to(self.dev) if hasattr(v, "to") else v) for k, v in collate([encoded]).items()}
            res = m.spatial(packed)
            dstate = res["decision_state"]
            gate = m.timing_from_state(
                dstate,
                torch.as_tensor(g["hud"][None], device=self.dev),
                torch.as_tensor(positions[None], device=self.dev),
                torch.as_tensor(g["public_timing"][None], device=self.dev),
                ability_legal=torch.zeros(1, dtype=torch.bool, device=self.dev),
            )
            probs = gate.softmax(-1)[0].tolist()
            deck_logits = res["deck_card_logits"][0]
            deck_ids = packed["deck_ids"][0]

            any_legal = bool(positions.any())
            verdict = (probs[1] >= self.threshold) or bool(force_act)
            if not verdict or not any_legal or (self.last_play_ms is not None and now_ms - self.last_play_ms < 300):
                actions = [ActionV1(owner=p, kind=ActionKind.WAIT)]
            else:
                deck_cards = [r["card"] for r in observation["battle"]["own"]["deck"]]
                choice = [k for k in range(4) if hand[k] in deck_cards and positions[k].any()]
                if not choice:
                    actions = [ActionV1(owner=p, kind=ActionKind.WAIT)]
                else:
                    slot = max(choice, key=lambda k: float(deck_logits[deck_cards.index(hand[k])]))
                    card_id = deck_ids[deck_cards.index(hand[slot])][None]
                    tiles = m.spatial.placement_logits(dstate, card_id)[0]
                    tile = int(tiles.masked_fill(~torch.as_tensor(positions[slot], device=self.dev), -1e9).argmax())
                    brow, col = divmod(tile, 18)
                    row_own = 31 - brow
                    row_world = row_own if p == 0 else (31 - row_own)
                    self.last_play_ms = now_ms
                    self._add_event({
                        "elapsed_ms": now_ms + RUN_DELAY_MS,
                        "owner": "self",
                        "kind": "play_card",
                        "card": hand[slot],
                        "position_source_units": {"x": (col + 0.5) / 18.0 * 18000.0, "y": (brow + 0.5) / 32.0 * 32000.0},
                    })
                    actions = [
                        ActionV1(
                            owner=p,
                            kind=ActionKind.PLAY_CARD,
                            hand_slot=int(slot),
                            target_kind=TargetKind.GRID,
                            target_grid=(int(col), int(row_world)),
                        )
                    ]

        ms = (time.monotonic() - t0) * 1000.0
        return SimpleNamespace(inference_ms=ms, decoded=SimpleNamespace(actions=actions))
