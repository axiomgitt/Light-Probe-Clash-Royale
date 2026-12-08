"""Placement-capable offline successor with explicit spatial play history.

Human deployment positions are not current entities. Current arena state travels
through the separate V3 entity branch, with unknown/observed/estimated evidence.
No persistent outer memory, device control, timing labels or automatic migration.
"""
from copy import deepcopy
from dataclasses import asdict
import math
from pathlib import Path

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

from live_bot.causal_spatial_context import SCHEMA as CONTEXT_SCHEMA
from live_bot.il_window_batch_v3 import observation_features
from live_bot.recurrent_policy_v2 import PolicySpecV2, collate
from live_bot.recurrent_policy_v3 import HISTORY, RecurrentPolicyV3, TensorizerV3

SCHEMA = 'spatial_decision_policy_experimental_v1'
EVIDENCE = ('unavailable', 'partial', 'recorded_prefix')
ARENA = ('unavailable', 'observed', 'estimated')
CHECKPOINT_SCHEMA = 'spatial_decision_pilot_checkpoint_v1'


def masked_battle(context):
    """IL-compatible information subset. No hand, wait or arena invention."""
    return {'schema': 'battle_observation_v2', 'action_schema': 'battle_action_v2',
        'elapsed_ms': context['decision_ms'],
        'own': {'deck': deepcopy(context['own_deck']),
            'hand': [{'slot': i, 'card': None, 'cost': None, 'legal': False} for i in range(4)],
            'next_card': None, 'elixir': None, 'cycle': None, 'cycle_known': False,
            'evolutions': None, 'abilities': None},
        'opponent': {'deck': [None]*8, 'hand': None, 'cycle': None, 'elixir': None},
        'public': {'clock_ms_remaining': None, 'phase': 'battle', 'elixir_rate': None,
            'entities': [], 'effects': None, 'projectiles': None, 'plays': None},
        'legal': {'wait': True, 'positions': [[False]*576 for _ in range(4)], 'abilities': []}}


def actor_input(context, *, battle=None, arena_evidence=None):
    return {'schema': SCHEMA, 'history': deepcopy(context),
            'battle': masked_battle(context) if battle is None else deepcopy(battle),
            'arena_evidence': deepcopy(arena_evidence) if arena_evidence is not None else
                {'status': 'unavailable', 'age_ms': None, 'confidence': 0.}}


class SpatialTensorizer(TensorizerV3):
    def encode(self, value):
        if value['schema'] != SCHEMA or value['history']['schema'] != CONTEXT_SCHEMA:
            raise ValueError('explicit spatial decision input required')
        context, battle, arena = value['history'], deepcopy(value['battle']), value['arena_evidence']
        at, watermark = context['decision_ms'], context['observed_until_ms']
        if (type(at) is not int or type(watermark) is not int or not 0 <= watermark <= at
                or battle['elapsed_ms'] != at or context['observation_lag_ms'] != at-watermark):
            raise ValueError('inconsistent decision/observation clocks')
        if sorted(battle['own']['deck'], key=lambda r: r['card']) != context['own_deck']:
            raise ValueError('history and battle own decks disagree')
        if context['history_status'] not in EVIDENCE or set(context['owner_evidence']) != {'self', 'opponent'}:
            raise ValueError('invalid history evidence')
        owners = context['owner_evidence']
        if any(s not in EVIDENCE for s in owners.values()):
            raise ValueError('invalid owner evidence')
        plays = context['plays']
        if (plays is None) != (context['history_status'] == 'unavailable'):
            raise ValueError('history missingness contradicts payload')
        if context['history_status'] == 'unavailable' and any(s != 'unavailable' for s in owners.values()):
            raise ValueError('unavailable history cannot carry owner evidence')
        if context['history_status'] == 'recorded_prefix' and any(s != 'recorded_prefix' for s in owners.values()):
            raise ValueError('partial owner evidence needs partial history status')
        if arena['status'] not in ARENA or type(arena['confidence']) not in (float, int) or not math.isfinite(arena['confidence']) or not 0 <= arena['confidence'] <= 1:
            raise ValueError('invalid current-arena evidence')
        arena_lag = arena.get('observation_lag_ms', at-watermark)
        if type(arena_lag) is not int or not 0 <= arena_lag <= at:
            raise ValueError('invalid independent arena lag')
        if arena['status'] == 'unavailable':
            if (battle['public']['entities'] or battle['public']['effects'] is not None
                    or battle['public']['projectiles'] is not None or arena['age_ms'] is not None or arena['confidence'] != 0):
                raise ValueError('unavailable arena cannot carry entity state')
        elif type(arena['age_ms']) is not int or not arena_lag <= arena['age_ms'] <= at:
            raise ValueError('invalid arena age')
        old_plays, spatial = [], []
        previous = -1
        for event in plays or []:
            when, available = event['elapsed_ms'], event['available_at_ms']
            lo, hi = event['occurred_between_ms']
            if (any(type(t) is not int for t in (when, available, lo, hi))
                    or when < previous
                    or not 0 <= lo <= when <= hi <= available < watermark
                    or event['owner'] not in owners or owners[event['owner']] == 'unavailable'
                    or event['kind'] not in ('play_card', 'activate_ability')):
                raise ValueError('noncausal or contradictory spatial play')
            previous = when
            point = event['deployment_position']
            if point is not None and any(type(point[k]) not in (int, float) or not math.isfinite(point[k]) or not 0 <= point[k] <= 1 for k in ('x', 'y')):
                raise ValueError('invalid normalized deployment point')
            old_plays.append({k: event[k] for k in ('elapsed_ms', 'owner', 'kind', 'card')})
            spatial.append([1. if event['owner'] == 'self' else -1., float(event['kind'] == 'activate_ability'),
                math.log1p((at-when)/1000)/8, math.log1p((at-available)/1000)/8,
                math.log1p((hi-lo)/1000)/8, point['x'] if point else 0., point['y'] if point else 0.,
                float(point is not None), float(event['card'] is not None), float(hi == lo)])
        battle['public']['plays'] = old_plays if plays is not None else None
        out = super().encode(battle)
        values = np.zeros((HISTORY, 10), dtype=np.float32)
        tail = spatial[-HISTORY:]
        values[:len(tail)] = np.asarray(tail, dtype=np.float32).reshape(-1, 10)
        evidence = [float(owners[o] == s) for o in ('self', 'opponent') for s in EVIDENCE]
        evidence += [float(arena['status'] == s) for s in ARENA]
        evidence += [(arena['age_ms'] or 0)/1000, arena['confidence'], float(len(spatial) > HISTORY)]
        out.update(spatial_plays=values, spatial_evidence=np.asarray(evidence, dtype=np.float32))
        return out


class SpatialDecisionPolicy(RecurrentPolicyV3):
    def __init__(self, spec):
        super().__init__(spec)
        self.spatial_history = nn.GRU(42, 64, batch_first=True)
        self.spatial_history_projection = nn.Linear(76, 256)

    def forward(self, batch, memory=None, reset=None):
        if memory is not None or reset is not None:
            raise ValueError('spatial decision contract has no cross-query memory')
        fused = observation_features(self, batch)
        sequence = torch.cat([self.embedding(batch['history_ids']), batch['spatial_plays']], -1)
        encoded, _ = self.spatial_history(sequence)
        lengths = batch['history_length']
        last = encoded[torch.arange(len(lengths), device=encoded.device), (lengths-1).clamp_min(0)]
        last = last*(lengths > 0).unsqueeze(-1)
        enriched = fused+self.spatial_history_projection(torch.cat([last, batch['spatial_evidence']], -1))
        state = self.memory(enriched, self.initial_state(len(lengths)))
        return {'decision_state': state, 'deck_card_logits': self.card_logits(state, batch['deck_ids'])}


def warm_start(reference):
    """Explicit branch: preserve compatible tensors, initially zero new residual.

    Optimizer/RNG and cross-query state are NOT silently resumed or converted.
    Fresh-vs-warm-start comparison remains necessary.
    """
    model = SpatialDecisionPolicy(reference.spec).to(next(reference.parameters()).device)
    missing, unexpected = model.load_state_dict(reference.state_dict(), strict=False)
    expected = {k for k in model.state_dict() if k.startswith(('spatial_history.', 'spatial_history_projection.'))}
    if set(missing) != expected or unexpected:
        raise ValueError('unexpected warm-start tensor mismatch')
    nn.init.zeros_(model.spatial_history_projection.weight)
    nn.init.zeros_(model.spatial_history_projection.bias)
    return model


def placement_distribution(point):
    """Bilinear mass on physical cell centres; symmetric at tile boundaries."""
    if any(type(point[k]) not in (int, float) or not math.isfinite(point[k]) or not 0 <= point[k] <= 1 for k in ('x', 'y')):
        raise ValueError('finite normalized placement required')
    x, y = point['x']*18-.5, point['y']*32-.5
    low_x, low_y = math.floor(x), math.floor(y)
    result = np.zeros((32, 18), dtype=np.float32)
    for ix, wx in ((low_x, 1-(x-low_x)), (low_x+1, x-low_x)):
        for iy, wy in ((low_y, 1-(y-low_y)), (low_y+1, y-low_y)):
            result[min(31, max(0, iy)), min(17, max(0, ix))] += wx*wy
    return result.reshape(-1)


def spatial_objective(model, tensorizer, examples, *, split, allow_provisional=False, device='cpu'):
    """Card + soft placement auxiliary; no guessed hand-slot or wait labels."""
    if split not in ('train', 'validation'):
        raise ValueError('held-out test payloads cannot fit/select weights')
    if type(allow_provisional) is not bool:
        raise ValueError('experimental coordinate permission must be boolean')
    if not examples:
        raise ValueError('nonempty spatial examples required')
    encoded, cards, targets, provisional = [], [], [], 0
    for example in examples:
        if example['metadata']['split'] != split:
            raise ValueError('example split differs from requested objective')
        if not example['metadata'].get('coordinate_orientation_certified', False):
            if not allow_provisional:
                raise ValueError('provisional coordinates require explicit experimental arm')
            provisional += 1
        row = tensorizer.encode(actor_input(example['observation'], battle=example.get('battle'),
                                             arena_evidence=example.get('arena_evidence')))
        card = tensorizer.name('card', example['target']['card'])
        matches = np.flatnonzero(row['deck_ids'] == card)
        if card == 1 or len(matches) != 1:
            raise ValueError('target card must be known and unique in own deck')
        encoded.append(row); cards.append(int(matches[0]))
        targets.append(placement_distribution(example['target']['deployment_position']))
    batch = collate(encoded, device)
    out = model(batch)
    chosen = torch.tensor(cards, device=device)
    card_loss = F.cross_entropy(out['deck_card_logits'], chosen)
    card_ids = batch['deck_ids'].gather(1, chosen[:, None]).squeeze(1)
    placement = model.placement_logits(out['decision_state'], card_ids)
    tile_loss = F.cross_entropy(placement, torch.as_tensor(np.stack(targets), device=device))
    return card_loss+tile_loss, {'card_nll': float(card_loss.detach()),
        'placement_soft_cross_entropy': float(tile_loss.detach()), 'labels': len(examples),
        'provisional_labels': provisional, 'slot_or_wait_labels': 0}


def save_checkpoint(path, model, optimizer, metadata):
    if metadata.get('live_deployment_allowed') is not False or metadata.get('coordinate_status') != 'provisional_experiment':
        raise ValueError('explicit offline provisional experiment metadata required')
    path = Path(path)
    payload = {'schema': CHECKPOINT_SCHEMA, 'input_schema': SCHEMA, 'spec': asdict(model.spec),
        'model': model.state_dict(), 'optimizer': optimizer.state_dict() if optimizer else None,
        'metadata': deepcopy(metadata), 'torch_rng': torch.get_rng_state()}
    temporary = path.with_suffix(path.suffix+'.tmp')
    torch.save(payload, temporary); temporary.replace(path)


def load_checkpoint(path):
    """Trusted local pilot checkpoints only. Does not resume an optimizer."""
    payload = torch.load(path, map_location='cpu', weights_only=False)
    if payload.get('schema') != CHECKPOINT_SCHEMA or payload.get('input_schema') != SCHEMA:
        raise ValueError('explicit spatial pilot checkpoint required')
    metadata = payload['metadata']
    if metadata.get('live_deployment_allowed') is not False or metadata.get('coordinate_status') != 'provisional_experiment':
        raise ValueError('pilot checkpoint contract differs')
    spec = dict(payload['spec']); spec['vocabulary'] = tuple(spec['vocabulary'])
    model = SpatialDecisionPolicy(PolicySpecV2(**spec)); model.load_state_dict(payload['model'])
    return model, payload
