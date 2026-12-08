"""Small trainable entity/spatial/recurrent policy. No frozen teacher or play prior.

This module is deliberately independent of native-engine imports. Input batches
are selected-player observations; reconstruction quality/admission belongs to the
dataset adapter. A checkpoint is architecture + vocabulary + optimizer + RNG,
not a claim of playing strength. Inference state is explicit and match-local.
"""
from dataclasses import asdict, dataclass
from pathlib import Path
import random

import numpy as np
import torch
from torch import nn
from torch.nn import functional as F

SCHEMA = 'recurrent_policy_checkpoint_v2'
INPUT_SCHEMA = 'recurrent_tensor_v2_evidence_masks_1'
NODE_FEATURES = 32
OWN_FEATURES = 91
BUTTONS = 3


@dataclass(frozen=True)
class PolicySpecV2:
    vocabulary: tuple[str, ...]
    hidden: int = 256

    def __post_init__(self):
        if (len(set(self.vocabulary)) != len(self.vocabulary) or
                self.vocabulary[:2] != ('<pad>', '<unknown>') or self.hidden != 256):
            raise ValueError('invalid v2 policy specification')

    @classmethod
    def from_catalogue(cls, cards, unit_names):
        names = {'card:' + c.name for c in cards} | {'unit:' + n for n in unit_names}
        return cls(('<pad>', '<unknown>', *sorted(names)))


class TensorizerV2:
    def __init__(self, spec):
        self.spec = spec
        self.ids = {n: i for i, n in enumerate(spec.vocabulary)}

    def name(self, namespace, name):
        return self.ids.get(namespace + ':' + name, 1) if name is not None else 1

    def encode(self, obs):
        if obs['schema'] != 'battle_observation_v2':
            raise ValueError('v2 observations required')
        # Never accept hidden-state enrichments from replay/reconstruction adapters.
        if obs['opponent'] != {'deck': [None]*8, 'hand': None, 'cycle': None, 'elixir': None}:
            raise ValueError('opponent private fields forbidden')
        own, public = obs['own'], obs['public']
        ids, values, cells = [], [], []
        for entity in public['entities']:
            hp, maximum = entity['hp'], entity['max_hp']
            status = entity['status_flags']
            level = entity['level']
            node = [entity['x'], entity['y'], 1. if entity['owner'] == 'self' else -1.,
                hp/maximum if maximum and hp is not None else 0.,
                float(hp is not None and maximum is not None and maximum > 0),
                np.log1p(max(0, hp))/12 if hp is not None else 0.,
                entity['shield']/maximum if maximum and entity['shield'] is not None else 0., float(entity['flying'] or False),
                entity['radius'] or 0., (entity['deploy_ms'] or 0.)/1000, (entity['stun_ms'] or 0.)/1000,
                (entity['knockback_ms'] or 0.)/1000,
                *[float(bool(status & bit)) if status is not None else 0. for bit in (8, 16, 32)],
                float(status is not None), level/16 if level is not None else 0.,
                float(level is not None), float(entity['kind'])/3 if entity['kind'] is not None else -1.,
                0., 0., 0., 0., 0., 0.,
                *[float(entity[k] is not None) for k in ('shield', 'flying', 'radius', 'deploy_ms', 'stun_ms', 'knockback_ms')],
                float(entity['kind'] is not None)]
            ids.append(self.name('unit', entity['type']))
            values.append(node)
            cells.append(self.cell(entity['x'], entity['y']))
        for effect in public['effects'] or []:
            ids.append(self.name('card', effect['card']))
            values.append([effect['x'], effect['y'], 1. if effect['owner'] == 'self' else -1.,
                *([0.]*16), 1., 0., effect['aim_x'], effect['aim_y'], 1., float(effect['motion'])/10, *([0.]*7)])
            cells.append(self.cell(effect['x'], effect['y']))
        for shot in public['projectiles'] or []:
            ids.append(1)
            values.append([shot['x'], shot['y'], 1. if shot['owner'] == 'self' else -1.,
                *([0.]*16), 0., 1., shot['aim_x'], shot['aim_y'], 1., shot['splash'], *([0.]*7)])
            cells.append(self.cell(shot['x'], shot['y']))
        # An empty arena still has one MASKED padding row; nothing is silently truncated.
        nodes = np.asarray(values or [[0.]*NODE_FEATURES], dtype=np.float32)
        if nodes.shape[1:] != (NODE_FEATURES,) or not np.isfinite(nodes).all():
            raise ValueError('invalid entity tensor')
        hand = own['hand']
        if len(hand) != 4 or len(own['deck']) != 8 or len(own['abilities'] or []) > BUTTONS:
            raise ValueError('unsupported own hand/deck/button shape')
        base = [(own['elixir'] or 0.)/10, (public['clock_ms_remaining'] or 0.)/300000, obs['elapsed_ms']/300000,
                (public['elixir_rate'] or 0.)/3, float(public['phase'] == 'ended')]
        for row in hand:
            base += [max(0, row['cost'])/10 if row['cost'] is not None else 0.,
                     float(row['cost'] is not None), float(row['legal'])]
        evolutions = {r['card']: r for r in own['evolutions'] or []}
        for card in own['deck']:
            row = evolutions.get(card['card'])
            base += [row['plays']/4, float(row['ready']), row['normal_plays_required']/4, 1.] if row else [0.]*4
        for index in range(BUTTONS):
            row = own['abilities'][index] if index < len(own['abilities'] or []) else None
            base += [row['cost']/10, float(row['available']), float(row['spent']),
                     row['cooldown_ms']/30000 if row['cooldown_ms'] is not None else 0.,
                     float(row['cooldown_ms'] is not None), float(row['legal'])] if row else [0.]*6
        base += [float(own['cycle_known'])]
        cycle = own['cycle']
        steps = cycle['plays_until_hand'] if cycle is not None and cycle['plays_until_hand'] is not None else {}
        for card in own['deck']:
            remaining = steps.get(card['card'])
            base += [remaining/4 if remaining is not None else 0., float(remaining is not None)]
        base += [float(own['elixir'] is not None), float(public['clock_ms_remaining'] is not None),
                 float(public['elixir_rate'] is not None), float(public['effects'] is not None),
                 float(public['projectiles'] is not None), float(own['evolutions'] is not None),
                 float(own['abilities'] is not None)]
        base = np.asarray(base, dtype=np.float32)
        if base.shape != (OWN_FEATURES,) or not np.isfinite(base).all():
            raise ValueError('invalid own tensor')
        ability_mask = np.zeros(BUTTONS, dtype=bool)
        raw_mask = obs['legal']['abilities']
        ability_mask[:len(raw_mask)] = raw_mask
        return {'node_ids': np.asarray(ids or [0], dtype=np.int64), 'nodes': nodes,
                'node_mask': np.asarray([True]*len(ids) or [False]),
                'cells': np.asarray(cells or [0], dtype=np.int64), 'own': base,
                'hand_ids': np.asarray([self.name('card', r['card']) for r in hand], dtype=np.int64),
                'next_id': np.int64(self.name('card', own['next_card'])),
                'deck_ids': np.asarray([self.name('card', r['card']) for r in own['deck']], dtype=np.int64),
                'forms': np.asarray([r['form'] for r in own['deck']], dtype=np.int64),
                'positions': np.asarray(obs['legal']['positions'], dtype=bool), 'abilities': ability_mask}

    @staticmethod
    def cell(x, y):
        # Projectiles/effects can be travelling outside the arena; rasterize at the edge.
        if not np.isfinite([x, y]).all():
            raise ValueError('non-finite position')
        return min(31, max(0, int(y*32)))*18 + min(17, max(0, int(x*18)))


def collate(encoded, device='cpu'):
    if not encoded:
        raise ValueError('empty batch')
    size = max(len(e['nodes']) for e in encoded)
    out = {}
    for key in encoded[0]:
        arrays = []
        for row in encoded:
            value = np.asarray(row[key])
            if key in ('node_ids', 'nodes', 'node_mask', 'cells'):
                padding = [(0, size-len(value))] + [(0, 0)]*(value.ndim-1)
                value = np.pad(value, padding)
            arrays.append(value)
        out[key] = torch.as_tensor(np.stack(arrays), device=device)
    return out


class RecurrentPolicyV2(nn.Module):
    def __init__(self, spec):
        super().__init__()
        self.spec = spec
        self.embedding = nn.Embedding(len(spec.vocabulary), 32, padding_idx=0)
        # 3 means not recorded, rather than silently flattening a TV deck to base forms.
        self.form_embedding = nn.Embedding(4, 8)
        self.deck_encoder = nn.Sequential(nn.Linear(40, 40), nn.ReLU())
        self.entity = nn.Sequential(nn.Linear(32+NODE_FEATURES, 64), nn.ReLU(), nn.Linear(64, 64), nn.ReLU())
        self.spatial_channels = nn.Linear(64, 16)
        self.spatial = nn.Sequential(nn.Conv2d(16, 24, 3, stride=2, padding=1), nn.ReLU(),
                                     nn.Conv2d(24, 32, 3, stride=2, padding=1), nn.ReLU(),
                                     nn.Flatten(), nn.Linear(32*8*5, 96), nn.ReLU())
        self.fuse = nn.Sequential(nn.Linear(128+96+128+32+40+OWN_FEATURES, 256), nn.ReLU())
        self.memory = nn.GRUCell(256, spec.hidden)
        self.wait = nn.Linear(spec.hidden, 1)
        self.slot_query = nn.Linear(spec.hidden, 32)
        self.ability = nn.Linear(spec.hidden, BUTTONS)
        self.position = nn.Sequential(nn.Linear(spec.hidden+32, 128), nn.ReLU(), nn.Linear(128, 576))
        self.value = nn.Linear(spec.hidden, 1)

    def initial_state(self, batch=1, device=None):
        return torch.zeros(batch, self.spec.hidden, device=device or self.embedding.weight.device)

    def placement_logits(self, memory, card_ids):
        """Condition the placement prediction on a LABEL card, never the input state.

        Enables placement-only auxiliary loss when a text replay's hand is unknown.
        This does not supervise slot selection, readiness, wait timing or value.
        """
        return self.position(torch.cat([memory, self.embedding(card_ids)], -1))

    def card_logits(self, memory, candidate_ids):
        """Same scorer for live hand cards or an auxiliary OWN-deck choice set.

        Eight-card auxiliary classification is conditional on a play occurring,
        with an unobserved hand marginalized out. It is not a legal-action mask
        and never supplies a hypothetical hand to the encoder or live actor.
        """
        return (self.embedding(candidate_ids)*self.slot_query(memory).unsqueeze(1)).sum(-1)/(32**.5)

    def forward(self, batch, memory=None, reset=None):
        count = batch['own'].shape[0]
        if memory is None:
            memory = self.initial_state(count)
        if reset is not None:
            memory = memory * (~reset.bool()).unsqueeze(-1)
        valid = batch['node_mask'].unsqueeze(-1)
        node = self.entity(torch.cat([self.embedding(batch['node_ids']), batch['nodes']], dim=-1))
        mean = (node*valid).sum(1)/valid.sum(1).clamp_min(1)
        maximum = node.masked_fill(~valid, -1e9).amax(1)
        maximum = torch.where(valid.any(1), maximum, torch.zeros_like(maximum))
        grid = node.new_zeros(count, 16, 576)
        features = self.spatial_channels(node)*valid
        grid.scatter_add_(2, batch['cells'].unsqueeze(1).expand(-1, 16, -1), features.transpose(1, 2))
        grid = self.spatial(grid.reshape(count, 16, 32, 18))
        hand = self.embedding(batch['hand_ids'])
        deck = self.deck_encoder(torch.cat([self.embedding(batch['deck_ids']), self.form_embedding(batch['forms'])], -1)).mean(1)
        fused = self.fuse(torch.cat([mean, maximum, grid, hand.flatten(1),
                                    self.embedding(batch['next_id']), deck, batch['own']], -1))
        memory = self.memory(fused, memory)
        slots = self.card_logits(memory, batch['hand_ids'])
        choices = torch.cat([self.wait(memory), slots, self.ability(memory)], -1)
        legal = torch.cat([torch.ones(count, 1, dtype=torch.bool, device=choices.device),
                           batch['positions'].any(-1), batch['abilities']], -1)
        choices = choices.masked_fill(~legal, -1e9)
        query = memory.unsqueeze(1).expand(-1, 4, -1)
        positions = self.position(torch.cat([query, hand], -1)).masked_fill(~batch['positions'], -1e9)
        return {'choices': choices, 'positions': positions, 'value': self.value(memory).squeeze(-1),
                'memory': memory}

    @torch.no_grad()
    def act(self, batch, memory=None, reset=None, greedy=False):
        out = self(batch, memory, reset)
        choices = out['choices'].argmax(-1) if greedy else torch.distributions.Categorical(logits=out['choices']).sample()
        positions = torch.full_like(choices, -1)
        for index, choice in enumerate(choices.tolist()):
            if 1 <= choice <= 4:
                logits = out['positions'][index, choice-1]
                positions[index] = logits.argmax() if greedy else torch.distributions.Categorical(logits=logits).sample()
        return choices, positions, out


def supervised_loss(out, choices, positions, weights=None):
    """Action labels: 0 wait, 1..4 hand slots, 5..7 ability buttons.

    Only an admitted observed action (or verified no-play gap) is a label. This
    function cannot establish capture completeness or reconstruct missing state.
    """
    if ((choices < 0) | (choices >= out['choices'].shape[1])).any():
        raise ValueError('invalid action label')
    if (out['choices'].gather(1, choices[:, None]) < -1e8).any():
        raise ValueError('illegal action label')
    loss = F.cross_entropy(out['choices'], choices, reduction='none')
    placement = (choices >= 1) & (choices <= 4)
    if placement.any():
        if ((positions[placement] < 0) | (positions[placement] >= 576)).any():
            raise ValueError('deployment label requires a tile')
        rows = out['positions'][placement, choices[placement]-1]
        if (rows.gather(1, positions[placement, None]) < -1e8).any():
            raise ValueError('illegal position label')
        loss = loss.clone()
        loss[placement] += F.cross_entropy(rows, positions[placement], reduction='none')
    if weights is None:
        return loss.mean()
    if (weights < 0).any() or weights.sum() <= 0:
        raise ValueError('positive supervision weight required')
    return (loss*weights).sum()/weights.sum()


def save_checkpoint(path, model, optimizer, metadata):
    path = Path(path)
    payload = {'schema': SCHEMA, 'input_schema': INPUT_SCHEMA, 'spec': asdict(model.spec), 'model': model.state_dict(),
               'optimizer': optimizer.state_dict() if optimizer is not None else None,
               'rng': {'torch': torch.get_rng_state(), 'python': random.getstate(),
                       'numpy': np.random.get_state(),
                       'cuda': torch.cuda.get_rng_state_all() if torch.cuda.is_initialized() else None},
               'metadata': metadata}
    temporary = path.with_suffix(path.suffix+'.tmp')
    torch.save(payload, temporary)
    temporary.replace(path)


def load_checkpoint(path, device='cpu', restore_rng=False):
    # Local checkpoints only; pickle includes NumPy/Python RNG tuples. Never load
    # downloaded/user-provided checkpoints through this trusted-artifact loader.
    payload = torch.load(path, map_location=device, weights_only=False)
    if payload['schema'] != SCHEMA:
        raise ValueError('unsupported checkpoint')
    if payload.get('input_schema') != INPUT_SCHEMA:
        raise ValueError('incompatible input schema; explicit checkpoint migration required')
    spec = dict(payload['spec'])
    spec['vocabulary'] = tuple(spec['vocabulary'])
    model = RecurrentPolicyV2(PolicySpecV2(**spec)).to(device)
    model.load_state_dict(payload['model'])
    if restore_rng:
        torch.set_rng_state(payload['rng']['torch'].cpu())
        random.setstate(payload['rng']['python'])
        np.random.set_state(payload['rng']['numpy'])
        if payload['rng']['cuda'] is not None and torch.cuda.is_available():
            torch.cuda.set_rng_state_all([r.cpu() for r in payload['rng']['cuda']])
    return model, payload['optimizer'], payload['metadata']
