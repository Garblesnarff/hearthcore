"""Crafted gear planner: which gear and enchants the guild's professions can make for whom, and what it takes.

Read-only and deterministic, no model calls. Recipes come from the installed server's DBC files, everything else from
the game database. Item scoring and equip legality are shared with gear_ambition.py.
"""
from __future__ import annotations

import os
import re
import struct
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .core import Invalid, profile, profiles
from .dungeons import CLASS_ID_TO_NAME
from .gear_ambition import (
    INVTYPE_TO_SLOTS,
    WOW_EQUIP_SLOT_MAP,
    CatalogItem,
    can_character_equip_item,
    decode_item_template_row,
    score_item_for_role,
)

CRAFT_SKILLS = {164: "Blacksmithing", 165: "Leatherworking", 197: "Tailoring", 202: "Engineering",
                333: "Enchanting", 755: "Jewelcrafting", 773: "Inscription"}
OWNER_ACCOUNTS = ("WONKY",)
EXCLUDED_ACCOUNTS = ("LOGAN",)
HEIRLOOM = 7
DEFAULT_PLAYERBOTS_CONF = (Path.home() / "AzerothCore" / "azerothcore-wotlk" / "env" / "dist" / "etc" / "modules"
                           / "playerbots.conf")
MIN_GAIN = 3.0          # below this a craft is not worth the materials
LEVEL_LOOKAHEAD = 2     # also suggest gear the wearer can put on within this many levels
CRAFT_DEPTH = 3         # intermediate crafts (cloth -> bolt) followed when listing missing materials

# Spell.dbc field indexes (3.3.5a, 234 fields)
_REAGENT, _REAGENT_COUNT, _EQUIP_CLASS, _EQUIP_SUBCLASSES, _EQUIP_INVTYPES = 52, 60, 68, 69, 70
_ATTR_EX2, _BASE_LEVEL = 6, 38
_OWN_ITEM_ONLY = 0x2000
_SHIELD_MASK = 1 << 6
_BODY_ARMOR = frozenset({1, 3, 4, 5, 6, 7, 8, 9, 10, 20})
_ARMOR_TOKENS = {"cloth": 1, "leather": 2, "mail": 3, "plate": 4}
_NOT_WEAPONS = frozenset({14, 20})           # tools and fishing poles held in the weapon slot
_BAG_SLOTS = range(19, 23)
BAG_TARGET = 10                              # owner rule: every companion's four bags hold at least this many
_EFFECT, _EFFECT_BASE, _EFFECT_ITEM, _EFFECT_TRIGGER, _NAME = 71, 80, 107, 116, 136
_EFFECT_CREATE_ITEM, _EFFECT_LEARN_SPELL, _EFFECT_ENCHANT_ITEM = 24, 36, 53


@dataclass(frozen=True)
class Recipe:
    spell: int
    skill: int
    name: str
    product: int = 0                             # 0 for an enchant
    made: int = 1
    reagents: tuple[tuple[int, int], ...] = ()
    enchant_slots: tuple[str, ...] = ()
    grey: int = 0                                # skill value from which the recipe gives no more skill
    item_class: int = 0                          # enchants: required item class, subclass mask, minimum item level
    subclasses: int = 0
    min_item_level: int = 0
    own_only: bool = False
    auto: bool = False                           # learned with the profession itself, so not saved per character


@dataclass
class Member:
    guid: int
    name: str
    class_id: int
    race_id: int
    level: int
    role: str
    skills: dict[int, int]
    known: set[int]
    equipped: dict[str, tuple[int, bool, bool]]   # slot -> (item, has random stats, is enchanted)
    held: dict[int, int]                          # bags and personal bank
    owner: bool = False
    skill_max: dict[int, int] = field(default_factory=dict)
    armor: tuple[str, ...] = ("best",)            # bots only: AiPlayerbot.Companion.ArmorTypes.<Name>
    bags: list[int] = field(default_factory=list)  # equipped bag items
    online: bool = True


@dataclass
class Suggestion:
    wearer: str
    slot: str
    item: CatalogItem
    crafter: str
    recipe: Recipe
    how: str                 # known | trainer | pattern
    skill_rank: int
    gain: float
    replaces: CatalogItem | None
    unsure: bool             # the replaced item has random stats the score cannot see
    bot_will_craft: bool = True
    later: bool = False      # the wearer needs more levels first


# ---------------------------------------------------------------------------- recipes from DBC

def _read_dbc(path: Path) -> tuple[bytes, int, int, int]:
    data = path.read_bytes()
    magic, records, fields, size, _ = struct.unpack_from("<4sIIII", data)
    if magic != b"WDBC":
        raise Invalid(f"Not a DBC file: {path}")
    return data, records, fields, size


def dbc_dir() -> Path:
    return Path(os.getenv("HEARTHCORE_DBC_DIR") or Path.home() / "AzerothCore" / "azerothcore-wotlk" / "ip-dbc")


def load_recipes(directory: Path) -> tuple[dict[int, Recipe], dict[int, int]]:
    """({recipe spell: Recipe}, {teaching spell: recipe spell}) for the gear-making professions."""
    ability_path, spell_path = directory / "SkillLineAbility.dbc", directory / "Spell.dbc"
    for path in (ability_path, spell_path):
        if not path.is_file():
            raise Invalid(f"Missing {path} (set HEARTHCORE_DBC_DIR to the server's DBC folder)")

    data, records, fields, size = _read_dbc(ability_path)
    skill_of: dict[int, int] = {}
    grey_at: dict[int, int] = {}
    automatic: set[int] = set()
    for i in range(records):
        ability = struct.unpack_from("<11i", data, 20 + i * size)
        skill, spell = ability[1], ability[2]
        if skill in CRAFT_SKILLS:
            skill_of[spell] = skill
            grey_at[spell] = ability[10]
            if ability[9] == 1:
                automatic.add(spell)

    data, records, fields, size = _read_dbc(spell_path)
    strings = 20 + records * size
    recipes: dict[int, Recipe] = {}
    teaches: dict[int, int] = {}
    for i in range(records):
        offset = 20 + i * size
        spell = struct.unpack_from("<i", data, offset)[0]
        effects = struct.unpack_from("<3i", data, offset + _EFFECT * 4)
        if _EFFECT_LEARN_SPELL in effects:
            taught = struct.unpack_from("<3i", data, offset + _EFFECT_TRIGGER * 4)[effects.index(_EFFECT_LEARN_SPELL)]
            if taught in skill_of:
                teaches[spell] = taught
        if spell not in skill_of:
            continue
        row = struct.unpack_from(f"<{fields}i", data, offset)
        start = strings + row[_NAME]
        name = data[start:data.index(b"\0", start)].decode("utf-8", "replace")
        reagents = tuple((row[_REAGENT + n], row[_REAGENT_COUNT + n]) for n in range(8)
                         if row[_REAGENT + n] > 0 and row[_REAGENT_COUNT + n] > 0)
        if _EFFECT_CREATE_ITEM in effects:
            n = effects.index(_EFFECT_CREATE_ITEM)
            if row[_EFFECT_ITEM + n] > 0:
                recipes[spell] = Recipe(spell, skill_of[spell], name, product=row[_EFFECT_ITEM + n],
                                        made=max(1, row[_EFFECT_BASE + n] + 1), reagents=reagents,
                                        grey=grey_at[spell], auto=spell in automatic)
        elif _EFFECT_ENCHANT_ITEM in effects:
            slots = enchant_slots(row[_EQUIP_CLASS], row[_EQUIP_INVTYPES], row[_EQUIP_SUBCLASSES])
            if slots:
                recipes[spell] = Recipe(spell, skill_of[spell], name, reagents=reagents, enchant_slots=slots,
                                        grey=grey_at[spell], item_class=row[_EQUIP_CLASS],
                                        subclasses=row[_EQUIP_SUBCLASSES], min_item_level=row[_BASE_LEVEL],
                                        own_only=bool(row[_ATTR_EX2] & _OWN_ITEM_ONLY), auto=spell in automatic)
    return recipes, teaches


def enchant_slots(item_class: int, inventory_types: int, subclasses: int = 0) -> tuple[str, ...]:
    """Equipment slots an enchant can go on, from the spell's required item class and inventory type mask."""
    if item_class == 2:
        return ("main_hand", "off_hand")
    if item_class != 4:
        return ()
    if not inventory_types and subclasses == _SHIELD_MASK:
        return ("off_hand",)
    found: list[str] = []
    for inventory_type, slots in INVTYPE_TO_SLOTS.items():
        if inventory_types & (1 << inventory_type):
            found.extend(s for s in slots if s not in found)
    return tuple(found)


def enchant_fits(recipe: Recipe, item: CatalogItem) -> bool:
    if item.item_class != recipe.item_class or item.item_level < recipe.min_item_level:
        return False
    if recipe.subclasses and not recipe.subclasses & (1 << item.item_subclass):
        return False
    return True


def armor_types(conf: Path) -> dict[str, tuple[str, ...]]:
    """{lowercase companion name: allowed armour tokens} from the server's playerbots.conf (empty when unreadable)."""
    if not conf.is_file():
        return {}
    found = {}
    for line in conf.read_text(encoding="utf-8", errors="replace").splitlines():
        match = re.match(r'\s*AiPlayerbot\.Companion\.ArmorTypes\.(\w+)\s*=\s*"?([^"#]*)', line)
        if match:
            tokens = tuple(t.strip().lower() for t in match.group(2).split(",") if t.strip())
            found[match.group(1).lower()] = tokens or ("best",)
    return found


def best_armor(class_id: int, level: int, every_class: bool | None = None) -> int:
    """The server's BestArmorSubclass. Servers without gear-order support only cover warriors, paladins, hunters and
    rogues (0 otherwise); HEARTHCORE_GEAR_ORDERS=1 says the server has the rule for every class."""
    if every_class is None:
        every_class = os.getenv("HEARTHCORE_GEAR_ORDERS", "").strip() == "1"
    if class_id in (1, 2):
        return 3 if level < 40 else 4
    if class_id == 3:
        return 2 if level < 40 else 3
    if class_id == 4:
        return 2
    if not every_class:
        return 0
    if class_id == 7:
        return 2 if level < 40 else 3
    return {5: 1, 6: 4, 8: 1, 9: 1, 11: 2}.get(class_id, 0)


def armor_type_allowed(member: Member, item: CatalogItem) -> bool:
    """True when item's armor subclass is on the companion's ArmorTypes list (or item is not body armor)."""
    if item.item_class != 4 or item.inventory_type not in _BODY_ARMOR:
        return True
    best = best_armor(member.class_id, member.level)
    return any((t == "best" and best and item.item_subclass == best) or _ARMOR_TOKENS.get(t) == item.item_subclass
               for t in member.armor)


def bot_would_wear(member: Member, item: CatalogItem, items: dict[int, CatalogItem],
                   *, allow_empty_slot_fallback: bool = True) -> bool:
    """The server's companion equip rules (CompanionBotMgr::CanEquip): armour type (with Engineering
    goggles & optional empty-slot lower-armor fallback) and never replacing an heirloom."""
    candidates = INVTYPE_TO_SLOTS.get(item.inventory_type, ())
    if item.item_class == 4 and item.inventory_type in _BODY_ARMOR:
        best = best_armor(member.class_id, member.level)
        armor_ok = armor_type_allowed(member, item)
        is_eng_goggles = (item.inventory_type == 1 and item.required_skill == 202 and member.skills.get(202, 0) > 0)
        slot_empty = (allow_empty_slot_fallback and bool(best) and 1 <= item.item_subclass < best
                      and bool(candidates) and all(slot not in member.equipped for slot in candidates))
        if not (armor_ok or is_eng_goggles or slot_empty):
            return False
    return not any((worn := member.equipped.get(slot)) and (old := items.get(worn[0])) and old.quality == HEIRLOOM
                   for slot in candidates)


def bot_will_craft(member: Member, recipe: Recipe) -> bool:
    """A companion crafts only while the recipe can still raise its skill (CompanionCraft::SkillGap, grey recipes)."""
    value = member.skills.get(recipe.skill, 0)
    target = min(5 * member.level, member.skill_max.get(recipe.skill, 0))
    return value < target and (not recipe.grey or value < recipe.grey)


# ---------------------------------------------------------------------------- planning (pure)

def knows(member: Member, recipe: Recipe) -> bool:
    return recipe.spell in member.known or (recipe.auto and member.skills.get(recipe.skill, 0) > 0)


def how_available(member: Member, recipe: Recipe, trainer: dict[int, tuple[int, int]],
                  patterns: dict[int, list[tuple[int, int]]], bank: dict[int, int]) -> tuple[str, int] | None:
    """How a member can make a recipe today: known, trainable now, or from a pattern in reach."""
    skill = member.skills.get(recipe.skill, 0)
    if skill <= 0:
        return None
    if knows(member, recipe):
        return "known", 0
    if recipe.spell in trainer:
        rank, level = trainer[recipe.spell]
        if skill >= rank and member.level >= level:
            return "trainer", rank
    for item, rank in patterns.get(recipe.spell, ()):
        if skill >= rank and (member.held.get(item, 0) or bank.get(item, 0)):
            return "pattern", rank
    return None


def _score(item: CatalogItem, member: Member) -> float:
    return score_item_for_role(item, class_id=member.class_id, role=member.role, level=member.level)[0]


def slot_gain(member: Member, item: CatalogItem, slot: str,
              items: dict[int, CatalogItem]) -> tuple[float, CatalogItem | None, bool] | None:
    """(score gain, replaced item, unsure) for putting item in slot, or None when the slot must not change."""
    affected = [slot]
    if item.inventory_type == 17:
        affected = ["main_hand", "off_hand"]
    for name in affected:
        old = items.get(member.equipped.get(name, (0,))[0])
        if old and old.item_class == 2 and old.item_subclass in _NOT_WEAPONS:
            return None
    main = member.equipped.get("main_hand")
    if slot == "off_hand" and main and main[0] in items and items[main[0]].inventory_type == 17:
        return None
    current, replaced, unsure = 0.0, None, False
    for name in affected:
        worn = member.equipped.get(name)
        if not worn:
            continue
        old = items.get(worn[0])
        if old is None:
            return None
        if old.quality == HEIRLOOM:      # owner rule: heirlooms stay until a real replacement is chosen
            return None
        current += _score(old, member)
        replaced = replaced or old
        unsure = unsure or worn[1]
    return _score(item, member) - current, replaced, unsure


def suggest_gear(members: list[Member], recipes: dict[int, Recipe], items: dict[int, CatalogItem],
                 trainer: dict[int, tuple[int, int]], patterns: dict[int, list[tuple[int, int]]],
                 bank: dict[int, int], can_make: Callable[[Member], bool] = lambda m: True) -> list[Suggestion]:
    """The best craftable upgrade per wearer and slot, from the crafters `can_make` allows."""
    makers: list[tuple[Recipe, CatalogItem, Member, str, int]] = []
    for recipe in recipes.values():
        item = items.get(recipe.product)
        if item is None or item.inventory_type not in INVTYPE_TO_SLOTS:
            continue
        for member in filter(can_make, members):
            found = how_available(member, recipe, trainer, patterns, bank)
            if found:
                makers.append((recipe, item, member, found[0], found[1]))
    ready = {"known": 0, "pattern": 1, "trainer": 2}
    # Owners craft whatever they know; a bot first has to be willing to craft the recipe.
    makers.sort(key=lambda m: (not (m[2].owner or bot_will_craft(m[2], m[0])), ready[m[3]], not m[2].owner,
                               -m[2].skills.get(m[0].skill, 0), m[2].name, m[0].spell))

    best: dict[tuple[str, str, bool], Suggestion] = {}
    for wearer in members:
        worn_ids = {w[0] for w in wearer.equipped.values()}
        for recipe, item, crafter, how, rank in makers:
            if item.bonding == 1 and crafter.guid != wearer.guid:   # bind on pickup cannot be mailed or banked
                continue
            if item.entry in worn_ids or wearer.held.get(item.entry):
                continue
            # A bot banks gear it cannot wear yet, so gear ahead of its level is only offered when a person makes it
            # and can hold it back.
            later = item.required_level > wearer.level
            if item.required_level > wearer.level + (LEVEL_LOOKAHEAD if wearer.owner or crafter.owner else 0):
                continue
            if item.required_skill and wearer.skills.get(item.required_skill, 0) < item.required_skill_rank:
                continue
            if not wearer.owner and not bot_would_wear(wearer, item, items, allow_empty_slot_fallback=False):
                continue
            for slot in INVTYPE_TO_SLOTS[item.inventory_type]:
                legal, _ = can_character_equip_item(
                    item, class_id=wearer.class_id, race_id=wearer.race_id, faction="alliance", level=wearer.level,
                    role=wearer.role, target_slot=slot, skills=wearer.skills, known_spells=wearer.known,
                    check_level_now=False)
                if not legal:
                    continue
                found = slot_gain(wearer, item, slot, items)
                if not found or found[0] < MIN_GAIN:
                    continue
                gain, replaced, unsure = found
                key = (wearer.name, "finger" if slot.startswith("finger") else slot, later)
                old = best.get(key)
                # A comparison the score can trust beats a bigger gain against an item it cannot read.
                if old is None or (not unsure, gain) > (not old.unsure, old.gain):
                    best[key] = Suggestion(wearer.name, slot, item, crafter.name, recipe, how, rank,
                                           round(gain, 1), replaced, unsure,
                                           crafter.owner or bot_will_craft(crafter, recipe), later)
    # One copy of an item per wearer, even when it fits two slots.
    # Gear for later is listed only when it beats what can be worn now.
    chosen = [s for (name, slot, later), s in best.items()
              if not later or (name, slot, False) not in best or s.gain > best[(name, slot, False)].gain]
    unique: dict[tuple[str, int], Suggestion] = {}
    for s in sorted(chosen, key=lambda s: (s.later, s.unsure, -s.gain, s.wearer, s.slot)):
        unique.setdefault((s.wearer, s.item.entry), s)
    return list(unique.values())


def missing_materials(recipe: Recipe, crafter: Member, recipes: dict[int, Recipe], stock: dict[int, int],
                      vendor: set[int], depth: int = 0, times: int = 1) -> tuple[dict[int, int], dict[int, int]]:
    """(to farm, to buy from a vendor) to run recipe `times` times. Consumes `stock` as it goes."""
    farm: dict[int, int] = defaultdict(int)
    buy: dict[int, int] = defaultdict(int)
    for item, count in recipe.reagents:
        need = count * times
        used = min(need, stock.get(item, 0))
        stock[item] = stock.get(item, 0) - used
        need -= used
        if not need:
            continue
        if item in vendor:
            buy[item] += need
            continue
        sub = next((r for r in sorted(recipes.values(), key=lambda r: r.spell)
                    if r.product == item and knows(crafter, r) and r.reagents), None)
        if sub is None or depth >= CRAFT_DEPTH:
            farm[item] += need
            continue
        runs = -(-need // sub.made)
        more_farm, more_buy = missing_materials(sub, crafter, recipes, stock, vendor, depth + 1, runs)
        stock[item] = stock.get(item, 0) + runs * sub.made - need
        for key, value in more_farm.items():
            farm[key] += value
        for key, value in more_buy.items():
            buy[key] += value
    return dict(farm), dict(buy)


def missing_enchants(members: list[Member], recipes: dict[int, Recipe], items: dict[int, CatalogItem],
                     trainer: dict[int, tuple[int, int]], patterns: dict[int, list[tuple[int, int]]],
                     bank: dict[int, int]) -> dict[str, dict[str, Any]]:
    """Per enchanter: the enchants they can do today and which members have that slot unenchanted."""
    out: dict[str, dict[str, Any]] = {}
    for crafter in members:
        usable = [r for r in recipes.values()
                  if r.enchant_slots and how_available(crafter, r, trainer, patterns, bank)]
        if not usable:
            continue
        # slot -> {enchants that fit that member's item: members}
        open_slots: dict[str, dict[tuple[str, ...], list[str]]] = defaultdict(lambda: defaultdict(list))
        for wearer in members:
            for slot, (entry, _, enchanted) in wearer.equipped.items():
                item = items.get(entry)
                if enchanted or not item or item.quality == HEIRLOOM:
                    continue
                options = tuple(sorted(r.name for r in usable
                                       if slot in r.enchant_slots and enchant_fits(r, item)
                                       and (not r.own_only or wearer.guid == crafter.guid)))
                if options:
                    open_slots[slot][options].append(wearer.name)
        out[crafter.name] = {slot: {k: sorted(v) for k, v in sorted(groups.items())}
                             for slot, groups in sorted(open_slots.items())}
    return out


def plan_bags(state: dict[str, Any], recipes: dict[int, Recipe], target: int = BAG_TARGET) -> dict[str, Any]:
    """How many bags the companions lack to carry four of at least `target` slots, and what making them takes."""
    sizes = state.get("bag_sizes", {})
    short = {m.name: 4 - sum(sizes.get(b, ("", 0))[1] >= target for b in m.bags)
             for m in state["members"] if not m.owner}
    short = {name: min(4, n) for name, n in short.items() if n > 0}
    # Spare big bags in the guild bank are picked up by themselves.
    in_bank = sum(n for entry, n in state["bank"].items() if sizes.get(entry, ("", 0))[1] >= target)
    wanted = max(0, sum(short.values()) - in_bank)
    plan: dict[str, Any] = {"target": target, "bots": len(short), "needed": sum(short.values()), "in_bank": in_bank,
                            "to_craft": wanted, "short": dict(sorted(short.items()))}
    options = []
    for recipe in recipes.values():
        if sizes.get(recipe.product, ("", 0))[1] < target:
            continue
        for maker in state["members"]:
            if knows(maker, recipe):
                weight = sum(count for _, count in recipe.reagents)
                options.append((not maker.owner, weight, maker.name, recipe.spell, maker, recipe))
    if not options or not wanted:
        return plan
    *_, maker, recipe = min(options, key=lambda o: o[:4])
    stock = dict(state["bank"])
    for entry, count in maker.held.items():
        stock[entry] = stock.get(entry, 0) + count
    farm, buy = missing_materials(recipe, maker, recipes, stock, state["vendor"], times=wanted)
    plan.update(item_entry=recipe.product, item=sizes[recipe.product][0], crafter=maker.name, recipe=recipe,
                farm=farm, buy=buy,
                held_by_others={entry: sum(m.held.get(entry, 0) for m in state["members"] if m is not maker)
                                for entry in farm})
    return plan


# ---------------------------------------------------------------------------- database

_ITEM_COLUMNS = ("entry", "name", "ItemLevel", "RequiredLevel", "Quality", "class", "subclass", "InventoryType",
                 "AllowableClass", "AllowableRace", "bonding", "maxcount", "Flags", "FlagsExtra",
                 "ItemLimitCategory", "RequiredSkill", "RequiredSkillRank", "RequiredReputationFaction",
                 "RequiredReputationRank", "armor", "delay", "dmg_min1", "dmg_min2", "dmg_max1", "dmg_max2",
                 *(f"stat_type{i}" for i in range(1, 11)), *(f"stat_value{i}" for i in range(1, 11)))


def _ids(values: Iterable[int]) -> str:
    return ",".join(str(int(v)) for v in sorted(set(values))) or "0"


def _role_for(name: str) -> str:
    """The companion profile's role; characters without a profile (the owners) are scored as damage dealers."""
    slug = name.lower()
    return (profile(slug).get("primary_role") if slug in profiles() else "") or "damage"


def fetch_items(run_sql: Callable[[str], list[list[Any]]], wanted: Iterable[int]) -> dict[int, CatalogItem]:
    columns = ", ".join(f"`{c}`" for c in _ITEM_COLUMNS)
    items = {}
    for r in run_sql(f"SELECT {columns} FROM acore_world.item_template WHERE entry IN ({_ids(wanted)});"):
        item = decode_item_template_row(dict(zip(_ITEM_COLUMNS, r)))
        items[item.entry] = item
    return items


def fetch_state(run_sql: Callable[[str], list[list[Any]]], guild_id: int, recipes: dict[int, Recipe],
                teaches: dict[int, int]) -> dict[str, Any]:
    owners = ",".join(f"'{a}'" for a in OWNER_ACCOUNTS)
    excluded = ",".join(f"'{a}'" for a in EXCLUDED_ACCOUNTS)
    people = run_sql(f"""
        SELECT c.guid, c.name, c.class, c.race, c.level, a.username IN ({owners}), c.online
        FROM characters c
        JOIN acore_auth.account a ON a.id = c.account
        LEFT JOIN guild_member gm ON gm.guid = c.guid AND gm.guildid = {int(guild_id)}
        WHERE (gm.guid IS NOT NULL OR a.username IN ({owners}))
          AND a.username NOT IN ({excluded});
    """)
    members = {
        int(r[0]): Member(int(r[0]), r[1], int(r[2]), int(r[3]), int(r[4]), _role_for(r[1]),
                          {}, set(), {}, {}, owner=str(r[5]) == "1", online=str(r[6]) == "1")
        for r in people if int(r[2]) in CLASS_ID_TO_NAME
    }
    guids = _ids(members)
    allowed = armor_types(Path(os.getenv("HEARTHCORE_PLAYERBOTS_CONF") or DEFAULT_PLAYERBOTS_CONF))
    for member in members.values():
        member.armor = allowed.get(member.name.lower(), ("best",))
    for r in run_sql(f"SELECT guid, skill, value, max FROM character_skills WHERE guid IN ({guids});"):
        members[int(r[0])].skills[int(r[1])] = int(r[2])
        members[int(r[0])].skill_max[int(r[1])] = int(r[3])
    for r in run_sql(f"SELECT guid, spell FROM character_spell WHERE guid IN ({guids}) "
                     f"AND spell IN ({_ids(recipes)});"):
        members[int(r[0])].known.add(int(r[1]))

    for r in run_sql(f"""
            SELECT ci.guid, ci.bag, ci.slot, ii.itemEntry, ii.count, ii.randomPropertyId,
                   SUBSTRING_INDEX(ii.enchantments, ' ', 1)
            FROM character_inventory ci JOIN item_instance ii ON ii.guid = ci.item
            WHERE ci.guid IN ({guids});"""):
        member = members[int(r[0])]
        bag, slot, entry = int(r[1]), int(r[2]), int(r[3])
        if bag == 0 and slot in WOW_EQUIP_SLOT_MAP:
            member.equipped[WOW_EQUIP_SLOT_MAP[slot]] = (entry, int(r[5]) != 0, str(r[6]) not in ("0", ""))
        else:
            if bag == 0 and slot in _BAG_SLOTS:
                member.bags.append(entry)
            member.held[entry] = member.held.get(entry, 0) + int(r[4])

    bank = {int(r[0]): int(r[1]) for r in run_sql(f"""
        SELECT ii.itemEntry, SUM(ii.count) FROM guild_bank_item g JOIN item_instance ii ON ii.guid = g.item_guid
        WHERE g.guildid = {int(guild_id)} GROUP BY ii.itemEntry;""")}

    trainer: dict[int, tuple[int, int]] = {}     # recipe -> (skill rank, character level)
    # Specialisation recipes (ReqAbility) are left out: they need a choice the planner cannot see.
    for r in run_sql("SELECT SpellId, ReqSkillRank, ReqLevel FROM acore_world.trainer_spell "
                     f"WHERE ReqSkillLine IN ({_ids(CRAFT_SKILLS)}) AND ReqAbility1 = 0;"):
        spell = teaches.get(int(r[0]), int(r[0]))
        if spell in recipes:
            trainer[spell] = min((int(r[1]), int(r[2])), trainer.get(spell, (1000, 0)))

    patterns: dict[int, list[tuple[int, int]]] = defaultdict(list)
    for r in run_sql("SELECT entry, spellid_2, RequiredSkillRank FROM acore_world.item_template "
                     f"WHERE class = 9 AND RequiredSkill IN ({_ids(CRAFT_SKILLS)}) AND spellid_2 > 0;"):
        patterns[int(r[1])].append((int(r[0]), int(r[2])))

    wanted = {r.product for r in recipes.values() if r.product}
    wanted |= {item for r in recipes.values() for item, _ in r.reagents}
    wanted |= {w[0] for m in members.values() for w in m.equipped.values()}
    items = fetch_items(run_sql, wanted)

    reagent_ids = _ids(item for r in recipes.values() for item, _ in r.reagents)
    vendor = {int(r[0]) for r in run_sql(
        "SELECT DISTINCT item FROM acore_world.npc_vendor "
        f"WHERE item IN ({reagent_ids}) AND ExtendedCost = 0 AND maxcount = 0;")}
    bag_sizes = {int(r[0]): (r[1], int(r[2])) for r in run_sql(
        "SELECT entry, name, ContainerSlots FROM acore_world.item_template WHERE class = 1 AND subclass = 0;")}
    return {"bag_sizes": bag_sizes, "members": list(members.values()), "bank": bank, "trainer": trainer, "patterns": dict(patterns),
            "items": items, "vendor": vendor}


# ---------------------------------------------------------------------------- report

def fetched_names(items: dict[int, CatalogItem], *_: Any) -> Callable[[dict[int, int]], str]:
    def named(counts: dict[int, int]) -> str:
        return ", ".join(f"{n} {items[i].name if i in items else f'item {i}'}" for i, n in sorted(counts.items()))
    return named


def render_report(state: dict[str, Any], recipes: dict[int, Recipe], *, crafter: str = "", wearer: str = "",
                  per_crafter: int = 12) -> str:
    members = {m.name: m for m in state["members"]}
    for name in (crafter, wearer):
        if name and name not in members:
            raise Invalid(f"No guild member or owner character named {name}")
    items = state["items"]

    def named(counts: dict[int, int]) -> str:
        return ", ".join(f"{n} {items[i].name if i in items else f'item {i}'}"
                         for i, n in sorted(counts.items()))

    found = suggest_gear(state["members"], recipes, items, state["trainer"], state["patterns"], state["bank"])
    grouped: dict[str, list[Suggestion]] = defaultdict(list)
    for s in found:
        if (not crafter or s.crafter == crafter) and (not wearer or s.wearer == wearer):
            grouped[s.crafter].append(s)

    lines = ["# Crafted gear the guild can make", "",
             "Gains use Hearthcore's own item score. A bot also applies its built-in upgrade check, which may disagree.",
             ""]
    # The guild bank is shared: what one crafter's list uses is gone for the next.
    shared = defaultdict(int, state["bank"])
    elsewhere: dict[int, int] = defaultdict(int)
    for member in state["members"]:
        for item, count in member.held.items():
            elsewhere[item] += count
    for name in sorted(grouped, key=lambda n: (not members[n].owner, n)):
        maker = members[name]
        now = [s for s in grouped[name] if not s.later][:per_crafter]
        soon = [s for s in grouped[name] if s.later][:per_crafter]
        shown = now + soon
        lines.append(f"## {name}" + (f" ({len(grouped[name])} upgrades, top {len(shown)})"
                                     if len(grouped[name]) > len(shown) else ""))
        # One shared stock per crafter, so the shopping list does not spend the same material twice.
        stock = defaultdict(int, shared)
        for item, count in maker.held.items():
            stock[item] += count
        farm_total: dict[int, int] = defaultdict(int)
        buy_total: dict[int, int] = defaultdict(int)
        for s in shown:
            if soon and s is soon[0]:
                lines.append("  Within a few levels (hold until the level shown):")
            farm, buy = missing_materials(s.recipe, maker, recipes, stock, state["vendor"])
            for key, value in farm.items():
                farm_total[key] += value
            for key, value in buy.items():
                buy_total[key] += value
            note = {"known": "", "trainer": f" [train at {CRAFT_SKILLS[s.recipe.skill]} {s.skill_rank}]",
                    "pattern": " [learn from a pattern in the bank or bags]"}[s.how]
            wearer_level = members[s.wearer].level
            if s.item.required_level > wearer_level:
                note += f" [wearable at level {s.item.required_level}]"
            if s.unsure:
                note += " [current item has random stats: check in game]"
            old = f"replaces {s.replaces.name}" if s.replaces else "slot is empty"
            need = named(farm) or "nothing to farm"
            if buy:
                need += f"; buy {named(buy)}"
            if not s.bot_will_craft:
                note += f" [{name} is a bot and will not craft this today: needs a server change]"
            lines.append(f"- {s.item.name} for {s.wearer} ({s.slot}, +{s.gain}, {old}){note}\n    needs: {need}")
        lines.append(f"  Farm for all of the above: {named(farm_total) or 'nothing'}")
        others = {i: min(n, elsewhere[i] - maker.held.get(i, 0)) for i, n in farm_total.items()
                  if elsewhere[i] - maker.held.get(i, 0) > 0}
        if others:
            lines.append(f"  Of that, other members already hold: {named(others)}")
        # Whatever came out of the shared bank for this crafter (their own holdings are spent first).
        for item in list(shared):
            shared[item] = min(shared[item], stock[item])
        if buy_total:
            lines.append(f"  Vendor: {named(buy_total)}")
        lines.append("")
    if not grouped:
        lines.append("No craftable upgrades found.\n")

    bags = plan_bags(state, recipes)
    if bags["needed"] and not wearer:
        lines.append(f"# Bags\n- {bags['bots']} companions need {bags['needed']} bags of {bags['target']}+ slots "
                     f"({bags['in_bank']} already in the guild bank)")
        if bags.get("item"):
            extra = fetched_names(items, bags["farm"], bags["buy"])
            lines.append(f"- {bags['crafter']} can make {bags['to_craft']} x {bags['item']}: farm "
                         f"{extra(bags['farm']) or 'nothing'}; buy {extra(bags['buy']) or 'nothing'}")
            held = {k: min(v, bags['farm'][k]) for k, v in bags["held_by_others"].items() if v}
            if held:
                lines.append(f"- Others already hold: {extra(held)}")
        lines.append("")

    lines.append("# Enchants")
    listed: set[tuple[str, str]] = set()    # (slot, enchant) already offered by an earlier enchanter
    for name, data in sorted(missing_enchants(state["members"], recipes, items, state["trainer"],
                                              state["patterns"], state["bank"]).items(),
                             key=lambda kv: (not members[kv[0]].owner, kv[0])):
        if crafter and name != crafter:
            continue
        block = []
        for slot, groups in data.items():
            for options, wearers in groups.items():
                if wearer:
                    wearers = [w for w in wearers if w == wearer]
                if not wearers or (not crafter and all((slot, o) in listed for o in options)):
                    continue
                listed.update((slot, o) for o in options)
                block.append(f"- {slot}: {', '.join(options)}\n    unenchanted: {', '.join(wearers)}")
        if block:
            lines += [f"## {name}", *block, ""]
    return "\n".join(lines)


def gear_report(*, crafter: str = "", wearer: str = "", per_crafter: int = 12) -> str:
    from .bridge import run_sql
    from .quartermaster import HEARTHGUARD_GUILD_ID

    recipes, teaches = load_recipes(dbc_dir())
    state = fetch_state(run_sql, HEARTHGUARD_GUILD_ID, recipes, teaches)
    return render_report(state, recipes, crafter=crafter, wearer=wearer, per_crafter=per_crafter)
