"""Buttercup on crforge's environment (schema v4): the reference setup for running Buttercup at full strength.

Builds Buttercup's observation from what the seat is shown (own hand, elixir, queue, the board, the enemy's
plays as the screen shows them), the same way Buttercup's training rows were built from crforge replays,
and turns the model's outputs into one action per decision.

Fair play: a seat reads only what its player sees on the screen. Every input comes from that seat's own
observation and action mask (crforge shows a seat the board, its own hand, elixir and queue, and the enemy's
plays only as the screen shows them) and from the seat's own deck. The enemy's deck, hand, elixir and
pending plays are never read: the enemy's elixir and cycle are counted from its public plays, and an enemy
unit whose health bar the screen does not draw is taken as unhurt. No field export, no other seat.

The bot follows towerbench-eval's bot interface (bind / begin / act / end), which crforge's vector environment
drives; build it with ``make_bot(**settings)`` using the settings below. See SETUP.md for what each step does.

Credit: Buttercup by B) (see LICENSE).
"""
from __future__ import annotations

import math
import random
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
_os = __import__('os')
MODEL_DIR = Path(_os.environ['BUTTERCUP_DIR']) if 'BUTTERCUP_DIR' in _os.environ else next(
    (d for d in (HERE.parent, HERE.parent/'buttercup', HERE) if (d/'live_bot').is_dir()), HERE.parent)
if str(MODEL_DIR) not in sys.path:
    sys.path.insert(0, str(MODEL_DIR))

DEFAULTS = dict(
    gate='threshold',        # 'threshold': play when P(play in the 500 ms window) >= threshold; 'sampled': draw
    threshold=0.45,          # stated for a 2 s window, converted to the model's 500 ms window (0.45 -> 0.139)
    board_advance_ms=850,    # delay compensation: troops moved forward this far (play delay - 150 ms; training saw
                             # the board 150 ms before the card landed)
    history_lag_ms=100,      # history watermark (training: 100 ms)
    min_play_gap_ms=300,     # shortest time between own plays
    leak_guard_ms=5000,      # at >= 9.8 elixir this long with a legal play, a wait becomes a play (None: off)
    first_decision_ms=2000,  # no plays before this (no training rows earlier)
    ability_threshold=0.02,  # hero ability when its window probability reaches this (None: never)
    time_shift_ms=0,         # present the decision as this much later (clock, regen) - experimental
    device='auto',
)
THRESHOLD_WINDOW_MS = 2000
RUN_DELAY_MS = 1000          # crforge: a play runs 20 ticks after it is given
TICK_MS = 50


def masked_battle(context):
    return {'schema': 'battle_observation_v2', 'action_schema': 'battle_action_v2',
            'elapsed_ms': context['decision_ms'], 'own': {'deck': [dict(r) for r in context['own_deck']],
                'hand': [{'slot': i, 'card': None, 'cost': None, 'legal': False} for i in range(4)],
                'next_card': None, 'elixir': None, 'cycle': None, 'cycle_known': False,
                'evolutions': None, 'abilities': None},
            'opponent': {'deck': [None]*8, 'hand': None, 'cycle': None, 'elixir': None},
            'public': {'clock_ms_remaining': None, 'phase': 'battle', 'elixir_rate': None,
                       'entities': [], 'effects': None, 'projectiles': None, 'plays': None},
            'legal': {'wait': True, 'positions': [[False]*576 for _ in range(4)], 'abilities': []}}


class Model:
    """The checkpoint and its tensorizer, shared by every seat the bot plays."""

    def __init__(self, path, device):
        import torch
        from live_bot.buttercup_model_v3 import from_payload_v3
        from live_bot.spatial_decision_policy_v2 import fast_tensorizer
        torch.set_num_threads(1)  # the work is on the GPU; keep the CPU free
        payload = torch.load(path, map_location='cpu', weights_only=False)
        self.metadata = payload['metadata']
        if device == 'auto':
            device = 'cuda' if torch.cuda.is_available() else 'cpu'
        self.device = torch.device(device)
        self.model = from_payload_v3(payload).eval().to(self.device)
        self.tensor = fast_tensorizer(self.model.spatial.spec)
        self.window_ms = self.metadata.get('gate_window_ms') or 500


class Player:
    """One seat of one game."""

    def __init__(self, bot, seat, game, cfg):
        from live_bot.unit_facts import catalog
        self.bot, self.cfg, self.s = bot, cfg, bot.vector.schema
        self.voc = bot.voc
        deck = game.decks[seat]
        flags = game.slots[seat]
        forms = [1 if f & int(self.s.slot_evolution) else 2 if f & int(self.s.slot_hero) else 0 for f in flags]
        self.deck = [{'card': c, 'form': f} for c, f in zip(deck, forms)]
        self.forms = {c: f for c, f in zip(deck, forms)}
        self.costs = catalog()['costs']
        self.events = []            # Buttercup's public event log (own and enemy plays, own abilities)
        self.enemy_seen = {}        # (run ms, card) -> added
        self.hp_seen = {}           # entity id -> [(ms, hp)]
        self.last_play_ms = None
        self.full_since = None
        window = bot.model.window_ms
        t = cfg['threshold']
        self.threshold = t if window == THRESHOLD_WINDOW_MS else 1-(1-t)**(window/THRESHOLD_WINDOW_MS)
        self.rng = random.Random(int(game.rng.integers(1 << 31)))
        self.stats = {'plays': 0, 'waits': 0, 'leak_guard': 0, 'pending_rechosen': 0, 'abilities': 0, 'errors': 0}

    # -- the event log -------------------------------------------------------------------------
    def _add(self, event):
        i = len(self.events)
        while i and self.events[i-1]['elapsed_ms'] > event['elapsed_ms']:
            i -= 1
        self.events.insert(i, event)

    def _enemy_plays(self, h, now):
        s = self.s
        rows = int(s.enemy_play_rows)
        cards, ticks = h['enemy_play_card'], h['enemy_play_ticks']
        forms, xs, ys, flags = h['enemy_play_form'], h['enemy_play_x'], h['enemy_play_y'], h['enemy_play_flags']
        for k in range(rows):
            if cards[k] < 0 or not flags[k] & 1 or not flags[k] & 2:
                continue  # card or point not shown yet
            card = self.voc[cards[k]]
            run = now-int(ticks[k])*TICK_MS
            key = (run, card)
            if key in self.enemy_seen or card not in self.costs:
                continue
            self.enemy_seen[key] = True
            x = min(35, max(1, round(xs[k]/18000*36)))/36
            y = min(63, max(1, round((1-ys[k]/32000)*64)))/64
            self._add({'elapsed_ms': max(0, run), 'owner': 'opponent', 'kind': 'play_card', 'card': card,
                       'position_source_units': {'x': x*18000, 'y': y*32000},
                       'form_at_play': int(forms[k]) if forms[k] in (1, 2) else 0, 'level': None})

    # -- the board -------------------------------------------------------------------------------
    def _board(self, obs, now, horizon):
        from live_bot.unit_facts import trained_form
        cols = self.s.columns(obs)
        out = []
        for i in range(len(cols['id'])):
            kind, side, row = int(cols['kind'][i]), int(cols['side'][i]), int(cols['row'][i])
            if kind not in (1, 2) or side not in (0, 1) or row < 0 or not int(cols['flags'][i]) & 1:
                continue
            name = trained_form(self.voc[row])
            if name is None:
                continue
            if name == 'ChefTowerKing':
                name = 'KingTower'
            ident = int(cols['id'][i])
            hp, top = int(cols['hp'][i]), int(cols['max_hp'][i])
            if hp < 0:
                hp = top  # a bar the screen does not draw is an unhurt unit
            x, y = cols['x'][i]/18000, 1-cols['y'][i]/32000
            if side == 1 and kind == 1:
                seen = self.hp_seen.setdefault(ident, [])
                seen.append((now, hp))
                while seen and now-seen[0][0] > 1500:
                    seen.pop(0)
            if horizon > 0 and kind == 1:
                dx, dy = cols['dx'][i]/18000, -cols['dy'][i]/32000
                step = 5*TICK_MS
                x, y = min(1., max(0., x+dx*horizon/step)), min(1., max(0., y+dy*horizon/step))
                if side == 1 and top > 0:
                    seen = self.hp_seen.get(ident, [])
                    older = [p for p in seen if now-p[0] >= 500]
                    if older:
                        rate = max(0., (older[-1][1]-hp)/(now-older[-1][0]))
                        if rate > 0:
                            hp = max(round(.03*top), round(hp-.75*rate*horizon))
            out.append({'track': ident, 'type': name, 'owner': 'self' if side == 0 else 'opponent',
                        'x': float(x), 'y': float(y), 'hp': hp, 'max_hp': top if top >= 0 else None,
                        **dict.fromkeys(('kind', 'radius', 'flying', 'deploy_ms', 'stun_ms', 'knockback_ms',
                                         'status_flags', 'shield', 'target')),
                        'level': int(cols['level'][i])})
        return out

    # -- the observation ---------------------------------------------------------------------------
    def _observation(self, at, entities, elixir, hand, upcoming):
        from live_bot.buttercup_format_v2 import fill_battle, public_state
        from live_bot.causal_spatial_context import deployment_context
        from live_bot.spatial_decision_policy import SCHEMA
        lag = self.cfg['history_lag_ms']
        prior = [e for e in self.events if e['elapsed_ms'] < at]
        watermark = max(0, at-lag)
        context = deployment_context([{**e, 'available_at_ms': e['elapsed_ms']} for e in prior],
            decision_ms=at, observed_until_ms=watermark, history_status='recorded_prefix',
            own_deck=self.deck, actor='team', owner_evidence={'self': 'recorded_prefix', 'opponent': 'recorded_prefix'})
        battle = masked_battle(context)
        battle['public']['entities'] = list(entities)
        state = public_state([{k: e.get(k) for k in ('elapsed_ms', 'owner', 'kind', 'card', 'form_at_play')} for e in prior],
                             own_deck=[c['card'] for c in self.deck], own_forms=self.forms,
                             at_ms=at, opponent_until_ms=watermark)
        filled = fill_battle(battle, state, elixir_override=elixir, hand_override=hand, next_override=upcoming)
        l = min(at, lag)
        evidence = {'status': 'estimated', 'age_ms': l, 'confidence': 0., 'observation_lag_ms': l, 'true_age_ms': l}
        return {'schema': SCHEMA, 'history': context, 'battle': filled, 'arena_evidence': evidence}

    def _forward(self, observation, positions, ability_legal=False):
        import torch
        from live_bot.recurrent_policy_v2 import collate
        from live_bot.spatial_decision_policy_v2 import gate_inputs
        m = self.bot.model
        dev = m.device
        encoded = m.tensor.encode(observation)
        g = gate_inputs(observation['battle'])
        with torch.inference_mode():
            packed = {k: (v.to(dev) if hasattr(v, 'to') else v) for k, v in collate([encoded]).items()}
            out = m.model.spatial(packed)
            state = out['decision_state']
            gate = m.model.timing_from_state(state, torch.as_tensor(g['hud'][None], device=dev),
                torch.as_tensor(positions[None], device=dev), torch.as_tensor(g['public_timing'][None], device=dev),
                ability_legal=torch.tensor([bool(ability_legal)], device=dev))
        return packed, out, state, gate.softmax(-1)[0].tolist(), g

    # -- one decision, in two halves so a bot can batch the forward pass of many seats -----------------
    def prepare(self, obs, mask):
        """('act', action) when the decision needs no model, else ('model', context)."""
        s, cfg = self.s, self.cfg
        h = {name: s.field(obs, name) for name in ('tick', 'elixir', 'hand_card', 'hand_pending', 'next_card',
             'enemy_play_card', 'enemy_play_ticks', 'enemy_play_form', 'enemy_play_x', 'enemy_play_y', 'enemy_play_flags')}
        now = int(h['tick'])*TICK_MS
        self._enemy_plays(h, now)
        if now < cfg['first_decision_ms']:
            return 'act', s.wait
        at = now+cfg['time_shift_ms']
        elixir = min(10., int(h['elixir'])/10000+(cfg['time_shift_ms']/1000/2.8 if cfg['time_shift_ms'] else 0.))
        hand_ids = [int(c) for c in h['hand_card']]
        hand = [self.voc[c] if c >= 0 else None for c in hand_ids]
        upcoming = self.voc[int(h['next_card'])] if int(h['next_card']) >= 0 else None
        pending = [bool(p) for p in h['hand_pending']]
        hud_hand = hand if all(c is not None and c in self.costs for c in hand) else None
        # legal tiles by hand slot, in Buttercup's tile order (row 0 at the enemy's back line)
        play = np.asarray(mask[1:1+4*576], bool).reshape(4, 32, 18)[:, ::-1, :].reshape(4, 576)
        positions = np.ascontiguousarray(play)
        observation = self._observation(at, self._board(obs, now, cfg['board_advance_ms']), elixir, hud_hand, upcoming)
        from live_bot.spatial_decision_policy_v2 import gate_inputs
        ctx = dict(obs=obs, now=now, at=at, elixir=elixir, hand=hand, hud_hand=hud_hand, upcoming=upcoming,
                   pending=pending, positions=positions, observation=observation,
                   encoded=self.bot.model.tensor.encode(observation), g=gate_inputs(observation['battle']),
                   ability_open=[k for k in range(int(s.ability_slots)) if mask[int(s.first_ability)+k]])
        return 'model', ctx

    def finish(self, ctx, probs, deck_logits, state, deck_ids):
        """The action from the batched forward pass's outputs for this seat."""
        import torch
        s, cfg = self.s, self.cfg
        now, positions, hand, pending, elixir = ctx['now'], ctx['positions'], ctx['hand'], ctx['pending'], ctx['elixir']
        observation = ctx['observation']
        # hero ability: decided on the board as observed (no delay compensation)
        if ctx['ability_open'] and cfg['ability_threshold'] is not None and ctx['g']['ability_legal']:
            plain = (self._observation(ctx['at'], self._board(ctx['obs'], now, 0), elixir, ctx['hud_hand'], ctx['upcoming'])
                     if cfg['board_advance_ms'] else observation)
            p_ability = self._forward(plain, positions, ability_legal=True)[3]
            if len(p_ability) == 3 and p_ability[2] >= cfg['ability_threshold']:
                self._add({'elapsed_ms': now, 'owner': 'self', 'kind': 'activate_ability', 'card': None,
                           'position_source_units': None})
                self.stats['abilities'] += 1
                return s.ability(ctx['ability_open'][0])
        any_legal = bool(positions.any())
        if cfg['gate'] == 'threshold':
            verdict = probs[1] >= self.threshold
        else:
            p = 1-(1-probs[1])**((5*TICK_MS)/self.bot.model.window_ms)
            verdict = self.rng.random() < p
        if elixir < 9.8:
            self.full_since = None
        elif self.full_since is None:
            self.full_since = now
        if (not verdict and cfg['leak_guard_ms'] is not None and any_legal and self.full_since is not None
                and now-self.full_since >= cfg['leak_guard_ms']):
            verdict = True
            self.stats['leak_guard'] += 1
        if not verdict or not any_legal or (self.last_play_ms is not None and now-self.last_play_ms < cfg['min_play_gap_ms']):
            self.stats['waits'] += 1
            return s.wait
        deck_cards = [r['card'] for r in observation['battle']['own']['deck']]
        choice = [k for k in range(4) if hand[k] in deck_cards and (positions[k].any() or pending[k])]
        if not choice:
            return s.wait
        slot = max(choice, key=lambda k: float(deck_logits[deck_cards.index(hand[k])]))
        if pending[slot] or not positions[slot].any():
            self.stats['pending_rechosen'] += 1
            return s.wait  # the card it wants is still on its way
        card_id = deck_ids[deck_cards.index(hand[slot])][None]
        with torch.inference_mode():
            tiles = self.bot.model.model.spatial.placement_logits(state[None], card_id)[0]
            tile = int(tiles.masked_fill(~torch.as_tensor(positions[slot], device=tiles.device), -1e9).argmax())
        brow, col = divmod(tile, 18)
        self.last_play_ms = now
        self.stats['plays'] += 1
        x, y = (col+.5)/18, (brow+.5)/32
        self._add({'elapsed_ms': now+RUN_DELAY_MS, 'owner': 'self', 'kind': 'play_card', 'card': hand[slot],
                   'position_source_units': {'x': x*18000, 'y': y*32000}})
        return s.play(slot, col, 31-brow)


class ButtercupBot:
    """One player per battle and seat; all rows of a call share one forward pass."""
    needs_fields = False
    max_batch = None

    def __init__(self, checkpoint=None, **settings):
        unknown = set(settings)-set(DEFAULTS)
        if unknown:
            raise ValueError(f'unknown settings {sorted(unknown)}')
        self.cfg = {**DEFAULTS, **settings}
        self.checkpoint = str(checkpoint or MODEL_DIR/'buttercup-e8.pt')
        self.model = Model(self.checkpoint, self.cfg['device'])
        self.players = {}

    def bind(self, vector, registry=None):
        self.vector = vector
        self.voc = [str(n) for n in vector.vocabulary]
        self.player_errors = []

    def begin(self, env, seat, game):
        self.players[(env, seat)] = Player(self, seat, game, self.cfg)

    def act(self, envs, seats):
        """Every row's observation is built on the CPU, then one forward pass serves them all."""
        import torch
        from live_bot.recurrent_policy_v2 import collate
        out = np.full(len(envs), self.vector.schema.wait, np.int32)
        self.row_errors = []
        work = []
        for i, (e, st) in enumerate(zip(envs.tolist(), seats.tolist())):
            p = self.players[(e, st)]
            try:
                kind, value = p.prepare(self.vector.observations[e, st], self.vector.masks[e, st])
                if kind == 'act':
                    out[i] = value
                else:
                    work.append((i, e, st, p, value))
            except Exception as error:  # noqa: BLE001 - a failed decision waits, recorded
                p.stats['errors'] += 1
                self.row_errors.append((e, st, f'{type(error).__name__}: {error}'[:300]))
        if not work:
            return out
        m = self.model
        dev = m.device
        try:
            with torch.inference_mode():
                packed = {k: (v.to(dev) if hasattr(v, 'to') else v) for k, v in collate([w[4]['encoded'] for w in work]).items()}
                res = m.model.spatial(packed)
                state = res['decision_state']
                gate = m.model.timing_from_state(state,
                    torch.as_tensor(np.stack([w[4]['g']['hud'] for w in work]), device=dev),
                    torch.as_tensor(np.stack([w[4]['positions'] for w in work]), device=dev),
                    torch.as_tensor(np.stack([w[4]['g']['public_timing'] for w in work]), device=dev),
                    ability_legal=torch.zeros(len(work), dtype=torch.bool, device=dev))
                probs = gate.softmax(-1).tolist()
                deck_logits = res['deck_card_logits']
        except Exception as error:  # noqa: BLE001
            for i, e, st, p, _ in work:
                p.stats['errors'] += 1
                self.row_errors.append((e, st, f'{type(error).__name__}: {error}'[:300]))
            return out
        for b, (i, e, st, p, ctx) in enumerate(work):
            try:
                out[i] = int(p.finish(ctx, probs[b], deck_logits[b], state[b], packed['deck_ids'][b]))
            except Exception as error:  # noqa: BLE001
                p.stats['errors'] += 1
                self.row_errors.append((e, st, f'{type(error).__name__}: {error}'[:300]))
        return out

    def end(self, env, seat):
        self.players.pop((env, seat), None)

    def game_stats(self, env, seat):
        p = self.players.get((env, seat))
        return dict(p.stats) if p else None

    def describe(self):
        return {'name': 'Buttercup', 'checkpoint': Path(self.checkpoint).name, 'settings': self.cfg}


def make_bot(**args):
    return ButtercupBot(**args)
