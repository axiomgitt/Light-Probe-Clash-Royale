"""Vue riche : nulls_reader (26790) contre la sonde Null's injectee (26789).

Verifie que le pont accepte la vue riche du lecteur (bind_rich_telemetry + capacites projetees)
et compare capacites, evolutions et dataGlobalId des objets avec la sonde, au meme tick.
Usage : python compare_rich.py [nombre_de_relevés]
"""
import sys, time, pathlib
_R = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_R / "agent")); sys.path.insert(0, str(_R))
import light_bridge as lb

# ports locaux : sonde Frida puis lecteur (par defaut 26789 / 26790), modifiables en argument
A = lb.Probe("127.0.0.1", int(sys.argv[2]) if len(sys.argv) > 2 else 26789, timeout=8)
B = lb.Probe("127.0.0.1", int(sys.argv[3]) if len(sys.argv) > 3 else 26790, timeout=5)
AB_KEYS = ("controllerSlot", "actionDataGlobalId", "actionDataName", "selectedCharacterDataGlobalId",
           "remainingCooldownMs", "configuredCooldownMs", "remainingChargesRaw", "maxCharges",
           "buttonState", "available")
EV_KEYS = ("deckSlot", "cardId", "evolvable", "evolutionFormGlobalId", "progress", "cycleRequired", "ready")


def players_rich(cap):
    return {p["owner"]: p for p in (cap.get("rich") or {}).get("players") or ()}


def main(n):
    diffs_total = bound = 0
    for k in range(n):
        for _ in range(30):
            a = A.request("observe-atomic", tries=2)
            b = B.request("observe-atomic", tries=2)
            if (a.get("ordinary") or {}).get("tick") == (b.get("ordinary") or {}).get("tick"):
                break
        ta, tb = (a.get("ordinary") or {}).get("tick"), (b.get("ordinary") or {}).get("tick")
        diffs = []
        # 1) le pont accepte-t-il la vue riche du lecteur ?
        raw, snap = B.observe_atomic()
        if snap is None:
            diffs.append(("bind", getattr(B, "_last_rich_err", "?")))
        else:
            bound += 1
        if ta != tb:
            print("tick mismatch", ta, tb, diffs); continue
        pa, pb = players_rich(a), players_rich(b)
        for o in (0, 1):
            ra = [tuple(x.get(f) for f in AB_KEYS) + (len(x.get("championEntityKeys") or ()),)
                  for x in (pa.get(o) or {}).get("abilityRuntime") or ()]
            rb = [tuple(x.get(f) for f in AB_KEYS) + (len(x.get("championEntityKeys") or ()),)
                  for x in (pb.get(o) or {}).get("abilityRuntime") or ()]
            if ra != rb:
                diffs.append((f"p{o}.abilityRuntime", ra, rb))
            ea = [tuple(x.get(f) for f in EV_KEYS) for x in (pa.get(o) or {}).get("evolutionRuntime") or ()]
            eb = [tuple(x.get(f) for f in EV_KEYS) for x in (pb.get(o) or {}).get("evolutionRuntime") or ()]
            if ea != eb:
                diffs.append((f"p{o}.evolutionRuntime", ea, eb))
        oa = {x["nativeObjectId"]: x for x in (a.get("rich") or {}).get("objects") or ()}
        ob = {x["nativeObjectId"]: x for x in (b.get("rich") or {}).get("objects") or ()}
        for nid in set(oa) & set(ob):
            for key in ("dataGlobalId", "cardId", "owner", "hp", "maxHp"):
                if oa[nid].get(key) != ob[nid].get(key):
                    diffs.append((f"obj{nid}.{key}", oa[nid].get(key), ob[nid].get(key)))
        # cartes (forme evo/heros) dans la vue normale
        for o in (0, 1):
            ca = [(h.get("cardId"), h.get("cardParameter")) for p in a["ordinary"]["players"] if p["owner"] == o
                  for h in p.get("deck") or ()]
            cb = [(h.get("cardId"), h.get("cardParameter")) for p in b["ordinary"]["players"] if p["owner"] == o
                  for h in p.get("deck") or ()]
            if ca != cb:
                diffs.append((f"p{o}.deck.cardParameter", ca, cb))
        diffs_total += len(diffs)
        abil = [len((pb.get(o) or {}).get("abilityRuntime") or ()) for o in (0, 1)]
        print("tick", ta, "abilities", abil, "diffs", len(diffs), diffs[:4], flush=True)
        time.sleep(float(sys.argv[4]) if len(sys.argv) > 4 else 0.5)
    print(f"bound by the bridge: {bound}/{n}, total diffs {diffs_total}")


if __name__ == "__main__":
    main(int(sys.argv[1]) if len(sys.argv) > 1 else 10)
