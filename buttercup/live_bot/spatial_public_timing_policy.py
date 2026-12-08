"""Explicit offline observation extension: fresh public pressure for timing.

The existing live timing guard already consumes this public signal. The new
head may learn its weight; it does not force an action or change rewards.
Missing pressure is UNQUALIFIED and rejected, not fabricated as a clear arena.
"""
from copy import deepcopy
import torch
from torch import nn
from live_bot.spatial_outcome_policy import SpatialOutcomePolicy
from live_bot.timing_guard import legacy_timing_state

SCHEMA='spatial_public_timing_reference_v2'


def public_timing_features(features):
    arena=features['public']['arena']
    available=bool(arena['known'] and arena['age_ms'] is not None and 0<=arena['age_ms']<=1500)
    return [float(legacy_timing_state(features)[0]) if available else 0.,float(available)]


class StandardizedTimingHead(nn.Module):
    def __init__(self,architecture='normalized_mlp128'):
        super().__init__();self.architecture=architecture
        self.register_buffer('mean',torch.zeros(267));self.register_buffer('std',torch.ones(267))
        if architecture=='normalized_mlp128':self.network=nn.Sequential(nn.Linear(267,128),nn.Tanh(),nn.Linear(128,2))
        elif architecture=='normalized_linear':self.network=nn.Linear(267,2)
        else:raise ValueError('unknown timing architecture')
        final=self.network[-1] if isinstance(self.network,nn.Sequential) else self.network
        nn.init.zeros_(final.weight);nn.init.zeros_(final.bias)

    def forward(self,value):return self.network((value-self.mean)/self.std)

    def load_probe(self,payload):
        if payload['schema']!='spatial_timing_feature_probe_v1' or payload['architecture']!=self.architecture or 'fresh public pressure' not in payload['input_contract']:
            raise ValueError('explicit public-pressure feature probe required')
        if payload['mean'].shape!=(267,) or payload['std'].shape!=(267,) or (payload['std']<=0).any():raise ValueError('invalid timing normalization')
        with torch.no_grad():self.mean.copy_(payload['mean']);self.std.copy_(payload['std'])
        self.network.load_state_dict(payload['head'],strict=True)


class SpatialPublicTimingPolicy(SpatialOutcomePolicy):
    def __init__(self,spatial,architecture='normalized_mlp128',action_temperature=1.):
        if not .01<=action_temperature<=2.:raise ValueError('bounded explicit policy temperature required')
        super().__init__(spatial);self.timing=StandardizedTimingHead(architecture);self.action_temperature=float(action_temperature)
        self.critic=nn.Linear(spatial.spec.hidden+11,1)
        nn.init.zeros_(self.critic.weight);nn.init.zeros_(self.critic.bias)

    def timing_from_state(self,state,hud,positions,public_timing):
        """Live-only head reuse; full forward remains the independent reference."""
        count=state.shape[0]
        if hud.shape!=(count,9) or positions.shape!=(count,4,576) or public_timing.shape!=(count,2):raise ValueError('explicit HUD, legality and public timing required')
        if not torch.isfinite(public_timing).all() or ((public_timing[:,0]!=0)&(public_timing[:,0]!=1)).any() or (public_timing[:,1]!=1).any():raise ValueError('missing/unknown public pressure is unqualified')
        gate=self.timing(torch.cat([state,hud,public_timing],-1)).clone()
        gate[:,1]=gate[:,1].masked_fill(~positions.any(-1).any(-1),-1e9)
        return gate/self.action_temperature

    def forward(self,batch,hud,slot_deck,positions,public_timing):
        if hud.shape!=(len(slot_deck),9) or positions.shape!=(len(slot_deck),4,576) or public_timing.shape!=(len(slot_deck),2):raise ValueError('explicit HUD, legality and public timing required')
        if not torch.isfinite(public_timing).all() or ((public_timing[:,0]!=0)&(public_timing[:,0]!=1)).any() or (public_timing[:,1]!=1).any():raise ValueError('missing/unknown public pressure is unqualified')
        base=self.spatial(batch);state=base['decision_state'];extra=torch.cat([state,hud,public_timing],-1)
        legal=positions.any(-1);gate=self.timing(extra).clone();gate[:,1]=gate[:,1].masked_fill(~legal.any(-1),-1e9)
        cards=base['deck_card_logits'].gather(1,slot_deck).masked_fill(~legal,-1e9)
        ids=batch['deck_ids'].gather(1,slot_deck);expanded=state[:,None,:].expand(-1,4,-1)
        tiles=self.spatial.placement_logits(expanded.reshape(-1,state.shape[-1]),ids.reshape(-1)).reshape(-1,4,576)
        return dict(gate=gate/self.action_temperature,cards=cards/self.action_temperature,
                    tiles=tiles.masked_fill(~positions,-1e9)/self.action_temperature,value=self.critic(extra).squeeze(-1),legal=legal)


def from_payload(payload):
    from live_bot.recurrent_policy_v2 import PolicySpecV2
    from live_bot.spatial_decision_policy import SpatialDecisionPolicy
    if payload['schema']!=SCHEMA or payload['metadata']['live_deployment_allowed'] is not False:raise ValueError('offline public timing checkpoint required')
    spec=dict(payload['spec']);spec['vocabulary']=tuple(spec['vocabulary'])
    model=SpatialPublicTimingPolicy(SpatialDecisionPolicy(PolicySpecV2(**spec)),payload['timing_architecture'],payload.get('action_temperature',1.))
    model.load_state_dict(payload['model'],strict=True);return model
