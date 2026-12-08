"""Adapter allowing Superbaaaaber/cr-rl-public checkpoints (e.g. ppo_step724051358.pt,
bc_v2_ft3.pt) to run on top of SONDE_PROPRE's cr_reader probe and light_bridge.py.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import torch

HERE = Path(__file__).resolve().parent
SONDE = HERE.parent
if str(SONDE) not in sys.path:
    sys.path.insert(0, str(SONDE))

from cr_ai.config import _wrap
from cr_ai.env import features as F_cr
from cr_ai.env import masks as M_cr
from cr_ai.env import rasterize as R_cr
from cr_ai.env import tables as T_cr
from cr_ai.env.engine_adapter import (
    CLS_BUILDING,
    CLS_KING,
    CLS_PROJ,
    CLS_SPELL,
    CLS_TOWER,
    CLS_TROOP,
    UNIT_DTYPE,
)
from cr_ai.env.opponent_tracker import OpponentTracker
from cr_ai.model.net import Net, input_keys


@dataclass
class CrRlLoaded:
    model: Net
    cfg: Any
    place_flat: np.ndarray
    card_cls: np.ndarray
    device: str
    checkpoint_sha256: str
    is_cr_rl: bool = True


def _build_id_maps() -> tuple[dict[int, str], dict[str, int]]:
    """Map native dataGlobalId -> cr_ai card/unit name using native_runner specs."""
    id_to_name: dict[int, str] = {}
    specs_path = SONDE / "native_runner" / "data" / "competitive" / "card_specs.json.gz"
    if specs_path.exists():
        raw = json.loads(gzip.open(specs_path, "rb").read())
        for c in raw.get("specs", []):
            cid = c.get("card_id")
            name = c.get("name")
            if cid is not None and name:
                id_to_name[int(cid)] = str(name)
        for ab in raw.get("abilities", []):
            cid = ab.get("source_card_id")
            aid = ab.get("ability_id")
            if cid is not None and aid:
                id_to_name.setdefault(int(cid), str(aid))

    for fn in ("effects.json.gz", "projectiles.json.gz"):
        p = SONDE / "native_runner" / "data" / "competitive" / fn
        if p.exists():
            raw = json.loads(gzip.open(p, "rb").read())
            reg = raw.get("global_id_registry") or {}
            if isinstance(reg, dict):
                for k, v in reg.items():
                    try:
                        gid = int(k)
                        nm = v.get("name") if isinstance(v, dict) else str(v)
                        if nm:
                            id_to_name.setdefault(gid, nm)
                    except Exception:
                        pass
    return id_to_name, T_cr.unit_vocab()


def is_cr_rl_checkpoint(checkpoint_path: str | Path) -> bool:
    """Return True if checkpoint is a cr-rl-public .pt file."""
    ck = torch.load(str(checkpoint_path), map_location="cpu", weights_only=False)
    if not isinstance(ck, dict):
        return False
    cfg = ck.get("cfg")
    sd = ck.get("model")
    return (
        isinstance(cfg, dict)
        and "env" in cfg
        and "model" in cfg
        and isinstance(sd, dict)
        and "noop_bias" in sd
        and "unit_emb.weight" in sd
    )


def load_cr_rl_checkpoint(checkpoint_path: str | Path, device: str = "cpu") -> CrRlLoaded:
    path = Path(checkpoint_path)
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    ck = torch.load(str(path), map_location="cpu", weights_only=False)
    cfg = _wrap(ck["cfg"])
    net = Net(cfg)
    net.load_state_dict(ck["model"], strict=False)
    net.to(device).eval()
    place_flat, card_cls = M_cr.all_masks()
    return CrRlLoaded(
        model=net,
        cfg=cfg,
        place_flat=place_flat,
        card_cls=card_cls,
        device=device,
        checkpoint_sha256=sha256,
    )


def _xy(pos: Any) -> tuple[float, float]:
    if pos is None:
        return 0.0, 0.0
    if hasattr(pos, "x") and hasattr(pos, "y"):
        return float(pos.x), float(pos.y)
    return float(pos[0]), float(pos[1])


def _norm_form(raw_form: Any) -> str:
    if not raw_form:
        return ""
    s = str(raw_form).lower()
    if "evo" in s:
        return "evo"
    if "hero" in s or "champ" in s:
        return "hero"
    return ""


class CrRlSession:
    """Drop-in replacement for PolicySessionV4 used by agent/light_bridge.py."""

    def __init__(self, loaded: CrRlLoaded, owner: int, sample: bool = False, temperature: float = 0.6) -> None:
        self.loaded = loaded
        self.net = loaded.model
        self.cfg = loaded.cfg
        self.dev = torch.device(loaded.device)
        self.owner = int(owner)
        self.sample = bool(sample)
        self.temperature = float(temperature)
        self.id_to_name, self.uvoc = _build_id_maps()
        self.keys = input_keys(self.cfg)
        self.opp_tracker = OpponentTracker(self.cfg.env)
        self.h: torch.Tensor | None = None
        self.c: torch.Tensor | None = None
        self.own_plays: dict[str, int] = {}
        self.seen_opp_oids: set[int] = set()
        self.last_card: str | None = None
        self.last_cell: int = -1
        self.king_fired: list[bool] = [False, False]

    def start_episode(self, obs: Any, initial_elixir: dict[int, float] | None = None) -> None:
        H = self.net.H
        self.h = torch.zeros(1, H, device=self.dev, dtype=torch.float32)
        self.c = torch.zeros(1, H, device=self.dev, dtype=torch.float32)
        self.opp_tracker.reset()
        if initial_elixir and (1 - self.owner) in initial_elixir:
            self.opp_tracker.elixir = float(initial_elixir[1 - self.owner])
        self.opp_tracker.tick = int(obs.tick)
        self.own_plays.clear()
        self.seen_opp_oids.clear()
        self.last_card = None
        self.last_cell = -1
        self.king_fired = [False, False]

    def end_episode(self) -> None:
        self.h = None
        self.c = None

    def _resolve_card_name(self, card_id: Any, fallback: str | None = None) -> str:
        if card_id is not None:
            try:
                nm = self.id_to_name.get(int(card_id))
                if nm:
                    return nm
            except Exception:
                pass
        return fallback or ""

    def _resolve_uid(self, entity: Any) -> int:
        gid = getattr(entity, "card_id", None) or getattr(entity, "native_data_global_id", None)
        nm = self._resolve_card_name(gid, getattr(entity, "entity_kind", None))
        if nm in self.uvoc:
            return self.uvoc[nm]
        # Try stripping common suffixes / matching prefix
        for cand in (nm, nm.split("_")[0] if nm else ""):
            if cand in self.uvoc:
                return self.uvoc[cand]
        return T_cr.UNK

    def _build_units(self, obs: Any) -> tuple[np.ndarray, list[tuple[str, int, bool, int]]]:
        rows = []
        abilities: list[tuple[str, int, bool, int]] = []
        for t in obs.towers:
            is_king = getattr(t, "tower_kind", "") == "king"
            cls = CLS_KING if is_king else CLS_TOWER
            tname = "KingTower" if is_king else "PrincessTower"
            uid = self.uvoc.get(tname, T_cr.UNK)
            hp = int(getattr(t, "hitpoints", 0) or 0)
            mhp = int(getattr(t, "max_hitpoints", hp) or max(1, hp))
            tx, ty = _xy(getattr(t, "position", None))
            if is_king and hp < mhp:
                self.king_fired[int(t.owner)] = True
            rows.append((
                int(getattr(t, "entity_id", 0) or 0),
                uid,
                int(t.owner),
                cls,
                0,
                int(round(tx)),
                int(round(ty)),
                0.0,
                0.0,
                hp,
                mhp,
                0.0,
                0.0,
                0,
                0,
            ))

        for e in obs.entities:
            oid = int(getattr(e, "entity_id", 0) or 0)
            own = int(e.owner)
            kind = str(getattr(e, "entity_kind", "troop") or "troop").lower()
            if "tower" in kind or "king" in kind:
                continue
            if "proj" in kind:
                cls = CLS_PROJ
            elif "spell" in kind or "area" in kind or "zone" in kind:
                cls = CLS_SPELL
            elif "build" in kind:
                cls = CLS_BUILDING
            else:
                cls = CLS_TROOP

            uid = self._resolve_uid(e)
            hp = int(getattr(e, "hitpoints", 0) or 0)
            mhp = int(getattr(e, "max_hitpoints", hp) or max(1, hp))
            dep_rt = getattr(e, "deployment_runtime", None) or {}
            dep = float(dep_rt.get("remaining_native_ms", 0.0) if isinstance(dep_rt, dict) else 0.0)
            ex, ey = _xy(getattr(e, "position", None))
            vx, vy = _xy(getattr(e, "velocity", None))
            rows.append((
                oid, uid, own, cls, 0,
                int(round(ex)), int(round(ey)),
                vx, vy, hp, mhp, dep, 0.0, 0, 0,
            ))

            if own != self.owner and oid not in self.seen_opp_oids and cls in (CLS_TROOP, CLS_BUILDING, CLS_SPELL):
                self.seen_opp_oids.add(oid)
                cname = self._resolve_card_name(getattr(e, "card_id", None) or getattr(e, "native_data_global_id", None))
                if cname and T_cr.card_id(cname) != T_cr.UNK:
                    self.opp_tracker.on_play(cname, "", int(obs.tick), T_cr.card_cost(cname))

        if not rows:
            return np.zeros(0, dtype=UNIT_DTYPE), abilities
        return np.array(rows, dtype=UNIT_DTYPE), abilities

    def decide(self, obs: Any, force_act: bool = False) -> Any:
        from native_runner.contracts import ActionKind, ActionV1, TargetKind

        t0 = time.monotonic()
        tick = int(obs.tick)
        ec = self.cfg.env
        oc = self.cfg.obs
        p = self.owner
        self.opp_tracker.advance(tick)

        units, _ = self._build_units(obs)
        gi, gf = R_cr.rasterize(units, p)
        ent_id, ent_num = R_cr.entities(units, p, int(oc.get("max_units", 128)))
        ent_ext = R_cr.entity_status(units, {}, int(oc.get("max_units", 128)))

        # Tower HP ratios [King, Left, Right]
        def _tw_ratios(side: int) -> np.ndarray:
            out = np.zeros(3, np.float32)
            for t in obs.towers:
                if int(t.owner) != side:
                    continue
                hp = max(0.0, float(getattr(t, "hitpoints", 0) or 0))
                mhp = max(1.0, float(getattr(t, "max_hitpoints", 1) or 1))
                r = min(1.0, hp / mhp)
                tx, _ = _xy(getattr(t, "position", None))
                if getattr(t, "tower_kind", "") == "king":
                    out[0] = r
                elif tx < 9000.0:
                    out[1] = r
                else:
                    out[2] = r
            return out

        me = next(pl for pl in obs.players if int(pl.owner) == p)
        own_elixir = float(getattr(me, "elixir_exact", None) or getattr(me, "elixir", 0.0) or 0.0)
        eff_elixir = float(obs.action_mask.reasons.get("effective_elixir", own_elixir))
        scal = F_cr.scalars(
            tick, own_elixir, _tw_ratios(p), _tw_ratios(1 - p),
            self.opp_tracker.elixir, ec, king_fired=self.king_fired,
        )

        # Hand & deck
        hand_names: list[str | None] = [None, None, None, None]
        forms: dict[str, str] = {}
        playable = [bool(x) for x in (obs.action_mask.hand_slots or (False, False, False, False))[:4]]
        hand_rt = (getattr(me, "metadata", None) or {}).get("hand_runtime_by_slot") or {}
        for idx, slot in enumerate(list(getattr(me, "hand", ()) or ())[:4]):
            cid = slot if isinstance(slot, int) else getattr(slot, "card_id", None)
            nm = self._resolve_card_name(cid)
            hand_names[idx] = nm or None
            if nm:
                fc = (hand_rt.get(str(idx)) or {}).get("form_code", 0)
                forms[nm] = "evo" if fc == 1 else ("hero" if fc == 2 else _norm_form(getattr(slot, "form", None)))
                if T_cr.card_cost(nm) > eff_elixir or tick < int(ec.min_deploy_tick):
                    playable[idx] = False

        nxt_name = self._resolve_card_name(getattr(me, "next_card", None) or getattr(obs, "next_card", None))
        hand_id, hand_form, hand_num = F_cr.hand_features(
            hand_names, nxt_name or None, forms, eff_elixir, own_elixir,
            tick, ec, float(oc.get("wait_norm_s", 10.0)), playable,
        )
        h_ext = F_cr.hand_ext(hand_names, nxt_name or None, forms, self.own_plays)

        deck_raw = list(getattr(me, "deck", ()) or getattr(obs, "deck", ()) or ())[:8]
        deck_names = [self._resolve_card_name(c) for c in deck_raw]
        while len(deck_names) < 8:
            deck_names.append("")
        deck_id, deck_form = F_cr.deck_features(deck_names, forms)

        opp_id, opp_form, opp_num = self.opp_tracker.features(
            tick, T_cr.card_id, F_cr.form_id, float(oc.get("since_norm_s", 30.0)),
        )
        o_ext = self.opp_tracker.ext_features(lambda c, f, n: F_cr.form_charge(c, f, n))

        K = int(ec.get("max_abilities", 2))
        ab_id = np.zeros(K, np.int16)
        ab_num = np.zeros((K, 2), np.float32)
        ab_ext = np.zeros((K, F_cr.AB_EXT), np.float32)
        ab_ext[:, 2] = 1.0

        pend_id = np.zeros(F_cr.MAX_PEND, np.int16)
        pend_num = np.zeros((F_cr.MAX_PEND, 3), np.float32)
        for i, pa in enumerate(list(getattr(obs, "pending_actions", ()) or ())[:F_cr.MAX_PEND]):
            nm = self._resolve_card_name(getattr(pa, "card_id", None))
            pend_id[i] = T_cr.card_id(nm)
            gx, gy = getattr(pa, "target_grid", (9, 16)) or (9, 16)
            pend_num[i] = [(gx + 0.5) / 18.0, (gy + 0.5) / 32.0, 0.5]

        last_id = np.array([T_cr.card_id(self.last_card)], np.int16)
        lx, ly = F_cr.cell_xy(self.last_cell)
        last_num = np.array([lx, ly], np.float32)

        tstate = M_cr.tower_state(units, p)
        card_mask = np.zeros(5 + K, bool)
        card_mask[0] = True
        for i in range(4):
            if playable[i] and hand_id[i] > 0:
                if self.loaded.place_flat[self.loaded.card_cls[hand_id[i]], p, tstate].any():
                    card_mask[1 + i] = True

        if force_act and card_mask[1:5].any():
            card_mask[0] = False

        obs_np = {
            "gi": gi[None],
            "gf": gf[None],
            "scal": scal[None],
            "hand_id": hand_id[None],
            "hand_form": hand_form[None],
            "hand_num": hand_num[None],
            "deck_id": deck_id[None],
            "deck_form": deck_form[None],
            "opp_id": opp_id[None],
            "opp_form": opp_form[None],
            "opp_num": opp_num[None],
            "ab_id": ab_id[None],
            "ab_num": ab_num[None],
            "pend_id": pend_id[None],
            "pend_num": pend_num[None],
            "last_id": last_id[None],
            "last_num": last_num[None],
            "card_mask": card_mask[None],
            "tstate": np.array([tstate], np.int64),
            "ent_id": ent_id[None],
            "ent_num": ent_num[None],
            "ab_ext": ab_ext[None],
            "hand_ext": h_ext[None],
            "opp_ext": o_ext[None],
            "ent_ext": ent_ext[None],
        }
        obs_t = {k: torch.as_tensor(obs_np[k], device=self.dev) for k in self.keys if k in obs_np}

        with torch.no_grad():
            out, (self.h, self.c) = self.net(obs_t, (self.h, self.c))
            pol = self.net.policy_logits(out["card"].float())
            if self.sample:
                probs = torch.softmax(pol / max(0.05, self.temperature), dim=-1)
                sel = int(torch.multinomial(probs, 1).item())
            else:
                sel = int(pol.argmax(dim=-1).item())

            actions: list[ActionV1] = []
            if 1 <= sel <= 4:
                sel_t = torch.tensor([sel], device=self.dev, dtype=torch.long)
                place = self.net.place_logits(out, sel_t).float()[0]
                hid = int(hand_id[sel - 1])
                pm = torch.as_tensor(self.loaded.place_flat[self.loaded.card_cls[hid], p, tstate], device=self.dev)
                place = place.masked_fill(~pm, -1e9)
                if self.sample:
                    p_probs = torch.softmax(place / max(0.05, self.temperature), dim=-1)
                    cell = int(torch.multinomial(p_probs, 1).item())
                else:
                    cell = int(place.argmax(dim=-1).item())

                cx, cy_view = cell % 18, cell // 18
                row_world = cy_view if p == 0 else (31 - cy_view)
                cname = hand_names[sel - 1]
                if cname:
                    self.own_plays[cname] = self.own_plays.get(cname, 0) + 1
                    self.last_card = cname
                    self.last_cell = cell
                actions.append(
                    ActionV1(
                        owner=p,
                        kind=ActionKind.PLAY_CARD,
                        hand_slot=sel - 1,
                        target_kind=TargetKind.GRID,
                        target_grid=(int(cx), int(row_world)),
                    )
                )
            else:
                actions.append(ActionV1(owner=p, kind=ActionKind.WAIT))

        ms = (time.monotonic() - t0) * 1000.0
        return SimpleNamespace(inference_ms=ms, decoded=SimpleNamespace(actions=actions))
