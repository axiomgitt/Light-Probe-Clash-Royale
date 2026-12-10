"""Enregistre pendant un match : cardParameter sonde vs lecteur + evolutions/capacites du lecteur,
et toutes les 8 s la vue riche de la sonde (capacites). Sortie JSONL (argument 1)."""
import sys, json, time, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2] / "agent"))
import light_bridge as lb
out = open(sys.argv[1], "w", encoding="utf-8")
A = lb.Probe("127.0.0.1", int(sys.argv[2]), timeout=8); B = lb.Probe("127.0.0.1", int(sys.argv[3]), timeout=5)
last_rich = 0.0; idle = 0; seen = False; t0 = time.monotonic()
while (idle < 40 if seen else time.monotonic() - t0 < 600):
    try:
        b = B.request("observe-atomic", tries=2)
        a = A.request("observe", tries=2)
    except Exception as e:
        idle += 1; time.sleep(1); continue
    o = b.get("ordinary") or {}
    if not o.get("tick") or o.get("ended"):
        idle += 1; time.sleep(1); continue
    idle = 0; seen = True
    rec = {"tA": a.get("tick"), "tB": o.get("tick"), "A": {p["owner"]: p.get("deck") for p in a.get("players", [])},
           "B": {p["owner"]: p.get("deck") for p in o.get("players", [])},
           "handA": {p["owner"]: p.get("hand") for p in a.get("players", [])},
           "rB": (b.get("rich") or {}).get("players")}
    if time.monotonic() - last_rich > 8:
        try:
            ra = A.request("observe-atomic", tries=1)
            rec["rA"] = (ra.get("rich") or {}).get("players"); rec["rA_tick"] = (ra.get("ordinary") or {}).get("tick")
        except Exception as e:
            rec["rA_err"] = str(e)
        last_rich = time.monotonic()
    out.write(json.dumps(rec) + "\n"); out.flush()
    time.sleep(0.7)
print("done")
