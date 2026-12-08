"""Batched conditional-card windows with exact causal recurrent prefix replay.

Independent of the serial trainer. Each row is one disjoint coverage window;
prefixes use current weights without gradients. The batch objective is the mean
of nonempty window means, so batch1 matches the existing supervised objective.
One Adam step per batch changes optimization, not the target coverage contract.
"""
from collections import Counter

import numpy as np
import torch
from torch.nn import functional as F

from live_bot.recurrent_policy_v2 import collate


def observation_features(model,batch):
    """Same V3 observation encoder; independent rows contain no future state.

    No batch-normalization/dropout exists in this pinned architecture. Encoding
    many time rows together does not connect their information or gradients.
    The recurrent policy memory is still advanced in chronological order below.
    """
    count=batch['own'].shape[0];valid=batch['node_mask'].unsqueeze(-1)
    node=model.entity(torch.cat([model.embedding(batch['node_ids']),batch['nodes']],dim=-1))
    mean=(node*valid).sum(1)/valid.sum(1).clamp_min(1)
    maximum=node.masked_fill(~valid,-1e9).amax(1)
    maximum=torch.where(valid.any(1),maximum,torch.zeros_like(maximum))
    grid=node.new_zeros(count,16,576);features=model.spatial_channels(node)*valid
    grid.scatter_add_(2,batch['cells'].unsqueeze(1).expand(-1,16,-1),features.transpose(1,2))
    grid=model.spatial(grid.reshape(count,16,32,18))
    hand=model.embedding(batch['hand_ids'])
    deck=model.deck_encoder(torch.cat([model.embedding(batch['deck_ids']),model.form_embedding(batch['forms'])],-1)).mean(1)
    fused=model.fuse(torch.cat([mean,maximum,grid,hand.flatten(1),model.embedding(batch['next_id']),deck,batch['own']],-1))
    sequence=torch.cat([model.embedding(batch['history_ids']),batch['history_values']],-1)
    encoded,_=model.public_history(sequence);indices=(batch['history_length']-1).clamp_min(0)
    last=encoded[torch.arange(count,device=encoded.device),indices]
    last=last*(batch['history_length']>0).unsqueeze(-1)
    mask=(batch['revealed_ids']!=0).unsqueeze(-1)
    revealed=(model.embedding(batch['revealed_ids'])*mask).sum(1)/mask.sum(1).clamp_min(1)
    context=torch.cat([last,revealed,batch['history_known'][:,None],batch['history_truncated'][:,None]],-1)
    return fused+model.history_projection(context)


def feature_chunks(model,rows,device,check=None):
    result=[]
    for start in range(0,len(rows),128):
        if check is not None:check()
        result.append(observation_features(model,collate(rows[start:start+128],device)))
    return torch.cat(result)


def il_window_batch(model,tensorizer,jobs,device='cpu',check=None,fuse_frames=False):
    """jobs: (episode,start,end); never accept held-out test or arena objectives."""
    if not jobs:raise ValueError('empty window batch')
    prepared=[];cache={};reports=[]
    for episode,start,end in jobs:
        if episode['split'] not in ('train','validation') or episode['source']!='il':
            raise ValueError('IL train/validation windows only; test forbidden')
        frames=episode['frames']
        if not 0<=start<end<=len(frames) or end-start>16:raise ValueError('invalid truncated window')
        encoded=[];targets=[];weights=[];used=[];metrics=Counter()
        for index,frame in enumerate(frames[:end]):
            key=(id(episode),index)
            if key not in cache:cache[key]=tensorizer.encode(frame['observation'])
            row=cache[key];encoded.append(row)
            target=-1;weight=0.
            label=frame['label']
            if index>=start and label is not None:
                if label['objective']!='card_aux':raise ValueError('non-card objective in IL batch')
                card=tensorizer.name('card',label['card'])
                choices=[i for i,c in enumerate(row['deck_ids']) if c==card]
                if card==1 or len(choices)!=1:metrics['unknown_or_nonunique_card_labels']+=1
                else:
                    target=choices[0];weight=label['weight'];used.append(index)
                    metrics['labels']+=1;metrics['card_labels']+=1
            targets.append(target);weights.append(weight)
        prepared.append((encoded,targets,weights,start,end,used))
        reports.append((dict(metrics),used))
    memory=model.initial_state(len(jobs)).to(device)
    prefix_length=max(j[3] for j in prepared)
    prefix_context=None
    # Stop each row at its own start, retaining its complete earlier prefix.
    with torch.no_grad():
        if fuse_frames and prefix_length:
            rows=[e[min(index,max(0,start-1))] for index in range(prefix_length) for e,_,_,start,_,_ in prepared]
            prefix_context=feature_chunks(model,rows,device,check).reshape(prefix_length,len(jobs),-1)
        for index in range(prefix_length):
            if check is not None and index%16==0:check()
            if fuse_frames:advanced=model.memory(prefix_context[index],memory)
            else:
                batch=collate([e[min(index,max(0,start-1))] for e,_,_,start,_,_ in prepared],device)
                advanced=model(batch,memory)['memory']
            active=torch.tensor([index<j[3] for j in prepared],device=device)[:,None]
            memory=torch.where(active,advanced,memory)
    sums=memory.new_zeros(len(jobs));nll_sums=memory.new_zeros(len(jobs))
    length=max(end-start for _,_,_,start,end,_ in prepared);contexts=None
    if fuse_frames:
        rows=[j[0][min(j[3]+offset,j[4]-1)] for offset in range(length) for j in prepared]
        contexts=feature_chunks(model,rows,device,check).reshape(length,len(jobs),-1)
    for offset in range(length):
        if check is not None:check()
        indices=[min(start+offset,end-1) for _,_,_,start,end,_ in prepared]
        if fuse_frames:
            memory=model.memory(contexts[offset],memory)
            deck_ids=torch.as_tensor(np.stack([j[0][i]['deck_ids'] for j,i in zip(prepared,indices)]),device=device)
        else:
            batch=collate([j[0][i] for j,i in zip(prepared,indices)],device)
            memory=model(batch,memory)['memory'];deck_ids=batch['deck_ids']
        targets=[j[1][i] if j[3]+offset<j[4] else -1 for j,i in zip(prepared,indices)]
        target=torch.tensor([max(0,t) for t in targets],device=device)
        valid=torch.tensor([t>=0 for t in targets],device=device)
        weight=memory.new_tensor([j[2][i] for j,i in zip(prepared,indices)])
        losses=F.cross_entropy(model.card_logits(memory,deck_ids),target,reduction='none')
        sums=sums+losses*valid*weight;nll_sums=nll_sums+losses.detach()*valid
    counts=memory.new_tensor([len(j[5]) for j in prepared]);valid=counts>0
    nll_values=nll_sums.cpu().tolist()
    for (metrics,_),nll in zip(reports,nll_values):
        metrics['card_nll_sum']=nll
    if not valid.any().item():return None,reports
    return (sums[valid]/counts[valid]).mean(),reports
