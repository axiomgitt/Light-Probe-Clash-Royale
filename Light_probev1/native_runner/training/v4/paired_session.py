"""Décisions des deux camps d'un duel en UN seul passage du modèle (lot de 2 lignes).

Même calcul que deux appels `PolicySessionV4.decide` (échantillonnage), mais les observations des deux camps
sont regroupées : un seul aller-retour carte graphique au lieu de deux.  Conditions : les deux sessions utilisent
le MÊME objet modèle et `sample=True`.  Une ligne « pose forcée » (ouverture) passe par le chemin normal
`decide` ; l'état récurrent de chaque session reste dans sa propre session (découpé / recollé à chaque appel).
"""
from __future__ import annotations

import time
from typing import Mapping, Sequence, cast

import torch

from ...contracts import ObservationV1
from .decoding import decode_action_sequence_v4
from .cluster_self_play import concatenate_padded_tensor_records_v4
from .policy_session import PolicyDecisionV4, PolicySessionV4
from .tensors import RecurrentPolicyStateV4, UniversalSemanticBatchV4, concatenate_tensor_records


@torch.inference_mode()
def decide_pair_v4(
    sessions: Sequence[PolicySessionV4],
    observations: Mapping[int, ObservationV1],
    *,
    force_act: Mapping[int, bool] | None = None,
) -> dict[int, PolicyDecisionV4]:
    """Décide pour chaque session (clé = index de session) ; les lignes non forcées partagent un passage."""
    force_act = dict(force_act or {})
    decisions: dict[int, PolicyDecisionV4] = {}
    batched = [index for index in range(len(sessions)) if not force_act.get(index, False)]
    for index in range(len(sessions)):
        if index not in batched:
            decisions[index] = sessions[index].decide(observations[index], force_act=True)
    if len(batched) == 1:
        index = batched[0]
        decisions[index] = sessions[index].decide(observations[index])
    if len(batched) < 2:
        return decisions

    selected = [sessions[index] for index in batched]
    model = selected[0].model
    device = selected[0].device
    for session in selected:
        if session.model is not model or not session.sample or session.device != device:
            raise ValueError("paired decisions need one shared model, sample=True and one device")
        if not session._episode_started or session.state is None:
            raise RuntimeError("start_episode must run before offline V4 inference")
    host_batches = []
    for index, session in zip(batched, selected):
        observation = observations[index]
        if observation.owner != session.actor_owner:
            raise ValueError("offline observation owner changed during the battle")
        host_batches.append(session.tensorizer.tensorize(observation, validate=session.validate_tensors))
    combined = cast(UniversalSemanticBatchV4, concatenate_padded_tensor_records_v4(tuple(host_batches)))
    state = cast(RecurrentPolicyStateV4, concatenate_tensor_records(tuple(s.state for s in selected)))
    episode_start = torch.tensor([s._first_decision for s in selected], dtype=torch.bool, device=device)

    started_ns = time.perf_counter_ns()
    output = model.sample_for_ppo_rollout(combined.to_model_input(device), state, episode_start=episode_start,
                                          validate=False)
    if device.type == "cuda":
        torch.cuda.synchronize(device)
    inference_ms = (time.perf_counter_ns() - started_ns) / 1_000_000.0

    for row, (index, session, host_batch) in enumerate(zip(batched, selected, host_batches)):
        actions = output.actions.narrow_batch(row, 1)
        candidate_count = int(host_batch.candidates.mask.shape[1])
        actions.validate(session.tensorizer.config, candidate_count=candidate_count)
        decoded = decode_action_sequence_v4(
            actions,
            host_batch.candidates,
            row=0,
            observation=observations[index],
            catalog=session.tensorizer.catalog,
            deck=session.tensorizer.deck,
            card_costs=session.tensorizer.card_costs,
            ability_id_by_vocab_id=session.tensorizer.ability_id_by_vocab_id,
            horizontal_mirror=session.tensorizer.perspective.horizontal_mirror,
            hand_slot_permutation=session.tensorizer.perspective.hand_slot_permutation,
            config=session.tensorizer.config,
            base_latency_ticks=1,
            base_latency_ms=0.0,
            validate=False,
        )
        session.tensorizer.record_action(actions, host_batch, row=0, validate=False)
        session.state = cast(RecurrentPolicyStateV4, output.next_state.narrow_batch(row, 1).index_select(
            torch.tensor([0], device=device)))  # copie : la session garde sa propre ligne
        session._first_decision = False
        decisions[index] = PolicyDecisionV4(decoded=decoded, inference_ms=inference_ms)
    return decisions
