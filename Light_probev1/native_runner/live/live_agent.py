"""Chantiers 7.3 / 7.4 / 7.7 / 7.8 : l'IA joue un combat amical Null's EN DIRECT, par touchers dans l'emulateur.

Prerequis (a faire avec l'accord de l'utilisateur, jamais sur IA=CLASH) :
  1. instance MuMu dediee au mode en ligne, APK ``build/cr-ai-live.apk`` installe, compte Null's dedie a l'IA ;
  2. ``adb -s <serie> forward tcp:<port> tcp:26789`` (la sonde n'ecoute que 127.0.0.1 dans l'instance) ;
  3. le combat amical est lance A LA MAIN (l'IA ne navigue pas dans les menus).

Modes :
  --observe-only  l'IA regarde, decide, et ecrit ce qu'elle AURAIT touche (aucun toucher)   -> etape 7.7
  (par defaut)    l'IA touche vraiment l'ecran (carte puis case)                              -> etape 7.8
A la fin du combat le programme s'arrete sans rien toucher (toucher « OK » plante le client 16.635.1).
"""

from __future__ import annotations

import hashlib
import argparse
from dataclasses import asdict
import json
from pathlib import Path
import time

import torch

from ..contracts import ActionKind, ActionV1
from ..match_factory import MatchConfig
from ..rich_telemetry_adapter import RuntimeEffectCatalog
from ..training.v4.expert import FIRST_POLICY_DECISION_TICK, POLICY_DECISION_TICKS
from ..training.v4.factory import production_semantic_bundle
from ..training.v4.offline_agent import _rendered_action
from ..training.v4.opening import opening_force_due
from ..training.v4.policy_session import build_policy_session_v4, load_policy_v4
from .live_env import LiveBattleEnvV1, LiveNativeClashEnv, live_match_config
from .touch import AdbTouch, ScreenGeometry

TAG_CHARS = "0289PYLQGRJCUV"


def player_tag(account_id: int) -> str:
    """Tag Clash Royale (#...) d'un identifiant de compte (haut 32 bits, bas 32 bits)."""
    high, low = (account_id >> 32) & 0xFFFFFFFF, account_id & 0xFFFFFFFF
    value, out = (low << 8) + high, ""
    while value:
        value, digit = divmod(value, len(TAG_CHARS))
        out = TAG_CHARS[digit] + out
    return "#" + (out or "0")


def choose_owner(observation: dict, owner_arg: str, account_tag: str | None) -> int:
    tags = {int(p["owner"]): player_tag(int(p["accountId"])) for p in observation["players"]}
    print("joueurs vus par la sonde :", json.dumps(tags), flush=True)
    if owner_arg in ("0", "1"):
        return int(owner_arg)
    if not account_tag:
        raise SystemExit("--owner auto demande --account-tag (le tag du compte Null's de l'IA)")
    wanted = account_tag.upper().replace("O", "0")
    matches = [owner for owner, tag in tags.items() if tag == (wanted if wanted.startswith("#") else "#" + wanted)]
    if len(matches) != 1:
        raise SystemExit(f"tag {account_tag} introuvable parmi {tags} : preciser --owner 0 ou 1")
    return matches[0]


def parse_args(argv=None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--checkpoint", default=r"C:\analyse_sonde\modeles\General-nr16635-step460.pt")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=26790)
    parser.add_argument("--adb", default=str(Path(__file__).resolve().parents[2] / "outils" / "adb" / "adb.exe"))
    parser.add_argument("--serial", required=True, help="serie adb de l'instance EN LIGNE (jamais IA=CLASH)")
    parser.add_argument("--screen", default="900x1600")
    parser.add_argument("--owner", default="auto", choices=("auto", "0", "1"))
    parser.add_argument("--account-tag")
    parser.add_argument("--observe-only", action="store_true")
    parser.add_argument("--mirror-x", action="store_true", help="si 7.6 montre gauche/droite inverses")
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "cpu")
    parser.add_argument("--deterministic", action="store_true")
    parser.add_argument("--artifact-dir", type=Path, required=True)
    parser.add_argument("--live-probe", type=Path, default=Path(r"C:\analyse_sonde\build\live_net\libcrprobe.so"),
                        help="fichier de la sonde injectee : son SHA-256 doit etre celui que la sonde annonce")
    parser.add_argument("--forced-opening-after-seconds", type=float, default=0.0,
                        help="TESTS HORS LIGNE seulement : pose forcee si l'IA n'a rien joue (0 = jamais)")
    return parser.parse_args(argv)


def run(args: argparse.Namespace, native: LiveNativeClashEnv | None = None) -> dict:
    if native is None and args.serial.strip() == "127.0.0.1:16384":
        raise SystemExit("127.0.0.1:16384 est IA=CLASH (hors ligne) : le mode en ligne exige l'instance dediee")
    width, height = (int(v) for v in args.screen.lower().split("x"))
    geometry = ScreenGeometry(width=width, height=height, mirror_x=args.mirror_x)
    touch = AdbTouch(args.adb, args.serial, dry_run=args.observe_only)
    out = args.artifact_dir
    out.mkdir(parents=True, exist_ok=True)

    def toucher(owner: int, hand_index: int, x: int, y: int) -> float:
        return touch.play(geometry.card_point(hand_index), geometry.arena_point(x, y, owner))

    if native is None:
        native = LiveNativeClashEnv(args.host, args.port, timeout=30.0, toucher=toucher)
    elif native.toucher is None:
        native.toucher = toucher
    loaded = load_policy_v4(args.checkpoint, device=args.device)
    bundle = production_semantic_bundle()
    print("en attente d'un combat (lance le combat amical a la main)...", flush=True)
    status = native.wait_for_battle()
    first = native.observe()
    first_rich = native.observe_rich()  # formes Evo (players[].evolutionRuntime), absentes de l'observation simple
    (out / "premiere_observation.json").write_text(json.dumps({"status": status, "observation": first,
                                                               "evolution": [p.get("evolutionRuntime") for p in
                                                                             first_rich.get("players") or ()]}),
                                                   "utf-8")
    owner = choose_owner(first, args.owner, args.account_tag)

    env = LiveBattleEnvV1(native=native, card_catalog=bundle.native_card_catalog,
                      semantic_subset_contract=bundle.semantic_subset_contract,
                      effect_catalog=RuntimeEffectCatalog.from_catalog(bundle.native_effect_catalog))
    env.live_probe_sha256 = hashlib.sha256(args.live_probe.read_bytes()).hexdigest()
    match = live_match_config(first, end_tick=env.max_battle_ticks, template=MatchConfig(), rich=first_rich)
    print(f"formes lues : {match.deck0_form_availability} / {match.deck1_form_availability}", flush=True)
    observations, _ = env.reset(match_config=match, options={
        "render_mode": "native-render", "allow_initial_remaining_runtime_rejections": True,
        "decision_ticks": POLICY_DECISION_TICKS, "event_driven_decisions": False})
    session = build_policy_session_v4(env, loaded.model, actor_owner=owner, device=args.device,
                                      sample=not args.deterministic)
    initial = {o: next(p.elixir_exact for p in ob.players if p.owner == o) for o, ob in observations.items()}
    session.start_episode(observations[owner], initial_elixir=initial)
    identity = {"mode": "live-observe-only" if args.observe_only else "live-touch", "owner": owner,
                "checkpoint_sha256": loaded.checkpoint_sha256, "match": asdict(match), "serial": args.serial,
                "geometry": asdict(geometry), "start_tick": observations[owner].tick,
                "joined_remaining_rejections": env.joined_remaining_rejections}
    (out / "identity.json").write_text(json.dumps(identity, indent=2, default=list), "utf-8")
    print(f"IA = camp {owner} ; decks lus : {match.deck0} / {match.deck1}", flush=True)

    terminated = truncated = False
    decisions = plays = 0
    with (out / "decisions.jsonl").open("w", encoding="utf-8", buffering=1) as log:
        while not terminated and not truncated:
            observation = observations[owner]
            commands = {o: (ActionV1.wait(o, ticks=POLICY_DECISION_TICKS),) for o in (0, 1)}
            record = {"tick": observation.tick, "t": time.time()}
            if observation.tick >= FIRST_POLICY_DECISION_TICK:
                force = args.forced_opening_after_seconds > 0 and opening_force_due(
                    tick=observation.tick, actions_so_far=plays, after_seconds=args.forced_opening_after_seconds)
                decision = session.decide(observation, force_act=force)
                chosen = tuple(_rendered_action(a) for a in decision.decoded.actions)
                commands[owner] = chosen or commands[owner]
                decisions += 1
                plays += sum(a.kind == ActionKind.PLAY_CARD for a in chosen)
                record.update(inference_ms=decision.inference_ms, actions=[a.to_dict() for a in chosen])
            else:
                session.tensorizer.tensorize(observation, validate=False)
            touched_before = len(touch.log)
            observations, _, terms, truncs, _ = env.step(commands, record_trace=False)
            record["touches"] = touch.log[touched_before:]
            record["events"] = [e.event_type for e in observations[owner].events
                                if e.event_type.startswith("action_") and e.owner == owner]
            # Diagnostic (journal seulement) : poses executees des deux camps, avec la position reelle dans le
            # jeu (coordonnees monde), pour comparer avec la case visee et mesurer le temps de reaction.
            record["poses_vues"] = [
                {"tick": e.tick, "type": e.event_type, "owner": e.owner, "card_id": e.card_id,
                 "position": e.position, "entity_id": e.entity_id,
                 "data": {k: e.data[k] for k in ("kind", "card_id", "target_grid", "position", "requested_tick",
                                                 "observed_execution_tick", "source") if k in e.data}}
                for e in observations[owner].events
                if e.event_type == "action_executed" or "card_play" in e.event_type]
            log.write(json.dumps(record, default=list) + "\n")
            terminated, truncated = bool(terms["__all__"]), bool(truncs["__all__"])
    session.end_episode()
    result = {"terminated": terminated, "truncated": truncated, "decisions": decisions, "plays": plays,
              "final_tick": observations[owner].tick, "live_status": native.live_status()}
    (out / "result.json").write_text(json.dumps(result, indent=2), "utf-8")
    print(json.dumps(result), flush=True)
    print("combat termine : tu peux toucher « OK » dans le jeu (ca ne plante pas), puis relancer 2_IA_JOUE.cmd pour le combat suivant.", flush=True)
    return result


def main(argv=None) -> int:
    run(parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
