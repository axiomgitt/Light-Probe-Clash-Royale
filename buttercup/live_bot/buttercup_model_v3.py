"""v3 policy network: the v2 inputs and heads at a configurable size, optional transformer entities.

Takes the exact batches the format-v2 tensorizer produces (so training, live and replay keep one
encoder) and exposes the interface the trainer and live policy already use: `spatial(batch)` returns
`decision_state` and `deck_card_logits`, `spatial.placement_logits(state, card_ids)`, and
`timing_from_state(state, hud, positions, public_timing, ability_legal)` with the same masking as v2
(play masked without a legal tile, ability masked unless legal). v2 checkpoints and classes are
untouched; this is a separate schema.

Size: `width` is the decision state; sub-layers scale with it (factor width/256). `encoder='pool'`
keeps v2's mean/max entity pooling; `encoder='transformer'` adds self-attention over the board's
entities (a learned summary token keeps empty boards well defined).
"""
from dataclasses import asdict, dataclass

import torch
from torch import nn

from live_bot.recurrent_policy_v2 import BUTTONS, NODE_FEATURES, OWN_FEATURES
from live_bot.spatial_decision_policy_v2 import OPP_FEATURES, OPP_PLAY_FEATURES

SCHEMA = 'buttercup_model_v3'


@dataclass(frozen=True)
class ModelSpecV3:
    vocabulary: tuple
    width: int = 256
    embed: int = 32
    encoder: str = 'pool'
    layers: int = 2
    heads: int = 4

    def __post_init__(self):
        if len(set(self.vocabulary)) != len(self.vocabulary) or tuple(self.vocabulary[:2]) != ('<pad>', '<unknown>'):
            raise ValueError('vocabulary must be unique and start with <pad>, <unknown>')
        if self.width % 64 or not 64 <= self.width <= 2048 or self.embed % 8 or self.encoder not in ('pool', 'transformer'):
            raise ValueError('unsupported v3 model size')

    @property
    def scale(self):
        return self.width/256


def _sized(value, spec):
    return max(8, int(round(value*spec.scale/8))*8)


def _last(outputs, lengths):
    picked = outputs[torch.arange(len(lengths), device=outputs.device), (lengths-1).clamp_min(0)]
    return picked*(lengths > 0).unsqueeze(-1)


class EncoderV3(nn.Module):
    def __init__(self, spec):
        super().__init__()
        self.spec = spec;e = spec.embed;n = _sized(64, spec);g = _sized(64, spec);w = spec.width
        self.embedding = nn.Embedding(len(spec.vocabulary), e, padding_idx=0)
        self.form_embedding = nn.Embedding(4, 8)
        self.entity = nn.Sequential(nn.Linear(e+NODE_FEATURES, n), nn.GELU(), nn.Linear(n, n))
        if spec.encoder == 'transformer':
            self.summary = nn.Parameter(torch.zeros(1, 1, n))
            layer = nn.TransformerEncoderLayer(n, spec.heads, 2*n, dropout=0., activation='gelu', batch_first=True, norm_first=True)
            self.attention = nn.TransformerEncoder(layer, spec.layers, enable_nested_tensor=False)
        self.spatial_channels = nn.Linear(n, 16)
        c1, c2, flat = _sized(24, spec), _sized(32, spec), _sized(96, spec)
        self.grid = nn.Sequential(nn.Conv2d(16, c1, 3, stride=2, padding=1), nn.GELU(),
                                  nn.Conv2d(c1, c2, 3, stride=2, padding=1), nn.GELU(), nn.Flatten(), nn.Linear(c2*8*5, flat), nn.GELU())
        self.deck_encoder = nn.Sequential(nn.Linear(e+8, e+8), nn.GELU())
        self.own_history = nn.GRU(e+4, g, batch_first=True)
        self.spatial_history = nn.GRU(e+10, g, batch_first=True)
        self.opponent_history = nn.GRU(e+OPP_PLAY_FEATURES, g, batch_first=True)
        pooled = 3*n if spec.encoder == 'transformer' else 2*n
        inputs = pooled+flat+4*e+e+(e+8)+OWN_FEATURES+g+e+2+g+12+OPP_FEATURES+e+e+g
        self.fuse = nn.Sequential(nn.Linear(inputs, w), nn.LayerNorm(w), nn.GELU())
        self.trunk = nn.Sequential(nn.Linear(w, w), nn.GELU(), nn.Linear(w, w))
        self.norm = nn.LayerNorm(w)
        self.slot_query = nn.Linear(w, e)
        p = _sized(128, spec)
        self.position = nn.Sequential(nn.Linear(w+e, p), nn.GELU(), nn.Linear(p, 576))

    def _mean(self, ids):
        mask = (ids != 0).unsqueeze(-1)
        return (self.embedding(ids)*mask).sum(1)/mask.sum(1).clamp_min(1)

    def card_logits(self, state, candidate_ids):
        return (self.embedding(candidate_ids)*self.slot_query(state).unsqueeze(1)).sum(-1)/(self.spec.embed**.5)

    def placement_logits(self, state, card_ids):
        return self.position(torch.cat([state, self.embedding(card_ids)], -1))

    def forward(self, batch):
        count = batch['own'].shape[0];valid = batch['node_mask'].unsqueeze(-1)
        node = self.entity(torch.cat([self.embedding(batch['node_ids']), batch['nodes']], -1))
        pooled = []
        if self.spec.encoder == 'transformer':
            tokens = torch.cat([self.summary.expand(count, -1, -1), node], 1)
            padding = torch.cat([torch.zeros(count, 1, dtype=torch.bool, device=node.device), ~batch['node_mask']], 1)
            attended = self.attention(tokens, src_key_padding_mask=padding)
            pooled.append(attended[:, 0]);node = attended[:, 1:]
        mean = (node*valid).sum(1)/valid.sum(1).clamp_min(1)
        maximum = node.masked_fill(~valid, -1e9).amax(1);maximum = torch.where(valid.any(1), maximum, torch.zeros_like(maximum))
        grid = node.new_zeros(count, 16, 576)
        grid.scatter_add_(2, batch['cells'].unsqueeze(1).expand(-1, 16, -1), (self.spatial_channels(node)*valid).transpose(1, 2))
        grid = self.grid(grid.reshape(count, 16, 32, 18))
        deck = self.deck_encoder(torch.cat([self.embedding(batch['deck_ids']), self.form_embedding(batch['forms'])], -1)).mean(1)
        # The GRUs run only over the batch's longest real history: `_last` reads step length-1, which never depends
        # on later padding.
        n = max(1, int(batch['history_length'].max()));o = max(1, int(batch['opponent_play_length'].max()))
        history_ids = self.embedding(batch['history_ids'][:, :n])
        own, _ = self.own_history(torch.cat([history_ids, batch['history_values'][:, :n]], -1))
        spatial, _ = self.spatial_history(torch.cat([history_ids, batch['spatial_plays'][:, :n]], -1))
        opponent, _ = self.opponent_history(torch.cat([self.embedding(batch['opponent_play_ids'][:, :o]), batch['opponent_play_values'][:, :o]], -1))
        upcoming = self.embedding(batch['opponent_next_id'])*(batch['opponent_next_id'] != 0).unsqueeze(-1)
        fused = self.fuse(torch.cat([*pooled, mean, maximum, grid, self.embedding(batch['hand_ids']).flatten(1),
            self.embedding(batch['next_id']), deck, batch['own'],
            _last(own, batch['history_length']), self._mean(batch['revealed_ids']),
            batch['history_known'][:, None], batch['history_truncated'][:, None],
            _last(spatial, batch['history_length']), batch['spatial_evidence'],
            batch['opponent_public'], self._mean(batch['opponent_hand_ids']), upcoming,
            _last(opponent, batch['opponent_play_length'])], -1))
        state = self.norm(fused+self.trunk(fused))
        return {'decision_state': state, 'deck_card_logits': self.card_logits(state, batch['deck_ids'])}


class TimingV3(nn.Module):
    def __init__(self, width, actions):
        super().__init__()
        self.network = nn.Sequential(nn.Linear(width+11, _sized(128, ModelSpecV3(('<pad>', '<unknown>'), width))), nn.GELU(),
                                     nn.Linear(_sized(128, ModelSpecV3(('<pad>', '<unknown>'), width)), actions))

    def forward(self, value):
        return self.network(value)


class ButtercupModelV3(nn.Module):
    def __init__(self, spec, gate_actions=3):
        super().__init__()
        if gate_actions not in (2, 3):raise ValueError('gate has 2 or 3 actions')
        self.spatial = EncoderV3(spec);self.timing = TimingV3(spec.width, gate_actions)
        self.gate_actions = gate_actions;self.action_temperature = 1.

    def timing_from_state(self, state, hud, positions, public_timing, ability_legal=None):
        count = state.shape[0]
        if hud.shape != (count, 9) or positions.shape != (count, 4, 576) or public_timing.shape != (count, 2):
            raise ValueError('explicit HUD, legality and public timing required')
        gate = self.timing(torch.cat([state, hud, public_timing], -1)).clone()
        gate[:, 1] = gate[:, 1].masked_fill(~positions.any(-1).any(-1), -1e9)
        if self.gate_actions == 3:
            if ability_legal is None:ability_legal = torch.zeros(count, dtype=torch.bool, device=gate.device)
            gate[:, 2] = gate[:, 2].masked_fill(~ability_legal, -1e9)
        return gate/self.action_temperature


def spec_dict(spec):
    return asdict(spec)


def from_payload_v3(payload):
    if payload['schema'] != SCHEMA or payload['metadata']['live_deployment_allowed'] is not False:
        raise ValueError('offline v3 model checkpoint required')
    spec = dict(payload['spec']);spec['vocabulary'] = tuple(spec['vocabulary'])
    model = ButtercupModelV3(ModelSpecV3(**spec), payload.get('gate_actions', 3))
    model.load_state_dict(payload['model'], strict=True);return model
