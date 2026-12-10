"""Shared name / unit facts for the model adapters (issues #4 and #7).

The probe reports, for every board object, the *card* that created it (`card_id`)
and the object's own data id (`native_data_global_id`). The models were trained on
*unit* names (Skeleton, not Skeletons; Bat, not Bats; FireballSpell for a Fireball
projectile ...), so the adapters must name entities from the object's own id and
fall back to the card's summoned unit only when that id is unknown.

Everything here is read from native_runner/data/competitive (read-only, local).
"""
from __future__ import annotations

import gzip
import json
from functools import lru_cache
from pathlib import Path
from typing import Any

SONDE = Path(__file__).resolve().parent.parent
DATA = SONDE / "native_runner" / "data" / "competitive"


def _load(name: str) -> dict:
    path = DATA / name
    if not path.exists():
        return {}
    try:
        return json.loads(gzip.open(path, "rb").read())
    except Exception:
        return {}


@lru_cache(maxsize=1)
def _tables() -> dict[str, Any]:
    specs = _load("card_specs.json.gz").get("specs") or []
    cat = (_load("model_catalogs.json.gz").get("catalogs") or {}).get("entity_archetype_catalog") or {}
    proj = (_load("projectiles.json.gz").get("global_id_registry") or {}).get("projectile_entries") or {}

    card_name: dict[int, str] = {}
    card_unit: dict[str, str] = {}
    card_radius: dict[str, float] = {}
    card_kind: dict[str, str] = {}
    card_places: dict[str, set[str]] = {}
    for s in specs:
        nm = s.get("name")
        cid = s.get("card_id")
        if not nm:
            continue
        if cid is not None:
            card_name[int(cid)] = str(nm)
        a = s.get("attributes") or {}
        kind = str(s.get("kind") or "")
        card_kind[nm] = kind
        forms = [str(f) for f in (s.get("summoned_forms") or ()) if f]
        unit = (forms[0] if forms else None) or a.get("SummonCharacter") or a.get("Projectile") or a.get("AreaEffectObject")
        if not unit and kind == "building":
            unit = nm
        card_unit[nm] = str(unit) if unit else str(nm)
        placed = {str(nm), card_unit[nm]} | set(forms)
        for key in ("SummonCharacter", "Projectile", "AreaEffectObject"):
            if a.get(key):
                placed.add(str(a[key]))
        card_places[nm] = placed
        try:
            r = float(s.get("radius_tiles") or 0.0)
        except (TypeError, ValueError):
            r = 0.0
        if r > 0:
            card_radius[nm] = r * 1000.0

    gid_name: dict[int, str] = {}
    for gid, nm in cat.get("character_global_ids") or ():
        gid_name[int(gid)] = str(nm)
    for nm, gid in proj.items():
        try:
            gid_name.setdefault(int(gid), str(nm))
        except (TypeError, ValueError):
            pass

    airborne: dict[str, bool] = {}
    radius_by_key: dict[str, float] = {}
    for md in cat.get("archetype_metadata") or ():
        key = str(md.get("archetype_key") or "")
        if md.get("is_airborne_known"):
            airborne[key] = bool(md.get("is_airborne"))
        if md.get("projectile_radius_known") and md.get("projectile_radius_tiles"):
            radius_by_key[key] = float(md["projectile_radius_tiles"]) * 1000.0

    return dict(card_name=card_name, card_unit=card_unit, card_places=card_places, card_radius=card_radius, card_kind=card_kind,
                gid_name=gid_name, airborne=airborne, radius_by_key=radius_by_key)


def card_name(card_id: Any) -> str | None:
    try:
        return _tables()["card_name"].get(int(card_id))
    except (TypeError, ValueError):
        return None


def card_unit(card: str | None) -> str | None:
    """Unit a card puts on the board (Skeletons -> Skeleton, Fireball -> FireballSpell)."""
    if not card:
        return None
    return _tables()["card_unit"].get(card, card)


def entity_unit_name(entity: Any) -> str | None:
    """Unit/character name of a board entity: own data id first, then the card's summoned unit."""
    t = _tables()
    gid = getattr(entity, "native_data_global_id", None)
    if gid:
        try:
            nm = t["gid_name"].get(int(gid))
        except (TypeError, ValueError):
            nm = None
        if nm:
            return nm
    return card_unit(card_name(getattr(entity, "card_id", None)))


def entity_card_name(entity: Any) -> str | None:
    """Card that created a board entity (for opponent play tracking)."""
    return card_name(getattr(entity, "card_id", None))


def is_airborne(unit: str | None, gid: Any = None) -> bool:
    if not unit:
        return False
    a = _tables()["airborne"]
    v = a.get(f"form:{unit}")
    if v is None and gid:
        v = a.get(f"projectile:{gid}") or a.get(f"area:{gid}")
    return bool(v)


def effect_radius(unit: str | None, card: str | None, gid: Any = None) -> float:
    """Area radius in world units (1 tile = 1000) for spells/areas, else 0."""
    t = _tables()
    if gid:
        for pre in ("area", "projectile"):
            r = t["radius_by_key"].get(f"{pre}:{gid}")
            if r:
                return r
    if card and t["card_kind"].get(card) == "spell":
        return t["card_radius"].get(card, 0.0)
    return 0.0


def is_card_own_object(card: str | None, unit: str | None) -> bool:
    """True when `unit` is an object the card itself puts down (a play), not a spawn/death unit/troop projectile."""
    if not card:
        return False
    if not unit:
        return True
    for placed in _tables()["card_places"].get(card, {card}):
        if unit == placed or unit.startswith(placed) or placed.startswith(unit):
            return True
    return False
