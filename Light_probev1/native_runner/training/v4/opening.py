"""Forced opening for AI-versus-AI evaluation (NR16.635 port).

FirstLight's historical evaluations gave a policy one forced first action when it
had not acted by 15 seconds (docs/training_history.md), and self-play uses the same
rule for frozen opponents (``_frozen_opponent_opening_force_owner_v4``).  General
"still tended to wait on an empty arena under argmax", so model-versus-model runs
can otherwise idle until double elixir.

Only the gate is forced (``PolicySessionV4.decide(force_act=True)``): the model
still chooses the card, the location and the timing within that decision.  This
is used by the AI-versus-AI entry points only (``evaluate``, ``offline_duel``),
never when a human plays against the model.
"""
from __future__ import annotations

from ...battle_env import TICKS_PER_SECOND

FORCED_OPENING_AFTER_SECONDS = 15


def opening_force_due(*, tick: int, actions_so_far: int, after_seconds: int | None) -> bool:
    """True while a side that has never played is past the opening timeout.

    ``after_seconds`` None or 0 disables the rule.  The rule stays due on later
    decisions until a card is actually played, because ``force_act`` has no
    effect when no deploy candidate is legal (for example while elixir is short).
    """

    if not after_seconds:
        return False
    if after_seconds < 0 or tick < 0 or actions_so_far < 0:
        raise ValueError("forced opening needs non-negative tick, count and timeout")
    return actions_so_far == 0 and tick >= after_seconds * TICKS_PER_SECOND
