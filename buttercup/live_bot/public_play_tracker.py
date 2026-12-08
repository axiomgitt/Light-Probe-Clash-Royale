"""Perfect-memory public play tracker for either side of a battle.

Buttercup may know what an attentive human with perfect memory could know: the
match clock, the published elixir timeline, and every card play it has seen.
This module turns that public evidence into an elixir interval and cycle
candidates. It never reads hidden client state.

Elixir: start, regeneration and cap come from the match timeline below.
Plays subtract their catalog cost. The interval
upper bound is the estimate assuming every play was seen; the lower bound
widens by `missed_play_allowance` per decision window when plays can be missed
(live bodiless spells), and is exact for complete replay histories. A play the
estimate says was unaffordable proves the estimate was too low, so the tracker
re-bases to zero after paying for it and counts the correction.

Cycle: the standard 8-card queue. After a card is played it goes to the back,
so once four plays are known the four most recent plays are exactly the cards
outside the hand, the oldest of them being Next. Before that, hand candidates
are the known deck minus recent plays. Mirror and cycle-changing mechanics are
reported as uncertainty rather than modelled.
"""
from __future__ import annotations

TIMELINE = {
    'starting_elixir': 6.,
    'cap': 10.,
    # (segment end in battle ms, ms per full 10-elixir bar)
    'segments': ((120000, 28000), (240000, 14000), (300000, 9300)),
}
UNMODELLED = frozenset({'Mirror', 'Elixir Collector', 'ElixirCollector', 'ElixirGolem', 'Heal'})


def regenerated(start_ms, end_ms, timeline=TIMELINE):
    """Elixir generated between two battle times, ignoring the cap."""
    if type(start_ms) is not int or type(end_ms) is not int or not 0 <= start_ms <= end_ms:
        raise ValueError('ordered nonnegative battle times required')
    total, lower = 0., 0
    for upper, full_bar_ms in timeline['segments']:
        lo, hi = max(start_ms, lower), min(end_ms, upper)
        if hi > lo:total += (hi-lo)*10./full_bar_ms
        lower = upper
    if end_ms > lower:total += (end_ms-max(start_ms, lower))*10./timeline['segments'][-1][1]
    return total


def elixir_rate(at_ms, timeline=TIMELINE):
    """Published multiplier (1, 2 or 3) at a battle time."""
    base = timeline['segments'][0][1]
    for upper, full_bar_ms in timeline['segments']:
        if at_ms < upper:return round(base/full_bar_ms)
    return round(base/timeline['segments'][-1][1])


class PublicPlayTracker:
    def __init__(self, costs, *, known_deck=None, missed_play_allowance=0., timeline=TIMELINE):
        if not isinstance(costs, dict) or any(type(v) not in (int, float) or v < 0 for v in costs.values()):
            raise ValueError('card cost map required')
        if known_deck is not None and (len(known_deck) != 8 or len(set(known_deck)) != 8):
            raise ValueError('known deck must hold eight distinct cards')
        if type(missed_play_allowance) not in (int, float) or missed_play_allowance < 0:
            raise ValueError('nonnegative missed-play allowance required')
        self.costs, self.timeline = costs, timeline
        self.known_deck = tuple(known_deck) if known_deck is not None else None
        self.allowance = float(missed_play_allowance)
        self.estimate, self.slack = timeline['starting_elixir'], 0.
        self.at_ms, self.plays, self.rebases, self.unmodelled = 0, [], 0, []

    def advance(self, at_ms):
        if type(at_ms) is not int or at_ms < self.at_ms:raise ValueError('battle time cannot move backwards')
        cap = self.timeline['cap']
        self.estimate = min(cap, self.estimate+regenerated(self.at_ms, at_ms, self.timeline))
        self.at_ms = at_ms

    def play(self, card, at_ms):
        """Record one public card play at its deployment time."""
        if not isinstance(card, str) or not card:raise ValueError('played card name required')
        if card not in self.costs:raise ValueError('cost unknown for '+card)
        self.advance(at_ms)
        cost = float(self.costs[card])
        if card in UNMODELLED:self.unmodelled.append(card)
        if cost > self.estimate+1e-9:
            # The player could afford it, so our estimate was low: re-base.
            self.rebases += 1;self.estimate = 0.;self.slack = 0.
        else:
            self.estimate -= cost
        self.slack = min(self.timeline['cap'], self.slack+self.allowance)
        self.plays.append((at_ms, card))

    def ability(self, cost, at_ms, *, uncertain_cost=3.):
        """Record a public ability activation; an unknown cost widens the interval."""
        self.advance(at_ms)
        if cost is None:
            self.slack = min(self.timeline['cap'], self.slack+float(uncertain_cost));return
        if type(cost) not in (int, float) or cost < 0:raise ValueError('nonnegative ability cost required')
        if cost > self.estimate+1e-9:
            self.rebases += 1;self.estimate = 0.;self.slack = 0.
        else:
            self.estimate -= float(cost)

    def elixir(self, at_ms):
        """Interval for current elixir; exact when the play history is complete."""
        self.advance(at_ms)
        return {'low': max(0., self.estimate-self.slack), 'high': self.estimate,
                'point': self.estimate, 'rate': elixir_rate(at_ms, self.timeline),
                'rebases': self.rebases, 'unmodelled_plays': len(self.unmodelled)}

    def revealed(self):
        seen = []
        for _, card in self.plays:
            if card not in seen:seen.append(card)
        return seen

    def cycle(self):
        """Hand/Next candidates under the standard queue; None where unknown."""
        deck = self.known_deck or tuple(self.revealed())
        recent = []
        for _, card in reversed(self.plays):
            if card not in recent:recent.append(card)
            if len(recent) == 4:break
        recent.reverse()  # oldest first
        complete_deck = len(deck) == 8
        exact = complete_deck and len(recent) == 4 and not self.unmodelled
        hand = [c for c in deck if c not in recent] if complete_deck else None
        return {'hand': sorted(hand) if hand is not None and (exact or len(hand) == 4) else None,
                'hand_candidates': sorted(hand) if hand is not None else None,
                'next': recent[0] if exact else None,
                'queue_after_next': recent[1:] if exact else None,
                'deck_known': list(deck), 'deck_complete': complete_deck, 'exact': exact}
