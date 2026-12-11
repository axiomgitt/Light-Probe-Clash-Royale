"""Rapport de defense d'une partie, a partir de decisions.jsonl.

Mesures :
- attaques : une troupe ennemie entre dans ma moitie de terrain (fin quand ma moitie est vide 3 s) ;
- temps de reaction : debut de l'attaque -> premiere carte posee par l'IA ;
- attaques sans reponse : l'IA n'a rien pose pendant toute l'attaque ;
- PV perdus en attente : PV de mes tours perdus pendant que l'IA attendait avec >= 4 d'elixir
  et qu'une troupe ennemie etait pres d'une de mes tours.

Usage : python defense_report.py <dossier de partie ou de session> [...]
"""
from __future__ import annotations

import json
import statistics
import sys
from pathlib import Path

ENOUGH_ELIXIR = 4.0
CALM_S = 3.0
JUST_BEFORE_S = 2.0       # une carte posee si peu avant l'attaque y repond deja


def _played(r: dict) -> bool:
    return any("PLAY_CARD" in str(a.get("kind")) for a in r.get("actions", ()))


def _hp_total(r: dict, keys: set[str]) -> float:
    hp = r.get("tower_hp") or {}
    return sum(float(hp.get(k, 0.0)) for k in keys)


def analyse(decisions: Path) -> dict | None:
    rows = [json.loads(l) for l in decisions.read_text("utf-8").splitlines() if l.strip()]
    rows = [r for r in rows if "error" not in r and "threats" in r]
    if not rows:
        return None
    keys = set().union(*((r.get("tower_hp") or {}).keys() for r in rows))
    attacks, cur, calm_since = [], None, None
    lost_waiting = lost_total = 0.0
    prev = last_play = None
    for r in rows:
        t = r["t"]
        if _played(r):
            last_play = t
        if prev is not None:
            drop = max(0.0, _hp_total(prev, keys) - _hp_total(r, keys))
            lost_total += drop
            if (not _played(prev) and prev.get("threats_near", 0) > 0
                    and prev.get("effective_elixir", prev.get("elixir", 0)) >= ENOUGH_ELIXIR):
                lost_waiting += drop
            if cur is not None:
                cur["hp_lost"] += drop
        if r["threats"] > 0:
            calm_since = None
            if cur is None:
                cur = {"start": t, "tick": r["tick"],
                       "first_play": t if last_play is not None and t - last_play <= JUST_BEFORE_S else None, "hp_lost": 0.0,
                       "elixir": r.get("elixir", 0.0), "max_threats": 0, "lanes": [0, 0]}
            cur["max_threats"] = max(cur["max_threats"], r["threats"])
            for i, n in enumerate(r.get("threat_lanes") or (0, 0)):
                cur["lanes"][i] = max(cur["lanes"][i], n)
        elif cur is not None:
            calm_since = calm_since or t
            if t - calm_since >= CALM_S:
                attacks.append(cur)
                cur, calm_since = None, None
        if cur is not None and cur["first_play"] is None and _played(r):
            cur["first_play"] = t
        prev = r
    if cur is not None:
        attacks.append(cur)
    reactions = [a["first_play"] - a["start"] for a in attacks if a["first_play"] is not None]
    unanswered = [a for a in attacks if a["first_play"] is None]
    res_file = decisions.with_name("result.json")
    result = json.loads(res_file.read_text("utf-8")) if res_file.exists() else {}
    return {
        "match": decisions.parent.name,
        "won": result.get("won"),
        "attacks": len(attacks),
        "reaction_median_s": round(statistics.median(reactions), 1) if reactions else None,
        "reaction_slow_count": sum(1 for x in reactions if x > 4.0),
        "unanswered": len(unanswered),
        "unanswered_hp_lost": round(sum(a["hp_lost"] for a in unanswered)),
        "tower_hp_lost": round(lost_total),
        "hp_lost_while_waiting": round(lost_waiting),
        "worst": sorted(({"tick": a["tick"], "hp_lost": round(a["hp_lost"]),
                          "reaction_s": (round(a["first_play"] - a["start"], 1) if a["first_play"] else None),
                          "elixir": round(a["elixir"], 1), "troupes": a["max_threats"],
                          "voie": ("gauche" if a["lanes"][0] >= a["lanes"][1] else "droite")}
                         for a in attacks), key=lambda a: -a["hp_lost"])[:3],
    }


def format_report(rep: dict) -> str:
    won = {True: "win", False: "loss"}.get(rep["won"], "?")
    lines = [
        f"[DEFENSE] {rep['match']} ({won}): {rep['attacks']} enemy attacks, "
        f"median reaction {rep['reaction_median_s'] if rep['reaction_median_s'] is not None else '-'} s, "
        f"{rep['reaction_slow_count']} reactions > 4 s, {rep['unanswered']} unanswered attacks",
        f"[DEFENSE] tower HP lost: {rep['tower_hp_lost']}, of which {rep['hp_lost_while_waiting']} "
        f"while the AI waited with >= {ENOUGH_ELIXIR:.0f} elixir",
    ]
    for w in rep["worst"]:
        if w["hp_lost"] > 0:
            lane = {"gauche": "left", "droite": "right"}.get(w["voie"], w["voie"])
            lines.append(f"[DEFENSE]   tick {w['tick']} {lane} lane: {w['troupes']} troop(s), "
                         f"{w['hp_lost']} HP lost, reaction "
                         f"{str(w['reaction_s']) + ' s' if w['reaction_s'] is not None else 'NONE'}, "
                         f"elixir {w['elixir']}")
    return "\n".join(lines)


def write_report(match_dir: Path) -> str | None:
    rep = analyse(match_dir / "decisions.jsonl")
    if rep is None:
        return None
    (match_dir / "defense.json").write_text(json.dumps(rep, indent=2), "utf-8")
    return format_report(rep)


if __name__ == "__main__":
    for arg in sys.argv[1:]:
        for f in sorted(Path(arg).rglob("decisions.jsonl")):
            text = write_report(f.parent)
            print(text or f"{f.parent.name}: no defense data (match played before the measurement existed)")
