"""Fresh policy lineage with a shared causal public-play encoder.

No V2 checkpoint is migrated implicitly. Old launchers cannot load this schema.
The actor still uses only current public arena and selected-player information.
"""
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
import math
import random

import numpy as np
import torch
from torch import nn

from live_bot.recurrent_policy_v2 import PolicySpecV2, RecurrentPolicyV2, TensorizerV2, collate

SCHEMA = 'recurrent_policy_checkpoint_v3_public_history'
INPUT_SCHEMA = 'battle_v2_plus_causal_history_v1'
HISTORY = 64


def attach_public_history(observation, events=None):
    """Same API for source adapters and a future live caller. No inferred plays.

None means unavailable, [] means a known empty prefix. Every event is already
public and strictly earlier than the current snapshot; no same-tick ordering is
assumed. Coordinates are omitted pending source orientation certification.
"""
    result = deepcopy(observation)
    if events is not None:
        previous = -1
        for event in events:
            if (type(event['elapsed_ms']) is not int or event['elapsed_ms'] < previous
                    or event['elapsed_ms'] < 0 or event['elapsed_ms'] >= observation['elapsed_ms']
                    or event['owner'] not in ('self', 'opponent')
                    or event['kind'] not in ('play_card', 'activate_ability')
                    or (event['card'] is not None and not isinstance(event['card'], str))):
                raise ValueError('noncausal or invalid public-play prefix')
            previous = event['elapsed_ms']
        result['public']['plays'] = [{k: e[k] for k in ('elapsed_ms', 'owner', 'kind', 'card')} for e in events]
    else:
        result['public']['plays'] = None
    return result


def auxiliary_observation(example):
    """IL action prefix -> masked actor input, never hypothetical hand/arena."""
    if example['schema'] != 'causal_action_aux_v1':
        raise ValueError('causal auxiliary required')
    inputs = example['inputs']
    own = inputs['own_deck']
    if len(own) != 8:
        raise ValueError('eight-card deck required')
    obs = {'schema': 'battle_observation_v2', 'action_schema': 'battle_action_v2',
           'elapsed_ms': inputs['tick']*50,
           'own': {'deck': [{'card': c['card'], 'form': c['form'] if c['form'] in (0, 1, 2) else 3} for c in own],
                   'hand': [{'slot': i, 'card': None, 'cost': None, 'legal': False} for i in range(4)],
                   'next_card': None, 'elixir': None, 'cycle': None, 'cycle_known': False,
                   'evolutions': None, 'abilities': None},
           'opponent': {'deck': [None]*8, 'hand': None, 'cycle': None, 'elixir': None},
           'public': {'clock_ms_remaining': None, 'phase': 'battle', 'elixir_rate': None,
                      'entities': [], 'effects': None, 'projectiles': None, 'plays': None},
           'legal': {'wait': True, 'positions': [[False]*576 for _ in range(4)], 'abilities': []}}
    history = [{'elapsed_ms': e['tick']*50, 'owner': e['owner'], 'kind': e['kind'], 'card': e['card']}
               for e in inputs['history']]
    return attach_public_history(obs, history)


class TensorizerV3(TensorizerV2):
    def encode(self, observation):
        out = super().encode(observation)
        history = observation['public'].get('plays')
        if history is not None:
            # Validate through the SAME contract used for source and live callers.
            attach_public_history(observation, history)
        recent = (history or [])[-HISTORY:]
        ids = np.zeros(HISTORY, dtype=np.int64)
        values = np.zeros((HISTORY, 4), dtype=np.float32)
        for i, event in enumerate(recent):
            ids[i] = self.name('card', event['card'])
            age = observation['elapsed_ms']-event['elapsed_ms']
            values[i] = [1. if event['owner']=='self' else -1.,
                         float(event['kind']=='activate_ability'), math.log1p(age/1000)/8,
                         float(event['card'] is not None)]
        # Pool all revealed opponent identities, not just the recent event tail.
        revealed = sorted({e['card'] for e in history or [] if e['owner']=='opponent' and e['card'] is not None})
        if len(revealed) > 32:
            raise ValueError('unexpected number of distinct publicly revealed cards')
        revealed_ids = np.zeros(32, dtype=np.int64)
        revealed_ids[:len(revealed)] = [self.name('card', c) for c in revealed]
        out.update(history_ids=ids, history_values=values, history_length=np.int64(len(recent)),
                   history_known=np.float32(history is not None),
                   history_truncated=np.float32(len(history or [])>HISTORY), revealed_ids=revealed_ids)
        return out


class RecurrentPolicyV3(RecurrentPolicyV2):
    def __init__(self, spec):
        super().__init__(spec)
        self.public_history = nn.GRU(36, 64, batch_first=True)
        self.history_projection = nn.Linear(64+32+2, 256)

    def forward(self, batch, memory=None, reset=None):
        count = batch['own'].shape[0]
        if memory is None:
            memory = self.initial_state(count)
        if reset is not None:
            memory = memory*(~reset.bool()).unsqueeze(-1)
        valid = batch['node_mask'].unsqueeze(-1)
        node = self.entity(torch.cat([self.embedding(batch['node_ids']), batch['nodes']], dim=-1))
        mean = (node*valid).sum(1)/valid.sum(1).clamp_min(1)
        maximum = node.masked_fill(~valid, -1e9).amax(1)
        maximum = torch.where(valid.any(1), maximum, torch.zeros_like(maximum))
        grid = node.new_zeros(count, 16, 576)
        features = self.spatial_channels(node)*valid
        grid.scatter_add_(2, batch['cells'].unsqueeze(1).expand(-1,16,-1), features.transpose(1,2))
        grid = self.spatial(grid.reshape(count,16,32,18))
        hand = self.embedding(batch['hand_ids'])
        deck = self.deck_encoder(torch.cat([self.embedding(batch['deck_ids']), self.form_embedding(batch['forms'])], -1)).mean(1)
        fused = self.fuse(torch.cat([mean, maximum, grid, hand.flatten(1), self.embedding(batch['next_id']), deck, batch['own']], -1))
        sequence = torch.cat([self.embedding(batch['history_ids']), batch['history_values']], -1)
        encoded, _ = self.public_history(sequence)
        indices = (batch['history_length']-1).clamp_min(0)
        last = encoded[torch.arange(count, device=encoded.device), indices]
        last = last*(batch['history_length']>0).unsqueeze(-1)
        mask = (batch['revealed_ids']!=0).unsqueeze(-1)
        revealed = (self.embedding(batch['revealed_ids'])*mask).sum(1)/mask.sum(1).clamp_min(1)
        context = torch.cat([last, revealed, batch['history_known'][:,None], batch['history_truncated'][:,None]], -1)
        memory = self.memory(fused+self.history_projection(context), memory)
        slots = self.card_logits(memory, batch['hand_ids'])
        choices = torch.cat([self.wait(memory), slots, self.ability(memory)], -1)
        legal = torch.cat([torch.ones(count,1,dtype=torch.bool,device=choices.device), batch['positions'].any(-1), batch['abilities']], -1)
        choices = choices.masked_fill(~legal, -1e9)
        positions = self.position(torch.cat([memory[:,None].expand(-1,4,-1), hand], -1)).masked_fill(~batch['positions'], -1e9)
        return {'choices':choices,'positions':positions,'value':self.value(memory).squeeze(-1),'memory':memory}


def save_checkpoint(path, model, optimizer, metadata, sampler_state=None):
    payload = {'schema':SCHEMA,'input_schema':INPUT_SCHEMA,'spec':asdict(model.spec),
               'model':model.state_dict(),'optimizer':optimizer.state_dict() if optimizer else None,
               'metadata':metadata,'sampler_state':sampler_state,
               'rng':{'torch':torch.get_rng_state(),'python':random.getstate(),'numpy':np.random.get_state(),
                      'cuda':torch.cuda.get_rng_state_all() if torch.cuda.is_initialized() else None}}
    path=Path(path); temporary=path.with_suffix(path.suffix+'.tmp')
    torch.save(payload,temporary); temporary.replace(path)


def load_checkpoint(path, device='cpu', restore_rng=False):
    payload=torch.load(path,map_location=device,weights_only=False)
    if payload['schema']!=SCHEMA or payload['input_schema']!=INPUT_SCHEMA:
        raise ValueError('explicit V3 checkpoint required')
    spec=dict(payload['spec']);spec['vocabulary']=tuple(spec['vocabulary'])
    model=RecurrentPolicyV3(PolicySpecV2(**spec)).to(device);model.load_state_dict(payload['model'])
    if restore_rng:
        torch.set_rng_state(payload['rng']['torch'].cpu());random.setstate(payload['rng']['python']);np.random.set_state(payload['rng']['numpy'])
        if payload['rng']['cuda'] is not None and torch.cuda.is_available():
            torch.cuda.set_rng_state_all([r.cpu() for r in payload['rng']['cuda']])
    return model,payload
