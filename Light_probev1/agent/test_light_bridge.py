"""Tests unitaires pour agent/light_bridge.py (blocs 1, 2, 3, 5, 6, 7, 13)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import light_bridge as sb


def _sample_raw(tick: int = 100, elixir: float = 7.0, hand0_cid: int = 26000001, extra_objects: list | None = None) -> dict:
    objs = [
        {"nativeObjectId": 1, "owner": 0, "kind": "tower-king", "cardId": 5000000, "dataGlobalId": 5000000,
         "x": 9000, "y": 3000, "hp": 4000, "maxHp": 4000},
        {"nativeObjectId": 2, "owner": 0, "kind": "tower-princess", "cardId": 5000001, "dataGlobalId": 5000001,
         "x": 3500, "y": 6500, "hp": 2500, "maxHp": 2500},
        {"nativeObjectId": 3, "owner": 0, "kind": "tower-princess", "cardId": 5000001, "dataGlobalId": 5000001,
         "x": 14500, "y": 6500, "hp": 2500, "maxHp": 2500},
        {"nativeObjectId": 4, "owner": 1, "kind": "tower-king", "cardId": 5000000, "dataGlobalId": 5000000,
         "x": 9000, "y": 29000, "hp": 4000, "maxHp": 4000},
        {"nativeObjectId": 5, "owner": 1, "kind": "tower-princess", "cardId": 5000001, "dataGlobalId": 5000001,
         "x": 3500, "y": 25500, "hp": 2500, "maxHp": 2500},
        {"nativeObjectId": 6, "owner": 1, "kind": "tower-princess", "cardId": 5000001, "dataGlobalId": 5000001,
         "x": 14500, "y": 25500, "hp": 2500, "maxHp": 2500},
        {"nativeObjectId": 100, "owner": 0, "kind": "troop", "cardId": 26000001, "dataGlobalId": 34000001,
         "x": 5000, "y": 10000, "hp": 300, "maxHp": 300, "shield": 0},
        {"nativeObjectId": 101, "owner": 1, "kind": "troop", "cardId": 26000014, "dataGlobalId": 34000014,
         "x": 12000, "y": 20000, "hp": 700, "maxHp": 700, "shield": 0},
    ]
    if extra_objects:
        objs.extend(extra_objects)
    return {
        "ok": True,
        "tick": tick,
        "ended": False,
        "winner": None,
        "crownsRaw": [0, 0],
        "objects": objs,
        "players": [
            {
                "owner": 0,
                "elixir": elixir,
                "hand": [
                    {"handIndex": 0, "cardId": hand0_cid, "cost": 3},
                    {"handIndex": 1, "cardId": 26000000, "cost": 3},
                    {"handIndex": 2, "cardId": 28000000, "cost": 4},
                    {"handIndex": 3, "cardId": 28000008, "cost": 2},
                ],
                "nextCard": {"cardId": 26000014},
                "deck": [{"cardId": c} for c in (26000001, 26000000, 28000000, 28000008, 26000014, 26000021, 27000000, 26000002)],
                "cycle": [{"cardId": c} for c in (26000014, 26000021, 27000000, 26000002)],
            },
            {
                "owner": 1,
                "elixir": 0.0,
                "hand": [],
                "deck": [],
                "cycle": [],
            },
        ],
    }


class FakeProbe:
    def __init__(self, responses: list[dict]) -> None:
        self._responses = list(responses)
        self.calls = 0

    def observe(self) -> dict:
        idx = min(self.calls, len(self._responses) - 1)
        self.calls += 1
        return self._responses[idx]


class FakeTouch:
    def __init__(self, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.plays: list[tuple] = []
        self.taps: list[tuple] = []
        self.swipes: list[tuple] = []
        self.last_play = 0.0
        self.log: list[dict] = []

    def play(self, owner: int, hand_index: int, col: int, row: int, *, use_swipe: bool = False) -> dict:
        self.plays.append((owner, hand_index, col, row))
        rec = {"hand_index": hand_index, "cell": (col, row), "dry_run": self.dry_run, "mode": ("swipe" if use_swipe else "tap")}
        self.log.append(rec)
        return rec

    def tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))

    def raw_tap(self, x: int, y: int) -> None:
        self.taps.append((x, y))

    def swipe(self, x0: int, y0: int, x1: int, y1: int, duration_ms: int = 220) -> None:
        self.swipes.append((x0, y0, x1, y1, duration_ms))


class TestLightBridge(unittest.TestCase):
    def test_geometry_profiles(self) -> None:
        g900 = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, "900x2000")
        self.assertEqual((g900.arena_top, g900.arena_bottom, g900.hand_y), (226, 1490, 1825))
        g1080 = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, "1080x2400")
        self.assertEqual((g1080.width, g1080.arena_top), (1080, 271))
        self.assertEqual(g900.card_point(0), (280, 1825))
        # Prouve par capture + observe : Camp 0 -> (0, 0) = bas-droite ; Camp 1 -> (0, 31) = bas-gauche
        self.assertGreater(g900.arena_point(0, 0, owner=0)[0], g900.width // 2)
        self.assertGreater(g900.arena_point(0, 0, owner=0)[1], g900.height // 2)
        self.assertLess(g900.arena_point(0, 31, owner=1)[0], g900.width // 2)
        self.assertGreater(g900.arena_point(0, 31, owner=1)[1], g900.height // 2)

    def test_native_data_global_id_troops_and_strict_tensorizer(self) -> None:
        from native_runner.contracts import EpisodeConfigV1
        from native_runner.training.v4.factory import build_episode_tensorizer_v4, production_semantic_bundle

        raw = _sample_raw()
        bundle = production_semantic_bundle()
        pt = sb.PendingActionTracker()
        et = sb.EventTracker()
        ot = sb.OpponentDeckTracker(1)
        obs = sb.build_observation(raw, 0, bundle, sb.RULESET_ID,
                                   pending_tracker=pt, event_tracker=et, opponent_tracker=ot)
        self.assertEqual(len(obs.entities), 2)
        self.assertTrue(all(e.native_data_global_id is not None and e.native_data_global_id > 0 for e in obs.entities))
        self.assertIn(26000014, ot.observed)

        deck0 = (26000001, 26000000, 28000000, 28000008, 26000014, 26000021, 27000000, 26000002)
        ep = EpisodeConfigV1(ruleset_id=sb.RULESET_ID, deck0=deck0, deck1=ot.deck, seed=0,
                             decision_hz=4.0, event_driven_decisions=False,
                             tags={"deck0_form_availability": (0,) * 8, "deck1_form_availability": (0,) * 8})
        tz = build_episode_tensorizer_v4(ep, actor_owner=0)
        tz.reject_unknown_public_semantics = True
        tz.start_episode(obs, initial_elixir={0: 7.0, 1: 0.0})
        tensors = tz.tensorize(obs)
        self.assertIsNotNone(tensors)

    def test_confirm_play_success_retry_and_cooldown(self) -> None:
        raw_before = _sample_raw(tick=100, elixir=7.0, hand0_cid=26000001)
        raw_confirmed = _sample_raw(tick=102, elixir=4.0, hand0_cid=26000014)
        # 1) Confirmed on first try
        pt = sb.PendingActionTracker(block_duration_s=1.0)
        touch = FakeTouch()
        rec, _ = sb.execute_and_confirm_play(
            probe=FakeProbe([raw_confirmed]), touch=touch, pending_tracker=pt,
            raw_before=raw_before, owner=0, hand_slot=0, col=5, row=10,
            confirm_window_ms=30, poll_step_ms=5,
        )
        self.assertTrue(rec["confirmed"])
        self.assertFalse(rec["retried"])
        self.assertEqual(len(touch.plays), 1)
        self.assertEqual(len(pt.pending), 0)

        # 2) Fails twice -> retries once, then blocks slot and cell for 1 s
        pt2 = sb.PendingActionTracker(block_duration_s=1.0)
        touch2 = FakeTouch()
        rec2, _ = sb.execute_and_confirm_play(
            probe=FakeProbe([raw_before]), touch=touch2, pending_tracker=pt2,
            raw_before=raw_before, owner=0, hand_slot=0, col=5, row=10,
            confirm_window_ms=15, poll_step_ms=5,
        )
        self.assertFalse(rec2["confirmed"])
        self.assertTrue(rec2["retried"])
        self.assertEqual(len(touch2.plays), 2)
        self.assertTrue(pt2.is_slot_blocked(0))
        self.assertTrue(pt2.is_cell_blocked(5, 10))

    def test_event_tracker_and_pending_effective_elixir(self) -> None:
        et = sb.EventTracker()
        r1 = _sample_raw(tick=100, elixir=7.0, hand0_cid=26000001)
        r2 = _sample_raw(tick=105, elixir=4.0, hand0_cid=26000014, extra_objects=[
            {"nativeObjectId": 200, "owner": 0, "kind": "troop", "cardId": 26000001, "dataGlobalId": 5000004,
             "x": 6000, "y": 11000, "hp": 300, "maxHp": 300}
        ])
        self.assertEqual(et.update(r1), ())
        evs = et.update(r2)
        ev_types = {e.event_type for e in evs}
        self.assertIn("spawn", ev_types)

        pt = sb.PendingActionTracker()
        pt.register(owner=0, hand_slot=2, card_id=28000000, cost=4.0, col=9, row=20,
                    tick=105, pre_elixir=4.0, pre_object_ids=frozenset({100, 200}), now=10.0)
        self.assertEqual(pt.reserved_elixir, 4.0)
        self.assertFalse(pt.decision_ready)
        self.assertEqual(len(pt.to_contracts()), 1)

    def test_automator_gem_guard(self) -> None:
        g = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, "900x2000")
        t = FakeTouch()
        auto = sb.MatchAutomator(t, g, max_gem_restarts=0)
        self.assertTrue(auto.start_next_match(last_won=False))
        self.assertTrue(auto.start_next_match(last_won=False))
        # 3e defaite consecutive -> bloque car max_gem_restarts == 0
        self.assertFalse(auto.start_next_match(last_won=False))

    def test_rotating_jsonl_writer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "decisions.jsonl"
            with sb.RotatingJsonlWriter(p, max_bytes=1024, max_files=3) as w:
                for i in range(40):
                    w.write_record({"i": i, "pad": "x" * 50})
            self.assertTrue(p.exists())
            self.assertTrue((Path(tmp) / "decisions.1.jsonl").exists())

    def test_rich_derived_fields_and_damage_events(self) -> None:
        from native_runner.contracts import EpisodeConfigV1
        from native_runner.training.v4.factory import build_episode_tensorizer_v4, production_semantic_bundle

        bundle = production_semantic_bundle()
        et = sb.EventTracker()
        pt = sb.PendingActionTracker()
        ot = sb.OpponentDeckTracker(1)

        r1 = _sample_raw(tick=100, elixir=7.0)
        # Ajoute cardParameter=1 (Evo prete) sur slot 0, deployRemainingMs sur troupe 100, shield sur 101
        r1["players"][0]["hand"][0]["cardParameter"] = 1
        r1["objects"][6]["deploying"] = True
        r1["objects"][6]["deployRemainingMs"] = 850
        r1["objects"][6]["deployTimeMs"] = 1000
        r1["objects"][7]["shield"] = 200
        obs1 = sb.build_observation(r1, 0, bundle, sb.RULESET_ID,
                                    pending_tracker=pt, event_tracker=et, opponent_tracker=ot)

        # Verifie form_code, deployment_runtime, et king non active
        self.assertEqual(obs1.players[0].metadata["hand_runtime_by_slot"]["0"]["form_code"], 1)
        self.assertEqual(obs1.action_mask.placement_masks["0"]["form_code"], 1)
        e100 = next(e for e in obs1.entities if e.entity_id == 100)
        self.assertIsNotNone(e100.deployment_runtime)
        self.assertEqual(e100.deployment_runtime["phase"], "deploying")
        self.assertEqual(e100.deployment_runtime["remaining_native_ms"], 850)
        king0 = next(t for t in obs1.towers if t.owner == 0 and t.tower_kind == "king")
        self.assertNotIn("activated", king0.status)

        # Tick suivant : la tour du Roi subit des degats, troupe 100 subit des degats, bouclier 101 casse
        r2 = _sample_raw(tick=105, elixir=7.5)
        r2["players"][0]["hand"][0]["cardParameter"] = 1
        r2["objects"][0]["hp"] = 3800  # king 0 endommage -> activated + tower_damage
        r2["objects"][6]["hp"] = 200   # troupe 100 endommagee -> damage
        r2["objects"][6]["deploying"] = False
        r2["objects"][6]["deployRemainingMs"] = 0
        r2["objects"][7]["shield"] = 0  # bouclier 101 casse -> shield_break
        obs2 = sb.build_observation(r2, 0, bundle, sb.RULESET_ID,
                                    pending_tracker=pt, event_tracker=et, opponent_tracker=ot)

        king0_after = next(t for t in obs2.towers if t.owner == 0 and t.tower_kind == "king")
        self.assertIn("activated", king0_after.status)
        ev_types = {e.event_type for e in obs2.events}
        self.assertIn("tower_damage", ev_types)
        self.assertIn("damage", ev_types)
        self.assertIn("shield_break", ev_types)

        # Validation stricte du tensorizer V4 sur obs1 et obs2
        deck0 = (26000001, 26000000, 28000000, 28000008, 26000014, 26000021, 27000000, 26000002)
        ep = EpisodeConfigV1(ruleset_id=sb.RULESET_ID, deck0=deck0, deck1=ot.deck, seed=0,
                             decision_hz=4.0, event_driven_decisions=False,
                             tags={"deck0_form_availability": (1, 0, 0, 0, 0, 0, 0, 0),
                                   "deck1_form_availability": (0,) * 8})
        tz = build_episode_tensorizer_v4(ep, actor_owner=0)
        tz.reject_unknown_public_semantics = True
        tz.start_episode(obs1, initial_elixir={0: 7.0, 1: 0.0})
        self.assertIsNotNone(tz.tensorize(obs1))
        self.assertIsNotNone(tz.tensorize(obs2))

    def test_ability_point_tap_and_action_mask(self) -> None:
        from types import SimpleNamespace
        from unittest.mock import patch
        from native_runner.contracts import (
            AbilityRuntimeStateV1,
            SemanticEvidenceLevel,
            SemanticProvenanceV1,
        )
        from native_runner.training.v4.factory import production_semantic_bundle

        g900 = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, "900x2000")
        g1080 = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, "1080x2400")
        g720 = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, "720x1600")
        self.assertEqual(g900.ability_point(1), (807, 1610))
        self.assertEqual(g1080.ability_point(1), (968, 1932))
        self.assertEqual(g720.ability_point(1), (646, 1288))

        touch = sb.Touch("adb", "serial", g900, dry_run=True)
        rec = touch.activate_ability(source_entity=5000019)
        self.assertEqual(rec["ability"], (807, 1610))
        self.assertEqual(rec["source_entity"], 5000019)

        bundle = production_semantic_bundle()
        ab_ok = AbilityRuntimeStateV1(
            ability_id="ice_wizard_hero_ability",
            source_entity=5000019,
            phase="ready",
            elixir_cost=2.0,
            cooldown_ms=10000,
            remaining_cooldown_ms=0,
            charges=1,
            available=True,
        )
        fake_prt = SimpleNamespace(
            ability_runtime_states=(ab_ok,),
            evolution_runtime_states=(),
            provenance=lambda tick: SemanticProvenanceV1(
                field_evidence={
                    "ability_runtime_states": SemanticEvidenceLevel.NATIVE_DERIVED,
                    "evolution_runtime_states": SemanticEvidenceLevel.UNKNOWN,
                },
                source_fields={"ability_runtime_states": ("players[].abilityRuntime",)},
                observed_tick=tick,
            ),
        )
        fake_snap = SimpleNamespace(
            objects_by_key={},
            phase_runtime=None,
            players={0: object()},
        )
        with patch("native_runner.rich_telemetry_adapter.project_player_runtime", return_value=fake_prt), \
             patch("native_runner.rich_telemetry_adapter.load_default_effect_catalog", return_value=None):
            obs_ready = sb.build_observation(
                _sample_raw(tick=100, elixir=3.0), 0, bundle, sb.RULESET_ID, rich_snapshot=fake_snap
            )
            self.assertTrue(obs_ready.action_mask.kinds["activate_ability"])
            self.assertEqual(obs_ready.action_mask.ability_sources, (5000019,))

            obs_low = sb.build_observation(
                _sample_raw(tick=100, elixir=1.5), 0, bundle, sb.RULESET_ID, rich_snapshot=fake_snap
            )
            self.assertFalse(obs_low.action_mask.kinds["activate_ability"])
            self.assertEqual(obs_low.action_mask.ability_sources, ())

    def test_tap_rows_match_the_game(self) -> None:
        # Pixels toujours ranges par le jeu dans cette ligne (80 poses mesurees, camp 1, 900x2000).
        g = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, "900x2000")
        seen = {443: 5, 522: 8, 562: 9, 641: 11, 680: 12, 917: 18, 957: 19, 1075: 22, 1115: 23, 1233: 26, 1312: 28}
        height = (g.tap_bottom - g.tap_top) / 32
        for y, row in seen.items():
            self.assertAlmostEqual((y - g.tap_top) / height, row + 0.5, delta=0.56)
        for row in range(32):
            y = g.arena_point(8, row, owner=1)[1]
            self.assertEqual(int((y - g.tap_top) / height), row)
            self.assertEqual(g.arena_point(9, 31 - row, owner=0)[1], y)      # l'autre camp voit le terrain tourne
        self.assertEqual(g.arena_point(8, 31, owner=1)[1], 1431)
        for res, scale in (("1080x2400", 1.2), ("720x1600", 0.8)):
            other = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, res)
            for row in range(32):
                self.assertAlmostEqual(other.arena_point(8, row, 1)[1], g.arena_point(8, row, 1)[1] * scale, delta=1.5)
        old = sb.dataclasses.replace(g, tap_top=None, tap_bottom=None, tap_left=None, tap_right=None,
                                     bottom_margin=70.0)     # Null's : inchange
        self.assertEqual((old.arena_point(0, 17, 1)[0], old.arena_point(17, 17, 1)[0]), (63, 837))
        self.assertEqual(old.arena_point(8, 17, owner=1)[1], 917)
        self.assertEqual(old.arena_point(8, 31, owner=1)[1], 1420)

    def test_read_pacer(self) -> None:
        pacer, now, reads = sb.ReadPacer(0.10), 0.0, []
        for work in (0.0, 0.03, 0.06, 0.25, 0.01, 0.01):     # one slow step in the middle
            now += work
            now += pacer.wait_s(now)
            reads.append(round(now, 3))
            now += 0.015                                     # the read itself
        self.assertEqual(reads, [0.1, 0.2, 0.3, 0.565, 0.665, 0.765])

    def test_fast_tap_then_fallback(self) -> None:
        g900 = sb.Geometry.from_profile(sb.DEFAULT_GEOMETRY_PROFILES, "900x2000")
        touch = sb.Touch("adb", "serial", g900, dry_run=True)
        touch.dry_run, touch._touch_dev = False, ("/dev/input/event4", 1800, 4000)   # axes x2
        sent, shell = [], []
        touch._adb_shell = lambda *a: shell.append(" ".join(a))

        class Fast(sb.FastTap):
            def __init__(self, ok): self.ok, self._proc = ok, None
            def send(self, command): sent.append(command); return self.ok

        touch._fast = Fast(True)
        rec = touch.play(0, 0, 5, 5, use_swipe=False)
        (cx, cy), (ax, ay) = rec["card"], rec["arena"]
        self.assertEqual(sent, [f"placeh {2 * cx} {2 * cy} {2 * ax} {2 * ay} 8 16"])
        self.assertEqual((rec["mode"], shell), ("fast_tap", []))
        touch._fast = Fast(False)            # programme arrete : un seul repli, en "input tap"
        rec = touch.play(0, 0, 5, 5, use_swipe=False)
        self.assertEqual((rec["mode"], len(shell)), ("tap", 1))
        self.assertTrue(shell[0].startswith(f"input tap {cx} {cy} "))


if __name__ == "__main__":
    unittest.main()
