"""Guild Quartermaster distribution: order what a companion is short of, for that companion, from a guild crafter.

Deterministic, no model calls. A need exists only when neither the companion nor the guild bank holds a suitable item
and another companion has the profession skill to make it. The order's requester is the companion that lacks it, so
the finished items are mailed to the one who will use them.
"""
from __future__ import annotations

import time
from typing import Any

from .guides import LEVELING_ORDER_CATALOG, ORDER_BY_ENTRY, PROFESSION_GUIDE_TIERS

OWNER_CORE = ("Wren", "Brannoc", "Aldric", "Kelda")
MAX_NEED_ORDERS_PER_RUN = 8
MAX_OPEN_ORDERS_WITH_NEEDS = 20
REORDER_COOLDOWN_SEC = 172800   # a delivered order is not repeated while it may still be waiting in the mail

# WotLK class ids
WARRIOR, PALADIN, HUNTER, ROGUE, PRIEST, DEATH_KNIGHT, SHAMAN, MAGE, WARLOCK, DRUID = 1, 2, 3, 4, 5, 6, 7, 8, 9, 11
MANA_CLASSES = {PALADIN, HUNTER, PRIEST, SHAMAN, MAGE, WARLOCK, DRUID}

# Catalog items by use, best first.
HEALING_POTIONS = (929, 858, 118)
MANA_POTIONS = (3827, 3385, 2455)
BAGS = ((10050, 12), (4240, 8), (4238, 6))                       # (item, slots)
ELIXIRS: tuple[tuple[set[int], tuple[int, ...]], ...] = (
    ({WARRIOR, PALADIN, DEATH_KNIGHT}, (2454,)),                 # strength
    ({ROGUE, HUNTER}, (8949, 2457)),                             # agility
    ({MAGE, WARLOCK, PRIEST, SHAMAN, DRUID}, (3383,)),           # wisdom
    ({WARRIOR, PALADIN, DEATH_KNIGHT}, (3389, 5997)),            # defence
    ({ROGUE, HUNTER, MAGE, WARLOCK, PRIEST, SHAMAN, DRUID}, (2458,)),
)
OILS: tuple[tuple[set[int], tuple[int, ...]], ...] = (
    ({PALADIN, HUNTER, PRIEST, DRUID}, (20747, 20745)),          # mana oil
    ({MAGE, WARLOCK}, (20746, 20744)),                           # wizard oil
)
USE_QTY = {"potion": 5, "elixir": 2, "oil": 1, "bag": 1}


def _usable(entry: int, level: int) -> bool:
    return entry in ORDER_BY_ENTRY and ORDER_BY_ENTRY[entry].min_guild_lvl <= level


def _crafter_for(entry: int, requester: int, members: list[dict[str, Any]]) -> bool:
    tpl = ORDER_BY_ENTRY[entry]
    return any(
        m["guid"] != requester and m["skills"].get(tpl.skill_id, (0, 0))[0] >= tpl.min_skill for m in members
    )


def _needs_of(char: dict[str, Any], bank: dict[int, int], members: list[dict[str, Any]]) -> list[tuple[int, int, int, str]]:
    """(rank, item_entry, quantity, reason) for one companion; lower rank is more urgent."""
    guid, level, cls = char["guid"], char["level"], char["class"]
    held = char["holds"]
    out: list[tuple[int, int, int, str]] = []

    def stocked(entries: tuple[int, ...]) -> bool:
        return any(_usable(e, level) and (held.get(e, 0) or bank.get(e, 0)) for e in entries)

    def best(entries: tuple[int, ...]) -> int | None:
        return next((e for e in entries if _usable(e, level) and _crafter_for(e, guid, members)), None)

    def want(rank: int, entries: tuple[int, ...], reason: str) -> None:
        if stocked(entries):
            return
        entry = best(entries)
        if entry is not None:
            tpl = ORDER_BY_ENTRY[entry]
            out.append((rank, entry, USE_QTY.get(tpl.category, tpl.qty), reason))

    # 1. Crafting materials of the current bracket that someone else can make (bars and the like).
    for skill_id, (value, _max) in char["skills"].items():
        for low, high, mats in PROFESSION_GUIDE_TIERS.get(skill_id, []):
            if not (low <= value < high):
                continue
            for entry in mats:
                tpl = ORDER_BY_ENTRY.get(entry)
                if (tpl and tpl.priority == 1 and tpl.category in ("bars", "bolts") and not held.get(entry, 0)
                        and not bank.get(entry, 0) and _crafter_for(entry, guid, members)):
                    out.append((1, entry, tpl.qty, f"out of {tpl.item_name} for profession training"))
    # 2. Potions, 3. weapon oil and elixirs, 4. bags.
    want(2, HEALING_POTIONS, "no healing potion")
    if cls in MANA_CLASSES:
        want(2, MANA_POTIONS, "no mana potion")
    for classes, entries in OILS:
        if cls in classes:
            want(3, entries, "no weapon oil")
    for classes, entries in ELIXIRS:
        if cls in classes:
            want(3, entries, "no elixir")
    smallest = min(char["bags"], default=0) if len(char["bags"]) >= 4 else 0
    for entry, slots in BAGS:
        if slots > smallest and _usable(entry, level) and _crafter_for(entry, guid, members) and not held.get(entry, 0) \
                and not bank.get(entry, 0):
            out.append((4, entry, 1, "needs a bigger bag"))
            break
    return out


def plan_need_orders(
    members: list[dict[str, Any]],
    bank: dict[int, int],
    open_entries: set[int],
    recently_delivered: set[tuple[int, int]],
    open_count: int,
) -> list[dict[str, Any]]:
    """Pick up to MAX_NEED_ORDERS_PER_RUN orders, one open order per item, owner's own companions first."""
    room = min(MAX_NEED_ORDERS_PER_RUN, max(0, MAX_OPEN_ORDERS_WITH_NEEDS - open_count))
    ranked = []
    for char in members:
        core = 0 if char["name"] in OWNER_CORE else 1
        for rank, entry, qty, reason in _needs_of(char, bank, members):
            ranked.append((core, rank, -char["level"], char["name"], entry, qty, reason, char["guid"]))
    ranked.sort()
    chosen: list[dict[str, Any]] = []
    taken = set(open_entries)
    per_requester: dict[int, int] = {}
    for _core, _rank, _lvl, name, entry, qty, reason, guid in ranked:
        if len(chosen) >= room:
            break
        if entry in taken or (guid, entry) in recently_delivered or per_requester.get(guid, 0) >= 2:
            continue
        taken.add(entry)
        per_requester[guid] = per_requester.get(guid, 0) + 1
        chosen.append({
            "item_entry": entry, "name": ORDER_BY_ENTRY[entry].item_name, "quantity": qty,
            "requester_guid": guid, "requester_name": name, "reason": reason,
        })
    return chosen


def fetch_distribution_state(run_sql, guild_id: int) -> dict[str, Any]:
    """Companion members of the guild with their skills, holdings (bags and own bank) and bags, plus order history."""
    members: dict[int, dict[str, Any]] = {}
    for r in run_sql(
        "SELECT c.guid, c.name, c.level, c.class FROM characters c JOIN guild_member m ON m.guid = c.guid "
        f"WHERE m.guildid = {int(guild_id)} AND c.name IN (SELECT name FROM companion_schedule) ORDER BY c.guid;"
    ):
        members[int(r[0])] = {"guid": int(r[0]), "name": r[1], "level": int(r[2]), "class": int(r[3]),
                              "skills": {}, "holds": {}, "bags": []}
    if members:
        guids = ",".join(str(g) for g in members)
        for r in run_sql(f"SELECT guid, skill, value, max FROM character_skills WHERE guid IN ({guids});"):
            members[int(r[0])]["skills"][int(r[1])] = (int(r[2]), int(r[3]))
        entries = ",".join(str(t.item_entry) for t in LEVELING_ORDER_CATALOG)
        for r in run_sql(
            "SELECT ci.guid, ii.itemEntry, SUM(ii.count) FROM character_inventory ci "
            f"JOIN item_instance ii ON ii.guid = ci.item WHERE ci.guid IN ({guids}) AND ii.itemEntry IN ({entries}) "
            "GROUP BY ci.guid, ii.itemEntry;"
        ):
            members[int(r[0])]["holds"][int(r[1])] = int(r[2])
        for r in run_sql(
            "SELECT ci.guid, it.ContainerSlots FROM character_inventory ci JOIN item_instance ii ON ii.guid = ci.item "
            "JOIN acore_world.item_template it ON it.entry = ii.itemEntry "
            f"WHERE ci.guid IN ({guids}) AND ci.bag = 0 AND ci.slot BETWEEN 19 AND 22 AND it.class = 1;"
        ):
            members[int(r[0])]["bags"].append(int(r[1]))
    bank = {int(r[0]): int(r[1]) for r in run_sql(
        "SELECT ii.itemEntry, SUM(ii.count) FROM guild_bank_item g JOIN item_instance ii ON ii.guid = g.item_guid "
        f"WHERE g.guildid = {int(guild_id)} GROUP BY ii.itemEntry;"
    )}
    open_rows = run_sql("SELECT item_entry FROM companion_work_orders WHERE status IN ('open', 'claimed') "
                        "AND story NOT LIKE '%[Gear]%' AND story NOT LIKE '%[Mats]%';")
    recent = run_sql(
        "SELECT requester_guid, item_entry FROM companion_work_orders WHERE status = 'delivered' "
        f"AND updated_at > {int(time.time()) - REORDER_COOLDOWN_SEC};"
    )
    return {
        "members": list(members.values()),
        "bank": bank,
        "open_entries": {int(r[0]) for r in open_rows},
        "open_count": len(open_rows),
        "recently_delivered": {(int(r[0]), int(r[1])) for r in recent},
    }


def need_order_statements(orders: list[dict[str, Any]], sql_esc, now: int) -> list[str]:
    """One guarded INSERT per order, in a single transaction (same invariants as apply_quartermaster_plan)."""
    stmts = ["START TRANSACTION;",
             "SELECT id FROM companion_work_orders WHERE status IN ('open', 'claimed') FOR UPDATE;",
             "SET @qm_need_added = 0;"]
    for wo in orders:
        name = sql_esc(wo["requester_name"])
        story = sql_esc(f"{wo['requester_name']}: [Need] {wo['reason']}"[:215])
        entry = int(wo["item_entry"])
        stmts.append(
            "INSERT INTO companion_work_orders "
            "(requester_guid, requester_name, crafter_guid, crafter_name, item_entry, item_name, quantity, story, "
            "status, created_at, updated_at) "
            f"SELECT {int(wo['requester_guid'])}, '{name}', 0, '', {entry}, '{sql_esc(wo['name'])}', "
            f"{int(wo['quantity'])}, '{story}', 'open', {now}, {now} FROM DUAL "
            "WHERE (SELECT COUNT(*) FROM (SELECT id FROM companion_work_orders WHERE status IN ('open', 'claimed') "
            "AND story NOT LIKE '%[Gear]%' AND story NOT LIKE '%[Mats]%') "
            f"AS open_cnt) < {MAX_OPEN_ORDERS_WITH_NEEDS} AND NOT EXISTS (SELECT 1 FROM (SELECT item_entry FROM "
            f"companion_work_orders WHERE status IN ('open', 'claimed') AND story NOT LIKE '%[Gear]%' "
            f"AND story NOT LIKE '%[Mats]%') AS open_items WHERE item_entry = {entry});"
        )
        stmts.append("SET @qm_need_added = @qm_need_added + ROW_COUNT();")
    stmts += ["SELECT @qm_need_added;", "COMMIT;"]
    return stmts
