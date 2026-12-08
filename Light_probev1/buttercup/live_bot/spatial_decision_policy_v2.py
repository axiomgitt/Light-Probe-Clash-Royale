"""Spatial decision policy for observation format v2; v1 classes are unchanged.

v2 rows fill inputs v1 always left blank (own hand/Next/elixir/clock, entity
flying/kind) and add the opponent's public plays and tracker state. A v1
checkpoint's weights on those blank inputs were never trained, so feeding real
values through them injects noise. The warm start therefore:

1. keeps the v1 history path own-only, exactly as v1 saw it, and routes the
   opponent's plays and `opponent_public` block through a NEW zero-initialized
   path (`opponent_history` GRU + `opponent_projection`);
2. folds every input column that was constant in v1 into its layer's bias and
   zeroes the column (`neutralize_constant_inputs`), so v2 inputs start with no
   influence and are learned from zero.

At step 0 a v2 model on v2 rows matches the v1 model on the same rows encoded
the v1 way (up to float summation order). Also provides the per-row HUD,
pressure and hand-slot tensors the v2 trainer uses for the play/wait gate.
"""
from copy import deepcopy
import math

import numpy as np
import torch
from torch import nn

from live_bot.il_window_batch_v3 import observation_features
from live_bot.recurrent_policy_v3 import HISTORY
from live_bot.spatial_decision_policy import SpatialDecisionPolicy, SpatialTensorizer
from live_bot.spatial_public_timing_policy import SCHEMA as V1_TIMING_SCHEMA, SpatialPublicTimingPolicy

OPP_FEATURES = 10
OPP_PLAY_FEATURES = 6
TIMING_SCHEMA = 'spatial_public_timing_format_v2'
# fuse input layout: mean 64, max 64, grid 96, hand 4x32, next 32, deck 40, own 91
FUSE_HAND, FUSE_NEXT, FUSE_OWN = slice(224, 352), slice(352, 384), slice(424, 515)
ENTITY_NODE = slice(32, 64)


def v1_context(context):
    """The own-only history view v1 trained on, from a both-sides v2 context (shallow copy)."""
    result = dict(context)
    result['plays'] = [dict(e, deployment_position=None) for e in context['plays'] if e['owner'] == 'self']
    result['history_status'] = 'partial'
    result['owner_evidence'] = {'self': 'partial', 'opponent': 'unavailable'}
    result['opponent_revealed_cards'] = []
    return result


class _FormatV2Encoding:
    """Shared v2 encode body; the base class supplies the v1 encoder."""
    def encode(self, value):
        battle = value['battle'];context = value['history']
        public = battle.get('opponent_public')
        stripped = {k: v for k, v in battle.items() if k not in ('opponent_public', 'format')}
        if stripped.get('legal', {}).get('positions') is None:
            # Stored rows omit the always-empty replay legality grid; restore it.
            stripped['legal'] = dict(stripped['legal'], positions=[[False]*576 for _ in range(4)])
        v1_view = v1_context(context) if context['owner_evidence'].get('opponent') != 'unavailable' else context
        out = super().encode({**value, 'history': v1_view, 'battle': stripped})
        vector = np.zeros(OPP_FEATURES, dtype=np.float32)
        hand_ids = np.zeros(4, dtype=np.int64);next_id = np.int64(0)
        if public is not None:
            vector[:] = [public['elixir_low']/10, public['elixir_high']/10, public['elixir_point']/10,
                         (public['elixir_high']-public['elixir_low'])/10, min(public['rebases'], 4)/4,
                         float(public['unmodelled_plays'] > 0), len(public['revealed'])/8,
                         float(public['deck_complete']), float(public['cycle_exact']), 1.]
            candidates = public['hand_candidates'] or []
            hand_ids[:min(4, len(candidates))] = [self.name('card', c) for c in candidates[:4]]
            next_id = np.int64(self.name('card', public['next']) if public['next'] else 0)
        at = context['decision_ms']
        opponent = [e for e in context['plays'] or [] if e['owner'] == 'opponent'][-HISTORY:]
        ids = np.zeros(HISTORY, dtype=np.int64);values = np.zeros((HISTORY, OPP_PLAY_FEATURES), dtype=np.float32)
        for i, event in enumerate(opponent):
            point = event.get('deployment_position')
            ids[i] = self.name('card', event['card'])
            values[i] = [math.log1p((at-event['elapsed_ms'])/1000)/8, float(point is not None),
                         point['x'] if point else 0., point['y'] if point else 0.,
                         float(event['kind'] == 'activate_ability'), float(event['card'] is not None)]
        if not np.isfinite(vector).all() or not np.isfinite(values).all():raise ValueError('invalid opponent public tensor')
        out.update(opponent_public=vector, opponent_hand_ids=hand_ids, opponent_next_id=next_id,
                   opponent_play_ids=ids, opponent_play_values=values, opponent_play_length=np.int64(len(opponent)))
        return out


class SpatialTensorizerV2(_FormatV2Encoding, SpatialTensorizer):
    """Reference v2 encoder (defensive deep copies)."""


def fast_tensorizer(spec):
    """Same outputs without defensive deep copies; for freshly parsed training rows only."""
    from scripts.buttercup_tensorizer import SelectiveCopySpatialTensorizer

    class FastSpatialTensorizerV2(_FormatV2Encoding, SelectiveCopySpatialTensorizer):
        pass
    return FastSpatialTensorizerV2(spec)


class SpatialDecisionPolicyV2(SpatialDecisionPolicy):
    def __init__(self, spec):
        super().__init__(spec)
        self.opponent_history = nn.GRU(32+OPP_PLAY_FEATURES, 64, batch_first=True)
        self.opponent_projection = nn.Linear(OPP_FEATURES+32+32+64, 256)
        nn.init.zeros_(self.opponent_projection.weight);nn.init.zeros_(self.opponent_projection.bias)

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
        mask = (batch['opponent_hand_ids'] != 0).unsqueeze(-1)
        hand = (self.embedding(batch['opponent_hand_ids'])*mask).sum(1)/mask.sum(1).clamp_min(1)
        upcoming = self.embedding(batch['opponent_next_id'])*(batch['opponent_next_id'] != 0).unsqueeze(-1)
        plays, _ = self.opponent_history(torch.cat([self.embedding(batch['opponent_play_ids']), batch['opponent_play_values']], -1))
        count = batch['opponent_play_length']
        recent = plays[torch.arange(len(count), device=plays.device), (count-1).clamp_min(0)]*(count > 0).unsqueeze(-1)
        enriched = enriched+self.opponent_projection(torch.cat([batch['opponent_public'], hand, upcoming, recent], -1))
        state = self.memory(enriched, self.initial_state(len(lengths)))
        return {'decision_state': state, 'deck_card_logits': self.card_logits(state, batch['deck_ids'])}


class SpatialPublicTimingPolicyV2(SpatialPublicTimingPolicy):
    """v1 gate/critic/card/tile heads around the v2 encoder; optional third gate action.

    With gate_actions=3 the gate chooses wait / play / activate ability. The
    ability logit is masked wherever `ability_legal` is False, so a deck without
    a single hero/champion (or a live caller without an ability executor) never
    selects it.
    """
    def __init__(self, spatial, architecture='normalized_mlp128', action_temperature=1., gate_actions=2):
        super().__init__(spatial, architecture, action_temperature)
        if gate_actions not in (2, 3):raise ValueError('gate has 2 or 3 actions')
        self.gate_actions = gate_actions
        if gate_actions == 3:
            final = self.timing.network[-1] if isinstance(self.timing.network, nn.Sequential) else self.timing.network
            wider = nn.Linear(final.in_features, 3);nn.init.zeros_(wider.weight);nn.init.zeros_(wider.bias)
            if isinstance(self.timing.network, nn.Sequential):self.timing.network[-1] = wider
            else:self.timing.network = wider

    def timing_from_state(self, state, hud, positions, public_timing, ability_legal=None):
        gate = super().timing_from_state(state, hud, positions, public_timing)
        if self.gate_actions == 3:
            if ability_legal is None:ability_legal = torch.zeros(len(gate), dtype=torch.bool, device=gate.device)
            gate = gate.clone();gate[:, 2] = gate[:, 2].masked_fill(~ability_legal, -1e9)
        return gate


@torch.no_grad()
def _fold(layer, columns, constants):
    """bias += W[:, columns] @ constants; W[:, columns] = 0. Exact for inputs equal to `constants`."""
    weight = layer.weight
    layer.bias += weight[:, columns] @ constants.to(weight)
    weight[:, columns] = 0


@torch.no_grad()
def neutralize_constant_inputs(spatial, v1_batch):
    """Zero the influence of inputs that were constant in v1 training rows.

    `v1_batch` is a collated batch of v1-format rows. Columns constant across it
    (and the always-<unknown> hand/Next embeddings) are folded into biases.
    Returns the folded column indices for the record.
    """
    if not (v1_batch['hand_ids'] == 1).all() or not (v1_batch['next_id'] == 1).all():
        raise ValueError('v1 rows must have unknown hand/Next')
    own = v1_batch['own'].float()
    own_constant = torch.nonzero(own.max(0).values == own.min(0).values).flatten()
    valid = v1_batch['node_mask'].bool()
    nodes = v1_batch['nodes'][valid].float()
    node_constant = torch.nonzero(nodes.max(0).values == nodes.min(0).values).flatten()
    unknown = spatial.embedding.weight[1]
    fuse = spatial.fuse[0]
    _fold(fuse, torch.arange(FUSE_HAND.start, FUSE_HAND.stop), unknown.repeat(4))
    _fold(fuse, torch.arange(FUSE_NEXT.start, FUSE_NEXT.stop), unknown)
    _fold(fuse, own_constant+FUSE_OWN.start, own[0, own_constant])
    entity = spatial.entity[0]
    _fold(entity, node_constant+ENTITY_NODE.start, nodes[0, node_constant])
    # Opponent revealed-card pooling was always empty in own-only v1 histories.
    revealed = torch.arange(64, 96)
    spatial.history_projection.weight[:, revealed] = 0
    return {'own_columns': own_constant.tolist(), 'node_columns': node_constant.tolist()}


def warm_start_v2(payload, v1_batch):
    """v1 timing payload -> v2 model that behaves like v1 at step 0 on v2 inputs."""
    from live_bot.spatial_public_timing_policy import from_payload
    if payload['schema'] != V1_TIMING_SCHEMA:raise ValueError('v1 public timing payload required')
    reference = from_payload(payload)
    spatial = SpatialDecisionPolicyV2(reference.spatial.spec)
    new = {k for k in spatial.state_dict() if k.startswith(('opponent_projection.', 'opponent_history.'))}
    missing, unexpected = spatial.load_state_dict(reference.spatial.state_dict(), strict=False)
    if unexpected or set(missing) != new:raise ValueError('unexpected v1->v2 tensor mismatch')
    model = SpatialPublicTimingPolicyV2(spatial, reference.timing.architecture, reference.action_temperature)
    missing, unexpected = model.load_state_dict(reference.state_dict(), strict=False)
    if unexpected or set(missing) != {'spatial.'+k for k in new}:raise ValueError('unexpected v1->v2 timing tensor mismatch')
    nn.init.zeros_(model.spatial.opponent_projection.weight);nn.init.zeros_(model.spatial.opponent_projection.bias)
    folded = neutralize_constant_inputs(model.spatial, v1_batch)
    return model, folded


def from_payload_v2(payload):
    from live_bot.recurrent_policy_v2 import PolicySpecV2
    if payload['schema'] != TIMING_SCHEMA or payload['metadata']['live_deployment_allowed'] is not False:
        raise ValueError('offline format v2 timing checkpoint required')
    spec = dict(payload['spec']);spec['vocabulary'] = tuple(spec['vocabulary'])
    model = SpatialPublicTimingPolicyV2(SpatialDecisionPolicyV2(PolicySpecV2(**spec)),
                                        payload['timing_architecture'], payload.get('action_temperature', 1.),
                                        payload.get('gate_actions', 2))
    model.load_state_dict(payload['model'], strict=True);return model


def gate_inputs(battle):
    """HUD (9), public pressure (2) and canonical hand -> deck-slot index (4) for one row."""
    own = battle['own']
    elixir = own['elixir'] if own['elixir'] is not None else 0.
    hand = own['hand']
    deck = [row['card'] for row in own['deck']]
    hud = [elixir/10]+[(row['cost'] or 0)/10 for row in hand]+[float(row['legal']) for row in hand]
    pressure = any(e.get('kind') == 0 and e['owner'] == 'opponent' and e['y'] >= .45 and (e['hp'] is None or e['hp'] > 0)
                   for e in battle['public']['entities'])
    slots = [deck.index(row['card']) if row['card'] in deck else 0 for row in hand]
    known = all(row['card'] is not None for row in hand)
    abilities = own.get('abilities') or []
    return {'hud': np.asarray(hud, dtype=np.float32), 'public_timing': np.asarray([float(pressure), 1.], dtype=np.float32),
            'slot_deck': np.asarray(slots, dtype=np.int64), 'hand_known': known,
            'legal': np.asarray([bool(row['legal']) for row in hand], dtype=bool),
            # Training mask: the deck has one attributable ability (labels exist only then).
            'ability_possible': bool(abilities), 'ability_legal': bool(abilities and abilities[0]['legal'])}
