"""Offline outcome-learning branch around the intact spatial imitation model.

Keep its masked actor inputs/card/tile heads. New binary play/wait and value
heads additionally see own HUD costs/elixir/availability. No opponent secrets,
no outer recurrent memory, and no compatibility with any live launcher.
"""
from copy import deepcopy
import torch
from torch import nn
from torch.distributions import Categorical

SCHEMA='spatial_outcome_reference_v1'


class SpatialOutcomePolicy(nn.Module):
    def __init__(self,spatial):
        super().__init__();self.spatial=deepcopy(spatial)
        self.timing=nn.Linear(spatial.spec.hidden+9,2)
        self.critic=nn.Linear(spatial.spec.hidden+9,1)
        nn.init.zeros_(self.timing.weight);nn.init.zeros_(self.timing.bias)
        nn.init.zeros_(self.critic.weight);nn.init.zeros_(self.critic.bias)

    def forward(self,batch,hud,slot_deck,positions):
        if hud.shape!=(len(slot_deck),9) or positions.shape!=(len(slot_deck),4,576):raise ValueError('explicit own HUD and legal positions required')
        base=self.spatial(batch);state=base['decision_state'];extra=torch.cat([state,hud],-1)
        legal=positions.any(-1)
        gate=self.timing(extra).clone();gate[:,1]=gate[:,1].masked_fill(~legal.any(-1),-1e9)
        cards=base['deck_card_logits'].gather(1,slot_deck).masked_fill(~legal,-1e9)
        ids=batch['deck_ids'].gather(1,slot_deck)
        expanded=state[:,None,:].expand(-1,4,-1)
        tiles=self.spatial.placement_logits(expanded.reshape(-1,state.shape[-1]),ids.reshape(-1)).reshape(-1,4,576)
        return dict(gate=gate,cards=cards,tiles=tiles.masked_fill(~positions,-1e9),
                    value=self.critic(extra).squeeze(-1),legal=legal)


def statistics(out,choices,tiles):
    """Factor log probabilities; unused card/tile components have zero weight."""
    n=len(choices);index=torch.arange(n,device=choices.device)
    deploy=choices>0;slot=(choices-1).clamp_min(0)
    if ((choices<0)|(choices>4)).any() or ((tiles[deploy]<0)|(tiles[deploy]>=576)).any():raise ValueError('invalid structured action')
    if (out['gate'][index,deploy.long()]<-1e8).any():raise ValueError('masked play/wait')
    if deploy.any() and ((out['cards'][index[deploy],slot[deploy]]<-1e8).any() or (out['tiles'][index[deploy],slot[deploy],tiles[deploy]]<-1e8).any()):raise ValueError('masked card/tile')
    gate=Categorical(logits=out['gate']);cards=Categorical(logits=out['cards']);positions=Categorical(logits=out['tiles'])
    logs=torch.stack([gate.log_prob(deploy.long()),cards.log_prob(slot)*deploy,
        positions.log_prob(tiles.clamp_min(0)[:,None].expand(-1,4))[index,slot]*deploy],-1)
    active=torch.stack([torch.ones_like(deploy),deploy,deploy],-1)
    entropy=gate.entropy()+gate.probs[:,1]*(cards.entropy()+(cards.probs*positions.entropy()).sum(-1))
    return logs,active,entropy


def conditional_teacher_kl(current,teacher):
    """Teacher has NO trained timing prior: anchor conditional card/tile only."""
    def kl(a,b):return (a.softmax(-1)*(a.log_softmax(-1)-b.log_softmax(-1))).sum(-1)
    cards=kl(teacher['cards'],current['cards'])
    tiles=kl(teacher['tiles'],current['tiles'])
    return (cards+(teacher['cards'].softmax(-1)*tiles).sum(-1))*current['legal'].any(-1)


@torch.no_grad()
def choose(out,*,greedy=False,legacy_hold=None):
    gate=out['gate'].argmax(-1) if greedy else Categorical(logits=out['gate']).sample()
    if legacy_hold is not None:gate=torch.tensor([int(not legacy_hold and bool(out['legal'].any()))],device=gate.device)
    slots=out['cards'].argmax(-1) if greedy else Categorical(logits=out['cards']).sample()
    choices=torch.where(gate.bool(),slots+1,torch.zeros_like(slots))
    index=torch.arange(len(slots),device=slots.device);selected=out['tiles'][index,slots]
    tiles=selected.argmax(-1) if greedy else Categorical(logits=selected).sample()
    tiles=torch.where(gate.bool(),tiles,torch.full_like(tiles,-1))
    return choices,tiles
