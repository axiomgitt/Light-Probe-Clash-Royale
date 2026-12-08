"""Observation format v2: fill the public, perfect-memory fields v1 left empty.

v1 observations gave the encoder no own hand, own elixir, clock or opponent
plays. v2 derives them from public evidence
only, identically for replay reconstruction and live play:

- own hand/Next/cycle from the standard queue and own plays; own elixir from
  the published timeline minus own card and ability costs;
- the clock and elixir rate from the match timeline;
- an `opponent_public` block (elixir interval, revealed deck, hand
  candidates, Next) from the opponent's visible plays;
- entity `flying`/`kind` from the static catalog.

`opponent` stays the all-None private block: hidden client state is still
refused by the encoder. Hand order is canonical (sorted by card) so the
encoder never depends on arbitrary screen slot order.
"""
from copy import deepcopy
from functools import lru_cache
import pickle

from live_bot.public_play_tracker import PublicPlayTracker, elixir_rate
from live_bot.unit_facts import CHAMPION_ABILITIES, annotate_entities, catalog

FORMAT = 'buttercup_observation_v2'
CHAMPIONS = frozenset(CHAMPION_ABILITIES)
NORMAL_MS, OVERTIME_MS = 180000, 300000


def clock_remaining(at_ms):
    return NORMAL_MS-at_ms if at_ms < NORMAL_MS else max(0, OVERTIME_MS-at_ms)


def _ability_cost(owner_cards, ability_costs):
    """Cost when exactly one card in `owner_cards` has an ability; else None."""
    candidates = {ability_costs[c] for c in owner_cards if c in ability_costs}
    return candidates.pop() if len(candidates) == 1 else None


def public_state(events, *, own_deck, own_forms, at_ms, opponent_until_ms, live_missed_allowance=0.):
    """Trackers for both sides from public events strictly before `at_ms`.

    Own plays are known up to the decision; opponent plays only up to
    `opponent_until_ms` (the public-visibility watermark). `own_forms` maps
    card -> form so only hero/champion forms charge ability costs.
    """
    facts = catalog();costs, ability_costs = facts['costs'], facts['ability_costs']
    own = PublicPlayTracker(costs, known_deck=tuple(own_deck))
    opponent = PublicPlayTracker(costs, missed_play_allowance=live_missed_allowance)
    own_ability_cards = [c for c in own_deck if c in ability_costs and (own_forms.get(c) == 2 or c in CHAMPIONS)]
    opponent_forms = {}
    previous = -1
    for event in events:
        at, owner, kind, card = event['elapsed_ms'], event['owner'], event['kind'], event['card']
        if type(at) is not int or at < previous or at >= at_ms:raise ValueError('noncausal public event')
        previous = at
        if owner == 'opponent' and at >= opponent_until_ms:continue
        tracker = own if owner == 'self' else opponent
        if kind == 'play_card':
            if card is None or card not in costs:
                tracker.ability(None, at);continue  # unidentified play: widen, never guess
            if owner == 'opponent' and event.get('form_at_play') is not None:opponent_forms[card] = event['form_at_play']
            tracker.play(card, at)
        elif kind == 'activate_ability':
            cards = own_ability_cards if owner == 'self' else [c for c in opponent.revealed()
                if c in ability_costs and (opponent_forms.get(c) == 2 or c in CHAMPIONS)]
            cost = ability_costs.get(card) if card in ability_costs else _ability_cost(cards, ability_costs)
            tracker.ability(cost, at)
    # Evolution readiness from own plays: after N normal plays the next play is
    # evolved, then the count restarts.
    rules = evolution_rules();counts = {c: 0 for c in own_deck if own_forms.get(c) == 1 and c in rules}
    for _, card in own.plays:
        if card in counts:counts[card] = 0 if counts[card] >= rules[card] else counts[card]+1
    evolutions = [{'card': c, 'plays': counts[c], 'ready': counts[c] >= rules[c], 'normal_plays_required': rules[c]}
                  for c in sorted(counts)]
    # Ability state for a deck with exactly one hero/champion: deployed at least
    # once, and whether an activation followed its latest deployment.
    ability = None
    if len(own_ability_cards) == 1:
        card = own_ability_cards[0];deployed = None;used = False
        for event in events:
            if event['owner'] != 'self' or event['elapsed_ms'] >= at_ms:continue
            if event['kind'] == 'play_card' and event['card'] == card:deployed, used = event['elapsed_ms'], False
            elif event['kind'] == 'activate_ability' and deployed is not None:used = True
        ability = {'card': card, 'cost': ability_costs[card], 'deployed': deployed is not None,
                   'used_since_deploy': used, 'deployed_at_ms': deployed}
    return {'own': own, 'opponent': opponent, 'at_ms': at_ms, 'evolutions': evolutions, 'ability': ability}


@lru_cache(maxsize=1)
def evolution_rules():
    import json
    from pathlib import Path
    path = Path(__file__).resolve().parents[1]/'generated/evolution_cycle_catalog.json'
    return {r['base_card']: r['normal_plays_before_evolution'] for r in json.loads(path.read_bytes())['rules']}


def own_fields(state, costs, *, elixir_override=None, legal_override=None, hand_override=None, next_override=None):
    """Encoder `own` fields from the own tracker, or certified live HUD values when given."""
    own, at = state['own'], state['at_ms']
    cycle = own.cycle();elixir = own.elixir(at)
    value = elixir['point'] if elixir_override is None else elixir_override
    hand = sorted(hand_override) if hand_override is not None else cycle['hand']
    if hand_override is not None:
        if len(hand_override) != 4 or any(c not in costs for c in hand_override):raise ValueError('HUD hand must be four known cards')
        cycle = dict(cycle, next=next_override if next_override is not None else cycle['next'])
    rows = [{'slot': i, 'card': None, 'cost': None, 'legal': False} for i in range(4)]
    if hand is not None:
        for i, card in enumerate(hand):
            legal = costs[card] <= value+1e-9 if legal_override is None else bool(legal_override.get(card))
            rows[i] = {'slot': i, 'card': card, 'cost': costs[card], 'legal': legal}
    until = None
    if cycle['exact'] and sorted(hand) == sorted(cycle['hand'] or []):
        until = {card: 0 for card in hand}
        for steps, card in enumerate([cycle['next']]+cycle['queue_after_next'], start=1):until[card] = steps
    abilities = None
    if state.get('ability') is not None:
        a = state['ability']
        abilities = [{'cost': a['cost'], 'available': a['deployed'], 'spent': a['used_since_deploy'],
                      'cooldown_ms': None, 'legal': a['deployed'] and value+1e-9 >= a['cost']}]
    return {'hand': rows, 'next_card': cycle['next'], 'elixir': value,
            'cycle': {'plays_until_hand': until} if until is not None else None,
            'cycle_known': until is not None, 'evolutions': state.get('evolutions') or None,
            'abilities': abilities}


def opponent_public(state):
    opp, at = state['opponent'], state['at_ms']
    elixir = opp.elixir(at);cycle = opp.cycle()
    return {'elixir_low': elixir['low'], 'elixir_high': elixir['high'], 'elixir_point': elixir['point'],
            'rebases': elixir['rebases'], 'unmodelled_plays': elixir['unmodelled_plays'],
            'revealed': cycle['deck_known'], 'deck_complete': cycle['deck_complete'],
            'hand_candidates': cycle['hand_candidates'], 'next': cycle['next'], 'cycle_exact': cycle['exact']}


def fill_battle(battle, state, *, elixir_override=None, legal_override=None, hand_override=None, next_override=None):
    """Return a copy of a v1 battle observation with v2 public fields filled."""
    costs = catalog()['costs']
    result = pickle.loads(pickle.dumps(battle, pickle.HIGHEST_PROTOCOL));at = result['elapsed_ms']  # deepcopy of plain data, faster
    if at != state['at_ms']:raise ValueError('battle and public state times differ')
    result['own'].update(own_fields(state, costs, elixir_override=elixir_override, legal_override=legal_override,
                                    hand_override=hand_override, next_override=next_override))
    result['legal']['abilities'] = [row['legal'] for row in result['own']['abilities'] or []]
    result['public']['clock_ms_remaining'] = clock_remaining(at)
    result['public']['elixir_rate'] = float(elixir_rate(at))
    result['public']['entities'] = annotate_entities(result['public']['entities'])
    result['opponent_public'] = opponent_public(state)
    result['format'] = FORMAT
    return result
