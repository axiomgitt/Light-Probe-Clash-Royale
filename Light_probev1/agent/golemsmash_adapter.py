"""GolemSmash (willyy5, MIT) on the Light probe: rebuilds crforge's schema-4 seat observation from the live game.

GolemSmash is an ONNX policy trained on crforge 16.635.8 (Level 11). It expects, per decision, the seat's
observation (7024 int32: a 224-int header and 200 entity rows of 34) and the action mask (2307), exactly as
crforge's vector environment writes them (third_party/crforge/docs/environment.md, "The schema (version 4)").
This module builds both from what the probe reads (the bridge's ObservationV1, built with the probe's rich
view, plus the raw reader frame), then samples the model's action as the author's bot.py does and turns it
into a bridge action.

Fair play, as in crforge: only what the seat's player sees is encoded (own hand/deck/elixir/queue, the board,
the enemy's plays as the screen shows them). The enemy's hand, elixir and deck are never read: its elixir is
counted from its public plays and the elixir gains the screen shows, its evolution progress from its plays,
and an enemy unit's hp follows the health-bar rule (hidden-bar rows show it only after their first damage).

Frames (crforge): seat 0 sees x' = 18000 - x, y' = y; seat 1 sees x' = x, y' = 32000 - y.

Credit: GolemSmash by willyy5 (huggingface.co/willyy5/GolemSmash, MIT). crforge by voonhous (Apache-2.0).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import re
import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
SONDE = HERE.parent
DEFAULT_MODEL = SONDE / "third_party" / "golemsmash" / "model.onnx"
DATA = SONDE / "native_runner" / "data" / "competitive"

TICK_MS = 50
HAND, TILES, COLS, ROWS = 4, 576, 18, 32
FIRST_ABILITY = 1 + HAND * TILES          # 2305
N_ACTIONS = FIRST_ABILITY + 2             # 2307
HEADER, ENT, MAX_ENT = 224, 34, 200
SEAT_INTS = HEADER + ENT * MAX_ENT        # 7024
ELIXIR_SCALE = 10000
PLAY_DELAY_TICKS = 20
DECISION_TICKS = 5
LEVEL = 11
REGULATION_MS = 180_000
OVERTIME_END_MS = 300_000

# header offsets (metadata header_fields order)
H = dict(tick=0, result=1, elixir=2, elixir_reserved=3, crowns=4, crowns_enemy=5, hand_refill_ms=6,
         hand_card=7, hand_cost=11, hand_pending=15, next_card=19, deck=20, enemy_seen=28, towers=36,
         entity_count=48, entity_overflow=49, decision_ticks=50, play_delay_ticks=51, seat=52,
         pending_count=53, episode_step=54, time_ms=55, section=56, section_type=57, section_left_ms=58,
         full_bar_ms=59, overtime=60, play_open_in_ticks=61, last_refusal=62, last_run_refusal=63,
         illegal=64, pending=65, deck_slot=81, deck_evolution=89, hand_form=97, ability=101,
         last_ability_run_refusal=113, enemy_play_count=114, enemy_elixir=115, enemy_play=116,
         queue=188, deck_level=192, enemy_seen_evolution=200, enemy_seen_evolution_need=208)
# entity row offsets
E = {n: i for i, n in enumerate((
    "id", "kind", "side", "row", "x", "y", "hp", "max_hp", "shield", "state", "flags", "level", "dx", "dy",
    "target", "target_x", "target_y", "deploy_ms", "attack_ms", "load_ms", "speed_percent",
    "hit_speed_percent", "buff_count", "buff_0", "buff_ms_0", "buff_1", "buff_ms_1", "buff_2", "buff_ms_2",
    "aim_x", "aim_y", "time_left_ms", "radius", "ability_ticks"))}
(F_ALIVE, F_HIDDEN, F_INVISIBLE, F_UNDERGROUND, F_AIR, F_BUILDING, F_KING, F_CLONE, F_AWAKE, F_NO_MOVE,
 F_NO_ATTACK, F_CHARGED) = (1 << i for i in range(12))
ST_STANDING, ST_MOVING, ST_ATTACKING, ST_DASHING, ST_DEPLOYING, ST_SPAWN_PATHFIND, ST_CASTING = 0, 1, 2, 3, 4, 6, 10
KIND_CHAR, KIND_TOWER, KIND_PROJ, KIND_AREA = 1, 2, 3, 4
PLAY_TROOP, PLAY_AREA, PLAY_LAUNCHED, PLAY_THROWN, PLAY_TUNNEL = 1, 2, 3, 4, 5
PF_CARD, PF_POINT, PF_MIRROR, PF_DIAMOND = 1, 2, 4, 8
# ChampionController button states (metadata fields.enums.ability_state)
AB_ABSENT, AB_READY, AB_DEPLOYING, AB_NO_CHARGES, AB_COOLDOWN, AB_NO_ELIXIR, AB_CASTING = 1, 2, 3, 6, 8, 9, 10
MIRROR_ID = 28000006
THROWN_CARDS = {"Log", "BarbLog"}
TUNNEL_CARDS = {"Miner", "GoblinDrill"}
COLLECTOR_UNIT = "ElixirCollector"
# elixir the opponent gets when one of the seat's Elixir Golem pieces dies (ManaOnDeathForOpponent, thousandths)
GOLEM_PIECE_GIFT = {"ElixirGolem1": 1.0, "ElixirGolem2": 0.5, "ElixirGolem4": 0.25}


# ---------------------------------------------------------------------- static tables
_TABLES: dict | None = None


def _tables() -> dict:
    """Card, unit and buff facts from the project's competitive data (no live state)."""
    global _TABLES
    if _TABLES is not None:
        return _TABLES
    t: dict[str, Any] = {"cost": {}, "name": {}, "play_kind": {}, "evo_form": {}, "evo_need": {},
                         "hero_form": {}, "hero_carrier": {}, "hit_ms": {}, "hide_bar": set(), "buff": {},
                         "collect_ms": 15000}
    try:
        specs = json.loads(gzip.open(DATA / "card_specs.json.gz", "rb").read())["specs"]
    except Exception:
        specs = []
    for c in specs:
        cid, name, a = int(c["card_id"]), c["name"], c.get("attributes") or {}
        t["name"][cid] = name
        if c.get("elixir_cost") is not None:
            t["cost"][cid] = float(c["elixir_cost"])
        if c.get("hit_speed_ms"):
            t["hit_ms"][cid] = int(c["hit_speed_ms"])
        if name in THROWN_CARDS:
            t["play_kind"][cid] = PLAY_THROWN
        elif name in TUNNEL_CARDS:
            t["play_kind"][cid] = PLAY_TUNNEL
        elif c.get("kind") == "spell":
            t["play_kind"][cid] = PLAY_LAUNCHED if a.get("Projectile") else PLAY_AREA
        else:
            t["play_kind"][cid] = PLAY_TROOP
        evo = c.get("evolution") or {}
        if evo.get("evolution_form_id"):
            t["evo_form"][cid] = evo["evolution_form_id"]
            t["evo_need"][cid] = int(evo.get("cycle_required") or 1)
            if (a.get("resolved_evolution_unit") or {}).get("HideHealthbar"):
                t["hide_bar"].add(evo["evolution_form_id"])
        hf = a.get("resolved_hero_form") or {}
        if hf.get("form_id"):
            t["hero_form"][cid] = hf["form_id"]
            t["hero_carrier"][cid] = hf.get("ability_carrier")
            if (hf.get("ability_carrier_definition") or {}).get("HideHealthbar"):
                t["hide_bar"].add(hf.get("ability_carrier"))
        for f in a.get("resolved_summoned_forms") or ():
            d = f.get("definition") or {}
            if d.get("HideHealthbar"):
                t["hide_bar"].add(f.get("name"))
            if f.get("name") == COLLECTOR_UNIT and d.get("ManaGenerateTimeMs"):
                t["collect_ms"] = int(d["ManaGenerateTimeMs"])
    try:
        effects = json.loads(gzip.open(DATA / "effects.json.gz", "rb").read())["effects"]
    except Exception:
        effects = []
    for ef in effects:
        ev = ef.get("mechanic_evidence") or {}
        vals: dict[str, int] = {}
        for lst in ev.values():
            for s in lst:
                m = re.match(r"BUFF\.resolved_record\.(SpeedMultiplier|HitSpeedMultiplier)=(-?\d+)", s)
                if m:
                    vals[m.group(1)] = int(m.group(2))
        lock = "incapacitate" in ev or "stun" in ev or "freeze" in ev or "movement_lock" in ev or "attack_lock" in ev
        t["buff"][int(ef["buff_global_id"])] = {
            "name": ef["effect_name"],
            "speed": vals.get("SpeedMultiplier", 0),
            "hit": vals.get("HitSpeedMultiplier", 0),
            "lock": lock, "slow": "slow" in ev, "clone": "clone" in ev,
            "no_move": "movement_lock" in ev or "incapacitate" in ev,
            "no_attack": "attack_lock" in ev or "incapacitate" in ev,
        }
    t["hide_bar"].discard(None)
    _TABLES = t
    return t


@dataclass
class GolemSmashLoaded:
    sess: Any
    metadata: dict
    names: list[str]
    buff_names: list[str]
    deck: list[str]
    deck_slots: list[int]
    checkpoint_sha256: str
    device: str = "cpu"
    is_golemsmash: bool = True


def is_golemsmash_checkpoint(path: str | Path) -> bool:
    p = Path(path)
    # un .onnx ne peut pas etre un checkpoint PyTorch : c'est GolemSmash (ou un autre modele crforge)
    return p.suffix.lower() == ".onnx" and p.is_file()


def load_golemsmash(path: str | Path = DEFAULT_MODEL, device: str = "cpu") -> GolemSmashLoaded:
    import onnxruntime as ort
    p = Path(path)
    sha = hashlib.sha256(p.read_bytes()).hexdigest()
    so = ort.SessionOptions()
    so.intra_op_num_threads = 1
    so.inter_op_num_threads = 1
    sess = ort.InferenceSession(str(p), sess_options=so, providers=["CPUExecutionProvider"])
    meta = sess.get_modelmeta().custom_metadata_map
    md = json.loads(meta["crforge.metadata"])
    sc = md["schema"]
    if (sc["version"], sc["seat_ints"], sc["actions"]) != (4, SEAT_INTS, N_ACTIONS):
        raise ValueError(f"unsupported crforge schema: {sc['version']} {sc['seat_ints']} {sc['actions']}")
    return GolemSmashLoaded(
        sess=sess, metadata=md, names=list(md["vocabulary"]["names"]),
        buff_names=list(md["vocabulary"]["buff_names"]),
        deck=(meta.get("crforge.deck") or "").split(","),
        deck_slots=[int(x) for x in (meta.get("crforge.deck_slots") or "").split(",") if x != ""],
        checkpoint_sha256=sha, device=device)


def _xy(pos: Any) -> tuple[float, float]:
    if pos is None:
        return 0.0, 0.0
    if hasattr(pos, "x"):
        return float(pos.x), float(pos.y)
    return float(pos[0]), float(pos[1])


def _val(x: Any) -> str:
    return str(getattr(x, "value", x) or "").lower()


def _slot_flags(param: Any) -> int:
    """Deck slot type from a reader's card parameter: 1 evolution, 2 hero, 0 plain."""
    v = int(param) if isinstance(param, int) else 0
    return (v & 0x3) | (2 if v & 0x100000 else 0) | (1 if v & 0x80000 else 0)


class GolemSmashSession:
    """Drop-in replacement for PolicySessionV4 (start_episode / decide / end_episode)."""

    def __init__(self, loaded: GolemSmashLoaded, owner: int, temperature: float = 0.25, sample: bool = True) -> None:
        import name_maps
        from cr_ai.env import masks as M_cr
        from cr_ai.env import tables as T_cr
        self.L = loaded
        self.owner = int(owner)
        self.temperature = float(temperature)
        self.sample = bool(sample)
        self.rng = np.random.default_rng()
        self.vocab = {n: i for i, n in enumerate(loaded.names)}
        self.buff_vocab = {n: i for i, n in enumerate(loaded.buff_names)}
        self.nm = name_maps
        self.place_flat, self.card_cls = M_cr.all_masks()
        self._cr_card_id = T_cr.card_id
        self.T = _tables()
        self._form_unit_card: dict[str, int] | None = None
        self.card_costs = self.T["cost"]
        self.raw: dict | None = None          # raw reader frame, set by the bridge before decide()
        self.dump_path: Path | None = None    # set by the bridge: one line of what the model got per decision
        self._reset()

    # ------------------------------------------------------------------ episode
    def _reset(self) -> None:
        self.seat_ids: dict[Any, int] = {}
        self.prev_pos: dict[Any, tuple[int, int]] = {}
        self.enemy_seen: list[int] = []
        self.enemy_seen_card: list[int] = []      # card ids, same order as enemy_seen
        self.enemy_evo: dict[int, dict] = {}      # card id -> {"progress", "need"} once marked evolution card
        self.enemy_plays: list[dict] = []         # newest last
        self.enemy_play_total = 0
        self.enemy_seen_eids: set[int] = set()
        self.enemy_elixir = 5.0
        self.collectors: dict[int, int] = {}      # enemy collector entity -> tick of its last payout
        self.own_golem_pieces: dict[int, str] = {}
        self.damaged: set[int] = set()            # enemy units whose health bar has shown
        self.king_awake: set[int] = set()
        self.unknown_names: dict[str, int] = {}
        self.play_by_oid: dict[Any, dict] = {}
        self.skipped_enemy: dict[str, int] = {}
        self.evo_source = "none"
        self.own_evo: dict[int, dict] = {}        # deck slot -> {"progress", "need"} when the reader gives none
        self.hand_slots_prev: dict[int, tuple] = {}
        self.last_shield: dict[int, float] = {}
        self.hand_prev: list[Any] = [None] * 4
        self.last_refill_tick = -10_000
        self.last_tick: int | None = None
        self.steps = 0
        self.last_play_tick = -999

    def start_episode(self, obs: Any, initial_elixir: dict[int, float] | None = None) -> None:
        self._reset()
        if initial_elixir:
            self.enemy_elixir = float(initial_elixir.get(1 - self.owner, 5.0))

    def end_episode(self) -> None:
        self._reset()

    # ------------------------------------------------------------------ helpers
    def _own_evo_counts(self, hand_raw: dict, deck_raw: list) -> dict[int, dict]:
        """Evolution counts of the own deck, for when the game's counter is missing: an evolution slot's
        card starts uncharged, each plain play counts one, the play at the card's need is evolved and resets."""
        slots = {int(d.get("deckSlot", i)): d for i, d in enumerate(deck_raw)}
        for ds, d in slots.items():
            param = int(d.get("cardParameter") or 0)
            if (_slot_flags(param) & 0x1) and ds not in self.own_evo and d.get("cardId"):
                self.own_evo[ds] = {"progress": 0, "need": int(self.T["evo_need"].get(int(d["cardId"]), 1) or 1)}
        now = {k: (int(h.get("deckSlot", -1)), h.get("cardId")) for k, h in hand_raw.items()}
        for k, (ds, cid) in self.hand_slots_prev.items():
            cur = now.get(k)
            if cid is not None and (cur is None or cur[1] != cid) and ds in self.own_evo:
                st = self.own_evo[ds]          # the card left the hand: it was played
                st["progress"] = 0 if st["progress"] >= st["need"] else st["progress"] + 1
        self.hand_slots_prev = now
        return {ds: {"progress": st["progress"], "ready": st["progress"] >= st["need"]} for ds, st in self.own_evo.items()}

    def _card_of_form_unit(self, unit: str | None) -> int | None:
        """Card of an evolved or hero unit (RoyalHog_EV1 -> RoyalHogs, MusketeerHero -> Musketeer)."""
        # only the evolved/hero unit itself, never its arrows, areas or spawns (ArcherQueen_EV1_Arrow)
        if not unit or not re.fullmatch(r"[A-Za-z]+(_EV1(_\d+)?|Hero|_hero)", unit):
            return None
        if self._form_unit_card is None:
            m: dict[str, int] = {}
            for c in self.card_costs:
                for key in ("evo_form", "hero_carrier", "hero_form"):
                    v = self.T[key].get(c)
                    if v:
                        m.setdefault(v, c)
                base = self.nm.card_unit(self.nm.card_name(c))
                if base:
                    m.setdefault("@" + base, c)
            self._form_unit_card = m
        m = self._form_unit_card
        if unit in m:
            return m[unit]
        base = unit.split("_EV1")[0]
        for suf in ("Hero", "_hero"):
            if base.endswith(suf):
                base = base[: -len(suf)]
        return m.get("@" + base)

    def _play_form(self, cid: int, unit: str | None) -> tuple[int, str]:
        """(form, cast name) of a play from the unit it put down: 1 evolved, 2 hero, 0 plain."""
        T = self.T
        card = self.nm.card_name(cid)
        if not unit:
            return 0, card
        evo = T["evo_form"].get(cid)
        if evo and (unit == evo or "_EV1" in unit):
            return 1, evo
        hero = T["hero_carrier"].get(cid)
        if (hero and unit == hero) or unit.endswith("Hero") or unit.endswith("_hero"):
            if hero or T["hero_form"].get(cid):
                return 2, T["hero_form"].get(cid) or card
        return 0, card

    def _vid(self, name: str | None) -> int:
        return self.vocab.get(name, -1) if name else -1

    def _card_vid(self, card_id: Any) -> int:
        return self._vid(self.nm.card_name(card_id)) if card_id is not None else -1

    def _frame(self, x: float, y: float) -> tuple[int, int]:
        if self.owner == 0:
            return int(round(18000 - x)), int(round(y))
        return int(round(x)), int(round(32000 - y))

    def _sid(self, key: Any) -> int:
        if key is None:
            return -1
        if key not in self.seat_ids:
            self.seat_ids[key] = len(self.seat_ids)
        return self.seat_ids[key]

    def _raw_player(self) -> dict:
        for pl in (self.raw or {}).get("players") or ():
            if int(pl.get("owner", -1)) == self.owner:
                return pl
        return {}

    def _raw_objects(self) -> dict[int, dict]:
        out = {}
        for it in (self.raw or {}).get("objects") or ():
            oid = int(it.get("nativeObjectId", 0) or 0)
            if oid > 0:
                out[oid] = it
        return out

    @staticmethod
    def _bar_ms(tick: int) -> int:
        """crforge full_bar_ms: time to fill the whole 10-elixir bar (28 s at x1, 14 s at x2, 9.3 s at x3)."""
        elapsed = tick * TICK_MS
        if elapsed >= 240_000:
            return 9_333
        if elapsed >= 120_000:
            return 14_000
        return 28_000

    @staticmethod
    def _refill_cooldown_ms(tick: int) -> int:
        elapsed = tick * TICK_MS
        return 1000 if elapsed < 120_000 else (500 if elapsed < 240_000 else 350)

    # ------------------------------------------------------------------ enemy plays and elixir (public)
    def _track_enemy(self, obs: Any, tick: int) -> None:
        T = self.T
        if self.last_tick is not None and tick > self.last_tick:
            self.enemy_elixir = min(10.0, self.enemy_elixir + (tick - self.last_tick) * TICK_MS * 10.0 / self._bar_ms(tick))
        alive = {int(getattr(e, "entity_id", 0) or 0): e for e in obs.entities}
        # elixir gains the screen shows: collector production and death, own Elixir Golem pieces dying
        for oid, last in list(self.collectors.items()):
            if oid in alive:
                while tick - last >= T["collect_ms"] // TICK_MS:
                    last += T["collect_ms"] // TICK_MS
                    self.enemy_elixir = min(10.0, self.enemy_elixir + 1.0)
                self.collectors[oid] = last
            else:
                self.enemy_elixir = min(10.0, self.enemy_elixir + 1.0)   # ManaOnDeath
                del self.collectors[oid]
        for oid, unit in list(self.own_golem_pieces.items()):
            if oid not in alive:
                self.enemy_elixir = min(10.0, self.enemy_elixir + GOLEM_PIECE_GIFT.get(unit, 0.0))
                del self.own_golem_pieces[oid]
        raw_now = self._raw_objects()
        for oid, e in alive.items():
            own = getattr(e, "owner", None)
            unit = self.nm.entity_unit_name(e)
            rn = (raw_now.get(oid) or {}).get("name")
            if isinstance(rn, str) and rn in self.vocab and rn != unit:
                unit = rn          # the reader's own name for the object (evolved and hero forms)
            if own is not None and int(own) == self.owner:
                if unit in GOLEM_PIECE_GIFT:
                    self.own_golem_pieces.setdefault(oid, unit)
                continue
            if own is None:
                continue
            if oid in self.enemy_seen_eids:
                # an evolved or hero unit may show its plain name on its first frame: upgrade the play
                pl = self.play_by_oid.get(oid)
                if pl is not None and pl["form"] == 0 and tick - pl["tick"] < 40:
                    form, cast = self._play_form(pl["card_id"], unit)
                    if form:
                        pl["form"], pl["cast"] = form, self._vid(cast)
                        if form == 1:
                            self.enemy_evo[pl["card_id"]] = {"progress": 0, "need": T["evo_need"].get(pl["card_id"], 1)}
                            pl["flags"] &= ~PF_DIAMOND
                continue
            self.enemy_seen_eids.add(oid)
            if unit == COLLECTOR_UNIT:
                self.collectors[oid] = tick
            cid = getattr(e, "card_id", None)
            kind = str(getattr(e, "entity_kind", "troop"))
            if kind == "tower":
                continue
            if cid is None or int(cid) not in self.card_costs or not self.nm.is_card_own_object(self.nm.card_name(cid), unit):
                alt = self._card_of_form_unit(unit) if kind in ("troop", "building") else None
                if alt is not None:
                    cid = alt
                elif cid is None or int(cid) not in self.card_costs:
                    self.skipped_enemy[f"{cid}:{unit}"] = self.skipped_enemy.get(f"{cid}:{unit}", 0) + 1
                    continue
            cid = int(cid)
            card = self.nm.card_name(cid)
            # only what the card itself puts down is a play: not a building's spawn, a death spawn,
            # nor a troop's own shot (those carry the card id too)
            if not self.nm.is_card_own_object(card, unit):
                continue
            if any(p["card_id"] == cid and tick - p["tick"] < 30 for p in self.enemy_plays):
                continue
            form, cast = self._play_form(cid, unit)
            pk = T["play_kind"].get(cid, PLAY_TROOP)
            x, y = self._frame(*_xy(getattr(e, "position", None)))
            flags = PF_CARD
            point_tick = tick
            if pk == PLAY_LAUNCHED:
                # a spell launched from the king shows its point only when it lands
                x = y = -1
                point_tick = None
            else:
                flags |= PF_POINT
            # evolution progress as a player counts it: an evolved play marks the card, its base plays
            # afterwards each show the evolution diamond
            evo = self.enemy_evo.get(cid)
            if form == 1:
                self.enemy_evo[cid] = {"progress": 0, "need": T["evo_need"].get(cid, 1)}
            elif evo is not None:
                evo["progress"] = min(evo["need"], evo["progress"] + 1)
                flags |= PF_DIAMOND
            if cid == MIRROR_ID:
                flags |= PF_MIRROR
            vid = self._vid(card)
            self.enemy_plays.append({"card_id": cid, "vid": vid, "cast": self._vid(cast), "form": form,
                                     "tick": tick, "x": x, "y": y, "kind": pk, "flags": flags,
                                     "point_tick": point_tick, "oid": oid})
            self.play_by_oid[oid] = self.enemy_plays[-1]
            self.enemy_play_total += 1
            if vid >= 0 and cid not in self.enemy_seen_card and len(self.enemy_seen) < 8:
                self.enemy_seen.append(vid)
                self.enemy_seen_card.append(cid)
            self.enemy_elixir = max(0.0, self.enemy_elixir - self.card_costs[cid])
        # launched spells: the point shows where the projectile lands
        raw_objs = self._raw_objects()
        for pl in self.enemy_plays:
            if pl["kind"] != PLAY_LAUNCHED or pl["point_tick"] is not None:
                continue
            ro = raw_objs.get(pl["oid"])
            if ro is not None and isinstance(ro.get("projectile"), dict):
                pl["dest"] = (ro["projectile"].get("destinationX"), ro["projectile"].get("destinationY"))
            if pl["oid"] not in alive:
                dest = pl.get("dest")
                if dest and dest[0] is not None:
                    pl["x"], pl["y"] = self._frame(float(dest[0]), float(dest[1]))
                    pl["flags"] |= PF_POINT
                pl["point_tick"] = tick
        self.enemy_plays = self.enemy_plays[-8:]

    # ------------------------------------------------------------------ observation
    def _encode(self, obs: Any) -> tuple[np.ndarray, np.ndarray, list[Any]]:
        o = np.zeros(SEAT_INTS, dtype=np.int32)
        p = self.owner
        tick = int(obs.tick)
        elapsed = tick * TICK_MS
        me = next((pl for pl in obs.players if int(pl.owner) == p), None)
        foe = next((pl for pl in obs.players if int(pl.owner) != p), None)
        rp = self._raw_player()
        hand_raw = {int(h.get("handIndex", -1)): h for h in rp.get("hand") or ()}
        deck_raw = sorted(rp.get("deck") or (), key=lambda d: int(d.get("deckSlot", 0)))
        # evolution counts, weakest source first: own count of the plays, then the count Null's packs in the
        # card parameter, then the game's own counter (rich view, both games)
        evo = self._own_evo_counts(hand_raw, deck_raw)
        self.evo_source = "counted" if evo else "none"
        for d in deck_raw:
            param = int(d.get("cardParameter") or 0)
            if param & 0x80000:
                evo[int(d.get("deckSlot", -1))] = {"progress": max(0, ((param >> 7) & 0x7) - 1), "ready": bool(param & 0x1)}
                self.evo_source = "parameter"
        for st in getattr(me, "evolution_runtime_states", ()) or ():
            ds, prog = getattr(st, "deck_slot", None), getattr(st, "deployments_in_cycle", None)
            if ds is not None and prog is not None and getattr(st, "ready", None) is not None:
                evo[int(ds)] = {"progress": int(prog), "ready": bool(st.ready)}
                self.evo_source = "game"

        elixir = float(getattr(me, "elixir_exact", None) or 0.0)
        o[H["tick"]] = tick
        o[H["result"]] = 0
        o[H["elixir"]] = int(round(min(10.0, elixir) * ELIXIR_SCALE))
        o[H["crowns"]] = int(getattr(me, "crowns", 0) or 0)
        o[H["crowns_enemy"]] = int(getattr(foe, "crowns", 0) or 0)

        # own commands given and not run yet
        pend = [pa for pa in (getattr(obs, "pending_actions", ()) or ())
                if getattr(getattr(pa, "action", None), "hand_slot", None) is not None]
        pend_slots = {int(pa.action.hand_slot) for pa in pend}

        costs = list((getattr(me, "metadata", None) or {}).get("hand_costs") or ())
        reserved = 0.0
        hand_ids: list[int | None] = [None] * 4
        for k in range(4):
            h = hand_raw.get(k)
            cid = int(h["cardId"]) if h and h.get("cardId") else None
            hand_ids[k] = cid
            o[H["hand_card"] + k] = self._card_vid(cid)
            cost = h.get("cost") if h else None
            if cost is None and k < len(costs):
                cost = costs[k]
            o[H["hand_cost"] + k] = int(cost) if cost is not None and cost >= 0 else 0
            o[H["hand_pending"] + k] = 1 if k in pend_slots else 0
            param = h.get("cardParameter") if h else None
            # the readers' low bits are the slot's type (1 evolution, 2 hero), not readiness:
            # an evolution slot's card plays evolved only once its cycle count is reached
            # (Null's marks the slot with 0x80000 / 0x100000 and sets the low bit only when ready)
            slot_type = _slot_flags(param)
            form = 0
            if slot_type & 2:
                form = 2
            elif slot_type & 1:
                ev = evo.get(int(h.get("deckSlot", -1))) if h else None
                form = 1 if (ev is None or ev.get("ready")) else 0
            o[H["hand_form"] + k] = form
            if k in pend_slots and cost:
                reserved += float(cost)
        # next-card cooldown: restarts when a slot is refilled
        if any(hand_ids[k] is not None and hand_ids[k] != self.hand_prev[k] for k in range(4)) and self.last_tick is not None:
            self.last_refill_tick = tick
        self.hand_prev = list(hand_ids)
        o[H["hand_refill_ms"]] = max(0, self._refill_cooldown_ms(tick) - (tick - self.last_refill_tick) * TICK_MS)
        o[H["elixir_reserved"]] = int(round(reserved * ELIXIR_SCALE))
        nxt = getattr(me, "next_card", None)
        o[H["next_card"]] = self._card_vid(nxt)
        cycle = [int(c) for c in (getattr(me, "cycle", ()) or ())]
        for k in range(4):
            o[H["queue"] + k] = self._card_vid(cycle[k]) if k < len(cycle) else -1
        if not cycle and nxt is not None:
            o[H["queue"]] = self._card_vid(nxt)

        for i in range(8):
            d = deck_raw[i] if i < len(deck_raw) else None
            cid = int(d["cardId"]) if d and d.get("cardId") else None
            o[H["deck"] + i] = self._card_vid(cid)
            param = int(d.get("cardParameter") or 0) if d else 0
            flags = _slot_flags(param)
            o[H["deck_slot"] + i] = flags
            ev = evo.get(int(d.get("deckSlot", i))) if d else None
            o[H["deck_evolution"] + i] = int(ev.get("progress", 0) or 0) if (ev and flags & 1) else 0
            o[H["deck_level"] + i] = LEVEL

        for i in range(8):
            o[H["enemy_seen"] + i] = self.enemy_seen[i] if i < len(self.enemy_seen) else -1
            ev = self.enemy_evo.get(self.enemy_seen_card[i]) if i < len(self.enemy_seen_card) else None
            o[H["enemy_seen_evolution"] + i] = ev["progress"] if ev else -1
            o[H["enemy_seen_evolution_need"] + i] = ev["need"] if ev else 0

        # towers: own king, left, right, enemy king, left, right (left/right as the seat sees them)
        tw = {}
        for t in obs.towers:
            side = 0 if int(t.owner) == p else 1
            x, _ = self._frame(*_xy(t.position))
            slot = 0 if t.tower_kind == "king" else (1 if x < 9000 else 2)
            tw[(side, slot)] = t
        for side in (0, 1):
            for slot in range(3):
                t = tw.get((side, slot))
                base = H["towers"] + side * 6 + slot * 2
                if t is not None:
                    o[base] = max(0, int(t.hitpoints))
                    o[base + 1] = int(t.max_hitpoints)

        o[H["decision_ticks"]] = DECISION_TICKS
        o[H["play_delay_ticks"]] = PLAY_DELAY_TICKS
        o[H["seat"]] = p
        o[H["episode_step"]] = self.steps
        o[H["time_ms"]] = elapsed
        overtime = elapsed >= REGULATION_MS
        o[H["section"]] = 1 if overtime else 0
        o[H["section_type"]] = 1 if overtime else 0
        rem = getattr(getattr(obs, "time", None), "remaining_ms", None)
        o[H["section_left_ms"]] = int(rem) if rem is not None else max(0, (OVERTIME_END_MS if overtime else REGULATION_MS) - elapsed)
        o[H["full_bar_ms"]] = self._bar_ms(tick)
        o[H["overtime"]] = 1 if overtime else 0
        playable_any = any(list(getattr(obs.action_mask, "hand_slots", ()) or ()))
        o[H["play_open_in_ticks"]] = 0 if (playable_any or tick >= 60) else max(0, 60 - tick)
        # only open actions are sent and the bridge retries refused plays itself
        o[H["last_refusal"]] = o[H["last_run_refusal"]] = o[H["illegal"]] = o[H["last_ability_run_refusal"]] = 0

        o[H["pending_count"]] = min(4, len(pend))
        for r in range(4):
            b = H["pending"] + r * 4
            if r < len(pend):
                a = pend[r].action
                o[b] = self._card_vid(hand_ids[int(a.hand_slot)] if 0 <= int(a.hand_slot) < 4 else None)
                tg = getattr(a, "target_grid", None)
                if tg is not None:
                    o[b + 1], o[b + 2] = self._frame((int(tg[0]) + 0.5) * 1000.0, (int(tg[1]) + 0.5) * 1000.0)
                o[b + 3] = max(0, int(pend[r].expected_execution_tick) - tick)
            else:
                o[b] = -1

        # champion / hero ability rows (written before the entity rows: they take seat ids first)
        ents = {getattr(e, "entity_id", None): e for e in obs.entities}
        states = list(getattr(me, "ability_runtime_states", ()) or ())
        for k in range(2):
            b = H["ability"] + k * 6
            o[b] = o[b + 1] = -1
            o[b + 4] = -1
            if k >= len(states):
                continue
            st = states[k]
            src = getattr(st, "source_entity", None)
            ent = ents.get(src)
            o[b] = self._vid(self.nm.entity_unit_name(ent)) if ent is not None else -1
            o[b + 1] = self._sid(src) if ent is not None else -1
            ph = _val(getattr(st, "phase", ""))
            cost = getattr(st, "elixir_cost", None)
            if ent is None:
                o[b + 2] = AB_ABSENT
            elif ph in ("casting", "active"):
                o[b + 2] = AB_CASTING
            elif ph == "cooldown":
                o[b + 2] = AB_COOLDOWN
            elif ph == "exhausted":
                o[b + 2] = AB_NO_CHARGES
            elif cost is not None and elixir < float(cost):
                o[b + 2] = AB_NO_ELIXIR
            elif getattr(st, "available", False) or ph == "ready":
                o[b + 2] = AB_READY
            else:
                o[b + 2] = AB_DEPLOYING
            o[b + 3] = int(getattr(st, "remaining_cooldown_ms", 0) or 0)
            ch = getattr(st, "charges", None)
            o[b + 4] = int(ch) if ch is not None else -1
            o[b + 5] = 0

        # enemy plays, newest first
        o[H["enemy_play_count"]] = self.enemy_play_total
        o[H["enemy_elixir"]] = int(round(self.enemy_elixir * ELIXIR_SCALE))
        for r in range(8):
            b = H["enemy_play"] + r * 9
            if r < len(self.enemy_plays):
                pl = self.enemy_plays[-1 - r]
                o[b], o[b + 1], o[b + 2] = pl["vid"], pl["cast"], pl["form"]
                o[b + 3] = max(1, tick - pl["tick"])
                o[b + 4], o[b + 5] = pl["x"], pl["y"]
                o[b + 6] = pl["kind"]
                o[b + 7] = pl["flags"]
                o[b + 8] = (tick - pl["point_tick"]) if pl["point_tick"] is not None else -1
            else:
                o[b:b + 3] = -1
                o[b + 4] = o[b + 5] = -1
                o[b + 8] = -1

        # entities: towers and characters (oldest first), then areas and projectiles (newest first)
        raw_objs = self._raw_objects()
        chars = [e for e in obs.entities if str(getattr(e, "entity_kind", "")) in ("troop", "building")]
        others = [e for e in obs.entities if str(getattr(e, "entity_kind", "")) in ("spell", "effect", "projectile")]
        chars.sort(key=lambda e: int(getattr(e, "entity_id", 0) or 0))
        others.sort(key=lambda e: -int(getattr(e, "entity_id", 0) or 0))
        rows = [(t, "tower") for t in obs.towers] + [(e, "char") for e in chars] + [(e, "other") for e in others]
        n = 0
        new_pos: dict[Any, tuple[int, int]] = {}
        for ent, what in rows:
            if n >= MAX_ENT:
                o[H["entity_overflow"]] += 1
                continue
            r = self._entity_row(ent, what, obs, ents, raw_objs, new_pos, tick)
            if r is None:
                continue
            o[HEADER + n * ENT:HEADER + (n + 1) * ENT] = r
            n += 1
        o[H["entity_count"]] = n
        self.prev_pos = new_pos
        mask = self._mask(obs, me, hand_ids, pend_slots, elixir, tw)
        return o, mask, hand_ids

    def _buffs(self, ent: Any) -> tuple[list[tuple[int, int, int]], int, int, int]:
        """(slots [(group, buff id, ms)], speed %, hit speed %, extra flags) from the unit's buffs."""
        T = self.T
        slots, speed, hit, flags = [], 0, 0, 0
        locked = False
        for ef in getattr(ent, "effect_states", ()) or ():
            eid = str(getattr(ef, "effect_id", "") or "")
            info = None
            if eid.startswith("buff:"):
                try:
                    info = T["buff"].get(int(eid[5:]))
                except ValueError:
                    info = None
            name = info["name"] if info else eid
            bid = self.buff_vocab.get(name)
            rem = getattr(ef, "remaining_ms", None)
            ms = int(rem) if rem is not None else -1
            if info:
                if info["no_move"] or info["no_attack"] or info["lock"]:
                    locked = locked or (info["speed"] <= -100 or info["hit"] <= -100)
                speed += info["speed"]
                hit += info["hit"]
                if info["no_move"]:
                    flags |= F_NO_MOVE
                if info["no_attack"]:
                    flags |= F_NO_ATTACK
                if info["clone"]:
                    flags |= F_CLONE
                group = 0 if info["lock"] else (1 if info["slow"] else (2 if ms >= 0 else 3))
            else:
                group = 2 if ms >= 0 else 3
            if bid is not None:
                slots.append((group, bid, ms))
        slots.sort(key=lambda s: s[0])
        sp = 0 if locked else max(0, 100 + speed)
        hs = 0 if locked else max(0, 100 + hit)
        return slots, sp, hs, flags

    def _entity_row(self, ent: Any, what: str, obs: Any, ents: dict, raw_objs: dict, new_pos: dict,
                    tick: int) -> np.ndarray | None:
        T = self.T
        r = np.zeros(ENT, dtype=np.int32)
        p = self.owner
        oid = int(getattr(ent, "entity_id", 0) or 0)
        key = ("t", oid) if what == "tower" else oid
        own = getattr(ent, "owner", None)
        side = 2 if own is None else (0 if int(own) == p else 1)
        x, y = self._frame(*_xy(getattr(ent, "position", None)))
        ro = raw_objs.get(oid) or {}
        r[E["id"]] = self._sid(key)
        r[E["side"]] = side
        r[E["x"]], r[E["y"]] = x, y
        r[E["level"]] = LEVEL
        r[E["ability_ticks"]] = -1
        r[E["target"]] = -1
        for k in ("buff_0", "buff_1", "buff_2"):
            r[E[k]] = -1
        prev = self.prev_pos.get(key)
        if prev is not None:
            r[E["dx"]], r[E["dy"]] = x - prev[0], y - prev[1]
        new_pos[key] = (x, y)
        card_id = getattr(ent, "card_id", None)

        if what in ("tower", "char"):
            atk = getattr(ent, "attack_state", None)
            phase = _val(getattr(atk, "phase", "")) if atk is not None else ""
            hit_ms = T["hit_ms"].get(int(card_id)) if card_id else None
            if atk is not None:
                if phase in ("windup", "charging", "acquiring"):
                    r[E["load_ms"]] = max(0, int(getattr(atk, "phase_remaining_ms", 0) or 0))
                cd = getattr(atk, "cooldown_remaining_ms", None)
                if hit_ms and cd is not None and phase not in ("idle", "unknown", ""):
                    r[E["attack_ms"]] = max(0, hit_ms - int(cd)) % max(1, hit_ms)
                if getattr(atk, "charge_stage", None):
                    r[E["flags"]] |= F_CHARGED
            slots, sp, hs, bflags = self._buffs(ent)
            r[E["speed_percent"]], r[E["hit_speed_percent"]] = sp, hs
            r[E["flags"]] |= bflags
            r[E["buff_count"]] = len(slots)
            for i, (_, bid, ms) in enumerate(slots[:3]):
                r[E[f"buff_{i}"]] = bid
                r[E[f"buff_ms_{i}"]] = ms
            tgt = self._real_target(ent, ents, what)
            self._target(r, ent, ents, obs, tgt)
            attacking = phase in ("windup", "release", "backswing", "channel", "cooldown") if what == "char"                 else tgt is not None
        else:
            attacking = False

        if what == "tower":
            r[E["kind"]] = KIND_TOWER
            king = ent.tower_kind == "king"
            r[E["row"]] = self._vid("KingTower" if king else "PrincessTower")
            hp, mhp = int(max(0, ent.hitpoints)), int(ent.max_hitpoints)
            r[E["hp"]], r[E["max_hp"]] = hp, mhp
            r[E["shield"]] = int(getattr(ent, "shield", 0) or 0)
            flags = F_BUILDING | (F_KING if king else 0)
            if hp > 0:
                flags |= F_ALIVE
                if not king:
                    flags |= F_AWAKE
                else:
                    # a king wakes when hit, when one of its princess towers falls, or when it shoots a unit
                    if hp < mhp or ent.owner in self.king_awake or self._real_target(ent, ents, "tower") is not None                             or sum(1 for t in obs.towers if t.owner == ent.owner and t.tower_kind != "king"
                                   and t.hitpoints > 0) < 2:
                        self.king_awake.add(ent.owner)
                        flags |= F_AWAKE
            r[E["flags"]] |= flags
            r[E["state"]] = ST_ATTACKING if attacking else ST_STANDING
            return r

        kind = str(getattr(ent, "entity_kind", ""))
        name = self.nm.entity_unit_name(ent)
        if name not in self.vocab:
            # the reader names each object from the game's data: use it when the id tables miss it
            raw_name = ro.get("name")
            if isinstance(raw_name, str) and raw_name in self.vocab:
                name = raw_name
            elif raw_name:
                self.unknown_names[str(raw_name)] = self.unknown_names.get(str(raw_name), 0) + 1
        if what == "char":
            hp = getattr(ent, "hitpoints", None)
            mhp = getattr(ent, "max_hitpoints", None)
            mhp_i = int(mhp) if mhp else (int(hp) if hp else 0)
            hp_i = int(hp) if hp is not None else mhp_i
            if hp is not None and hp_i <= 0:
                return None                    # dead / dying
            sh = getattr(ent, "shield", None)
            sh_i = int(sh) if sh else 0
            vis = _val(getattr(getattr(ent, "visibility_state", None), "phase", ""))
            underground = vis == "burrowed"
            if side == 1 and underground:
                # an enemy unit underground is only its trail: no row, hp, level, target, timers or buffs
                r[E["kind"]] = KIND_CHAR
                r[E["row"]] = r[E["max_hp"]] = r[E["level"]] = -1
                r[E["hp"]] = r[E["shield"]] = -1
                r[E["state"]] = ST_SPAWN_PATHFIND
                r[E["flags"]] = F_ALIVE | F_HIDDEN | F_UNDERGROUND
                r[E["target"]], r[E["target_x"]], r[E["target_y"]] = -1, 0, 0
                for k in ("attack_ms", "load_ms", "buff_count", "speed_percent", "hit_speed_percent"):
                    r[E[k]] = 0
                for k in ("buff_0", "buff_1", "buff_2"):
                    r[E[k]] = -1
                    r[E[k.replace("buff_", "buff_ms_")]] = 0
                return r
            r[E["kind"]] = KIND_CHAR
            r[E["row"]] = self._vid(name)
            # health bar rule: always shown, except rows that hide it until their first damage
            if side == 1:
                prev_sh = self.last_shield.get(oid)
                if hp_i < mhp_i or (prev_sh is not None and sh_i != prev_sh):
                    self.damaged.add(oid)
                self.last_shield[oid] = sh_i
                shown = name not in T["hide_bar"] or oid in self.damaged
                r[E["hp"]] = hp_i if shown else -1
                r[E["shield"]] = sh_i if shown else -1
            else:
                r[E["hp"]], r[E["shield"]] = hp_i, sh_i
            r[E["max_hp"]] = mhp_i
            flags = F_ALIVE
            if kind == "building":
                flags |= F_BUILDING
            try:
                if self.nm.is_airborne(name, getattr(ent, "native_data_global_id", None)):
                    flags |= F_AIR
            except Exception:
                pass
            if vis in ("hidden", "hiding", "revealing") or int(ro.get("invisibleCount") or 0) > 0:
                flags |= F_INVISIBLE if kind != "building" else F_HIDDEN
            if underground:
                flags |= F_HIDDEN | F_UNDERGROUND
            r[E["flags"]] |= flags
            dep = getattr(ent, "deployment_runtime", None) or {}
            dep_ms = 0
            if hasattr(dep, "get"):
                dep_ms = int(dep.get("remaining_native_ms") or dep.get("remaining_ms") or 0)
            if not dep_ms and ro.get("deploying"):
                dep_ms = int(ro.get("deployRemainingMs") or 0)
            r[E["deploy_ms"]] = max(0, dep_ms)
            vel = getattr(ent, "velocity", None)
            moving = vel is not None and (abs(_xy(vel)[0]) + abs(_xy(vel)[1])) > 0.5
            ab_states = list(getattr(ent, "ability_states", ()) or ())
            casting = any(_val(getattr(a, "phase", "")) in ("casting", "active") for a in ab_states)
            for a in ab_states:
                cst = getattr(a, "cast_started_tick", None)
                if cst is not None:
                    r[E["ability_ticks"]] = max(0, tick - int(cst))
            if underground:
                r[E["state"]] = ST_SPAWN_PATHFIND
            elif dep_ms > 0:
                r[E["state"]] = ST_DEPLOYING
            elif casting:
                r[E["state"]] = ST_CASTING
            elif attacking:
                r[E["state"]] = ST_ATTACKING
            elif moving and r[E["flags"]] & F_CHARGED:
                r[E["state"]] = ST_DASHING if "dash" in str(name or "").lower() else ST_MOVING
            elif moving:
                r[E["state"]] = ST_MOVING
            else:
                r[E["state"]] = ST_STANDING
            return r

        # projectiles and area effects
        r[E["row"]] = self._vid(name)
        r[E["state"]] = -1
        r[E["flags"]] = F_ALIVE
        if kind == "projectile":
            r[E["kind"]] = KIND_PROJ
            ps = getattr(ent, "projectile_state", None)
            proj = ro.get("projectile") if isinstance(ro.get("projectile"), dict) else {}
            dest = None
            if proj.get("destinationX") is not None:
                dest = (float(proj["destinationX"]), float(proj["destinationY"]))
            elif ps is not None and getattr(ps, "target_position", None) is not None:
                dest = _xy(ps.target_position)
            launched_enemy = side == 1 and card_id and T["play_kind"].get(int(card_id)) == PLAY_LAUNCHED and \
                self.nm.is_card_own_object(self.nm.card_name(card_id), name)
            if launched_enemy:
                r[E["aim_x"]] = r[E["aim_y"]] = -1      # nothing marks where an enemy king spell lands
            elif dest is not None:
                r[E["aim_x"]], r[E["aim_y"]] = self._frame(*dest)
            tgt = getattr(ps, "target_entity", None) if ps is not None else None
            if tgt is None:
                tgt = getattr(ent, "visible_target", None)
            self._target(r, ent, ents, obs, tgt)
        else:
            r[E["kind"]] = KIND_AREA
            zone = ro.get("zone") if isinstance(ro.get("zone"), dict) else None
            if zone is None:
                internal = getattr(ent, "internal", None) or {}
                zone = internal.get("zone") if hasattr(internal, "get") else None
            if isinstance(zone, dict):
                life = zone.get("lifetimeMs")
                r[E["time_left_ms"]] = max(0, int(life)) if life is not None else 0
                rad = zone.get("radius")
                r[E["radius"]] = int(rad) if rad is not None else 0
            else:
                rad = self.nm.effect_radius(name, self.nm.card_name(card_id), getattr(ent, "native_data_global_id", None))
                r[E["radius"]] = int(rad or 0)
            slots, _, _, bflags = self._buffs(ent)
            if bflags & F_CLONE:
                r[E["flags"]] |= F_CLONE
        return r

    def _real_target(self, ent: Any, ents: dict, what: str) -> Any:
        """The entity's target, or None. A tower's reported target that is another tower is a probe
        artefact (towers never shoot towers), so it is dropped."""
        tgt = getattr(ent, "visible_target", None)
        if tgt is None:
            return None
        if what == "tower" and tgt not in ents:
            return None
        return tgt

    def _target(self, r: np.ndarray, ent: Any, ents: dict, obs: Any, tgt: Any = None) -> None:
        if tgt is None:
            return
        te = ents.get(tgt)
        tkey: Any = tgt
        if te is None:
            te = next((t for t in obs.towers if getattr(t, "entity_id", None) == tgt), None)
            tkey = ("t", int(tgt)) if te is not None else None
        if te is None:
            return
        r[E["target"]] = self._sid(tkey)
        r[E["target_x"]], r[E["target_y"]] = self._frame(*_xy(getattr(te, "position", None)))

    # ------------------------------------------------------------------ mask
    def _tower_state(self, tw: dict) -> int:
        # seat frame: enemy left down 1, enemy right 2, own left 4, own right 8
        def down(side, slot):
            t = tw.get((side, slot))
            return t is None or t.hitpoints <= 0
        return int(down(1, 1)) + 2 * int(down(1, 2)) + 4 * int(down(0, 1)) + 8 * int(down(0, 2))

    def _mask(self, obs: Any, me: Any, hand_ids: list, pend_slots: set, elixir: float, tw: dict) -> np.ndarray:
        m = np.zeros(N_ACTIONS, dtype=bool)
        m[0] = True
        playable = list((obs.action_mask.hand_slots or (False,) * 4)[:4])
        if int(obs.tick) < 60 and not any(playable):
            return m
        costs = list((getattr(me, "metadata", None) or {}).get("hand_costs") or ())
        state = self._tower_state(tw)
        for k in range(4):
            cid = hand_ids[k]
            if cid is None or not playable[k] or k in pend_slots:
                continue
            cost = costs[k] if k < len(costs) else None
            if cost is not None and cost > elixir + 1e-6:
                continue
            name = self.nm.card_name(cid)
            try:
                cr_id = self._cr_card_id(name) if name else -1
            except Exception:
                cr_id = -1
            cls = int(self.card_cls[cr_id]) if cr_id is not None and 0 <= cr_id < len(self.card_cls) else 0
            tiles = self.place_flat[cls, 1, state]          # [576] row-major, row 0 = own back line
            m[1 + k * TILES: 1 + (k + 1) * TILES] = tiles.astype(bool)
        for k, _src in enumerate(list(getattr(obs.action_mask, "ability_sources", ()) or ())[:2]):
            m[FIRST_ABILITY + k] = True
        return m

    # ------------------------------------------------------------------ decision
    def _sample(self, flp: np.ndarray, tlp: np.ndarray, m: np.ndarray) -> int:
        inv_t = 1.0 / max(self.temperature, 1e-6)
        slot_open = [bool(m[1 + s * TILES: 1 + (s + 1) * TILES].any()) for s in range(HAND)]
        ab_open = [bool(m[FIRST_ABILITY + a]) for a in range(2)]
        if not (any(slot_open) or any(ab_open)):
            return 0
        p_wait = float(np.clip(np.exp(flp[0]), 0.0, 1.0))
        if self.sample:
            if self.rng.random() < p_wait:
                return 0
        elif p_wait >= 0.5:
            return 0
        act_open = np.array(slot_open + ab_open, dtype=bool)
        logits = np.where(act_open, flp[1:] * inv_t, -1e18)
        logits -= logits.max()
        probs = np.where(act_open, np.exp(logits), 0.0)
        probs /= probs.sum()
        choice = 1 + (int(self.rng.choice(len(probs), p=probs)) if self.sample else int(np.argmax(probs)))
        if choice <= HAND:
            slot = choice - 1
            tmask = m[1 + slot * TILES: 1 + (slot + 1) * TILES]
            tl = np.where(tmask, tlp[slot] * inv_t, -1e18)
            tl -= tl.max()
            tp = np.where(tmask, np.exp(tl), 0.0)
            tp /= tp.sum()
            tile = int(self.rng.choice(TILES, p=tp)) if self.sample else int(np.argmax(tp))
            return 1 + slot * TILES + tile
        return FIRST_ABILITY + (choice - 5)

    def _dump(self, o: np.ndarray, m: np.ndarray, act: int, p_wait: float) -> None:
        """One JSON line per decision: the header by name and the entity rows, to check what the model got."""
        if self.dump_path is None:
            return
        try:
            names = self.L.names
            hdr = {}
            for f, off in H.items():
                width = {"hand_card": 4, "hand_cost": 4, "hand_pending": 4, "deck": 8, "enemy_seen": 8,
                         "towers": 12, "pending": 16, "deck_slot": 8, "deck_evolution": 8, "hand_form": 4,
                         "ability": 12, "enemy_play": 72, "queue": 4, "deck_level": 8,
                         "enemy_seen_evolution": 8, "enemy_seen_evolution_need": 8}.get(f, 1)
                v = o[off:off + width].tolist()
                hdr[f] = v[0] if width == 1 else v
            for f in ("hand_card", "deck", "enemy_seen", "queue"):
                hdr[f + "_names"] = [names[v] if 0 <= v < len(names) else None for v in hdr[f]]
            rows = []
            for i in range(int(o[H["entity_count"]])):
                rr = o[HEADER + i * ENT:HEADER + (i + 1) * ENT].tolist()
                d = {k: rr[j] for k, j in E.items()}
                d["row_name"] = names[d["row"]] if 0 <= d["row"] < len(names) else None
                for b in (0, 1, 2):
                    bid = d[f"buff_{b}"]
                    if 0 <= bid < len(self.L.buff_names):
                        d[f"buff_{b}_name"] = self.L.buff_names[bid]
                rows.append(d)
            rec = {"header": hdr, "entities": rows, "action": int(act), "p_wait": round(p_wait, 4),
                   "unknown_names": dict(self.unknown_names), "skipped_enemy": dict(self.skipped_enemy),
                   "evo_source": self.evo_source,
                   "open_slots": [int(m[1 + k * TILES: 1 + (k + 1) * TILES].sum()) for k in range(4)],
                   "open_abilities": [bool(m[FIRST_ABILITY]), bool(m[FIRST_ABILITY + 1])]}
            with open(self.dump_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, separators=(",", ":")) + "\n")
        except Exception:
            pass

    def decide(self, obs: Any, force_act: bool = False) -> Any:
        from native_runner.contracts import ActionKind, ActionV1, TargetKind
        t0 = time.monotonic()
        p = self.owner
        tick = int(obs.tick)
        self._track_enemy(obs, tick)
        o, m, hand_ids = self._encode(obs)
        self.last_tick = tick
        self.steps += 1
        flp, tlp = self.L.sess.run(["first_logp", "tile_logp"],
                                   {"observations": o[None, :], "masks": m[None, :]})[:2]
        flp, tlp = flp[0].astype(np.float64), tlp[0].astype(np.float64)
        act = self._sample(flp, tlp, m)
        actions = [ActionV1(owner=p, kind=ActionKind.WAIT)]
        chosen = None
        if 1 <= act < FIRST_ABILITY:
            slot, tile = divmod(act - 1, TILES)
            row_s, col_s = divmod(tile, COLS)
            # seat tile -> world tile
            if p == 0:
                col_w, row_w = 17 - col_s, row_s
            else:
                col_w, row_w = col_s, 31 - row_s
            actions = [ActionV1(owner=p, kind=ActionKind.PLAY_CARD, hand_slot=int(slot),
                                target_kind=TargetKind.GRID, target_grid=(int(col_w), int(row_w)))]
            chosen = int(slot)
            self.last_play_tick = tick
        elif act >= FIRST_ABILITY:
            k = act - FIRST_ABILITY
            srcs = list(getattr(obs.action_mask, "ability_sources", ()) or ())
            if k < len(srcs):
                actions = [ActionV1(owner=p, kind=ActionKind.ACTIVATE_ABILITY, source_entity=int(srcs[k]),
                                    metadata={"ability_slot": k + 1})]
        p_wait = float(np.clip(np.exp(flp[0]), 0.0, 1.0))
        self._dump(o, m, act, p_wait)
        slot_p = np.exp(flp[1:5] - flp[1:5].max())
        slot_p = slot_p / slot_p.sum() if slot_p.sum() > 0 else slot_p
        viz = {"act_prob": 1.0 - p_wait, "chosen_slot": chosen,
               "slots": [{"slot": k, "card": (self.nm.card_name(hand_ids[k]) or f"Slot {k + 1}"),
                          "prob": float(slot_p[k]) if m[1 + k * TILES: 1 + (k + 1) * TILES].any() else 0.0,
                          "playable": bool(m[1 + k * TILES: 1 + (k + 1) * TILES].any())} for k in range(4)]}
        ms = (time.monotonic() - t0) * 1000.0
        return SimpleNamespace(inference_ms=ms, decoded=SimpleNamespace(actions=actions), viz=viz,
                               encoded=o, mask=m)
