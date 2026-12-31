"""Quartermaster gear orders: have guild crafters make upgrades, hand out bank gear, and move materials.

Deterministic, no model calls. Needs the server support tagged [Gear] and [Mats] in work-order stories, so nothing is
written unless HEARTHCORE_GEAR_ORDERS=1.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any, Callable

from .crafted_gear import (
    Member,
    Recipe,
    Suggestion,
    armor_type_allowed,
    bot_will_craft,
    bot_would_wear,
    dbc_dir,
    enchant_fits,
    fetch_state,
    how_available,
    knows,
    load_recipes,
    missing_materials,
    plan_bags,
    slot_gain,
    suggest_gear,
)
from .gear_ambition import INVTYPE_TO_SLOTS, CatalogItem, can_character_equip_item

GEAR_TAG, MATS_TAG = "[Gear]", "[Mats]"
BANK_NOTE = "set aside in the guild bank"
MAX_OPEN_GEAR = 18           # gear and glyph orders being crafted at once
MAX_OPEN_PER_CRAFTER = 5
MAX_OPEN_FOCUS = 8           # the focus crafter gets more of the queue
MAX_BANK_ASSIGNMENTS = 30    # bank gear set aside and not yet collected
MAX_OPEN_MATS = 14
MAX_MATS_QUANTITY = 40
RESERVE_SEC = 172800         # the server forgets a delivered order's reservation after 48 hours
MATS_REPEAT_SEC = 3 * 3600   # a crafter may ask for the same material again this long after it arrived
FOCUS_CRAFTERS = ("Wren",)
JEWELCRAFTING, INSCRIPTION = 755, 773
_JEWELLERY = frozenset({2, 11})

# Major glyphs worth ordering, best first, per (class id, role). Edit to taste: a class or role without an entry gets
# no major glyph. Minor glyphs are harmless, so any the guild can make is offered.
MAJOR_GLYPHS: dict[tuple[int, str], tuple[str, ...]] = {
    (1, "tank"): ("Glyph of Revenge", "Glyph of Sunder Armor", "Glyph of Cleaving"),
    (1, "damage"): ("Glyph of Rending", "Glyph of Heroic Strike", "Glyph of Cleaving"),
    (2, "tank"): ("Glyph of Judgement", "Glyph of Seal of Command"),
    (2, "healer"): ("Glyph of Holy Light", "Glyph of Flash of Light", "Glyph of Spiritual Attunement"),
    (2, "damage"): ("Glyph of Seal of Command", "Glyph of Judgement"),
    (3, "damage"): ("Glyph of Serpent Sting", "Glyph of Arcane Shot", "Glyph of Mending", "Glyph of Hunter's Mark"),
    (4, "damage"): ("Glyph of Sinister Strike", "Glyph of Eviscerate", "Glyph of Slice and Dice", "Glyph of Backstab"),
    (5, "healer"): ("Glyph of Power Word: Shield", "Glyph of Renew", "Glyph of Flash Heal"),
    (5, "damage"): ("Glyph of Shadow Word: Pain", "Glyph of Mind Flay"),
    (7, "healer"): ("Glyph of Healing Wave", "Glyph of Water Mastery"),
    (7, "damage"): ("Glyph of Lightning Bolt", "Glyph of Flame Shock"),
    (8, "damage"): ("Glyph of Frostbolt", "Glyph of Fireball", "Glyph of Arcane Missiles", "Glyph of Frost Nova"),
    (9, "damage"): ("Glyph of Corruption", "Glyph of Immolate"),
    (11, "tank"): ("Glyph of Maul",),
    (11, "healer"): ("Glyph of Rejuvenation", "Glyph of Healing Touch"),
    (11, "damage"): ("Glyph of Moonfire", "Glyph of Wrath", "Glyph of Rip"),
}
# Glyph socket index -> (level it unlocks at, 0 major / 1 minor), as the server's glyph effect enforces it.
GLYPH_SOCKETS = {0: (15, 0), 1: (15, 1), 2: (50, 1), 3: (30, 0), 4: (70, 1), 5: (80, 0)}


def enabled() -> bool:
    return os.getenv("HEARTHCORE_GEAR_ORDERS", "").strip() == "1"


def _order(requester: Member, item: int, name: str, quantity: int, story: str, **extra: Any) -> dict[str, Any]:
    return {"requester_guid": requester.guid, "requester_name": requester.name, "item_entry": item, "name": name,
            "quantity": quantity, "story": f"{requester.name}: {story}"[:215], **extra}


# ---------------------------------------------------------------------------- bank gear (pure)

def plan_bank_assignments(members: list[Member], items: dict[int, CatalogItem],
                          bank_rows: list[tuple[int, int]], active: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Give each piece of wearable gear in the guild bank to the companion it helps most.

    bank_rows: (item, tab) per bank slot. active: current [Gear] orders (requester_guid, item_entry, status).
    """
    taken_copies: dict[int, int] = {}
    busy: set[tuple[int, str]] = set()
    held_for: set[tuple[int, int]] = set()
    by_guid = {m.guid: m for m in members}
    waiting = 0
    for order in active:
        item = items.get(order["item_entry"])
        wearer = by_guid.get(order["requester_guid"])
        held_for.add((order["requester_guid"], order["item_entry"]))
        if item and wearer:
            busy.update((wearer.guid, _slot_group(s)) for s in INVTYPE_TO_SLOTS.get(item.inventory_type, ())[:1])
        if order.get("in_bank"):
            taken_copies[order["item_entry"]] = taken_copies.get(order["item_entry"], 0) + 1
            waiting += 1

    options: list[tuple[bool, float, int, int, str, Member]] = []     # (primary_armor, gain, bank index, item, slot, wearer)
    for index, (entry, _) in enumerate(bank_rows):
        item = items.get(entry)
        if item is None or item.inventory_type not in INVTYPE_TO_SLOTS or item.bonding == 1:
            continue
        for wearer in members:
            if wearer.owner or item.required_level > wearer.level or (wearer.guid, entry) in held_for:
                continue
            if any(w[0] == entry for w in wearer.equipped.values()) or wearer.held.get(entry):
                continue
            if item.required_skill and wearer.skills.get(item.required_skill, 0) < item.required_skill_rank:
                continue
            if not bot_would_wear(wearer, item, items):
                continue
            primary_armor = armor_type_allowed(wearer, item)
            for slot in INVTYPE_TO_SLOTS[item.inventory_type]:
                legal, _reason = can_character_equip_item(
                    item, class_id=wearer.class_id, race_id=wearer.race_id, faction="alliance", level=wearer.level,
                    role=wearer.role, target_slot=slot, skills=wearer.skills, known_spells=wearer.known,
                    check_level_now=False)
                found = legal and slot_gain(wearer, item, slot, items)
                if not found:
                    continue
                gain, replaced, unsure = found
                # The server only lets ordered gear be replaced by a higher item level, so never order a step down.
                if unsure or gain < 3.0 or (replaced and replaced.item_level > item.item_level):
                    continue
                options.append((primary_armor, gain, index, entry, slot, wearer))

    out: list[dict[str, Any]] = []
    used: set[int] = set()
    for entry, count in taken_copies.items():        # copies already promised are not handed out twice
        for index, (bank_entry, _) in enumerate(bank_rows):
            if count and bank_entry == entry and index not in used:
                used.add(index)
                count -= 1
    # Companions whose ArmorTypes match the item take precedence over empty-slot lower-armor fallback.
    for _primary, gain, index, entry, slot, wearer in sorted(options, key=lambda o: (not o[0], -o[1], o[2], o[5].name)):
        group = (wearer.guid, _slot_group(slot))
        if index in used or group in busy or (wearer.guid, entry) in held_for:
            continue
        if waiting + len(out) >= MAX_BANK_ASSIGNMENTS:
            break
        used.add(index)
        busy.add(group)
        held_for.add((wearer.guid, entry))
        out.append(_order(wearer, entry, items[entry].name, 1, f"{GEAR_TAG} {BANK_NOTE}",
                          tab=bank_rows[index][1], gain=round(gain, 1)))
    return out


def _slot_group(slot: str) -> str:
    return "finger" if slot.startswith("finger") else slot


# ---------------------------------------------------------------------------- crafting (pure)

def plan_glyph_orders(members: list[Member], recipes: dict[int, Recipe], items: dict[int, CatalogItem],
                      glyph_info: dict[int, tuple[int, int]], glyphs: dict[int, tuple[int, ...]],
                      active: list[dict[str, Any]],
                      bank_rows: list[tuple[int, int]] = ()) -> list[dict[str, Any]]:
    """Glyphs for companions with an unlocked empty socket. glyph_info: item -> (glyph id, 0 major / 1 minor)."""
    promised: dict[int, int] = {}
    for order in active:
        if order.get("in_bank"):
            promised[order["item_entry"]] = promised.get(order["item_entry"], 0) + 1
    spare: dict[int, list[int]] = {}             # glyph item -> tabs holding a copy nobody is waiting for
    for entry, tab in bank_rows:
        if promised.get(entry, 0):
            promised[entry] -= 1
        else:
            spare.setdefault(entry, []).append(tab)
    in_bank = {entry: tabs for entry, tabs in spare.items() if tabs}
    craftable: dict[int, Member] = {}
    for recipe in recipes.values():
        if recipe.product not in glyph_info:
            continue
        makers = sorted((m for m in members if not m.owner and recipe.spell in m.known),
                        key=lambda m: (m.name not in FOCUS_CRAFTERS, m.name))
        if makers:
            craftable.setdefault(recipe.product, makers[0])

    asked = {(o["requester_guid"], o["item_entry"]) for o in active}
    out: list[dict[str, Any]] = []
    for wearer in sorted(members, key=lambda m: (-m.level, m.name)):
        if wearer.owner:
            continue
        socketed = glyphs.get(wearer.guid, (0,) * 6)
        for kind in (0, 1):
            empty = [i for i, (level, k) in GLYPH_SOCKETS.items()
                     if k == kind and wearer.level >= level and not socketed[i]]
            if not empty:
                continue
            mine = [e for e, (glyph, k) in glyph_info.items()
                    if k == kind and (in_bank.get(e) or (e in craftable and craftable[e].guid != wearer.guid))
                    and glyph not in socketed and items[e].item_subclass == wearer.class_id
                    and items[e].required_level <= wearer.level and not wearer.held.get(e)]
            if kind == 0:
                wanted = MAJOR_GLYPHS.get((wearer.class_id, wearer.role), ())
                mine = sorted((e for e in mine if items[e].name in wanted), key=lambda e: wanted.index(items[e].name))
            else:
                mine = sorted(mine, key=lambda e: items[e].name)
            if not mine or any((wearer.guid, e) in asked for e in mine):
                continue
            entry = mine[0]
            if in_bank.get(entry):
                out.append(_order(wearer, entry, items[entry].name, 1, f"{GEAR_TAG} glyph {BANK_NOTE}",
                                  tab=in_bank[entry].pop(0)))
            else:
                out.append(_order(wearer, entry, items[entry].name, 1, f"{GEAR_TAG} glyph for an empty socket",
                                  crafter=craftable[entry].name, skill=INSCRIPTION))
    return out


def plan_craft_orders(suggestions: list[Suggestion], glyph_orders: list[dict[str, Any]], bank: dict[int, int],
                      active: list[dict[str, Any]], guids: dict[str, int]) -> list[dict[str, Any]]:
    """Pick the next gear and glyph orders: focus crafter first, then jewellery, then glyphs, then the best gains."""
    crafting = [o for o in active if o["status"] in ("open", "claimed")]
    open_items = {o["item_entry"] for o in crafting}
    busy_wearers = {o["requester_guid"] for o in crafting}
    asked = {(o["requester_guid"], o["item_entry"]) for o in active}
    per_crafter: dict[str, int] = {}
    for order in crafting:
        per_crafter[order.get("crafter", "")] = per_crafter.get(order.get("crafter", ""), 0) + 1

    wanted: list[tuple[tuple, dict[str, Any]]] = []
    for s in suggestions:
        if s.later or s.unsure or s.how != "known" or s.item.bonding == 1 or bank.get(s.item.entry):
            continue
        if s.crafter == s.wearer:          # the server refuses an order filled by its own requester
            continue
        if s.replaces and s.replaces.item_level > s.item.item_level:
            continue
        order = {"requester_guid": guids[s.wearer], "requester_name": s.wearer, "item_entry": s.item.entry, "name": s.item.name, "quantity": 1,
                 "story": f"{s.wearer}: {GEAR_TAG} {s.slot} upgrade"[:215], "crafter": s.crafter,
                 "skill": s.recipe.skill}
        jewellery = s.item.inventory_type in _JEWELLERY
        wanted.append(((s.crafter not in FOCUS_CRAFTERS, 0 if jewellery else 2, -s.gain, s.wearer), order))
    for order in glyph_orders:
        wanted.append(((order["crafter"] not in FOCUS_CRAFTERS, 1, 0.0, order["requester_name"]), order))

    out: list[dict[str, Any]] = []
    for _, order in sorted(wanted, key=lambda w: w[0]):
        if len(crafting) + len(out) >= MAX_OPEN_GEAR:
            break
        crafter = order["crafter"]
        limit = MAX_OPEN_FOCUS if crafter in FOCUS_CRAFTERS else MAX_OPEN_PER_CRAFTER
        key = (order["requester_guid"], order["item_entry"])
        # One open order per item: the server credits a craft to the first matching order.
        if order["item_entry"] in open_items or key in asked or per_crafter.get(crafter, 0) >= limit:
            continue
        if order["requester_guid"] in busy_wearers:
            continue
        out.append(order)
        open_items.add(order["item_entry"])
        busy_wearers.add(order["requester_guid"])
        per_crafter[crafter] = per_crafter.get(crafter, 0) + 1
    return out


# What a scribe mills for each pigment (Inscription levels 1-150).
MILLED_FROM = {39151: (2447, 765, 2449), 39334: (785, 2450, 2452, 2453, 3820), 39338: (3355, 3369, 3356, 3357)}
FOCUS_RUNS = 5               # crafts of a levelling recipe to gather for


def focus_requests(members: list[Member], recipes: dict[int, Recipe]) -> list[tuple[Member, Recipe, int]]:
    """Materials for the focus crafters' own levelling: jewellery and inscription recipes that still give skill."""
    out = []
    for crafter in sorted((m for m in members if m.name in FOCUS_CRAFTERS), key=lambda m: m.name):
        usable = [r for r in recipes.values() if r.skill in (JEWELCRAFTING, INSCRIPTION) and r.reagents
                  and knows(crafter, r) and bot_will_craft(crafter, r)]
        # Closest to turning grey last: those give skill for longest.
        for recipe in sorted(usable, key=lambda r: (-r.grey, r.spell)):
            out.append((crafter, recipe, FOCUS_RUNS))
    return out


def plan_material_orders(requests: list[tuple], members: list[Member], recipes: dict[int, Recipe],
                         items: dict[int, CatalogItem], bank: dict[int, int], vendor: set[int],
                         open_mats: list[dict[str, Any]],
                         substitutes: dict[int, tuple[int, ...]] = MILLED_FROM) -> list[dict[str, Any]]:
    """[Mats] orders for what a crafter is missing and another companion holds.

    requests: (crafter, recipe) or (crafter, recipe, times), most wanted first.
    """
    asked = {(o["requester_guid"], o["item_entry"]) for o in open_mats}
    open_items = {o["item_entry"] for o in open_mats}
    missing: dict[tuple[int, int], int] = {}
    crafters: dict[int, Member] = {}
    stock: dict[int, dict[int, int]] = {}
    shared = dict(bank)
    for crafter, recipe, *times in requests:
        have = stock.setdefault(crafter.guid, {**shared})
        if crafter.guid not in crafters:
            crafters[crafter.guid] = crafter
            for entry, count in crafter.held.items():
                have[entry] = have.get(entry, 0) + count
        farm, _ = missing_materials(recipe, crafter, recipes, have, vendor, times=times[0] if times else 1)
        for entry, count in farm.items():
            missing[(crafter.guid, entry)] = missing.get((crafter.guid, entry), 0) + count

    def holders_of(entry: int, requester: int) -> list[Member]:
        """Companions logged in now that hold the item and do not also need it for their own ordered crafts."""
        return [
            m for m in members
            if m.guid != requester and not m.owner and m.online
            and m.held.get(entry, 0) and (m.guid, entry) not in missing
        ]

    wanted: list[tuple[int, int, int]] = []
    for (guid, entry), count in missing.items():
        if entry in substitutes and not holders_of(entry, guid):
            # Nobody holds the pigment: ask for the herb that is held in the largest amount (milled five at a time).
            herbs = [(sum(m.held[h] for m in holders_of(h, guid)), h) for h in substitutes[entry]]
            have, herb = max(herbs)
            if have:
                wanted.append((guid, herb, max(5, (count * 2 + 4) // 5 * 5)))
        else:
            wanted.append((guid, entry, count))

    out: list[dict[str, Any]] = []
    for guid, entry, count in wanted:
        if len(open_mats) + len(out) >= MAX_OPEN_MATS:
            break
        holders = holders_of(entry, guid)
        if not holders or (guid, entry) in asked or entry in open_items:
            continue
        # One companion is asked, so that only its stash is opened for this order.
        holder = max(holders, key=lambda m: (m.held[entry], m.name))
        name = items[entry].name if entry in items else f"item {entry}"
        out.append(_order(crafters[guid], entry, name, min(count, holder.held[entry], MAX_MATS_QUANTITY),
                          f"{MATS_TAG} materials for ordered crafts", crafter_guid=holder.guid, crafter=holder.name))
        open_items.add(entry)
    return out


# ---------------------------------------------------------------------------- database

def load_glyph_info(spell_dir, glyph_dir, items: dict[int, CatalogItem],
                    use_spells: dict[int, int]) -> dict[int, tuple[int, int]]:
    """{glyph item: (glyph id, 0 major / 1 minor)} from GlyphProperties.dbc and the item's use spell."""
    import struct

    from .crafted_gear import _read_dbc

    data, records, fields, size = _read_dbc(glyph_dir / "GlyphProperties.dbc")
    kinds = {}
    for i in range(records):
        glyph, _, kind = struct.unpack_from("<3i", data, 20 + i * size)
        kinds[glyph] = kind
    data, records, fields, size = _read_dbc(spell_dir / "Spell.dbc")
    wanted = {spell: item for item, spell in use_spells.items() if item in items}
    found = {}
    for i in range(records):
        offset = 20 + i * size
        spell = struct.unpack_from("<i", data, offset)[0]
        if spell not in wanted:
            continue
        effects = struct.unpack_from("<3i", data, offset + 71 * 4)
        if 74 in effects:                                     # SPELL_EFFECT_APPLY_GLYPH
            glyph = struct.unpack_from("<3i", data, offset + 110 * 4)[effects.index(74)]
            if glyph in kinds:
                found[wanted[spell]] = (glyph, kinds[glyph])
    return found


def glyph_dbc_dir():
    from pathlib import Path

    return Path(os.getenv("HEARTHCORE_GLYPH_DBC_DIR") or Path.home() / "companion-tests" / "dbc")


def fetch_orders(run_sql: Callable[[str], list[list[Any]]], now: int) -> list[dict[str, Any]]:
    rows = run_sql(
        "SELECT requester_guid, requester_name, crafter_name, item_entry, status, story, updated_at "
        "FROM companion_work_orders WHERE (story LIKE '%[Gear]%' OR story LIKE '%[Mats]%') "
        f"AND (status IN ('open', 'claimed') OR updated_at > {now - RESERVE_SEC});")
    return [{"requester_guid": int(r[0]), "requester_name": r[1], "crafter": r[2], "item_entry": int(r[3]),
             "status": r[4], "mats": MATS_TAG in r[5], "in_bank": BANK_NOTE in r[5] and r[4] == "delivered"}
            for r in rows]


def build_plan(run_sql: Callable[[str], list[list[Any]]], guild_id: int, now: int | None = None) -> dict[str, Any]:
    """Everything the Quartermaster would order now, plus what the owner could craft (no writes)."""
    now = int(time.time()) if now is None else now
    recipes, teaches = load_recipes(dbc_dir())
    state = fetch_state(run_sql, guild_id, recipes, teaches)
    members, items = state["members"], state["items"]
    by_name = {m.name: m for m in members}

    bank_rows = [(int(r[0]), int(r[1])) for r in run_sql(
        "SELECT i.itemEntry, g.TabId FROM guild_bank_item g JOIN item_instance i ON i.guid = g.item_guid "
        f"WHERE g.guildid = {int(guild_id)} ORDER BY g.TabId, g.SlotId;")]
    # Bank items and the herbs asked for instead of pigment are in no recipe, but orders need their names.
    herbs = {herb for group in MILLED_FROM.values() for herb in group}
    extra = sorted(({e for e, _ in bank_rows} | herbs) - set(items))
    if extra:
        from .crafted_gear import fetch_items

        items.update(fetch_items(run_sql, extra))

    glyph_items = {r.product for r in recipes.values() if r.product in items and items[r.product].item_class == 16}
    glyph_items |= {e for e, _ in bank_rows if e in items and items[e].item_class == 16}
    use_spells = {}
    if glyph_items:
        use_spells = {int(r[0]): int(r[1]) for r in run_sql(
            "SELECT entry, spellid_1 FROM acore_world.item_template WHERE entry IN "
            f"({','.join(str(i) for i in sorted(glyph_items))});")}
    glyph_info = load_glyph_info(dbc_dir(), glyph_dbc_dir(), items, use_spells)
    glyphs = {int(r[0]): tuple(int(v) for v in r[1:7]) for r in run_sql(
        "SELECT g.guid, g.glyph1, g.glyph2, g.glyph3, g.glyph4, g.glyph5, g.glyph6 FROM character_glyphs g "
        "JOIN characters c ON c.guid = g.guid AND c.activeTalentGroup = g.talentGroup;")}

    existing = fetch_orders(run_sql, now)
    gear = [o for o in existing if not o["mats"]]
    open_mats = [o for o in existing if o["mats"] and o["status"] in ("open", "claimed")]

    assignments = plan_bank_assignments(members, items, bank_rows, gear)
    gear += [{"requester_guid": a["requester_guid"], "item_entry": a["item_entry"], "status": "delivered",
              "in_bank": True} for a in assignments]

    bots_make = suggest_gear(members, recipes, items, state["trainer"], state["patterns"], state["bank"],
                             can_make=lambda m: not m.owner)
    covered = {(a["requester_name"], a["item_entry"]) for a in assignments}
    bots_make = [s for s in bots_make if (s.wearer, s.item.entry) not in covered]
    glyph_orders = plan_glyph_orders(members, recipes, items, glyph_info, glyphs, gear, bank_rows)
    assignments += [o for o in glyph_orders if "tab" in o]
    glyph_orders = [o for o in glyph_orders if "tab" not in o]
    crafts = plan_craft_orders(bots_make, glyph_orders, state["bank"], gear,
                               {m.name: m.guid for m in members})

    wanted_items = {o["item_entry"] for o in crafts} | {o["item_entry"] for o in gear if o["status"] != "delivered"}
    requests: list[tuple] = []
    for item in sorted(wanted_items):
        for recipe in recipes.values():
            if recipe.product != item:
                continue
            makers = sorted((m for m in members if not m.owner and recipe.spell in m.known),
                            key=lambda m: (m.name not in FOCUS_CRAFTERS, m.name))
            if makers:
                requests.append((makers[0], recipe))
                break
    # What the owner could make right now also asks for the materials companions are sitting on.
    mine = suggest_gear(members, recipes, items, state["trainer"], state["patterns"], state["bank"],
                        can_make=lambda m: m.owner)
    requests += [(by_name[s.crafter], s.recipe) for s in mine if s.how == "known" and not s.later][:6]
    bags = plan_bags(state, recipes)
    if bags.get("recipe"):       # bags first: the owner wants every companion carrying them
        requests.insert(0, (by_name[bags["crafter"]], bags["recipe"], bags["to_craft"]))
    requests = focus_requests(members, recipes) + requests
    materials = plan_material_orders(requests, members, recipes, items, state["bank"], state["vendor"], open_mats)
    names = {m.guid: m.name for m in members}
    ordered = [dict(o, requester_name=names.get(o["requester_guid"], o.get("requester_name")))
               for o in gear + assignments + crafts]

    # Drop crafts for Wonky from the owner "For you" list (owner gears priests manually).
    mine = [s for s in mine if s.wearer.lower() != "wonky"]

    # Precompute available enchants from owner enchanters (fallback: guild enchanters) to suggest
    # role-appropriate enchants on each crafted gear piece where an enchant applies.
    owner_enchanters = [m for m in members if m.owner]
    enchanter_pool = [
        (m, [r for r in recipes.values()
             if r.enchant_slots and how_available(m, r, state["trainer"], state["patterns"], state["bank"])])
        for m in owner_enchanters
    ]
    enchanter_pool = [(m, rs) for m, rs in enchanter_pool if rs]
    if not enchanter_pool:
        enchanter_pool = [
            (m, [r for r in recipes.values()
                 if r.enchant_slots and how_available(m, r, state["trainer"], state["patterns"], state["bank"])])
            for m in members if not m.owner
        ]
        enchanter_pool = [(m, rs) for m, rs in enchanter_pool if rs]

    _ROLE_ENCHANT_KEYWORDS: dict[str, tuple[str, ...]] = {
        "tank": ("stamina", "armor", "defense", "health", "dodge", "parry", "shield", "deflection", "vitality"),
        "healer": ("spirit", "intellect", "mana", "spell power", "healing", "mp5", "vitality"),
        "caster": ("spell power", "intellect", "spirit", "crit", "mana"),
        "ranged": ("agility", "attack power", "crit", "stamina", "scope", "damage"),
        "melee": ("strength", "agility", "attack power", "striking", "weapon", "damage", "crit", "stamina"),
    }

    def recommend_enchant(s: Suggestion) -> str:
        wearer = by_name.get(s.wearer)
        if not wearer:
            return ""
        role = (wearer.role or "melee").lower()
        keywords = _ROLE_ENCHANT_KEYWORDS.get(role, _ROLE_ENCHANT_KEYWORDS["melee"])
        best_score: tuple[int, int, int, str] | None = None
        best_label = ""
        for ench_crafter, ench_recipes in enchanter_pool:
            for r in ench_recipes:
                if s.slot not in r.enchant_slots or not enchant_fits(r, s.item):
                    continue
                if r.own_only and wearer.guid != ench_crafter.guid:
                    continue
                lname = r.name.lower()
                # Skip vanity/niche/resistance enchants unless nothing else fits
                kw_rank = 0
                for idx, kw in enumerate(keywords):
                    if kw in lname:
                        kw_rank = len(keywords) - idx
                        break
                if kw_rank == 0:
                    continue
                is_known = 1 if knows(ench_crafter, r) else 0
                cand = (is_known, kw_rank, r.grey, r.name)
                if best_score is None or cand > best_score:
                    best_score = cand
                    best_label = r.name
        return best_label

    def named(counts: dict[int, int]) -> list[str]:
        return [f"{n} {items[i].name if i in items else f'item {i}'}" for i, n in sorted(counts.items())]

    marked_mine = mark_bank_stock(mine, bank_rows, ordered)

    def for_owner(s: Suggestion, banked: bool) -> dict[str, Any]:
        crafter = by_name[s.crafter]
        stock = dict(state["bank"])
        for entry, count in crafter.held.items():
            stock[entry] = stock.get(entry, 0) + count
        farm, buy = missing_materials(s.recipe, crafter, recipes, stock, state["vendor"])
        return {"crafter": s.crafter, "item_entry": s.item.entry, "item": s.item.name, "wearer": s.wearer,
                "slot": s.slot, "gain": s.gain, "level": s.item.required_level, "later": s.later,
                "learn": s.how != "known", "in_bank": banked, "farm": named(farm), "buy": named(buy),
                "enchant": "" if banked else recommend_enchant(s)}

    # Aggregate TOTAL materials needed across ALL non-banked crafts in "For you" using a single shared stock pool.
    total_stock = dict(state["bank"])
    for m in members:
        if m.owner:
            for entry, count in m.held.items():
                total_stock[entry] = total_stock.get(entry, 0) + count
    agg_farm: dict[int, int] = {}
    agg_buy: dict[int, int] = {}
    agg_raw: dict[int, int] = {}
    for s, banked in marked_mine:
        if banked:
            continue
        crafter = by_name[s.crafter]
        for r_item, r_cnt in s.recipe.reagents:
            agg_raw[r_item] = agg_raw.get(r_item, 0) + r_cnt
        f_part, b_part = missing_materials(s.recipe, crafter, recipes, total_stock, state["vendor"])
        for k, v in f_part.items():
            agg_farm[k] = agg_farm.get(k, 0) + v
        for k, v in b_part.items():
            agg_buy[k] = agg_buy.get(k, 0) + v

    owner_total_materials = {
        "craft_count": sum(1 for _, banked in marked_mine if not banked),
        "farm": named(agg_farm),
        "buy": named(agg_buy),
        "all_reagents": named(agg_raw),
    }

    return {"generated_at": now, "owners": sorted(m.name for m in members if m.owner),
            "bank_assignments": assignments, "craft_orders": crafts,
            "material_orders": materials,
            "owner_total_materials": owner_total_materials,
            "owner_can_make": [for_owner(s, banked) for s, banked in marked_mine],
            "bags": bags_summary(bags, items)}


def mark_bank_stock(suggestions: list[Suggestion], bank_rows: list[tuple[int, int]],
                    ordered: list[dict[str, Any]]) -> list[tuple[Suggestion, bool]]:
    """(suggestion, already in the guild bank) for what the owner could make.

    Each spare bank copy covers one suggestion, those that can be worn now first. Copies set aside for somebody, and
    upgrades that are already ordered for that wearer, are not offered again.
    """
    spare: dict[int, int] = {}
    for entry, _ in bank_rows:
        spare[entry] = spare.get(entry, 0) + 1
    asked = set()
    for order in ordered:
        asked.add((order.get("requester_name"), order["item_entry"]))
        if order.get("in_bank") and spare.get(order["item_entry"], 0):
            spare[order["item_entry"]] -= 1
    out = []
    for s in sorted(suggestions, key=lambda s: (s.later, -s.gain, s.wearer)):
        if (s.wearer, s.item.entry) in asked:
            continue
        held = spare.get(s.item.entry, 0) > 0
        if held:
            spare[s.item.entry] -= 1
        out.append((s, held))
    return out


def bags_summary(bags: dict[str, Any], items: dict[int, CatalogItem]) -> dict[str, Any]:
    """The bag plan with item names instead of ids, for the dashboard."""
    def named(counts: dict[int, int]) -> list[str]:
        return [f"{n} {items[i].name if i in items else f'item {i}'}" for i, n in sorted(counts.items())]

    out = {k: v for k, v in bags.items() if k not in ("recipe", "farm", "buy", "held_by_others")}
    if "farm" in bags:
        held = {i: min(n, bags["farm"][i]) for i, n in bags["held_by_others"].items() if n}
        out.update(farm=named(bags["farm"]), buy=named(bags["buy"]), held_by_others=named(held))
    return out


def statements(plan: dict[str, Any], sql_esc, now: int) -> list[str]:
    """Guarded inserts in one transaction: never a second live row for the same requester and item."""
    stmts = ["START TRANSACTION;",
             "SELECT id FROM companion_work_orders WHERE status IN ('open', 'claimed') FOR UPDATE;",
             "SET @qm_gear_added = 0;"]
    rows = ([(o, False) for o in plan["craft_orders"] + plan["material_orders"]]
            + [(o, True) for o in plan["bank_assignments"]])
    for order, in_bank in rows:
        guid, entry, quantity = int(order["requester_guid"]), int(order["item_entry"]), int(order["quantity"])
        # A materials order only collides with another materials order: a slow [Need] order for the same item must not
        # keep the crafter from getting what a colleague already holds.
        mats = MATS_TAG in order["story"]
        same_kind = f" AND o.story LIKE '%{MATS_TAG}%'" if mats else ""
        quiet = MATS_REPEAT_SEC if mats else RESERVE_SEC     # materials get used up; gear does not
        done = quantity if in_bank else 0
        # Only a materials order reserves who serves it (the guid). A craft order records the planned crafter's name,
        # for the per-crafter limits; whoever makes the item claims it.
        holder = int(order.get("crafter_guid", 0))
        holder_name = "" if in_bank else sql_esc(order.get("crafter", ""))
        tab = int(order.get("tab", 255)) if in_bank else 255
        stmts.append(
            "INSERT INTO companion_work_orders (requester_guid, requester_name, crafter_guid, crafter_name, "
            "item_entry, item_name, quantity, produced_qty, transferred_qty, received_qty, delivery_tab, story, "
            "status, created_at, updated_at) "
            f"SELECT {guid}, '{sql_esc(order['requester_name'])}', {holder}, '{holder_name}', {entry}, "
            f"'{sql_esc(order['name'])}', "
            f"{quantity}, {done}, {done}, {done}, {tab}, '{sql_esc(order['story'])}', "
            f"'{'delivered' if in_bank else 'open'}', {now}, {now} FROM DUAL "
            "WHERE NOT EXISTS (SELECT 1 FROM (SELECT requester_guid, item_entry, status, updated_at, story FROM "
            f"companion_work_orders) AS o WHERE o.requester_guid = {guid} AND o.item_entry = {entry}{same_kind} AND "
            f"(o.status IN ('open', 'claimed') OR (o.status = 'delivered' AND o.updated_at > {now - quiet})));")
        stmts.append("SET @qm_gear_added = @qm_gear_added + ROW_COUNT();")
    stmts += ["SELECT @qm_gear_added;", "COMMIT;"]
    return stmts


def plan_path():
    from .bridge import RUNTIME_DIR

    return RUNTIME_DIR / "gear_plan.json"


def save_plan(plan: dict[str, Any]) -> None:
    """The dashboard reads this file; it never touches the database for the plan."""
    path = plan_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(plan, indent=1), encoding="utf-8")
    temporary.replace(path)


def run_gear_orders(*, apply: bool, run_sql: Callable[[str], list[list[Any]]], guild_id: int, sql_esc,
                    sql_exec=None) -> dict[str, Any]:
    """One planning pass. Writes only when apply is set and gear orders are switched on."""
    now = int(time.time())
    plan = build_plan(run_sql, guild_id, now)
    plan["enabled"] = enabled()
    total = len(plan["craft_orders"]) + len(plan["material_orders"]) + len(plan["bank_assignments"])
    if apply and plan["enabled"] and total:
        (sql_exec or run_sql)("\n".join(statements(plan, sql_esc, now)))
    save_plan(plan)
    return plan
