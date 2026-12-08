"""Offline candidate actor contract, independent of Torch and device readers.

Deployment locations are observations of plays, NEVER current troop locations.
This schema does not upgrade uncertain coordinate orientation to certified tiles.
It intentionally does not modify V3 or resume/deploy existing checkpoints.
"""
from copy import deepcopy
import math

SCHEMA = 'causal_spatial_context_candidate_v1'
HOG_DECK = frozenset(('HogRider', 'Cannon', 'Musketeer', 'IceGolemite',
                      'Skeletons', 'IceSpirits', 'Fireball', 'Log'))


def nonnegative_ms(value):
    if type(value) is not int or value < 0:
        raise ValueError('nonnegative integer milliseconds required')
    return value


def source_point(position, actor, mirror=False):
    """Continuous physical extent convention, provisional source orientation.

    18000-x and 32000-y, not integer pixel-index reflection. Boundary points
    remain valid. No quantization or policy geometry admission occurs here.
    """
    if actor not in ('team', 'opponent') or type(mirror) is not bool:
        raise ValueError('invalid perspective/augmentation')
    if position is None:
        return None
    x, y = position['x'], position['y']
    if any(type(v) not in (int, float) or not math.isfinite(v) for v in (x, y)):
        raise ValueError('finite coordinates required')
    if not (0 <= x <= 18000 and 0 <= y <= 32000):
        raise ValueError('source point outside arena')
    x, y = x / 18000, y / 32000
    if actor == 'opponent':
        x, y = 1-x, 1-y
    if mirror:
        x = 1-x
    return {'x': x, 'y': y}


def deployment_context(events, *, decision_ms, observed_until_ms, history_status,
                       own_deck, actor='team', mirror=False, owner_evidence=None):
    """Shared replay/live prefix builder with an explicit observation watermark.

    Common event fields: elapsed_ms, owner, kind, card, position_source_units.
    Only evidence strictly before the watermark is exposed. The watermark may
    equal decision time; same-time events remain excluded without ordering proof.
    None is unavailable; [] can be a recorded empty prefix, not proof of a clear
    battlefield. Partial evidence never becomes complete merely by passing here.
    A live adapter must supply witnessed public plays; entity births do not count.
    """
    nonnegative_ms(decision_ms)
    nonnegative_ms(observed_until_ms)
    if observed_until_ms > decision_ms:
        raise ValueError('observation watermark cannot be in the future')
    if history_status not in ('unavailable', 'partial', 'recorded_prefix'):
        raise ValueError('explicit history evidence status required')
    if (events is None) != (history_status == 'unavailable'):
        raise ValueError('history evidence and availability disagree')
    owner_evidence = dict(owner_evidence) if owner_evidence is not None else {
        owner: history_status for owner in ('self', 'opponent')}
    if set(owner_evidence) != {'self', 'opponent'} or any(
            v not in ('unavailable', 'partial', 'recorded_prefix') for v in owner_evidence.values()):
        raise ValueError('explicit evidence for both owners required')
    if history_status == 'unavailable' and any(v != 'unavailable' for v in owner_evidence.values()):
        raise ValueError('unavailable history cannot have owner evidence')
    if history_status == 'recorded_prefix' and any(v != 'recorded_prefix' for v in owner_evidence.values()):
        raise ValueError('selective owner evidence requires partial history status')
    # Validate even empty histories' coordinate options.
    source_point(None, actor, mirror)
    deck = [{'card': row['card'], 'form': row['form']} for row in own_deck]
    if len(deck) != 8 or len({row['card'] for row in deck}) != 8:
        raise ValueError('eight distinct known own cards required')
    if any(not isinstance(row['card'], str) or not row['card']
           or type(row['form']) is not int or row['form'] not in (0, 1, 2, 3)
           for row in deck):
        raise ValueError('invalid own deck')
    prefix = [] if events is not None else None
    previous = -1
    for event in events or []:
        at = nonnegative_ms(event['elapsed_ms'])
        if at < previous:
            raise ValueError('unordered event evidence')
        previous = at
        available = nonnegative_ms(event.get('available_at_ms', at))
        interval = event.get('occurred_between_ms', [at, at])
        if (not isinstance(interval, (list, tuple)) or len(interval) != 2
                or any(type(t) is not int or t < 0 for t in interval)
                or not interval[0] <= at <= interval[1] <= available):
            raise ValueError('invalid event occurrence/availability bounds')
        if at >= observed_until_ms or available >= observed_until_ms:
            continue
        if event['owner'] not in ('self', 'opponent') or event['kind'] not in ('play_card', 'activate_ability'):
            raise ValueError('invalid public event')
        if owner_evidence[event['owner']] == 'unavailable':
            raise ValueError('event contradicts unavailable owner evidence')
        if event['card'] is not None and (not isinstance(event['card'], str) or not event['card']):
            raise ValueError('invalid public card')
        prefix.append({'elapsed_ms': at, 'owner': event['owner'],
                       'kind': event['kind'], 'card': event['card'],
                       'available_at_ms': available, 'occurred_between_ms': list(interval),
                       'deployment_position': source_point(event.get('position_source_units'), actor, mirror)})
    return {'schema': SCHEMA, 'decision_ms': decision_ms,
            'observed_until_ms': observed_until_ms,
            'observation_lag_ms': decision_ms-observed_until_ms,
            'own_deck': sorted(deck, key=lambda row: row['card']),
            'history_status': history_status, 'owner_evidence': owner_evidence, 'plays': prefix,
            'opponent_revealed_cards': sorted({e['card'] for e in prefix or []
                if e['owner'] == 'opponent' and e['kind'] == 'play_card' and e['card'] is not None}),
            'own_hand': None, 'own_elixir': None, 'current_arena': None,
            'coordinate_contract': 'provisional_own_bottom_normalized_physical_extent',
            'coordinate_orientation_certified': False}


def replay_context(example, *, lag_ms=0, mirror=False, history_mode='both',
                   confirmation_delay_ms=0):
    """Lossless spatial branch of action_contexts; labels stay outside input.

    This remains a review example, not an admitted policy training target. Lag
    drops late history, never shifts labels back or fabricates wait supervision.
    """
    if example['schema'] != 'causal_action_aux_v1':
        raise ValueError('causal auxiliary source required')
    nonnegative_ms(lag_ms)
    nonnegative_ms(confirmation_delay_ms)
    if history_mode not in ('both', 'own_only', 'unavailable'):
        raise ValueError('invalid history missingness arm')
    if confirmation_delay_ms and history_mode != 'own_only':
        raise ValueError('confirmation delay belongs to the own-only evidence arm')
    inputs, meta = example['inputs'], example['metadata']
    decision = nonnegative_ms(inputs['tick']*50)
    events = [{'elapsed_ms': e['tick']*50, 'owner': e['owner'], 'kind': e['kind'],
               'card': e['card'], 'position_source_units': e['position_source_units']}
              for e in inputs['history']]
    status, owners = 'recorded_prefix', None
    if history_mode == 'own_only':
        events = [e for e in events if e['owner'] == 'self']
        for event in events:
            event['available_at_ms'] = event['elapsed_ms']+confirmation_delay_ms
            # Requested UI locations do not witness live deployment coordinates.
            event['position_source_units'] = None
        status, owners = 'partial', {'self': 'partial', 'opponent': 'unavailable'}
    elif history_mode == 'unavailable':
        events, status = None, 'unavailable'
    observation = deployment_context(events, decision_ms=decision,
        observed_until_ms=max(0, decision-lag_ms), history_status=status,
        own_deck=inputs['own_deck'], actor=meta['actor'], mirror=mirror, owner_evidence=owners)
    return {'observation': observation,
            'target': {'card': example['target']['card'], 'deployment_position': source_point(
                example['target']['position_source_units'], meta['actor'], mirror)},
            'metadata': {**deepcopy(meta), 'schema': SCHEMA,
                         'requested_lag_ms': lag_ms, 'mirror': mirror,
                         'history_mode': history_mode,
                         'confirmation_delay_ms': confirmation_delay_ms,
                         'training_admitted': False,
                         'current_troops_reconstructed': False}}


def hog_deck_kind(deck):
    """Do not collapse evolution/hero variants into base-deck evidence."""
    if len(deck) != 8 or {c['card'] for c in deck} != HOG_DECK:
        return 'other'
    return 'exact_base_2_6' if all(c['form'] == 0 for c in deck) else '2_6_with_advanced_forms'
