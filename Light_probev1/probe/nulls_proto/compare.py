"""Compare nulls_reader (26790) a la sonde Null's injectee (26789), champ par champ."""
import sys, time, json
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[2] / 'agent'))
import light_bridge as lb
A = lb.Probe('127.0.0.1', int(sys.argv[2]) if len(sys.argv) > 2 else 26789, timeout=5); B = lb.Probe('127.0.0.1', int(sys.argv[3]) if len(sys.argv) > 3 else 26790, timeout=5)
same_tick = diffs_total = frames = 0
for k in range(int(sys.argv[1]) if len(sys.argv) > 1 else 10):
    for _ in range(20):
        a = A.request('observe', tries=2); b = B.request('observe', tries=2)
        if a.get('tick') == b.get('tick'): break
    frames += 1
    if a.get('tick') != b.get('tick'):
        print('tick mismatch', a.get('tick'), b.get('tick')); continue
    same_tick += 1
    diffs = []
    for key in ('ended', 'finalized', 'winner', 'crownsRaw', 'worldResultRaw'):
        if a.get(key) != b.get(key): diffs.append((key, a.get(key), b.get(key)))
    pa = {p['owner']: p for p in a['players']}; pb = {p['owner']: p for p in b['players']}
    for o in (0, 1):
        for key in ('accountId', 'elixirRaw', 'crownsRaw'):
            if pa[o].get(key) != pb[o].get(key): diffs.append((f'p{o}.{key}', pa[o].get(key), pb[o].get(key)))
        for part, fields in (('hand', ('handIndex', 'deckSlot', 'cardId', 'commandCardId', 'cardParameter', 'cost')),
                             ('deck', ('deckSlot', 'cardId', 'commandCardId', 'cardParameter', 'cost')), ('cycle', ('deckSlot', 'cardId'))):
            la = [tuple(x.get(f) for f in fields) for x in pa[o].get(part) or []]
            lb_ = [tuple(x.get(f) for f in fields) for x in pb[o].get(part) or []]
            if la != lb_: diffs.append((f'p{o}.{part}', la, lb_))
        if pa[o].get('nextCard') != pb[o].get('nextCard'): diffs.append((f'p{o}.nextCard', pa[o].get('nextCard'), pb[o].get('nextCard')))
    oa = {x['nativeObjectId']: x for x in a['objects'] if not x.get('null')}
    ob = {x['nativeObjectId']: x for x in b['objects'] if not x.get('null')}
    if set(oa) != set(ob): diffs.append(('object ids', sorted(set(oa) - set(ob)), sorted(set(ob) - set(oa))))
    for nid in set(oa) & set(ob):
        for key in ('owner', 'cardId', 'x', 'y', 'targetX', 'targetY', 'objectIndex', 'secondaryIndex', 'hp', 'maxHp'):
            if oa[nid].get(key) != ob[nid].get(key): diffs.append((f'obj{nid}.{key}', oa[nid].get(key), ob[nid].get(key)))
    diffs_total += len(diffs)
    kinds = __import__('collections').Counter(x.get('kind') for x in b['objects']); print('tick', a['tick'], 'objects', len(oa), 'diffs', len(diffs), diffs[:3], dict(kinds))
    time.sleep(0.5)
print(f'frames {frames}, same tick {same_tick}, total diffs {diffs_total}')
