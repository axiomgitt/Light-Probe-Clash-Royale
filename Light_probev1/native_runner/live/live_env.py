"""Chantier 7.3 : environnement « en direct » sur un vrai combat Null's (sonde en lecture seule).

- ``LiveNativeClashEnv`` : meme interface que NativeClashEnv, mais toute action qui modifierait le jeu (creer une
  partie, pause, vitesse, injection de commande) est REFUSEE ici, en plus du refus cote sonde.  Une pose de carte
  devient deux touchers (``touch.py``) : c'est le client lui-meme qui cree et envoie la commande, comme pour un humain.
- ``live_match_config`` : construit la configuration d'episode a partir de ce que la sonde lit dans la partie en
  cours (decks, formes Evo / Heros, troupes de tour) au lieu de la choisir.
"""

from __future__ import annotations

import time
from typing import Any, Callable, Mapping

from ..battle_env import BattleEnvError, BattleEnvV1
from ..contracts import RunnerAttestationV1
from ..contracts import COMPETITIVE_TOWER_TROOP_IDS
from ..cr_native_env import (
    LIVE_COMMAND_AGE_TICKS,
    AbilityAction,
    HandAction,
    NativeClashEnv,
    RunnerError,
    _decode_observed_hand_card,
    _observed_command_card_id,
)
from ..match_factory import PRINCESS_TOWER_TROOP_ID, MatchConfig

READ_ONLY_ERROR = "live mode is read-only: the AI only plays through screen touches"


class LiveNativeClashEnv(NativeClashEnv):
    """Lecture seule + poses par touchers.  ``toucher(owner, hand_index, x, y)`` renvoie la duree en ms."""

    # En ligne, le vrai client impose deja le delai touche -> execution : BattleEnvV1 ne doit pas ajouter le delai
    # simule de yes-delay (sinon les touchers partiraient 20 ticks trop tard).  Meme regle dans yes-delay.
    simulated_command_delay_ticks = 0

    def __init__(self, *args: Any, toucher: Callable[[int, int, int, int], float] | None = None,
                 network_margin_ticks: int = 20, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.toucher = toucher
        self.network_margin_ticks = network_margin_ticks
        self.public_card_play_events_from_combat_ring = True
        self.touch_log: list[dict[str, Any]] = []

    # --- lecture -----------------------------------------------------------------------------------------------
    def live_status(self) -> dict[str, Any]:
        result = self._request("live-status")
        if result.get("mode") != "live-observer" or result.get("readOnly") is not True:
            raise RunnerError("the connected probe is not the read-only live observer build")
        return result

    def wait_for_battle(self, timeout: float = 600.0, poll: float = 0.5) -> dict[str, Any]:
        """Attend un VRAI combat : gestionnaire capte ET observation lisible avec les camps 0 et 1 et leurs mains.

        En ligne (23/11/2026), le menu fait deja tourner un gestionnaire sans partie (« active object graph is not
        ready ») : « active » seul ne suffit pas.
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                status = self.live_status()
            except RunnerError:
                # Jeu en cours de relance (sonde pas encore reinjectee) : on attend sans s'arreter.
                time.sleep(poll)
                continue
            if status.get("active") and int(status.get("tick", -1)) >= 0:
                try:
                    observation = self.observe()
                except RunnerError:
                    observation = None
                if observation is not None and _is_battle_observation(observation):
                    return status
            time.sleep(poll)
        raise RunnerError("no live battle was captured before the timeout")

    def create_native_match(self, config: MatchConfig, **_: Any) -> dict[str, Any]:
        """Aucune creation : la partie existe deja (combat amical lance a la main).  Verifie seulement les decks."""
        self.wait_for_battle()
        observation = self.observe()
        observed = tuple(tuple(int(c["cardId"]) for c in p["deck"])
                         for p in sorted(observation["players"], key=lambda item: item["owner"]))
        if observed != (config.deck0, config.deck1):
            raise RunnerError(f"live decks changed: expected {(config.deck0, config.deck1)}, got {observed}")
        return observation

    # --- poses par touchers ------------------------------------------------------------------------------------
    def queue_hand_action_next_tick(self, action: HandAction) -> dict[str, Any]:
        return self._touch_hand_action(action)

    def queue_hand_action_at(self, action: HandAction, **_: Any) -> dict[str, Any]:
        return self._touch_hand_action(action)

    def _touch_hand_action(self, action: HandAction) -> dict[str, Any]:
        if self.toucher is None:
            raise RunnerError("observation-only run: no touch device configured")
        before = self.observe()
        tick = int(before["tick"])
        player = next(item for item in before["players"] if item["owner"] == action.owner)
        card = next((item for item in player["hand"] if item["handIndex"] == action.hand_index), None)
        if card is None:
            raise ValueError("selected native hand slot is not available")
        descriptor = _decode_observed_hand_card(card)
        elapsed_ms = self.toucher(action.owner, action.hand_index, action.x, action.y)
        # Le client fixe lui-meme t / t2 = t + 20 ; on ajoute la duree des touchers et une marge reseau.
        execute_tick = tick + LIVE_COMMAND_AGE_TICKS + 1 + round(elapsed_ms / 50.0) + self.network_margin_ticks
        self.touch_log.append({"tick": tick, "hand_index": action.hand_index, "card_id": int(card["cardId"]),
                               "world": (action.x, action.y), "touch_ms": round(elapsed_ms, 1)})
        return {
            "ok": True, "async": True, "sequence": len(self.touch_log), "owner": action.owner,
            "handIndex": action.hand_index, "cardId": int(card["cardId"]),
            "commandCardId": _observed_command_card_id(card), "cardParameter": descriptor.packed,
            "deckSlot": descriptor.deck_slot, "cost": descriptor.cost, "formCode": descriptor.form_code,
            "formName": descriptor.form_name, "queuedAtTick": tick, "executeTick": execute_tick,
            "terminalCanceled": False, "via": "screen-touch",
        }

    def queue_ability_action_at(self, action: AbilityAction, **_: Any) -> dict[str, Any]:
        # Bouton de capacite du champion : position a mesurer en 7.6.  En attendant, refus propre (meme message que
        # la sonde quand la source n'est plus prete), que BattleEnvV1 enregistre comme « action_rejected ».
        raise RunnerError("could not resolve one ready native champion ability source")

    # --- tout le reste est interdit ----------------------------------------------------------------------------
    def _refuse(self, *_: Any, **__: Any) -> dict[str, Any]:
        raise RunnerError(READ_ONLY_ERROR)

    create_match = step = advance_native_render = pause = resume = set_speed = set_rendering = _refuse
    inject_command = configure_replay = configure_native_render = transition = deploy = _refuse


def _is_battle_observation(observation: Mapping[str, Any]) -> bool:
    # Combat deja termine (ecran de fin, jeu non relance) : ce n'est pas le combat a jouer.
    if observation.get("ended"):
        return False
    players = observation.get("players") or ()
    owners = sorted(int(p.get("owner", -1)) for p in players)
    return owners == [0, 1] and all(p.get("hand") for p in players)


# Forme EQUIPEE dans le descripteur de carte du deck (cardParameter), mesure hors ligne le 23/11/2026
# (C:\analyse_sonde\scripts\bits_formes.py, 4 decks x 8 cartes, 32/32 coherents) :
#   Evo equipee  -> bits 0x80 et 0x80000 ; Heros equipe -> bit 0x100000 et code de forme 2 ; sinon aucun des deux.
# evolutionRuntime[].evolvable (observation riche) veut seulement dire « la carte POSSEDE une forme Evo » : ce n'est
# pas la forme equipee (l'ancienne lecture marquait Mousquetaire et Esprit de glace evolutifs a tort).
_DECK_EVOLUTION_EQUIPPED_BITS = 0x00080080
_DECK_HERO_EQUIPPED_BIT = 0x00100000


def _form_mask(player: Mapping[str, Any], rich_player: Mapping[str, Any] | None = None) -> tuple[int, ...]:
    runtime = (rich_player or {}).get("evolutionRuntime") or player.get("evolutionRuntime")
    has_evolution = None if runtime is None else {int(e["deckSlot"]) for e in runtime if e.get("evolvable")}
    masks = []
    for card in player["deck"]:
        param = int(card["cardParameter"])
        evo_bits = param & _DECK_EVOLUTION_EQUIPPED_BITS
        if evo_bits not in (0, _DECK_EVOLUTION_EQUIPPED_BITS):
            raise RunnerError(f"deck card {card['cardId']}: partial evolution bits {hex(param)}")
        mask = 1 if evo_bits else 0
        if mask and has_evolution is not None and int(card["deckSlot"]) not in has_evolution:
            raise RunnerError(f"deck card {card['cardId']}: evolution equipped but the card has no evolution form")
        hero_bit = bool(param & _DECK_HERO_EQUIPPED_BIT)
        hero_code = _decode_observed_hand_card(card).form_code == 2
        if hero_bit != hero_code:
            raise RunnerError(f"deck card {card['cardId']}: hero bit and form code disagree {hex(param)}")
        if hero_bit:
            mask |= 2
        masks.append(mask)
    return tuple(masks)


def _tower_troop(observation: Mapping[str, Any], owner: int) -> int:
    found = {int(o["cardId"]) for o in observation.get("objects", ())
             if o.get("owner") == owner and int(o.get("cardId", 0)) in COMPETITIVE_TOWER_TROOP_IDS}
    special = sorted(found - {PRINCESS_TOWER_TROOP_ID})
    if len(special) > 1:
        raise RunnerError(f"owner {owner}: several tower troops observed {special}")
    return special[0] if special else PRINCESS_TOWER_TROOP_ID


def live_match_config(observation: Mapping[str, Any], *, end_tick: int, template: MatchConfig,
                      rich: Mapping[str, Any] | None = None) -> MatchConfig:
    """Configuration d'episode = ce que la sonde lit dans le combat en cours (et non un choix du programme).

    ``rich`` = observation riche (observe-rich) : seule source des formes Evo (``players[].evolutionRuntime``).
    """
    players = sorted(observation["players"], key=lambda item: item["owner"])
    rich_players = {int(p["owner"]): p for p in ((rich or {}).get("players") or ())}
    if [p["owner"] for p in players] != [0, 1]:
        raise RunnerError("live battle does not expose exactly owners 0 and 1")
    decks = [tuple(int(c["cardId"]) for c in p["deck"]) for p in players]
    for owner, deck in enumerate(decks):
        if len(deck) != 8 or any(card <= 0 for card in deck):
            raise RunnerError(f"owner {owner} deck is not fully known in the live client: {deck}")
    return MatchConfig(
        deck0=decks[0], deck1=decks[1], seed=template.seed, game_mode=template.game_mode, arena=template.arena,
        location=template.location, level_cap=template.level_cap, minimum_card_level=template.minimum_card_level,
        deck0_form_availability=_form_mask(players[0], rich_players.get(0)),
        deck1_form_availability=_form_mask(players[1], rich_players.get(1)),
        tower_troop0_id=_tower_troop(observation, 0), tower_troop1_id=_tower_troop(observation, 1),
        king_tower_level=template.king_tower_level, owner0_name="Live-0", owner1_name="Live-1", end_tick=end_tick,
    )


class LiveBattleEnvV1(BattleEnvV1):
    """BattleEnvV1 pour un combat REJOINT en cours de route.

    Seule difference : au moment ou l'on rejoint, des refus deja comptes par le module « remaining » (par exemple
    l'initialisation des tours, faite avant que la sonde ne capte la partie) servent de point de depart au lieu
    d'arreter.  Tout NOUVEAU refus apres ce point reste detecte exactement comme hors ligne.  Le nombre est garde dans
    ``joined_remaining_rejections`` et ecrit dans identity.json.
    """

    joined_remaining_rejections: int | None = None
    live_probe_sha256: str | None = None

    def _verify_runner_attestation(self) -> Any:
        """Attestation du mode EN DIRECT (23/11/2026), aussi stricte que hors ligne sur l'identite.

        ``production_ready`` de la sonde decrit le moteur HORS LIGNE (headless, rendu natif, restauration, actions
        des deux camps, crochets du lecteur de replays) : la sonde en lecture seule ne les installe volontairement
        pas, donc il vaut toujours faux ici.  On exige a la place, sans exception :
          - libg, build-id, contenu (fingerprint, assets, version, manifeste) = exactement ceux du RulesetManifest ;
          - sonde = exactement la sonde en direct deployee (``live_probe_sha256``, calculee sur le fichier local) ;
          - paquet / ABI Null's, crochets installes, contenu pret et assets mappes ;
          - live-status : mode live-observer, lecture seule, crochets step / pas reseau / destruction actifs.
        """
        if self.ruleset_manifest is None:
            return super()._verify_runner_attestation()
        from ..attestation import RunnerAttestationError, _unique_hash, attestation_from_response

        try:
            reported = self.native.attest()  # type: ignore[attr-defined]
            actual = reported if isinstance(reported, RunnerAttestationV1) else attestation_from_response(reported)
            status = self.native.live_status()  # type: ignore[attr-defined]
            manifest = self.ruleset_manifest
            expected = {
                "libg_sha256": _unique_hash(manifest.files.get("engine", {}), "libg.so", group="engine"),
                "content_fingerprint_sha256": _unique_hash(manifest.files.get("data", {}), "fingerprint.json",
                                                           group="data"),
                "content_assets_sha256": _unique_hash(manifest.files.get("visual", {}), "assets.scdb",
                                                      group="visual"),
                "content_version": str(manifest.config.get("runtime_content_version", "")),
                "content_manifest_sha1": str(manifest.config.get("runtime_content_manifest_sha1", "")),
                "libg_build_id": str(manifest.config.get("runtime_libg_build_id", "")),
                "probe_sha256": self.live_probe_sha256 or "<sonde en direct non fournie>",
                "package_name": "nullsroyale.rel.free",
                "abi": "arm64-v8a",
            }
            problems = [f"{name}: expected {value}, got {getattr(actual, name)}"
                        for name, value in expected.items() if getattr(actual, name) != value]
            for name in ("hook_install_ok", "content_ready", "content_assets_mapped"):
                if getattr(actual, name) is not True:
                    problems.append(f"{name} is not true")
            for name in ("stepHook", "networkStepHook", "destroyHook", "readOnly"):
                if status.get(name) is not True:
                    problems.append(f"live-status {name} is not true")
            if status.get("mode") != "live-observer":
                problems.append("live-status mode is not live-observer")
            if problems:
                raise RunnerAttestationError("live runner does not match: " + "; ".join(problems))
        except (RunnerAttestationError, RunnerError, TypeError, ValueError) as error:
            raise BattleEnvError(f"native runner attestation failed: {error}") from error
        self.runner_attestation = actual
        return actual

    def _prime_remaining_event_cursor(self, snapshot: Any) -> None:
        envelope = snapshot.remaining_runtime
        if envelope is not None and envelope.rejected_count:
            self.joined_remaining_rejections = int(envelope.rejected_count)
            self._remaining_event_identity = (envelope.generation, envelope.state_epoch)
            self._remaining_next_sequence = envelope.next_sequence
            self._remaining_rejected_count_baseline = envelope.rejected_count
            return
        self.joined_remaining_rejections = 0
        super()._prime_remaining_event_cursor(snapshot)
