"""Details de combat des unites : lecteur (vue riche) contre la sonde Null's, au tick le plus proche.
Compare cible, etape d'attaque, invisibilite, effets actifs, projectiles ; affiche zones et deploiements du lecteur.
Usage : python compare_objs.py <releves> <port sonde> <port lecteur>"""
import sys, time, json, pathlib, collections
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "agent"))
import light_bridge as lb
n = int(sys.argv[1]); A = lb.Probe("127.0.0.1", int(sys.argv[2]), timeout=10); B = lb.Probe("127.0.0.1", int(sys.argv[3]), timeout=5)
FIELDS = ("targetEntityKey", "attackSequenceStage", "invisibleCount")
stat = collections.defaultdict(lambda: [0, 0]); ex = collections.defaultdict(list)
zones = collections.Counter(); deploys = []; bound = 0; done = 0
while done < n:
    a = A.request("observe-atomic", tries=1); b = B.request("observe-atomic", tries=1)
    raw, snap = B.observe_atomic(); bound += snap is not None
    ta, tb = a["ordinary"].get("tick"), b["ordinary"].get("tick")
    if not ta or a["ordinary"].get("ended"):
        time.sleep(1); continue
    done += 1
    oa = {x["nativeObjectId"]: x for x in a["rich"]["objects"]}; ob = {x["nativeObjectId"]: x for x in b["rich"]["objects"]}
    for nid in set(oa) & set(ob):
        for f in FIELDS:
            s = stat[f]; s[1] += 1
            if oa[nid].get(f) == ob[nid].get(f): s[0] += 1
            elif len(ex[f]) < 3: ex[f].append((nid, oa[nid].get(f), ob[nid].get(f), tb - ta))
        ea = sorted((e["name"], e["sourceEntityKey"] and tuple(e["sourceEntityKey"])) for e in oa[nid].get("activeEffects") or ())
        eb = sorted((e["name"], e["sourceEntityKey"] and tuple(e["sourceEntityKey"])) for e in ob[nid].get("activeEffects") or ())
        s = stat["activeEffects"]; s[1] += 1
        if ea == eb: s[0] += 1
        elif len(ex["activeEffects"]) < 3: ex["activeEffects"].append((nid, ea, eb, tb - ta))
        pa, pb = oa[nid].get("projectile"), ob[nid].get("projectile")
        if pa or pb:
            for f in ("projectileDataGlobalId", "sourceEntityKey", "targetEntityKey", "destinationX", "destinationY"):
                s = stat["proj." + f]; s[1] += 1
                va, vb = (pa or {}).get(f), (pb or {}).get(f)
                if f == "sourceEntityKey" and va is None: va = (pa or {}).get("sourceEntityKey")
                if va == vb: s[0] += 1
                elif len(ex["proj." + f]) < 3: ex["proj." + f].append((nid, va, vb, tb - ta))
    for x in b["ordinary"]["objects"]:
        if x.get("zone"): zones[(x["cardId"], x["zone"].get("radius"))] += 1
        if x.get("deploying"): deploys.append((x["cardId"], x.get("deployRemainingMs"), x.get("deployTimeMs")))
    time.sleep(0.8)
print("bridge accepted rich view", bound, "/", n)
for f, (ok, tot) in sorted(stat.items()): print(f"{f:32s} {ok}/{tot}", ex.get(f, [])[:2])
print("zones (card, radius):", zones.most_common(8)); print("deploying samples:", deploys[:8])
