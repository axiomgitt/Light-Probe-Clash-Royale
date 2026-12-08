"""Public catalog facts for the pinned build: card costs, ability costs, unit kinds.

Everything here is static game data any player can look up. It lets replay and
live observations fill `flying`/`kind` on entities and lets the public play
tracker charge card and ability costs. Unknown names stay unknown.
"""
from functools import lru_cache
import json
import math
from pathlib import Path
import re

CATALOG = Path(__file__).resolve().parents[1]/'generated/engine_catalog.json'
TROOP, BUILDING, TOWER = 0, 1, 2
CROWN_TOWERS = ('KingTower', 'PrincessTower')
# Champions whose ability names do not contain the card name.
CHAMPION_ABILITIES = {'ArcherQueen': 'ArcherQueenRapid', 'GoldenKnight': 'GoldenKnightChain',
                      'SkeletonKing': 'SkeletonKing', 'MightyMiner': 'MightyMinerLaneSwitch',
                      'Monk': 'Deflect', 'LittlePrince': 'ChampGuardianAbility',
                      'BossBandit': 'BossBandit_ability', 'Goblinstein': 'goblinstein_ability'}


def _key(name):
    return re.sub(r'(_?hero)?(_?ability)?$', '', name.lower().replace('_hero_', '_')).replace('_', '')


@lru_cache(maxsize=1)
def catalog(path=CATALOG):
    data = json.loads(Path(path).read_bytes())
    costs = {name: row['fields']['ManaCost'] for name, row in data['cards'].items()
             if type(row.get('fields', {}).get('ManaCost')) in (int, float)}
    abilities = {name.split('.', 1)[1]: row['fields'].get('ManaCost')
                 for name, row in data['definitions'].items() if name.startswith('ABILITY.')}
    by_key = {_key(name): cost for name, cost in abilities.items()}
    ability_costs = {}
    for card in costs:
        champion = CHAMPION_ABILITIES.get(card)
        cost = abilities.get(champion) if champion else by_key.get(card.lower())
        if type(cost) in (int, float):ability_costs[card] = cost
    units, families = {}, {}
    for name, row in data['definitions'].items():
        family, _, unit = name.partition('.')
        if family not in ('CHARACTER', 'BUILDING', 'EXT') or not unit:continue
        fields = row['fields']
        if family == 'EXT' and 'Hitpoints' not in fields:continue
        families[unit] = family
        units[unit] = {'flying': bool(fields.get('FlyingHeight')), 'kind': TROOP,
                       'attacks_air': bool(fields.get('AttacksAir')),
                       'buildings_only': bool(fields.get('TargetOnlyBuildings'))}
    for unit, family in families.items():
        # Evolution/hero variants (EXT) keep their base unit's kind.
        base = re.sub(r'(_EV\d+|Hero)$', '', unit)
        family = families.get(base, family) if family == 'EXT' else family
        units[unit]['kind'] = BUILDING if family == 'BUILDING' else TROOP
    for tower in CROWN_TOWERS:
        units.setdefault(tower, {'flying': False, 'kind': TOWER, 'attacks_air': True, 'buildings_only': False})
        units[tower]['kind'] = TOWER
    return {'costs': costs, 'ability_costs': ability_costs, 'units': units,
            'folded': {name.lower(): name for name in units}}


def unit(name):
    """Static facts for one engine unit type, or None when the name is unknown."""
    if not isinstance(name, str):return None
    data = catalog();units = data['units']
    for candidate in (name, re.sub(r'_EV\d+$', '', name)):
        found = units.get(candidate) or units.get(data['folded'].get(candidate.lower(), ''))
        if found is not None:return found
    return None


# Own cards the model sees as another card (deck config 'aliases'): the executor keeps the real card, its cost
# and its slot. BarbLog -> Log (trained without Barbarian Barrel); MinionGiant -> BabyDragon (newer than the
# training data; same cost, also a ranged flier).
MODEL_CARD_ALIASES = {'BarbLog': 'Log', 'MinionGiant': 'BabyDragon'}


def check_card_aliases(aliases):
    """The aliases as a dict, or ValueError for one outside MODEL_CARD_ALIASES."""
    aliases = dict(aliases or {})
    if any(MODEL_CARD_ALIASES.get(k) != v for k, v in aliases.items()):raise ValueError('unsupported own-card alias')
    return aliases


UNTRAINED_HERO_FORMS = Path(__file__).resolve().parents[1]/'generated/untrained_hero_forms.json'


@lru_cache(maxsize=1)
def _untrained_hero_forms():
    return json.loads(UNTRAINED_HERO_FORMS.read_bytes())


def trained_form(name):
    """The unit name the v3 model knows: hero units it never trained on show as their base unit
    (Electro Wizard Hero -> ElectroWizard); non-combat hero objects give None (left off the
    board). Every other name is returned unchanged."""
    table = _untrained_hero_forms()
    if name in table['drop']:return None
    return table['alias'].get(name, name)


ASSUMED_LEVEL = 16  # every unit is treated as max level
LEVEL_ANCHORS = Path(__file__).resolve().parents[1]/'generated/level_anchors.json'
# Anchors from the crforge boards Buttercup trained on (game data 16.635.3).
LEVEL_ANCHORS_CRFORGE = Path(__file__).resolve().parents[1]/'generated/level_anchors_crforge.json'


@lru_cache(maxsize=4)
def level_anchors(path=LEVEL_ANCHORS):
    """Per unit type, one (max hp, level) pair from training boards."""
    return json.loads(Path(path).read_bytes())


def level_from_max_hp(name, max_hp, path=LEVEL_ANCHORS):
    """Card level a visible max hp implies (hp grows ~10% per level), or None when it cannot be told.

    `path`: the anchors of the boards the model trained on.
    """
    if not isinstance(name, str) or not max_hp or max_hp <= 0:return None
    data = level_anchors(path);anchors = data['anchors']
    anchor = anchors.get(name) or anchors.get(re.sub(r'_EV\d+$', '', name))
    if anchor is None:return None
    level = anchor['level']+round(math.log(max_hp/anchor['max_hp'])/math.log(data['growth_per_level']))
    return level if 1 <= level <= 16 else None


# Tower troops' tower buildings. Training boards simulate them as princess towers,
# so both training and live entities use that one name, whatever the live registry calls them.
TOWER_TROOP_BUILDINGS = frozenset({'DaggerDuchess', 'ChefTower', 'Cannoneer'})
# A tower troop's King Tower is treated as KingTower.
TOWER_TROOP_KINGS = frozenset({'ChefTowerKing'})


def annotate_entities(entities):
    """Fill flying/kind on entities whose type is known; level stays if given, else the assumed level."""
    result = []
    for entity in entities:
        if entity.get('type') in TOWER_TROOP_BUILDINGS:entity = dict(entity, type='PrincessTower')
        facts = unit(entity.get('type'))
        row = dict(entity, level=entity['level'] if entity.get('level') is not None else ASSUMED_LEVEL)
        if facts is not None:row.update(flying=facts['flying'], kind=facts['kind'])
        result.append(row)
    return result
