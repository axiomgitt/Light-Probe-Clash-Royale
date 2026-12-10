"""Pendant un match : cherche le champ du joueur qui pointe sur la carte copiee par le Miroir
(commandCardId de la sonde) et verifie cardParameter sonde/lecteur au meme tick. Ports : sonde, lecteur."""
import sys, time, json, pathlib, collections
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "agent"))
import light_bridge as lb
A = lb.Probe("127.0.0.1", int(sys.argv[1]), timeout=8); B = lb.Probe("127.0.0.1", int(sys.argv[2]), timeout=5)
hits = collections.Counter(); samples = 0; same = diff = 0; seen = False; t0 = time.monotonic(); idle = 0; bad = set()
while (idle < 30 if seen else time.monotonic() - t0 < 1500):
    try:
        a = A.request("observe", tries=1); b = B.request("observe", tries=1)
    except Exception:
        idle += 1; time.sleep(1); continue
    if not b.get("tick") or b.get("ended"):
        idle += 1; time.sleep(1); continue
    seen = True; idle = 0
    if a.get("tick") == b.get("tick"):
        for pa in a["players"]:
            pb = next(p for p in b["players"] if p["owner"] == pa["owner"])
            for x, y in zip(pa.get("deck") or (), pb.get("deck") or ()):
                if x["cardId"] == 28000006 and x["commandCardId"] != 28000006: continue
                if x["cardParameter"] == y["cardParameter"]: same += 1
                else: diff += 1; bad.add((x["cardId"], hex(x["cardParameter"]), hex(y["cardParameter"])))
    for pa in a["players"]:
        for x in pa.get("deck") or ():
            if x["cardId"] == 28000006 and x["commandCardId"] != 28000006:
                f = B.request("pfield %d" % pa["owner"], tries=1).get("fields") or []
                samples += 1
                for off, cid in f:
                    if cid == x["commandCardId"]: hits[off] += 1
                print("mirror owner", pa["owner"], "copies", x["commandCardId"], "cost", x["cost"],
                      "fields with that card:", [o for o, c in f if c == x["commandCardId"]], flush=True)
    time.sleep(1.0)
print("cardParameter same", same, "diff", diff, sorted(bad)[:8])
print("mirror samples", samples, "offset hits", hits.most_common(5))
