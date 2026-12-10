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
for p in (HERE, SONDE, BUTTERCUP_DIR):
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


OPP_PLAY_DEDUP_MS = 1500      # issue #3: one play per (card, 1.5 s window)
BOARD_ADVANCE_MS = 850        # issue #5: board extrapolated to when the play lands (as crforge)
ABILITY_THRESHOLD = 0.02      # issue #2: hero ability when its window probability reaches this
ABILITY_COOLDOWN_MS = 1500    # do not tap the ability button again while the last tap resolves
# Aide a la defense : une troupe ennemie est dans ma moitie depuis un moment et j'ai de quoi repondre.
# Le modele choisit toujours la carte et l'endroit ; seul le seuil "jouer maintenant" est abaisse.
DEFENSE_DELAY_MS = 1000       # menace presente depuis au moins ce temps
DEFENSE_THRESHOLD = 0.12      # seuil abaisse sous menace (au lieu de 0.45)
DEFENSE_FORCE_MS = 3000       # menace depuis ce temps, elixir suffisant : on joue
DEFENSE_MIN_ELIXIR = 4.0
LEAK_GUARD_MS = 5000          # at >= 9.8 elixir this long with a legal play, a wait becomes a play
MIN_PLAY_GAP_MS = 300
# TEST : si ce fichier existe, la capacite est activee des que la sonde la dit disponible.
FORCE_ABILITY_FLAG = HERE / "force_ability.flag"


def _level(name: str, max_hp: Any) -> int | None:
    """Real card level from the unit's max hp (as crforge boards carry it); None = model's assumed level."""
    try:
        from live_bot.unit_facts import LEVEL_ANCHORS_CRFORGE, level_from_max_hp
        path = LEVEL_ANCHORS_CRFORGE if LEVEL_ANCHORS_CRFORGE.exists() else None
        return level_from_max_hp(name, max_hp, path) if path else level_from_max_hp(name, max_hp)
    except Exception:
        return None


def _clamp01(v: float) -> float:
    return min(1.0, max(0.0, float(v)))


class ButtercupSession:
    """Drop-in replacement for PolicySessionV4 using Buttercup by B)."""

    def __init__(
        self,
        loaded: ButtercupLoaded,
        owner: int,
        sample: bool = False,
        threshold: float = 0.45,
        gate: str | None = None,
    ) -> None:
        from cr_ai.env import masks as M_cr
        from cr_ai.env import tables as T_cr
        from live_bot.unit_facts import catalog

        self.loaded = loaded
        self.owner = int(owner)
        self.sample = bool(sample)
        # 'threshold' (crforge default): play as soon as P(play) >= threshold. 'sampled': random draw per step,
        # slower to react -> only for the Stochastic mode.
        self.gate = gate or ("sampled" if self.sample else "threshold")
        self.dev = torch.device(loaded.device)
        self.id_to_name = _build_id_to_name()
        self.costs = catalog()["costs"]
        self.place_flat, self.card_cls = M_cr.all_masks()
        self._cr_card_id = T_cr.card_id
        self.rng = np.random.default_rng()

        w = loaded.window_ms
        self.threshold = threshold if w == THRESHOLD_WINDOW_MS else 1.0 - (1.0 - threshold) ** (w / THRESHOLD_WINDOW_MS)
        self.deck: list[dict] = []
        self.forms: dict[str, int] = {}
        self.events: list[dict] = []
        self.seen_opp_oids: set[int] = set()
        self.enemy_last_play: dict[str, int] = {}
        self.hp_seen: dict[int, list[tuple[int, int]]] = {}
        self.last_play_ms: int | None = None
        self.last_ability_ms: int | None = None
        self.last_decide_ms: int | None = None
        self.full_since: int | None = None
        self.threat_since: int | None = None
        self.defense_assists = 0
        self._ability_seen = False

    def _resolve_name(self, card_id: Any, fallback: str | None = None) -> str:
        if card_id is not None:
            try:
                nm = self.id_to_name.get(int(card_id))
                if nm:
                    return nm
            except Exception:
                pass
        return fallback or ""

    def _set_form(self, nm: str, fm: int) -> None:
        """Issue #6: a form seen later in the match (evo charged, hero) updates forms and the deck."""
        if not nm or not fm:
            return
        if self.forms.get(nm, 0) == 0:
            self.forms[nm] = fm
            for d in self.deck:
                if d["card"] == nm:
                    d["form"] = fm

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
        hand_rt = (getattr(me, "metadata", None) or {}).get("hand_runtime_by_slot") or {}
        for idx, slot in enumerate(list(getattr(me, "hand", ()) or ())[:4]):
            cid = slot if isinstance(slot, int) else getattr(slot, "card_id", None)
            nm = self._resolve_name(cid)
            fc = (hand_rt.get(str(idx)) or {}).get("form_code", 0)
            fm = int(fc) if fc in (1, 2) else _form_int(getattr(slot, "form", None))
            self._set_form(nm, fm)
        self.events.clear()
        self.seen_opp_oids.clear()
        self.enemy_last_play.clear()
        self.hp_seen.clear()
        self.last_play_ms = None
        self.last_ability_ms = None
        self.last_decide_ms = None
        self.full_since = None
        self._ability_seen = False
        self.threat_since = None
        self.defense_assists = 0

    def end_episode(self) -> None:
        self.events.clear()
        self.seen_opp_oids.clear()
        self.enemy_last_play.clear()
        self.hp_seen.clear()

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

    def _track_enemy_plays(self, obs: Any, now_ms: int) -> None:
        """Issues #1, #3, #4: opponent plays from new board objects, one per card per window,
        only for the object the card itself puts down (not spawns, death units, projectiles of troops),
        with the position clamped to the arena grid exactly like crforge."""
        import name_maps

        p = self.owner
        for e in obs.entities:
            oid = int(getattr(e, "entity_id", 0) or 0)
            own = getattr(e, "owner", None)
            if own is None or int(own) == p or oid in self.seen_opp_oids:
                continue
            kind = str(getattr(e, "entity_kind", "") or "").lower()
            if "tower" in kind or "king" in kind:
                continue
            self.seen_opp_oids.add(oid)
            card = name_maps.entity_card_name(e) or ""
            if card not in self.costs:
                continue
            unit = name_maps.entity_unit_name(e) or ""
            if not name_maps.is_card_own_object(card, unit):
                continue  # spawned by a building, a death spawn, a troop's own projectile ...
            last = self.enemy_last_play.get(card)
            if last is not None and now_ms - last < OPP_PLAY_DEDUP_MS:
                continue  # same play: Skeletons x3, Barbarians x5, Goblin Gang ...
            self.enemy_last_play[card] = now_ms
            ex, ey = _xy(getattr(e, "position", None))
            y_view = ey if p == 0 else (32000.0 - ey)
            x = min(35, max(1, round(ex / 18000.0 * 36))) / 36
            y = min(63, max(1, round((1.0 - y_view / 32000.0) * 64))) / 64
            self._add_event({
                "elapsed_ms": max(0, now_ms),
                "owner": "opponent",
                "kind": "play_card",
                "card": card,
                "position_source_units": {"x": x * 18000.0, "y": y * 32000.0},
                "form_at_play": 0,
                "level": None,
            })

    def _build_entities(self, obs: Any, now_ms: int, horizon: int = 0) -> list[dict]:
        import name_maps
        from live_bot.unit_facts import trained_form

        out: list[dict] = []
        p = self.owner
        flip = -1.0 if p == 0 else 1.0   # view y grows toward the enemy for both seats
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
                "x": _clamp01(tx / 18000.0),
                "y": _clamp01(1.0 - y_view / 32000.0),
                "hp": hp,
                "max_hp": mhp,
                **dict.fromkeys(("kind", "radius", "flying", "deploy_ms", "stun_ms", "knockback_ms",
                                 "status_flags", "shield", "target")),
                "level": _level(tname, mhp),
            })

        for e in obs.entities:
            oid = int(getattr(e, "entity_id", 0) or 0)
            own = getattr(e, "owner", None)
            if own is None:
                continue
            own = int(own)
            kind = str(getattr(e, "entity_kind", "troop") or "troop").lower()
            if kind not in ("troop", "building"):
                continue  # crforge boards hold troops and buildings only (no spells, areas, projectiles, effects)
            raw_name = name_maps.entity_unit_name(e)   # issue #4: unit names, not card names
            name = trained_form(raw_name) if raw_name else None
            if name is None:
                continue
            ex, ey = _xy(getattr(e, "position", None))
            y_view = ey if p == 0 else (32000.0 - ey)
            x, y = ex / 18000.0, 1.0 - y_view / 32000.0
            raw_hp = getattr(e, "hitpoints", None)
            raw_mhp = getattr(e, "max_hitpoints", None)
            mhp = int(raw_mhp) if raw_mhp else None
            if raw_hp is None:
                hp = mhp  # hp not read: an unhurt unit (as crforge), never a dead one
            else:
                hp = int(raw_hp)
                if hp <= 0:
                    continue  # dead / dying
                if mhp is None:
                    mhp = hp
            moving = kind == "troop"
            if own != p and moving and hp is not None:
                seen = self.hp_seen.setdefault(oid, [])
                seen.append((now_ms, hp))
                while seen and now_ms - seen[0][0] > 1500:
                    seen.pop(0)
            if horizon > 0 and moving:
                vel = getattr(e, "velocity", None)
                if vel is not None:
                    vx, vy = _xy(vel)   # world units per tick
                    steps = horizon / TICK_MS
                    x += vx / 18000.0 * steps
                    y += flip * vy / 32000.0 * steps
                if own != p and mhp and hp is not None:
                    older = [s for s in self.hp_seen.get(oid, []) if now_ms - s[0] >= 500]
                    if older:
                        rate = max(0.0, (older[-1][1] - hp) / max(1, now_ms - older[-1][0]))
                        if rate > 0:
                            hp = max(round(0.03 * mhp), round(hp - 0.75 * rate * horizon))
            out.append({
                "track": oid,
                "type": name,
                "owner": "self" if own == p else "opponent",
                "x": _clamp01(x),
                "y": _clamp01(y),
                "hp": hp,
                "max_hp": mhp,
                **dict.fromkeys(("kind", "radius", "flying", "deploy_ms", "stun_ms", "knockback_ms",
                                 "status_flags", "shield", "target")),
                "level": _level(name, mhp),
            })
        return out

    def _observation(self, now_ms: int, entities: list[dict], elixir: float, hud_hand, upcoming) -> dict:
        from live_bot.buttercup_format_v2 import fill_battle, public_state
        from live_bot.causal_spatial_context import deployment_context
        from live_bot.spatial_decision_policy import SCHEMA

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
        return {"schema": SCHEMA, "history": context, "battle": filled, "arena_evidence": evidence}

    def _forward(self, observation: dict, positions: np.ndarray, ability_legal: bool = False):
        from live_bot.recurrent_policy_v2 import collate
        from live_bot.spatial_decision_policy_v2 import gate_inputs

        m = self.loaded.model
        encoded = self.loaded.tensor.encode(observation)
        g = gate_inputs(observation["battle"])
        with torch.inference_mode():
            packed = {k: (v.to(self.dev) if hasattr(v, "to") else v) for k, v in collate([encoded]).items()}
            res = m.spatial(packed)
            dstate = res["decision_state"]
            gate = m.timing_from_state(
                dstate,
                torch.as_tensor(g["hud"][None], device=self.dev),
                torch.as_tensor(positions[None], device=self.dev),
                torch.as_tensor(g["public_timing"][None], device=self.dev),
                ability_legal=torch.tensor([bool(ability_legal)], dtype=torch.bool, device=self.dev),
            )
            probs = gate.softmax(-1)[0].tolist()
        return packed, res, dstate, probs, g

    def decide(self, obs: Any, force_act: bool = False) -> Any:
        from native_runner.contracts import ActionKind, ActionV1, TargetKind

        t0 = time.monotonic()
        p = self.owner
        now_ms = int(obs.tick) * TICK_MS
        self._track_enemy_plays(obs, now_ms)
        wait = [ActionV1(owner=p, kind=ActionKind.WAIT)]

        if now_ms < 2000:
            ms = (time.monotonic() - t0) * 1000.0
            return SimpleNamespace(inference_ms=ms, decoded=SimpleNamespace(actions=wait))

        me = next(pl for pl in obs.players if int(pl.owner) == p)
        elixir = min(10.0, float(getattr(me, "elixir_exact", None) or 0.0))
        eff_elixir = float(obs.action_mask.reasons.get("effective_elixir", elixir))

        # Issue #5: slots whose play is still on its way (sent, not yet confirmed by the probe)
        pending = [False] * 4
        for pa in getattr(obs, "pending_actions", ()) or ():
            hs = getattr(getattr(pa, "action", None), "hand_slot", None)
            if hs is not None and 0 <= int(hs) < 4:
                pending[int(hs)] = True

        hand: list[str | None] = [None, None, None, None]
        playable = [bool(x) for x in (obs.action_mask.hand_slots or (False, False, False, False))[:4]]
        hand_rt = (getattr(me, "metadata", None) or {}).get("hand_runtime_by_slot") or {}
        for idx, slot in enumerate(list(getattr(me, "hand", ()) or ())[:4]):
            cid = slot if isinstance(slot, int) else getattr(slot, "card_id", None)
            nm = self._resolve_name(cid)
            hand[idx] = nm or None
            if nm:
                fc = (hand_rt.get(str(idx)) or {}).get("form_code", 0)
                fm = int(fc) if fc in (1, 2) else _form_int(getattr(slot, "form", None))
                if nm not in self.forms:
                    self.forms[nm] = fm
                    if len(self.deck) < 8 and all(d["card"] != nm for d in self.deck):
                        self.deck.append({"card": nm, "form": fm})
                else:
                    self._set_form(nm, fm)
            if nm and self.costs.get(nm, 99) > eff_elixir:
                playable[idx] = False

        upcoming = self._resolve_name(getattr(me, "next_card", None)) or None
        hud_hand = hand if all(c is not None and c in self.costs for c in hand) else None

        # Legal positions [4, 576] in Buttercup tile order (row 0 = enemy back line)
        tstate = self._tower_state(obs)
        positions = np.zeros((4, 576), dtype=bool)
        for idx in range(4):
            c = hand[idx]
            if playable[idx] and c and not pending[idx]:
                cid = self._cr_card_id(c)
                if cid > 0:
                    m2d = self.place_flat[self.card_cls[cid], p, tstate].reshape(32, 18)
                    positions[idx] = m2d[::-1, :].reshape(576)

        board_entities = self._build_entities(obs, now_ms, BOARD_ADVANCE_MS)
        threatened = any(e.get("owner") == "opponent" and e.get("y", 0) >= 0.55
                         and e.get("type") not in ("KingTower", "PrincessTower")
                         and (e.get("hp") is None or e["hp"] > 0) for e in board_entities)
        if not threatened:
            self.threat_since = None
        elif self.threat_since is None:
            self.threat_since = now_ms
        observation = self._observation(now_ms, board_entities,
                                        elixir, hud_hand, upcoming)
        packed, res, dstate, probs, g = self._forward(observation, positions)
        m = self.loaded.model
        deck_logits = res["deck_card_logits"][0]
        deck_ids = packed["deck_ids"][0]
        deck_cards = [r["card"] for r in observation["battle"]["own"]["deck"]]

        # 4-card hand probabilities for the live UI
        hand_logits = []
        hand_legal = []
        for k in range(4):
            nm = hand[k]
            ok_k = bool(nm and nm in deck_cards and positions[k].any())
            hand_legal.append(ok_k)
            hand_logits.append(float(deck_logits[deck_cards.index(nm)]) if ok_k else -1e9)
        if any(hand_legal):
            hp = torch.softmax(torch.tensor(hand_logits, dtype=torch.float32), dim=0).tolist()
        else:
            hp = [0.0, 0.0, 0.0, 0.0]
        chosen_slot = None
        ability_prob = 0.0
        actions = wait

        # Issue #2: hero/champion ability, decided on the board as observed (no advance), like crforge
        ability_sources = list(getattr(obs.action_mask, "ability_sources", ()) or ())
        ability_ready = (self.last_ability_ms is None or now_ms - self.last_ability_ms >= ABILITY_COOLDOWN_MS)
        acted = False
        forced = FORCE_ABILITY_FLAG.exists()
        if ability_sources and not self._ability_seen:
            self._ability_seen = True
            print(f"ABILITY available (probe): source {ability_sources[0]} | "
                  f"model ready={bool(g.get('ability_legal'))} | force={forced}", flush=True)
        if ability_sources and ability_ready and (g.get("ability_legal") or forced):
            plain = self._observation(now_ms, self._build_entities(obs, now_ms, 0), elixir, hud_hand, upcoming)
            p_ab = self._forward(plain, positions, ability_legal=True)[3]
            if len(p_ab) == 3:
                ability_prob = float(p_ab[2])
            if forced or ability_prob >= ABILITY_THRESHOLD:
                self.last_ability_ms = now_ms
                self._add_event({"elapsed_ms": now_ms, "owner": "self", "kind": "activate_ability",
                                 "card": None, "position_source_units": None})
                actions = [ActionV1(owner=p, kind=ActionKind.ACTIVATE_ABILITY,
                                    source_entity=int(ability_sources[0]),
                                    metadata={"ability_slot": 1})]
                acted = True

        if not acted:
            any_legal = bool(positions.any())
            if self.gate == "sampled":   # issue #5: 'sampled' gate, per decision period
                period = 250 if self.last_decide_ms is None else min(1000, max(50, now_ms - self.last_decide_ms))
                p_play = 1.0 - (1.0 - probs[1]) ** (period / max(1, self.loaded.window_ms))
                verdict = bool(self.rng.random() < p_play)
            else:
                verdict = probs[1] >= self.threshold
            verdict = verdict or bool(force_act)
            if (not verdict and any_legal and self.threat_since is not None and eff_elixir >= DEFENSE_MIN_ELIXIR):
                under = now_ms - self.threat_since
                if ((under >= DEFENSE_DELAY_MS and probs[1] >= DEFENSE_THRESHOLD)
                        or under >= DEFENSE_FORCE_MS):
                    verdict = True
                    self.defense_assists += 1
            if elixir < 9.8:
                self.full_since = None
            elif self.full_since is None:
                self.full_since = now_ms
            if (not verdict and any_legal and self.full_since is not None
                    and now_ms - self.full_since >= LEAK_GUARD_MS):
                verdict = True
            gap_ok = self.last_play_ms is None or now_ms - self.last_play_ms >= MIN_PLAY_GAP_MS
            if verdict and gap_ok:
                choice = [k for k in range(4) if hand[k] in deck_cards and (positions[k].any() or pending[k])]
                if choice:
                    slot = max(choice, key=lambda k: float(deck_logits[deck_cards.index(hand[k])]))
                    if not pending[slot] and positions[slot].any():
                        chosen_slot = int(slot)
                        card_id = deck_ids[deck_cards.index(hand[slot])][None]
                        with torch.inference_mode():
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
                    # else: the card it wants is still on its way -> wait (crforge 'pending_rechosen')
        self.last_decide_ms = now_ms

        viz_slots = [
            {
                "slot": k,
                "card": hand[k] or f"Slot {k + 1}",
                "prob": float(hp[k]) if hand_legal[k] else 0.0,
                "playable": bool(hand_legal[k]),
            }
            for k in range(4)
        ]
        viz = {"act_prob": float(probs[1]), "defense_assists": self.defense_assists, "ability_prob": ability_prob, "chosen_slot": chosen_slot, "slots": viz_slots}
        ms = (time.monotonic() - t0) * 1000.0
        return SimpleNamespace(inference_ms=ms, decoded=SimpleNamespace(actions=actions), viz=viz)
