"""Existing live saving behavior shared with offline comparisons; no learned rule."""


def legacy_timing_state(features, *, learned_timing=False):
    pressure = any(e['kind'] == 'unit' and e['owner'] == 'opponent' and e['y'] >= .45
                   and (not e['hp_known'] or e['hp'] > 0)
                   for e in features['public']['arena']['entities'])
    hold = (not learned_timing and not pressure and features['own']['elixir']['value'] < 8)
    return pressure, hold
