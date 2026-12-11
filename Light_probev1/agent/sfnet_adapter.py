"""SF-Net ("Standard Free Version") adapter for Light AI.

This file only turns a Light reader frame into the model's input. The network, its tokenizer and the weights are
their author's work (Clash AI), not covered by Light AI's licence. The code is in third_party/sfnet, shared with the
author's agreement; the weights are not included and go in modele.

What the model gets (SEE_ENEMY, as in its training; a human player sees neither of the first two):
  * the exact enemy elixir;
  * enemy cards on their way: `commands`, from the moment the game client knows them until they land;
  * state (6 = underground), height, heading, level and play number of every unit, read by cr_reader.

An older reader that does not send these fields still works: they are then rebuilt from
what is on the board, as before. The `tags` of a unit say when an enemy ability is blocked (stunned, captured, ...).
Units newer than the model are shown as the closest one it knows (STAND_INS).
"""
from __future__ import annotations

import hashlib
import importlib
import json
import re
import sys
import time
import types
import zipfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

HOME = Path(__file__).resolve().parents[1] / "third_party" / "sfnet"
CHARACTER, PROJECTILE, AREA = 5, 4, 3
FORMS = {0: "base", 1: "evolution", 2: "hero"}
LANDING = 20            # ticks between a tap and the card landing (measured: always 20)
GIVE_UP = 60            # a tap not seen on the board after this many ticks was refused
SAME_PLAY = 30          # objects of one card within this many ticks belong to one play
MAX_LEVEL = 16
POPULATION = 1          # "ranked": the bulk of the training games
# The model was trained seeing the enemy's exact elixir, cards on their way and ability timers.
# False: only what a player can know.
SEE_ENEMY = True
# Units newer than the model: it is shown the closest unit it knows (real HP, level and position are kept).
STAND_INS = {
    "BarbarianKing": "SkeletonKing",
    "ArcherQueen_EV1": "ArcherQueen",
    "ArcherQueen_EV1_Ranger": "Archer",               # the two archers that follow her
    "ArcherQueen_EV1_Arrow": "ArcherQueenArrow",
    "ArcherQueen_EV1_Ranger_Arrow": "ArcherArrow",
    # same shots, renamed by a game update
    "Cannon_EV1_barrage_flight_aeo_slow": "Cannon_EV1_barrage_visualizer_slow",
    "Cannon_EV1_barrage_flight_aeo_fast": "Cannon_EV1_barrage_visualizer_fast",
    "Cannon_EV1_barrage_flight_aeo_JULIO": "Cannon_EV1_barrage_visualizer_JULIO",
}
NEW_FORM = re.compile(r"_EV\d+$|_?[Hh]ero$")           # any other new evolution or hero: its ordinary unit
# Unit tags (bits of `tags`) that keep an enemy ability from being used: INACTIVE, ABILITY_DISABLED, COMBAT_DISABLED,
# CAPTURED, CASTING_ABILITY, ABILITY_PENDING. For our own units the game's button already says it.
ABILITY_BLOCKED = sum(1 << bit for bit in (20, 25, 38, 45, 50, 59))
CASTING = 10            # stateRaw of a unit using its ability
TOWER_XY = ((9000, 3000), (3500, 6500), (14500, 6500), (9000, 29000), (3500, 25500), (14500, 25500))
# The sampled part is "act or wait"; card, tile and ability take the best choice (the author's setting).
POLICY = {"temperature": {"slot": 1.0, "cell": 1.0, "ability": 1.0},
          "greedy": {"slot": True, "cell": True, "ability": True}, "gate_stream": "shared"}


def is_sfnet_checkpoint(path: str | Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            for name in zf.namelist():
                if name.endswith("data.pkl"):
                    return b"sf-net-v1" in zf.read(name)
    except (OSError, zipfile.BadZipFile):
        pass
    return False


def _model_code() -> Any:
    """Import the author's adapter. Its training modules want fcntl (Linux file locks), never used here."""
    if not (HOME / "tools" / "env_adapter.py").is_file():
        raise FileNotFoundError("SF-Net code is missing from "
                                f"{HOME}. Download Light AI again, or choose another model.")
    for p in (HOME / "tools", HOME / "src"):
        if str(p) not in sys.path:
            sys.path.append(str(p))
    stub = "fcntl" not in sys.modules and importlib.util.find_spec("fcntl") is None
    if stub:
        sys.modules["fcntl"] = types.ModuleType("fcntl")
    try:
        import env_adapter as EA
        tables = EA.AdapterTables(EA.ROOT)
    finally:
        if stub:
            sys.modules.pop("fcntl", None)
    return EA, tables


@dataclass
class SfNetLoaded:
    model: Any
    EA: Any
    tables: Any
    names: dict
    checkpoint_sha256: str
    device: str = "cpu"
    is_sfnet: bool = True


def load_sfnet(path: str | Path, device: str = "cpu") -> SfNetLoaded:
    import torch
    EA, tables = _model_code()
    from model_core.nn.sf_net import SFNet, SFNetConfig
    path = Path(path)
    ck = torch.load(str(path), map_location="cpu", weights_only=True)
    cfg = dict(ck["model_config"])
    cfg["policy_params"] = POLICY
    model = SFNet(SFNetConfig.from_dict(cfg)).eval()
    model.load_state_dict(ck["model_ema"])
    names = json.loads((HOME / "engine_names.json").read_text("utf-8"))["names"]
    return SfNetLoaded(model=model, EA=EA, tables=tables, names=names,
                       checkpoint_sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def _int(v: Any, default: int = 0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _form(param: Any) -> int:
    v = _int(param)
    return 2 if (v & 2 or v & 0x100000) else 1 if (v & 1 or v & 0x80000) else 0


def _key_id(key: Any) -> int:
    return _int(key[2], -1) if isinstance(key, (list, tuple)) and len(key) == 3 else -1


class SfNetSession:
    """Drop-in replacement for PolicySessionV4 (start_episode / decide / end_episode)."""

    decision_ticks = 1     # show every game tick (0.05 s), like Clash AI's own app; the model picks its own decision ticks

    def __init__(self, loaded: SfNetLoaded, owner: int, seed: int | None = None) -> None:
        import name_maps
        self.L, self.EA, self.T = loaded, loaded.EA, loaded.tables
        self.owner = int(owner)
        self.seed = seed
        self.card_name = name_maps.card_name
        self.raw: dict | None = None       # raw reader frame, set by the bridge before decide()
        cards = self.T.cards
        self.by_gid: dict[int, dict[int, dict]] = {}
        for e in cards.entries:
            if e.get("native_gid") and e.get("key"):
                self.by_gid.setdefault(int(e["native_gid"]), {})[int(e["form"])] = e
        self.plays_of = self.T.spawn_plays
        self._reset()

    # ------------------------------------------------------------------ episode
    def _reset(self) -> None:
        self.seat = self.clock = self.next = None
        self.tick = -1
        self.hand: set[int] = set()
        self.own: list[dict] = []                     # taps not confirmed yet
        self.count = {0: 0, 1: 0}                     # commands registered per side
        self.accepted = {0: 0, 1: 0}                  # plays that landed per side
        self.card_play: dict[tuple[int, int], tuple[int, int]] = {}    # (side, card) -> (play index, tick)
        self.object_play: dict[int, int] = {}
        self.level = MAX_LEVEL
        self.commands_seen: set[tuple] = set()
        self.travelling: list[dict] = []              # enemy commands not landed yet
        self.play_map: dict[tuple[int, int], int] = {}    # (side, the game's play number) -> play index
        self.evolution: dict[int, int] = {}
        self.targets: dict[int, int] = {}              # unit -> the unit it is after
        self.unknown: Counter = Counter()
        self.replaced: Counter = Counter()
        self.notes: Counter = Counter()

    def start_episode(self, obs: Any, initial_elixir: dict | None = None) -> None:
        self._reset()

    def end_episode(self) -> None:
        if self.seat is not None:
            print(f"[SF-Net] battle over: {dict(self.seat.counts)} notes={dict(self.notes)}", flush=True)
            if self.replaced:
                print(f"[SF-Net] new units shown as the closest known one: {', '.join(self.replaced)}", flush=True)
            if self.unknown:
                print(f"[SF-Net] units unknown to the model: {dict(self.unknown)}", flush=True)
        self._reset()

    # ------------------------------------------------------------------ reading the frame
    def _player(self, owner: int) -> dict:
        return next((p for p in self.raw.get("players") or () if _int(p.get("owner"), -1) == owner), {})

    def _card(self, item: dict) -> dict[int, dict]:
        """The model's forms of a card. commandCardId keeps the real id when Light had to substitute cardId."""
        for key in ("commandCardId", "deckCardId", "cardId"):
            gid = _int(item.get(key))
            card = self.by_gid.get(gid)
            # an evolved or hero unit carries the id of its form: 13000058 is 26000058 evolved, 203000018 is 26000018's hero
            form = {13: 1, 203: 2}.get(gid // 1_000_000)
            if not card and form:
                like = [c for g, c in self.by_gid.items() if g // 1_000_000 in (26, 27, 28)
                        and g % 1_000_000 == gid % 1_000_000 and form in c]
                card = like[0] if len(like) == 1 else None
            if card:
                return card
        return {}

    def _name(self, o: dict) -> str:
        known = self.T.objects.ids
        name = o.get("name")
        if isinstance(name, str) and name in known:
            return name
        table = self.L.names.get(str(o.get("dataGlobalId")))
        if table in known:
            return table
        for new in (name, table):
            like = STAND_INS.get(new) or NEW_FORM.sub("", new or "")
            if like in known:
                self.replaced[f"{new} -> {like}"] += 1
                return like
        name = name or table or f"unknown-{o.get('dataGlobalId')}"
        self.unknown[name] += 1
        return name

    def _objects(self) -> list[dict]:
        out = []
        for o in self.raw.get("objects") or ():
            uid = _int(o.get("nativeObjectId"))
            if uid // 1_000_000 in (CHARACTER, PROJECTILE, AREA) and _int(o.get("owner"), -1) in (0, 1):
                out.append(o)
        return out

    def _entity(self, o: dict, where: dict[int, tuple[int, int]]) -> dict:
        uid, side, name = _int(o["nativeObjectId"]), _int(o["owner"]), self._name(o)
        family = uid // 1_000_000
        x, y = _int(o.get("x")), _int(o.get("y"))
        # targetX/targetY of the ordinary view hold the position one tick earlier
        px, py = _int(o.get("targetX"), x), _int(o.get("targetY"), y)
        if abs(x - px) > 2000 or abs(y - py) > 2000:
            px, py = x, y
        hp = _int(o["hp"]) if family == CHARACTER and o.get("hp") is not None else None
        e = {"id": uid, "owner": side, "asset_id": _int(o.get("dataGlobalId")), "name": name, "hp": hp,
             "x": x, "y": y, "px": px, "py": py, "z": _int(o.get("z")), "pz": _int(o.get("previousZ"), _int(o.get("z"))),
             "play_index": self.object_play.get(uid, -1)}
        if family == PROJECTILE:
            p = o.get("projectile") or {}
            e.update(tx=_int(p.get("destinationX"), x), ty=_int(p.get("destinationY"), y),
                     source_id=_key_id(p.get("sourceEntityKey")), target_id=_key_id(p.get("targetEntityKey")))
        elif family == AREA:
            e.update(area_left_ms=max(0, _int((o.get("zone") or {}).get("lifetimeMs"))), source_id=-1)
        else:
            dx, dy = _int(o.get("headingX")), _int(o.get("headingY"))
            if not (dx or dy):
                dx, dy = x - px, y - py
            if not (dx or dy):
                aim = where.get(self.targets.get(uid, -1))
                dx, dy = (aim[0] - x, aim[1] - y) if aim else (0, 1 if side == 0 else -1)
            norm = max(1.0, (dx * dx + dy * dy) ** 0.5)
            e.update(level=_int(o.get("levelRaw"), self.level - 1) + 1, state=max(0, _int(o.get("stateRaw"))), deploy_left_ms=_int(o.get("deployRemainingMs")),
                     heading=[round(256 * dx / norm), round(256 * dy / norm)])
            if hp is not None:
                e.update(max_hp=_int(o.get("maxHp")), ab_busy=int(_int(o.get("stateRaw")) == CASTING), ab_lock=0,
                         uflags=_int(o.get("tags")))
        return e

    # ------------------------------------------------------------------ plays
    def _play_class(self, card: dict[int, dict], name: str, family: int) -> int | None:
        """Form (0 plain, 1 evolved, 2 hero) if `name` is what the card itself puts down, else None."""
        base = card.get(0) or next(iter(card.values()))
        entry = self.plays_of.get(base["key"]) or {}
        classes = {int(k): set(v.get("names") or ()) for k, v in (entry.get("classes") or {}).items()}
        for form, names in classes.items():
            if name in names:
                return form
        if name in (entry.get("names") or ()):
            return 0
        # plain spells whose area has no name of its own in the model's table (Zap, Freeze, ...)
        return 0 if base.get("is_spell") and family == AREA and not classes.get(0) else None

    def _landed(self, side: int) -> int:
        self.accepted[side] += 1
        return self.accepted[side] - 1

    @staticmethod
    def _play_number(o: dict) -> int | None:
        """The game's own number of the play an object comes from; None if the reader does not say."""
        return _int(o.get("secondaryIndex"), -1) if "landTick" in o else None

    def _commands(self, tick: int, objects: list[dict]) -> None:
        """Cards and abilities on their way, both sides. They land LANDING ticks after the tap."""
        names = {_int(o["nativeObjectId"]): self._name(o) for o in objects}
        for c in self.raw.get("commands") or ():
            side, tap, kind = _int(c.get("owner"), -1), _int(c.get("tapTick")), c.get("kind")
            what = _int(c.get("playNumber")) if kind == "play" else _int(c.get("sourceObjectId"))
            key, landed = (side, tap, kind, what), tap + LANDING
            if key in self.commands_seen or side not in (0, 1):
                continue
            self.commands_seen.add(key)
            if landed < max(tick - 1, self.tick, 0):           # landed before we looked
                continue
            if side == self.owner:
                for rec in self.own:
                    same = rec.get("deck_index") == c.get("deckSlot") if kind == "play" else rec.get("cgid") == what
                    if rec["kind"] == kind and same and not rec.get("seen"):
                        rec.update(seen=True, number=what - 1)
                        self._set_landing(rec, landed)
                        break
                else:
                    self.notes["own_command_not_ours"] += 1
                continue
            rec = {"owner": side, "source_index": self.count[side], "tap": tap, "D": landed, "kind": kind,
                   "card_gid": None, "x": 0, "y": 0, "cgid": None, "pd": None}
            if kind == "play":
                card = self._card(c)
                if not card:
                    self.notes["enemy_command_unknown_card"] += 1
                    continue
                rec.update(card_gid=_int(next(iter(card.values()))["native_gid"]), x=_int(c.get("x")),
                           y=_int(c.get("y")), pd=_int(c.get("cardParameter")))
            else:
                rec.update(cgid=what, caster_name=names.get(what))
            self.count[side] += 1
            self.travelling.append(dict(rec, number=what - 1))
            self.notes["enemy_commands"] += 1
            if SEE_ENEMY:
                self.seat._push((tick, 0, 0, landed, side, rec["source_index"]), "opp_cmd", (rec, tick - tap))
        waiting = []
        for rec in self.travelling:
            if tick <= rec["D"]:
                waiting.append(rec)
                continue
            rec["D"] = max(rec["D"], self.tick, 0)
            if rec["kind"] == "play":
                self._accept(rec, tick)
            self.seat.on_outcome(dict(rec, status="accepted", cgid_landed=rec["cgid"]))
        self.travelling = waiting

    def _accept(self, rec: dict, tick: int) -> None:
        side, index = rec["owner"], self._landed(rec["owner"])
        self.card_play[side, rec.get("card_gid") or rec.get("gid")] = (index, tick)
        if rec.get("number") is not None:
            self.play_map[side, rec["number"]] = index

    def _enemy_plays(self, fresh: list[dict], tick: int) -> None:
        side = 1 - self.owner
        for o in sorted(fresh, key=lambda o: _int(o["nativeObjectId"])):
            if _int(o["owner"]) != side:
                continue
            card = self._card(o)
            if not card or (o.get("hp") is not None and _int(o["hp"]) <= 1):      # 1 HP: a clone
                continue
            uid = _int(o["nativeObjectId"])
            gid = _int(next(iter(card.values()))["native_gid"])
            form = self._play_class(card, self._name(o), uid // 1_000_000)
            last, number = self.card_play.get((side, gid)), self._play_number(o)
            if number is None:
                known = last is not None and tick - last[1] < SAME_PLAY
            else:                             # with the commands, only a play we missed is left here
                known = number < 0 or _int(o.get("landTick")) <= 0 or (side, number) in self.play_map
            if form is None or known:
                continue
            aim = o.get("projectile") or {}
            x, y = _int(aim.get("destinationX"), _int(o.get("x"))), _int(aim.get("destinationY"), _int(o.get("y")))
            entry = card.get(form) or card.get(0) or next(iter(card.values()))
            landed = max(tick - 1, self.tick, 0)
            rec = {"owner": side, "source_index": self.count[side], "tap": landed - LANDING, "D": landed,
                   "kind": "play", "card_gid": gid, "x": x, "y": y, "cgid": None, "status": "accepted",
                   "pd": (_int(entry.get("elixir")) << 28) | (form & 3)}
            self.count[side] += 1
            self._accept(dict(rec, number=number), tick)
            self.seat.on_outcome(rec)

    def _set_landing(self, rec: dict, landed: int) -> None:
        seat, idx = self.seat, rec["source_index"]
        rec["D"] = landed
        seat.own_cmds[idx]["rec"]["D"] = landed
        seat.evt[seat.side, idx]["D"] = landed
        if (seat.side, idx) in seat.hist.events:
            seat.hist.set_own_D(idx, landed)
        seat._own_taps_cache = None
        seat._evt_changed()

    def _own_landed(self, hand: set[int], tick: int) -> None:
        keep = []
        for rec in self.own:
            if rec.get("seen"):               # the game has it: its landing tick is known
                if tick <= rec["D"]:
                    keep.append(rec)
                    continue
                if rec["kind"] == "play":
                    self._accept(rec, tick)
                self.seat.on_outcome(dict(rec, status="accepted"))
            elif rec["kind"] == "play" and rec["deck_index"] not in hand:
                landed = max(tick - 1, rec["tap"] + 1)
                self._set_landing(rec, landed)
                self._accept(rec, tick)
                self.seat.on_outcome(dict(rec, status="accepted"))
            elif rec["kind"] == "ability" and tick > rec["D"]:
                self.seat.on_outcome(dict(rec, status="accepted"))
            elif tick - rec["tap"] > GIVE_UP:
                self._set_landing(rec, max(tick - 1, rec["tap"] + 1))
                self.seat.on_outcome(dict(rec, status="rejected"))
                self.notes["refused_taps"] += 1
            else:
                if rec["kind"] == "play" and rec["D"] < tick + 4:
                    self._set_landing(rec, tick + 4)
                keep.append(rec)
        self.own = keep

    def _link(self, fresh: list[dict]) -> None:
        for o in fresh:
            card, number = self._card(o), self._play_number(o)
            if number is not None:
                key = (_int(o["owner"]), number)
                if key in self.play_map:
                    self.object_play[_int(o["nativeObjectId"])] = self.play_map[key]
                    continue
                if number < 0 or _int(o.get("landTick")) <= 0:        # tower shots, or a play we never saw
                    continue
            if card:
                gid = _int(next(iter(card.values()))["native_gid"])
                last = self.card_play.get((_int(o["owner"]), gid))
                if last is not None:
                    self.object_play[_int(o["nativeObjectId"])] = last[0]
                    if number is not None:
                        self.play_map.setdefault((_int(o["owner"]), number), last[0])

    # ------------------------------------------------------------------ frame for the model
    def _find_towers(self, objects: list[dict]) -> list[dict]:
        """The six towers. One already down when the battle is joined gets a stand-in with 0 HP."""
        found: list[dict | None] = [None] * 6
        for o in objects:
            if o.get("hp") is None or _int(o.get("cardId"), -1) > 0:
                continue
            for k, (tx, ty) in enumerate(TOWER_XY):
                if (k < 3) == (_int(o["owner"]) == 0) and abs(_int(o["x"]) - tx) <= 700 \
                        and abs(_int(o["y"]) - ty) <= 700 and found[k] is None:
                    found[k] = {"id": _int(o["nativeObjectId"]), "owner": k // 3, "x": tx, "y": ty,
                                "name": self._name(o), "max_hp": _int(o.get("maxHp")), "hp": _int(o["hp"])}
        for k in range(6):
            if found[k] is None:
                if k in (0, 3):               # a king tower only falls with the battle
                    raise RuntimeError(f"towers not readable yet ({[f is not None for f in found]})")
                twin = next((found[j] for j in (1, 2, 4, 5) if found[j] is not None),
                            {"name": "PrincessTower", "max_hp": 3052})
                found[k] = dict(twin, id=5_999_990 + k, owner=k // 3, x=TOWER_XY[k][0], y=TOWER_XY[k][1], hp=0)
        return found      # type: ignore[return-value]

    def _player_row(self, owner: int, abilities: set[int], objects: list[dict]) -> dict:
        p, mine = self._player(owner), owner == self.owner
        hand = [-1] * 4
        queue: list[int] = []
        if mine:
            for h in p.get("hand") or ():
                if 0 <= _int(h.get("handIndex"), -1) < 4:
                    hand[_int(h["handIndex"])] = _int(h.get("deckSlot"), -1)
            queue = [_int(c.get("deckSlot"), -1) for c in p.get("cycle") or ()]
            elixir = _int(p.get("elixirRaw"), round(float(p.get("elixir") or 0.0) * 10000))
        else:
            # as the model was trained: the real value; its public count when the reader has none
            elixir = p.get("elixirRaw") if SEE_ENEMY else None
            if elixir is None:
                elixir = self.seat.hist.opp_elixir_public if self.seat is not None else 60000
            elixir = int(elixir)
        slots = []
        timers = {u: t for t in self.raw.get("abilityTimers") or () if _int(t.get("owner"), -1) == owner
                  for u in t.get("objectIds") or ()}
        for o in objects:
            uid = _int(o["nativeObjectId"])
            if _int(o["owner"]) == owner and self._name(o) in self.T.ability_costs and len(slots) < 4:
                if uid not in timers and o.get("name") not in self.T.ability_costs:
                    continue                  # a stand-in: no ability unless the game shows a timer for it
                # ours: ready when the game shows the button; theirs: assumed available
                ready, uses = uid in abilities if mine else True, -1
                wait = 0 if ready else 1000
                if uid in timers and (mine or SEE_ENEMY):
                    left = max(0, _int(timers[uid].get("remainingCooldownMs")))
                    wait, uses = (left if not mine else 0 if ready else max(1, left)), _int(
                        timers[uid].get("remainingCharges"), -1)
                slots.append({"card": 1, "cooldown": wait, "uses": uses, "card_match": 1, "ab_ad": 1,
                              "unit_index": self.object_play.get(uid, -1)})
        return {"owner": owner, "hand": hand, "queue": queue, "elixir_fixed": elixir, "ab_slots": slots,
                "ab_block_mask": ABILITY_BLOCKED if SEE_ENEMY and not mine else 0}

    def _frame(self, obs: Any, objects: list[dict]) -> dict:
        mask = getattr(obs, "action_mask", None)
        abilities = {int(a) for a in getattr(mask, "ability_sources", ()) or ()}
        where = {_int(o["nativeObjectId"]): (_int(o.get("x")), _int(o.get("y"))) for o in objects}
        self.targets = {_int(getattr(e, "entity_id", 0)): _int(getattr(e, "visible_target", None), -1)
                        for e in getattr(obs, "entities", ()) or ()}
        return {"tick": _int(self.raw["tick"]),
                "players": [self._player_row(s, abilities, objects) for s in (0, 1)],
                "entities": [self._entity(o, where) for o in objects]}

    def _begin(self, objects: list[dict], frame: dict, tick: int) -> None:
        deck = sorted(self._player(self.owner).get("deck") or (), key=lambda d: _int(d.get("deckSlot")))
        if len(deck) != 8:
            raise RuntimeError(f"own deck not readable yet ({len(deck)} cards)")
        cards = []
        self.deck = []
        for item in deck:
            forms, form = self._card(item), _form(item.get("cardParameter"))
            if not forms:
                raise RuntimeError(f"SF-Net does not know the card {self.card_name(item.get('cardId')) or item}")
            e = forms.get(form) or forms.get(0) or next(iter(forms.values()))
            cards.append({"card_key": e.get("card_key") or e["key"], "registry_card_id": e["key"],
                          "base_name": e.get("base_name") or e.get("name"), "form": FORMS[int(e["form"])],
                          "display_level": MAX_LEVEL, "native_gid": e.get("native_gid")})
            self.deck.append({"gid": int(e["native_gid"]), "name": e.get("card_key") or e["key"],
                              "cycle": e.get("evo_cycle") if int(e["form"]) == 1 else None})
        seen = [_int(o["levelRaw"]) + 1 for o in objects if _int(o.get("cardId"), -1) <= 0 and o.get("levelRaw")]
        if seen:                              # the model only knows battles at level 11 and 16
            self.level = 11 if min(seen) <= 13 else 16
            for c in cards:
                c["display_level"] = self.level
        seed = (time.time_ns() & 0x7FFFFFFF) if self.seed is None else int(self.seed)
        seat = self.EA.SeatAdapter(self.owner, cards, self.T, population=POPULATION, level=self.level, variant="emu",
                                   policy=self.L.model, seed=seed, name="light",
                                   client_rules={"client_mask": True, "min_tap_tick": 90})
        seat.start(self.EA.client_raw(frame, tracker=False), self._find_towers(objects))
        # A wrong guess of ours about an object's play must not stop the model for the whole battle.
        seat._flag = lambda what, detail, t: self.notes.update([what])
        own_plays = seat.hist.slot_plays
        seat.hist.slot_plays = lambda deck, before: self.evolution.get(deck, own_plays(deck, before))
        self.seat = seat
        self.clock = self.EA.DecisionClock(seed)
        self.next = self.clock.next_tick(tick - 1)
        print(f"[SF-Net] deck in the model's names: {', '.join(d['name'] for d in self.deck)}", flush=True)

    def _read_evolutions(self, obs: Any) -> None:
        """The game's own evolution counter, so that joining late or a missed play cannot shift it."""
        me = next((p for p in obs.players if int(p.owner) == self.owner), None)
        for st in getattr(me, "evolution_runtime_states", ()) or ():
            slot, done = getattr(st, "deck_slot", None), getattr(st, "deployments_in_cycle", None)
            if slot is None or done is None or not 0 <= int(slot) < 8 or self.deck[int(slot)]["cycle"] is None:
                continue
            cycle = int(self.deck[int(slot)]["cycle"])
            self.evolution[int(slot)] = cycle if getattr(st, "ready", False) else min(int(done), cycle - 1)

    # ------------------------------------------------------------------ decision
    def decide(self, obs: Any, force_act: bool = False) -> Any:
        import torch
        from native_runner.contracts import ActionKind, ActionV1
        t0 = time.monotonic()
        tick = int(self.raw["tick"])
        wait = [ActionV1(owner=self.owner, kind=ActionKind.WAIT)]
        if tick <= self.tick:
            return self._answer(t0, wait, None, None, obs)
        objects = self._objects()
        started = self.seat is not None
        if not started:
            self._begin(objects, self._frame(obs, objects), tick)
        seen = self.seat.hist.first_seen
        fresh = [o for o in objects if _int(o["nativeObjectId"]) not in seen]
        hand = {_int(h.get("deckSlot"), -1) for h in self._player(self.owner).get("hand") or ()}
        self._read_evolutions(obs)
        self._commands(tick, objects)
        if len(hand) >= 3:                    # an empty or half-read hand says nothing about our plays
            self._own_landed(hand, tick)
        if started:                           # what stood there when we joined is not a play we saw
            self._enemy_plays(fresh, tick)
            self._link(fresh)
        frame = self.EA.client_raw(self._frame(obs, objects), tracker=False)
        self.seat.observe(tick, frame)
        self.tick = tick
        if self.next[0] > tick:
            return self._answer(t0, wait, None, None, obs)
        threat = self.EA.WS.threat(frame, self.owner, self.T.card_cast)
        with torch.inference_mode():
            d = self.seat.query(tick, threat, self.next[1])
        self.next = self.clock.next_tick(tick)
        del self.seat.rows[:-1]               # the author keeps every row for his tests; one is enough here
        return self._answer(t0, *self._act(d, tick, obs, wait), d, obs)

    def _act(self, d: dict, tick: int, obs: Any, wait: list) -> tuple[list, int | None]:
        from native_runner.contracts import ActionKind, ActionV1, TargetKind
        EA, mask = self.EA, obs.action_mask
        base = {"owner": self.owner, "source_index": self.count[self.owner], "tap": tick, "D": tick + LANDING}
        if d["family"] == EA.FAMILY_PLAY and d.get("deck_index", -1) >= 0:
            slot, allowed = int(d["slot"]), tuple(getattr(mask, "hand_slots", ()) or ())
            if slot < len(allowed) and not allowed[slot]:
                self.notes["slot_blocked_by_light"] += 1
                return wait, None
            x, y = int(d["x"]), int(d["y"])
            rec = dict(base, kind="play", deck_index=int(d["deck_index"]), x=x, y=y,
                       gid=self.deck[int(d["deck_index"])]["gid"])
            action = ActionV1(owner=self.owner, kind=ActionKind.PLAY_CARD, hand_slot=slot, target_kind=TargetKind.GRID,
                              target_grid=(min(17, max(0, x // 1000)), min(31, max(0, y // 1000))))
        elif d["family"] == EA.FAMILY_ABILITY and d.get("cgid", -1) >= 0:
            sources = list(getattr(mask, "ability_sources", ()) or ())
            if int(d["cgid"]) not in sources:
                return wait, None
            slot = None
            rec = dict(base, kind="ability", cgid=int(d["cgid"]), x=0, y=0)
            action = ActionV1(owner=self.owner, kind=ActionKind.ACTIVATE_ABILITY, source_entity=int(d["cgid"]),
                              metadata={"ability_slot": sources.index(int(d["cgid"])) + 1})
        else:
            return wait, None
        self.count[self.owner] += 1
        self.seat.on_own_scheduled(rec)
        self.own.append(rec)
        return [action], slot

    def _answer(self, t0: float, actions: list, chosen: int | None, d: dict | None, obs: Any) -> Any:
        viz = None
        if d is not None:
            probs = [float(p) for p in d.get("probs") or (1.0, 0.0, 0.0)]
            allowed = tuple(getattr(obs.action_mask, "hand_slots", ()) or ())
            slots = []
            for h in sorted(self._player(self.owner).get("hand") or (), key=lambda h: _int(h.get("handIndex"))):
                k = _int(h.get("handIndex"))
                slots.append({"slot": k, "card": self.card_name(h.get("cardId")) or f"Slot {k + 1}",
                              "prob": probs[1] if k == chosen else 0.0,
                              "playable": bool(allowed[k]) if k < len(allowed) else False})
            viz = {"act_prob": probs[1] + probs[2], "ability_prob": probs[2], "chosen_slot": chosen, "slots": slots}
        return SimpleNamespace(inference_ms=(time.monotonic() - t0) * 1000.0,
                               decoded=SimpleNamespace(actions=actions), viz=viz)
