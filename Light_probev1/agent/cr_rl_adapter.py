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
for _p in (HERE, SONDE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from cr_ai.config import _wrap
from cr_ai.env import features as F_cr
from cr_ai.env import masks as M_cr
from cr_ai.env import rasterize as R_cr
from cr_ai.env import tables as T_cr
from cr_ai.env.engine_adapter import (
    CLS_BUILDING,
    CLS_EFFECT,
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


OPP_PLAY_DEDUP_TICKS = 30        # issue #3: one opponent play per (card, 1.5 s window)
ABILITY_COOLDOWN_TICKS = 30      # do not press the same ability again while the last press resolves
# TEST : si ce fichier existe, la capacite est activee des que la sonde la dit disponible.
FORCE_ABILITY_FLAG = HERE / "force_ability.flag"


def _status_vector(effect_states: Any) -> np.ndarray | None:
    """Issue #7.2: unit status features [N_STATUS] from the probe's effect states.
    Uses the game's buff table when it is installed (same as training), else the effect kind."""
    names = []
    kinds = []
    for st in effect_states or ():
        if getattr(st, "active", True) is False:
            continue
        eid = str(getattr(st, "effect_id", "") or "")
        if eid:
            names.append(eid)
        k = getattr(st, "kind", None)
        kinds.append(str(getattr(k, "value", k) or "").lower())
    if not names and not kinds:
        return None
    bt = T_cr.buff_table()
    if bt and any(n in bt for n in names):
        return F_cr.status_features(tuple(names))
    v = np.zeros(F_cr.N_STATUS, np.float32)
    v[0] = 1.0
    v[10] = min(1.0, len(kinds) / 4.0)
    for k, n in zip(kinds + [""] * len(names), names + [""] * len(kinds)):
        nl = n.lower()
        if k in ("freeze", "stun", "root"):
            v[1] -= 1.0
            if k != "root":
                v[2] -= 1.0
        elif k == "slow":
            v[1] -= 0.35
            v[2] -= 0.35
        elif k in ("rage", "haste"):
            v[1] += 0.35
            v[2] += 0.35
            v[3] += 0.35
        elif k == "damage_over_time":
            v[4] = 1.0
        elif k == "heal_over_time":
            v[5] = 1.0
        elif k == "pull":
            v[8] = 1.0
        if "invisib" in nl:
            v[6] = 1.0
        if "shield" in nl or "unkill" in nl:
            v[7] = 1.0
    for i in (1, 2, 3, 9):
        v[i] = min(1.0, max(-1.0, v[i]))
    return v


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
        self.forms: dict[str, str] = {}
        self.seen_opp_oids: set[int] = set()
        self.opp_last_play: dict[str, int] = {}
        self.ab_uses: dict[int, list[int]] = {}
        self.last_card: str | None = None
        self.last_cell: int = -1
        self.king_fired: list[bool] = [False, False]   # by absolute owner
        self._ability_seen = False
        # Capacite tiree avec la vraie probabilite du modele (voir decide) ; graine fixable pour les tests.
        import random as _random
        self._rng = _random.Random()
        self.native_ability_draws = 0

    def start_episode(self, obs: Any, initial_elixir: dict[int, float] | None = None) -> None:
        H = self.net.H
        self.h = torch.zeros(1, H, device=self.dev, dtype=torch.float32)
        self.c = torch.zeros(1, H, device=self.dev, dtype=torch.float32)
        self.opp_tracker.reset()
        if initial_elixir and (1 - self.owner) in initial_elixir:
            self.opp_tracker.elixir = float(initial_elixir[1 - self.owner])
        self.opp_tracker.tick = int(obs.tick)
        self.own_plays.clear()
        self.forms.clear()
        self.seen_opp_oids.clear()
        self.opp_last_play.clear()
        self.ab_uses.clear()
        self.native_ability_draws = 0
        self._ability_seen = False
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

    def _resolve_uid(self, entity: Any) -> tuple[int, str]:
        """Issue #4: the unit vocabulary holds unit/character names (Skeleton, Bat, FireballSpell)."""
        import name_maps

        nm = name_maps.entity_unit_name(entity) or ""
        for cand in (nm, nm.split("_")[0] if nm else ""):
            if cand and cand in self.uvoc:
                return self.uvoc[cand], nm
        card = name_maps.entity_card_name(entity) or ""
        if card in self.uvoc:
            return self.uvoc[card], nm or card
        return T_cr.UNK, nm

    def _build_units(self, obs: Any, abilities_by_src: dict[int, tuple[bool, float]]):
        import name_maps

        rows = []
        statuses: dict[int, np.ndarray] = {}
        tick = int(obs.tick)
        for t in obs.towers:
            is_king = getattr(t, "tower_kind", "") == "king"
            cls = CLS_KING if is_king else CLS_TOWER
            tname = "KingTower" if is_king else "PrincessTower"
            uid = self.uvoc.get(tname, T_cr.UNK)
            hp = int(getattr(t, "hitpoints", 0) or 0)
            mhp = int(getattr(t, "max_hitpoints", hp) or max(1, hp))
            tx, ty = _xy(getattr(t, "position", None))
            if is_king and (hp < mhp or "activated" in (getattr(t, "status", ()) or ())):
                self.king_fired[int(t.owner)] = True
            oid = int(getattr(t, "entity_id", 0) or 0)
            sv = _status_vector(getattr(t, "effect_states", ()))
            if sv is not None:
                statuses[oid] = sv
            rows.append((oid, uid, int(t.owner), cls, 0, int(round(tx)), int(round(ty)),
                         0.0, 0.0, hp, mhp, 0.0, 0.0, 0, 0))

        for e in obs.entities:
            oid = int(getattr(e, "entity_id", 0) or 0)
            own_raw = getattr(e, "owner", None)
            if own_raw is None:
                continue
            own = int(own_raw)
            kind = str(getattr(e, "entity_kind", "troop") or "troop").lower()
            if "tower" in kind or "king" in kind:
                continue
            if "proj" in kind:
                cls = CLS_PROJ
            elif "spell" in kind or "area" in kind or "zone" in kind:
                cls = CLS_SPELL
            elif "build" in kind:
                cls = CLS_BUILDING
            elif kind == "troop":
                cls = CLS_TROOP
            else:
                cls = CLS_EFFECT  # effects / unknown objects: hidden from the net, as in training

            uid, unit = self._resolve_uid(e)
            card = name_maps.entity_card_name(e) or ""
            gid = getattr(e, "native_data_global_id", None)
            air = 1 if name_maps.is_airborne(unit, gid) else 0                          # issue #7.1
            radius = name_maps.effect_radius(unit, card, gid) if cls in (CLS_SPELL, CLS_PROJ) else 0.0
            raw_hp = getattr(e, "hitpoints", None)
            raw_mhp = getattr(e, "max_hitpoints", None)
            if raw_hp is None:  # hp not read: an unhurt unit, never a dead one
                mhp = int(raw_mhp or 0)
                hp = mhp
            else:
                hp = int(raw_hp)
                mhp = int(raw_mhp or 0) or max(1, hp)
            dep_rt = getattr(e, "deployment_runtime", None) or {}
            dep = float((dep_rt.get("remaining_native_ms") or 0.0) if isinstance(dep_rt, dict) else 0.0)
            ex, ey = _xy(getattr(e, "position", None))
            vx, vy = _xy(getattr(e, "velocity", None))
            ab_ready, ab_cost = 0, 0
            if oid in abilities_by_src:
                ok, cost = abilities_by_src[oid]
                ab_ready, ab_cost = int(bool(ok)), int(round(cost))
            sv = _status_vector(getattr(e, "effect_states", ()))
            if sv is not None:
                statuses[oid] = sv
            rows.append((oid, uid, own, cls, air, int(round(ex)), int(round(ey)),
                         vx, vy, hp, mhp, dep, float(radius), ab_ready, ab_cost))

            # Issue #3: one play per card per window, only for the object the card itself puts down
            if own != self.owner and oid not in self.seen_opp_oids and cls in (CLS_TROOP, CLS_BUILDING, CLS_SPELL, CLS_PROJ):
                self.seen_opp_oids.add(oid)
                if not card or T_cr.card_id(card) == T_cr.UNK:
                    continue
                if not name_maps.is_card_own_object(card, unit):
                    continue
                last = self.opp_last_play.get(card)
                if last is not None and tick - last < OPP_PLAY_DEDUP_TICKS:
                    continue
                self.opp_last_play[card] = tick
                self.opp_tracker.on_play(card, "", tick, T_cr.card_cost(card))

        if not rows:
            return np.zeros(0, dtype=UNIT_DTYPE), statuses
        return np.array(rows, dtype=UNIT_DTYPE), statuses

    def _entity_status(self, units: np.ndarray, statuses: dict[int, np.ndarray], n: int) -> np.ndarray:
        out = np.zeros((n, F_cr.N_STATUS), np.float32)
        if statuses and len(units):
            for i, j in enumerate(R_cr.entity_rows(units, n)):
                v = statuses.get(int(units["oid"][j]))
                if v is not None:
                    out[i] = v
        return out.astype(np.float16)

    def decide(self, obs: Any, force_act: bool = False) -> Any:
        from native_runner.contracts import ActionKind, ActionV1, TargetKind

        t0 = time.monotonic()
        tick = int(obs.tick)
        ec = self.cfg.env
        oc = self.cfg.obs
        p = self.owner
        self.opp_tracker.advance(tick)
        K = int(ec.get("max_abilities", 2))

        me = next(pl for pl in obs.players if int(pl.owner) == p)
        own_elixir = float(getattr(me, "elixir_exact", None) or getattr(me, "elixir", 0.0) or 0.0)
        eff_elixir = float(obs.action_mask.reasons.get("effective_elixir", own_elixir))

        # Issue #2: hero/champion abilities of our own units
        legal_src = {int(s) for s in (getattr(obs.action_mask, "ability_sources", ()) or ())}
        abil: list[tuple[int, Any, bool, float]] = []
        for ab in getattr(me, "ability_runtime_states", ()) or ():
            src = getattr(ab, "source_entity", None)
            if src is None or any(a[0] == int(src) for a in abil):
                continue
            cost = float(getattr(ab, "elixir_cost", 0) or 0)
            uses = self.ab_uses.get(int(src))
            cooling = uses is not None and tick - uses[1] < ABILITY_COOLDOWN_TICKS
            ok = int(src) in legal_src and cost <= eff_elixir + 1e-6 and not cooling
            abil.append((int(src), ab, ok, cost))
        abil = abil[:K]
        abilities_by_src = {a[0]: (a[2], a[3]) for a in abil}

        units, statuses = self._build_units(obs, abilities_by_src)
        max_units = int(oc.get("max_units", 128))
        gi, gf = R_cr.rasterize(units, p)
        ent_id, ent_num = R_cr.entities(units, p, max_units)
        ent_ext = self._entity_status(units, statuses, max_units)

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

        scal = F_cr.scalars(
            tick, own_elixir, _tw_ratios(p), _tw_ratios(1 - p),
            self.opp_tracker.elixir, ec,
            king_fired=(self.king_fired[p], self.king_fired[1 - p]),                      # issue #7.4
        )

        # Hand & deck (issue #6: forms persist for the whole match)
        hand_names: list[str | None] = [None, None, None, None]
        playable = [bool(x) for x in (obs.action_mask.hand_slots or (False, False, False, False))[:4]]
        hand_rt = (getattr(me, "metadata", None) or {}).get("hand_runtime_by_slot") or {}
        for idx, slot in enumerate(list(getattr(me, "hand", ()) or ())[:4]):
            cid = slot if isinstance(slot, int) else getattr(slot, "card_id", None)
            nm = self._resolve_card_name(cid)
            hand_names[idx] = nm or None
            if nm:
                fc = (hand_rt.get(str(idx)) or {}).get("form_code", 0)
                fm = "evo" if fc == 1 else ("hero" if fc == 2 else _norm_form(getattr(slot, "form", None)))
                if not self.forms.get(nm):
                    self.forms[nm] = fm
                if T_cr.card_cost(nm) > eff_elixir or tick < int(ec.min_deploy_tick):
                    playable[idx] = False
        forms = self.forms

        # Issue #7.3: pending plays from the bridge tracker (hand slot + target cell + time left)
        pend_id = np.zeros(F_cr.MAX_PEND, np.int16)
        pend_num = np.zeros((F_cr.MAX_PEND, 3), np.float32)
        pending_slots: set[int] = set()
        for i, pa in enumerate(list(getattr(obs, "pending_actions", ()) or ())[:F_cr.MAX_PEND]):
            act = getattr(pa, "action", None)
            hs = getattr(act, "hand_slot", None)
            nm = self._resolve_card_name(getattr(act, "card_id", None))
            if not nm and hs is not None and 0 <= int(hs) < 4:
                nm = hand_names[int(hs)] or ""
            if hs is not None:
                pending_slots.add(int(hs))
            pend_id[i] = T_cr.card_id(nm) if nm else 0
            grid = getattr(act, "target_grid", None)
            if grid is not None:
                gx, gy = int(grid[0]), int(grid[1])
                cy_view = gy if p == 0 else (31 - gy)
                x, y = F_cr.cell_xy(cy_view * 18 + gx)
            else:
                x, y = 0.0, 0.0
            dt = max(0, int(getattr(pa, "expected_execution_tick", tick) or tick) - tick)
            pend_num[i] = [x, y, dt / 20.0]
        for s in pending_slots:
            if 0 <= s < 4:
                playable[s] = False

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

        ab_id = np.zeros(K, np.int16)
        ab_num = np.zeros((K, 2), np.float32)
        ab_ext = np.zeros((K, F_cr.AB_EXT), np.float32)
        ab_ext[:, 2] = 1.0
        ent_by_oid = {int(getattr(e, "entity_id", 0) or 0): e for e in obs.entities}
        for k, (src, ab, ok, cost) in enumerate(abil):
            src_e = ent_by_oid.get(src)
            card = self._resolve_card_name(getattr(src_e, "card_id", None)) if src_e is not None else ""
            if not card:
                card = T_cr.ability_card(str(getattr(ab, "ability_id", "") or ""), deck_names) or ""
            ab_id[k] = T_cr.card_id(card) if card else T_cr.UNK
            ab_num[k] = (1.0 if ok else 0.0, cost / 10.0)
            uses, last = self.ab_uses.get(src, (0, -1))
            ab_ext[k] = F_cr.ability_ext(bool(getattr(ab, "available", False)), uses, last, tick)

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
        for k, a in enumerate(abil):
            card_mask[5 + k] = bool(a[2])

        if force_act and card_mask[1:].any():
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
            cm_t = torch.as_tensor(card_mask[None], device=self.dev)
            pol_masked = pol.masked_fill(~cm_t, -1e9)
            temp = max(0.05, self.temperature) if self.sample else 1.0
            viz_probs = torch.softmax(pol_masked / temp, dim=-1)[0].detach().cpu().tolist()
            native_probs = torch.softmax(pol_masked, dim=-1)[0].detach().cpu().tolist()  # temperature 1 (modele brut)
            if self.sample:
                probs = torch.softmax(pol_masked / max(0.05, self.temperature), dim=-1)
                sel = int(torch.multinomial(probs, 1).item())
            else:
                sel = int(pol_masked.argmax(dim=-1).item())
            # Capacite : la temperature basse (Hybride) ou le meilleur coup ecrasent sa probabilite
            # a 0. On la tire donc avec la VRAIE probabilite du modele (temperature 1) ; les cartes et
            # les positions gardent la temperature choisie. Rien n'est force : a 0 % elle ne sort jamais.
            tempered = not (self.sample and abs(self.temperature - 1.0) < 1e-6)
            if tempered and sel < 5 and len(native_probs) > 5:
                ab_legal = [k for k in range(len(abil)) if 5 + k < len(card_mask) and card_mask[5 + k]]
                p_ab = [float(native_probs[5 + k]) for k in ab_legal]
                total = sum(p_ab)
                if ab_legal and total > 0.0 and self._rng.random() < total:
                    r = self._rng.random() * total
                    pick = ab_legal[-1]
                    for k, pk in zip(ab_legal, p_ab):
                        r -= pk
                        if r <= 0.0:
                            pick = k
                            break
                    sel = 5 + pick
                    self.native_ability_draws += 1
            if abil and not self._ability_seen:
                self._ability_seen = True
                print(f"ABILITY available (probe): source {abil[0][0]} | legal={abil[0][2]} | "
                      f"force={FORCE_ABILITY_FLAG.exists()}", flush=True)
            if FORCE_ABILITY_FLAG.exists():
                legal_ab = [k for k in range(len(abil)) if card_mask[5 + k]]
                if legal_ab:
                    sel = 5 + legal_ab[0]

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
            elif sel >= 5 and (sel - 5) < len(abil):
                src = abil[sel - 5][0]
                u = self.ab_uses.setdefault(src, [0, -1])
                u[0] += 1
                u[1] = tick
                actions.append(ActionV1(owner=p, kind=ActionKind.ACTIVATE_ABILITY, source_entity=int(src),
                                        metadata={"ability_slot": int(sel - 5) + 1}))
            else:
                actions.append(ActionV1(owner=p, kind=ActionKind.WAIT))

        act_p = float(sum(viz_probs[1:5]))
        slot_sum = act_p if act_p > 1e-6 else 1.0
        viz = {
            "act_prob": act_p,
            "ability_prob": float(sum(viz_probs[5:])) if len(viz_probs) > 5 else 0.0,
            "chosen_slot": (sel - 1) if (1 <= sel <= 4) else None,
            # diagnostic capacite : etats vus (sonde riche) / legales / sources legales du masque
            "ab_seen": len(abil),
            "ab_native_draws": self.native_ability_draws,
            "ability_prob_native": float(sum(native_probs[5:])) if len(native_probs) > 5 else 0.0,
            "ab_legal": sum(1 for a in abil if a[2]),
            "ab_sources": len(legal_src),
            "slots": [
                {
                    "slot": k,
                    "card": hand_names[k] or f"Slot {k + 1}",
                    "prob": float(viz_probs[1 + k] / slot_sum) if card_mask[1 + k] else 0.0,
                    "playable": bool(card_mask[1 + k]),
                }
                for k in range(4)
            ],
        }
        ms = (time.monotonic() - t0) * 1000.0
        return SimpleNamespace(inference_ms=ms, decoded=SimpleNamespace(actions=actions), viz=viz)
