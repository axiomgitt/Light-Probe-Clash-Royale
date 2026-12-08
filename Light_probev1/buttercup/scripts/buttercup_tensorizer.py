"""Isolated selective-copy encoder prototype; qualification required before fitting.
Generated from pinned reference encode bodies, retaining the causal validators.
Only battle/public dictionaries are copied where plays is assigned; all other
nested input values are read-only. Unused validation deepcopy is removed.
"""
import hashlib,math
from pathlib import Path
import numpy as np
from live_bot.spatial_decision_policy import SpatialTensorizer,SCHEMA,CONTEXT_SCHEMA,EVIDENCE,ARENA
from live_bot.recurrent_policy_v2 import TensorizerV2
from live_bot.recurrent_policy_v3 import HISTORY
ROOT=Path(__file__).resolve().parents[1]
REFERENCES={'live_bot\\spatial_decision_policy.py': '08cd9bd77ae5e150aebb523e315ab10902635b02ad3640a3dcea30f5272a4663', 'live_bot\\recurrent_policy_v3.py': '9f09514d1d54ea765a2901783c5239466217ea97e0063123adad35c9eb7b6af1', 'live_bot\\recurrent_policy_v2.py': '7018caadffa4a5117333acd081c2e86ae78f2c9ebcb46a6637a4dbf5eaee8209'}

def copy_battle_for_history(battle):
    result=dict(battle);result['public']=dict(battle['public']);return result

def validate_public_history(observation,events):
    previous=-1
    for event in events:
        if (type(event['elapsed_ms']) is not int or event['elapsed_ms']<previous
                or event['elapsed_ms']<0 or event['elapsed_ms']>=observation['elapsed_ms']
                or event['owner'] not in ('self','opponent')
                or event['kind'] not in ('play_card','activate_ability')
                or (event['card'] is not None and not isinstance(event['card'],str))):
            raise ValueError('noncausal or invalid public-play prefix')
        previous=event['elapsed_ms']

def encode_public_history_readonly(self, observation):
    out = TensorizerV2.encode(self, observation)
    history = observation['public'].get('plays')
    if history is not None:
        # Validate through the SAME contract used for source and live callers.
        validate_public_history(observation, history)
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

class SelectiveCopySpatialTensorizer(SpatialTensorizer):
    def __init__(self,spec):
        if any(hashlib.sha256((ROOT/p.replace('\\','/')).read_bytes()).hexdigest()!=h for p,h in REFERENCES.items()):raise ValueError("reference_encoder_source_changed")
        super().__init__(spec)

    def encode(self, value):
        if value['schema'] != SCHEMA or value['history']['schema'] != CONTEXT_SCHEMA:
            raise ValueError('explicit spatial decision input required')
        context, battle, arena = value['history'], copy_battle_for_history(value['battle']), value['arena_evidence']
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
        out = encode_public_history_readonly(self,battle)
        values = np.zeros((HISTORY, 10), dtype=np.float32)
        tail = spatial[-HISTORY:]
        values[:len(tail)] = np.asarray(tail, dtype=np.float32).reshape(-1, 10)
        evidence = [float(owners[o] == s) for o in ('self', 'opponent') for s in EVIDENCE]
        evidence += [float(arena['status'] == s) for s in ARENA]
        evidence += [(arena['age_ms'] or 0)/1000, arena['confidence'], float(len(spatial) > HISTORY)]
        out.update(spatial_plays=values, spatial_evidence=np.asarray(evidence, dtype=np.float32))
        return out
