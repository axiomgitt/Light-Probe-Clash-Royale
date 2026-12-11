"""SF-Net adapter on a small scripted battle (no game needed). Run: python agent/test_sfnet_adapter.py"""
import copy
import statistics
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "agent")]
import sfnet_adapter as A

MODEL = ROOT / "modele" / "sfnet-standard-free.pt"
# Knight (evolution slot), Archers, Fireball, Zap, Giant, Musketeer (hero slot), Mini PEKKA, Cannon
DECK = [26000000, 26000001, 28000000, 28000008, 26000003, 26000014, 26000018, 27000000]
COST = [3, 3, 4, 2, 5, 4, 4, 3]
PARAM = [1, 0, 0, 0, 0, 2, 0, 0]
UNIT = {26000000: "Knight", 26000001: "Archer", 26000003: "Giant", 26000014: "Musketeer", 26000018: "MiniPekka"}


class Game:
    """Just enough of a battle: elixir, hands, taps that land 20 ticks later, units walking forward."""

    def __init__(self, owner):
        self.owner, self.tick, self.elixir = owner, 60, 60000
        self.hand, self.cycle, self.taps, self.uid = [0, 1, 2, 3], [4, 5, 6, 7], [], 5_000_010
        self.objects = []
        for k, (x, y) in enumerate(A.TOWER_XY):
            king = k in (0, 3)
            self.objects.append({"nativeObjectId": 5_000_001 + k, "owner": k // 3, "cardId": -1, "x": x, "y": y,
                                 "targetX": x, "targetY": y, "hp": 4800 if king else 3000, "maxHp": 4800 if king else 3000,
                                 "dataGlobalId": 35000016 if king else 34000022, "name": "KingTowerMiddle" if king else "TowerPrincess"})

    def spawn(self, side, card, x, y, name=None):
        self.uid += 1
        self.objects.append({"nativeObjectId": self.uid, "owner": side, "cardId": card, "x": x, "y": y, "targetX": x,
                             "targetY": y, "hp": 1500, "maxHp": 1500, "name": name or UNIT.get(card, "Knight"),
                             "dataGlobalId": 1, "deployRemainingMs": 1000})
        return self.uid

    def step(self):
        self.tick += 1
        self.elixir = min(100000, self.elixir + 179)
        for o in self.objects:
            if o["cardId"] > 0:
                o["targetX"], o["targetY"] = o["x"], o["y"]
                o["deployRemainingMs"] = max(0, o["deployRemainingMs"] - 50)
                if not o["deployRemainingMs"] and 4000 < o["y"] < 28000:
                    o["y"] += 50 if o["owner"] == 0 else -50
        for due, slot, x, y in [t for t in self.taps if t[0] == self.tick]:
            deck = self.hand[slot]
            self.elixir -= COST[deck] * 10000
            assert self.elixir >= 0, "the model played a card it could not pay"
            self.hand[slot] = self.cycle.pop(0)
            self.cycle.append(deck)
            if DECK[deck] in UNIT:
                self.spawn(self.owner, DECK[deck], x, y)
        self.taps = [t for t in self.taps if t[0] > self.tick]

    def frame(self):
        item = lambda d: {"deckSlot": d, "cardId": DECK[d], "commandCardId": DECK[d], "cost": COST[d],
                          "cardParameter": COST[d] << 28 | (d + 1) << 22 | PARAM[d]}
        me = {"owner": self.owner, "elixirRaw": self.elixir, "elixir": self.elixir / 10000,
              "hand": [dict(item(d), handIndex=i) for i, d in enumerate(self.hand)],
              "cycle": [item(d) for d in self.cycle], "deck": [item(d) for d in range(8)]}
        foe = {"owner": 1 - self.owner, "elixirRaw": 12345, "elixir": 1.2345, "hand": [], "deck": [], "cycle": []}
        return copy.deepcopy({"tick": self.tick, "players": [me, foe], "objects": self.objects})

    def obs(self):
        return NS(tick=self.tick, players=[NS(owner=self.owner), NS(owner=1 - self.owner)], entities=[],
                  action_mask=NS(hand_slots=(True,) * 4, ability_sources=()))


@unittest.skipUnless(MODEL.is_file() and A.HOME.is_dir(), "local SF-Net files are not here")
class SfNet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        assert A.is_sfnet_checkpoint(MODEL)
        cls.loaded = A.load_sfnet(MODEL)

    def play(self, owner, ticks=1500, lands=True, seed=3):
        g, s = Game(owner), A.SfNetSession(self.loaded, owner, seed=seed)
        s.start_episode(None)
        plays, ms, log = [], [], []
        foe_y = 26000 if owner == 0 else 6000
        for _ in range(ticks):
            g.step()
            if g.tick in (400, 800, 1200):
                g.spawn(1 - owner, 26000003 if g.tick == 800 else 26000000, 3500, foe_y,
                        "Knight_EV1" if g.tick == 1200 else None)
            if g.tick % 2:
                continue
            s.raw = g.frame()
            r = s.decide(g.obs())
            if r.viz:
                ms.append(r.inference_ms)
            log.append((g.tick, s.seat.hist.opp_elixir_public))
            for a in r.decoded.actions:
                if getattr(a, "hand_slot", None) is not None:
                    x, y = a.target_grid[0] * 1000 + 500, a.target_grid[1] * 1000 + 500
                    plays.append((g.tick, DECK[g.hand[a.hand_slot]], x, y))
                    if lands:
                        g.taps.append((g.tick + 20, a.hand_slot, x, y))
        return g, s, plays, ms, log

    def test_both_sides(self):
        for owner in (0, 1):
            g, s, plays, ms, log = self.play(owner)
            print(f"\nside {owner}: {len(plays)} plays {[(t, c, x // 1000, y // 1000) for t, c, x, y in plays]}\n"
                  f"  decisions {len(ms)}, median {statistics.median(ms):.0f} ms, max {max(ms):.0f} ms, notes {dict(s.notes)}, "
                  f"model checks {dict(s.seat.counts)}, unknown {dict(s.unknown)}")
            self.assertGreater(len(plays), 3)
            self.assertFalse(s.unknown)
            self.assertEqual(s.accepted[1 - owner], 3)                     # the three enemy cards
            self.assertEqual(s.accepted[owner] + len(s.own), len(plays))
            self.assertNotIn("refused_taps", s.notes)
            troops = [y for _, c, x, y in plays if c in UNIT]
            self.assertTrue(all((y < 16000) == (owner == 0) for y in troops), troops)   # own half
            # the model's own count of the enemy elixir drops when a card is seen
            before, after = (next(e for t, e in log if t >= k) for k in (398, 404))
            self.assertLess(after, before - 25000)

    def test_enemy_card_on_its_way(self):
        g, s = Game(0), A.SfNetSession(self.loaded, 0, seed=3)
        s.start_episode(None)
        command = {"kind": "play", "owner": 1, "tapTick": 400, "cardId": 26000000, "deckCardId": 0, "deckSlot": 2,
                   "cardParameter": 3 << 28 | 3 << 22, "x": 3500, "y": 26000, "playNumber": 7}
        while g.tick < 440:
            g.step()
            if g.tick == 421:
                g.spawn(1, 26000000, 3500, 26000)
            if g.tick % 2:
                continue
            s.raw = dict(g.frame(), commands=[command] if 410 <= g.tick <= 420 else [], abilityTimers=[])
            for o in s.raw["objects"]:
                enemy = o.get("cardId") == 26000000 and o["owner"] == 1
                o.update(secondaryIndex=6 if enemy else -1, landTick=420 if enemy else 0, stateRaw=6, levelRaw=10,
                         headingX=0, headingY=-256, z=5, previousZ=4)
            s.decide(g.obs())
            if g.tick == 414:
                self.assertEqual([(c["tap"], c["card_gid"]) for c in s.seat.hist.opp_commands], [(400, 26000000)])
                self.assertEqual(s.seat.hist.accepted_plays[1], [])          # known, but not on the board
        self.assertEqual([e.D for e in s.seat.hist.accepted_plays[1]], [420])   # once, not again when the unit appears
        self.assertEqual(s.play_map[1, 6], 0)
        unit = next(o for o in s._objects() if o["owner"] == 1 and o.get("cardId") == 26000000)
        e = s._entity(unit, {})
        self.assertEqual((e["state"], e["level"], e["heading"], e["z"], e["pz"], e["play_index"]),
                         (6, 11, [0, -256], 5, 4, 0))

    def test_units_newer_than_the_model(self):
        s = A.SfNetSession(self.loaded, 0, seed=1)
        known = self.loaded.tables.objects.ids
        for new, like in A.STAND_INS.items():
            self.assertIn(like, known)
            self.assertNotIn(new, known)
            self.assertEqual(s._name({"name": new}), like)
        self.assertEqual(s._name({"name": "Golem_EV1"}), "Golem")
        self.assertEqual(s._name({"name": "Knight_EV1"}), "Knight_EV1")     # known: left as it is
        self.assertFalse(s.unknown)
        self.assertEqual(s._name({"name": "BrandNewThing"}), "BrandNewThing")
        self.assertEqual(s.unknown["BrandNewThing"], 1)

    def test_enemy_ability_blocked_by_its_tags(self):
        s = A.SfNetSession(self.loaded, 0, seed=1)
        queen = {"nativeObjectId": 5_000_050, "owner": 1, "cardId": 26000072, "name": "ArcherQueen_EV1", "x": 9000,
                 "y": 20000, "hp": 1000, "maxHp": 1000, "tags": 1 << 25}
        timer = {"owner": 1, "objectIds": [5_000_050], "remainingCooldownMs": 0, "remainingCharges": 1}
        s.raw = {"tick": 100, "players": [], "objects": [queen], "abilityTimers": [timer]}
        row = s._player_row(1, set(), [queen])
        self.assertEqual(len(row["ab_slots"]), 1)
        self.assertTrue(s._entity(queen, {})["uflags"] & row["ab_block_mask"])
        self.assertFalse(s._entity(dict(queen, tags=1 << 23), {})["uflags"] & row["ab_block_mask"])    # only hit
        s.raw["abilityTimers"] = []
        self.assertEqual(s._player_row(1, set(), [queen])["ab_slots"], [])

    def test_enemy_elixir_source(self):
        g, s = Game(0), A.SfNetSession(self.loaded, 0, seed=1)
        s.raw = g.frame()
        self.assertEqual(s._player_row(1, set(), [])["elixir_fixed"], 12345)
        A.SEE_ENEMY = False
        try:
            self.assertEqual(s._player_row(1, set(), [])["elixir_fixed"], 60000)
        finally:
            A.SEE_ENEMY = True

    def test_refused_taps(self):
        _, s, plays, _, _ = self.play(0, ticks=500, lands=False)
        self.assertGreater(s.notes["refused_taps"], 0)
        self.assertEqual(s.accepted[0], 0)

    def test_joining_late_without_a_tower(self):
        g, s = Game(1), A.SfNetSession(self.loaded, 1, seed=1)
        g.tick = 2000
        del g.objects[1]
        s.start_episode(None)
        for _ in range(40):
            g.step()
            s.raw = g.frame()
            s.decide(g.obs())
        self.assertEqual(s.seat.ctx.tower_uid[1], 5_999_991)
        self.assertEqual(s.accepted, {0: 0, 1: 0})


if __name__ == "__main__":
    unittest.main()
