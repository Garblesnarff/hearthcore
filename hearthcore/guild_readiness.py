"""Deterministic read-only guild shift dungeon readiness & swap-suggestion audit.

Evaluates every non-core, non-lab guild shift against supported dungeons (`hearthcore.dungeons.DUNGEON_BY_ID`):
  - Role coverage (1 tank, 1 healer, 3 damage)
  - Level band fit (`recommended_min - 1 <= level <= max_level`, matching `guild_nightly.py`)
  - Tank shield readiness for shield-using tank classes (Warrior / Paladin)
  - Actionable 1-for-1 cross-shift swap suggestions when swapping an out-of-band member with an
    in-band member from another shift unlocks a dungeon for one or both shifts.

Pure core (`evaluate_guild_readiness`, `format_readiness_report`) has zero DB/network dependencies so
unit tests cover every rule deterministically; `live_guild_readiness_report` queries live MySQL + `brain.db`.
"""
from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Sequence

from .dungeons import DUNGEON_BY_ID, DungeonSpec

DEFAULT_DUNGEONS: tuple[str, ...] = (
    "deadmines_n",
    "shadowfang_keep_n",
    "stockade_n",
    "razorfen_kraul_n",
    "scarlet_monastery_graveyard_n",
)
SHIELD_TANK_CLASSES = frozenset({"warrior", "paladin"})
MAX_LEVELS_BELOW_RECOMMENDED = 1

CLASS_ID_TO_NAME = {
    1: "warrior",
    2: "paladin",
    3: "hunter",
    4: "rogue",
    5: "priest",
    6: "death_knight",
    7: "shaman",
    8: "mage",
    9: "warlock",
    11: "druid",
}


@dataclass(frozen=True)
class ShiftMember:
    guid: int
    name: str
    slug: str
    shift_group: str
    class_name: str
    level: int
    role: str  # "tank", "healer", "damage"
    has_shield: bool = False
    has_main_hand: bool = True
    enrolled_coop: bool = True


def _infer_role(class_name: str, has_shield: bool) -> str:
    cls = class_name.strip().lower()
    if cls in ("warrior", "paladin") and has_shield:
        return "tank"
    if cls == "priest":
        return "healer"
    if cls == "shaman" and has_shield:
        return "healer"
    return "damage"


def _member_fits_dungeon(m: ShiftMember, spec: DungeonSpec) -> tuple[bool, str]:
    if not m.enrolled_coop:
        return False, "not_enrolled_coop"
    min_ok = int(spec.recommended_min) - MAX_LEVELS_BELOW_RECOMMENDED
    if m.level < min_ok:
        return False, f"level_too_low({m.level}<{min_ok})"
    if m.level > int(spec.max_level):
        return False, f"level_too_high({m.level}>{spec.max_level})"
    if m.role == "tank" and m.class_name.lower() in SHIELD_TANK_CLASSES and not m.has_shield:
        return False, "tank_missing_shield"
    return True, "ok"


def evaluate_shift_for_dungeon(members: Sequence[ShiftMember], spec: DungeonSpec) -> dict[str, Any]:
    tanks: list[ShiftMember] = []
    healers: list[ShiftMember] = []
    dps: list[ShiftMember] = []
    blockers: list[str] = []

    for m in members:
        ok, reason = _member_fits_dungeon(m, spec)
        if not ok:
            blockers.append(f"{m.name}:{reason}")
            continue
        if m.role == "tank":
            tanks.append(m)
        elif m.role == "healer":
            healers.append(m)
        else:
            dps.append(m)

    # Secondary healer flexibility: if a shift has 2 healers and only 2 dps, 2nd healer can flex DPS
    # (matches shadow-match flexibility for Priests/Shamans/Druids), while still requiring >=1 tank & >=1 healer.
    flex_dps = list(dps)
    if len(healers) > 1 and len(flex_dps) < 3:
        flex_dps.extend(healers[1:])

    ready = len(tanks) >= 1 and len(healers) >= 1 and len(flex_dps) >= 3
    missing_roles: list[str] = []
    if len(tanks) < 1:
        missing_roles.append("tank")
    if len(healers) < 1:
        missing_roles.append("healer")
    if len(flex_dps) < 3:
        missing_roles.append(f"damage({len(flex_dps)}/3)")

    return {
        "dungeon_id": spec.dungeon_id,
        "dungeon_name": spec.name,
        "band": f"{spec.min_level}-{spec.max_level}",
        "ready": ready,
        "tanks": [m.name for m in tanks],
        "healers": [m.name for m in healers],
        "damage": [m.name for m in flex_dps],
        "missing_roles": missing_roles,
        "blockers": blockers,
    }


def _find_swap_suggestions(
    by_shift: dict[str, list[ShiftMember]],
    specs: Sequence[DungeonSpec],
    baseline_ready: dict[str, set[str]],
) -> list[dict[str, Any]]:
    """Find 1-for-1 same-role swaps across two shifts that strictly increase total ready (shift, dungeon) pairs
    without breaking any already-ready shift."""
    suggestions: list[dict[str, Any]] = []
    shifts = sorted(by_shift.keys())
    base_total = sum(len(v) for v in baseline_ready.values())

    for i, s1 in enumerate(shifts):
        for s2 in shifts[i + 1 :]:
            m1_list = by_shift[s1]
            m2_list = by_shift[s2]
            for a in m1_list:
                for b in m2_list:
                    if a.role != b.role:
                        continue
                    # Only consider swaps that actually change level band meaningfully.
                    if a.level == b.level:
                        continue
                    new_m1 = [b if x.guid == a.guid else x for x in m1_list]
                    new_m2 = [a if x.guid == b.guid else x for x in m2_list]
                    r1 = {sp.dungeon_id for sp in specs if evaluate_shift_for_dungeon(new_m1, sp)["ready"]}
                    r2 = {sp.dungeon_id for sp in specs if evaluate_shift_for_dungeon(new_m2, sp)["ready"]}
                    # Never break a shift that was already ready for a dungeon unless it still has >=1 ready dungeon.
                    if baseline_ready[s1] and not r1:
                        continue
                    if baseline_ready[s2] and not r2:
                        continue
                    new_total = base_total - len(baseline_ready[s1]) - len(baseline_ready[s2]) + len(r1) + len(r2)
                    unlocked_1 = sorted(r1 - baseline_ready[s1])
                    unlocked_2 = sorted(r2 - baseline_ready[s2])
                    if new_total > base_total and (unlocked_1 or unlocked_2):
                        suggestions.append(
                            {
                                "swap": f"{a.name} (Lv{a.level}, {s1}) <-> {b.name} (Lv{b.level}, {s2})",
                                "role": a.role,
                                "shift_a": s1,
                                "shift_b": s2,
                                "unlocked_a": unlocked_1,
                                "unlocked_b": unlocked_2,
                                "net_gain": new_total - base_total,
                            }
                        )

    suggestions.sort(key=lambda x: (-x["net_gain"], x["swap"]))
    return suggestions[:10]


def evaluate_guild_readiness(
    members: Sequence[ShiftMember],
    dungeon_ids: Sequence[str] = DEFAULT_DUNGEONS,
) -> dict[str, Any]:
    specs: list[DungeonSpec] = [DUNGEON_BY_ID[d] for d in dungeon_ids if d in DUNGEON_BY_ID]
    by_shift: dict[str, list[ShiftMember]] = {}
    for m in members:
        sg = m.shift_group.strip().lower()
        if not sg or sg.startswith("core-") or sg == "dungeon-lab":
            continue
        by_shift.setdefault(sg, []).append(m)

    shift_reports: dict[str, dict[str, Any]] = {}
    baseline_ready: dict[str, set[str]] = {}
    for sg in sorted(by_shift.keys()):
        roster = sorted(by_shift[sg], key=lambda x: (-x.level, x.name))
        evals = [evaluate_shift_for_dungeon(roster, sp) for sp in specs]
        ready_ids = [e["dungeon_id"] for e in evals if e["ready"]]
        baseline_ready[sg] = set(ready_ids)
        levels = [m.level for m in roster]
        shift_reports[sg] = {
            "count": len(roster),
            "level_range": f"{min(levels)}-{max(levels)}" if levels else "none",
            "ready_dungeons": ready_ids,
            "members": [
                {
                    "name": m.name,
                    "class": m.class_name,
                    "level": m.level,
                    "role": m.role,
                    "has_shield": m.has_shield,
                    "enrolled_coop": m.enrolled_coop,
                }
                for m in roster
            ],
            "dungeons": evals,
        }

    swaps = _find_swap_suggestions(by_shift, specs, baseline_ready)
    return {"shifts": shift_reports, "swap_suggestions": swaps}


def format_readiness_report(report: dict[str, Any]) -> str:
    lines: list[str] = ["=== Guild Shift Dungeon Readiness ==="]
    for sg, info in report.get("shifts", {}).items():
        ready_str = ", ".join(info["ready_dungeons"]) if info["ready_dungeons"] else "NONE"
        lines.append(f"\n[{sg}] ({info['count']} bots, Lv {info['level_range']}) -> READY: {ready_str}")
        for m in info["members"]:
            shd = " [shield]" if m["has_shield"] else ""
            enr = "" if m["enrolled_coop"] else " [UNENROLLED]"
            lines.append(f"  - {m['name']:<14} Lv{m['level']:<2} {m['class']:<8} role={m['role']:<6}{shd}{enr}")
        if not info["ready_dungeons"]:
            for d in info["dungeons"]:
                if d["blockers"] or d["missing_roles"]:
                    miss = ", ".join(d["missing_roles"]) if d["missing_roles"] else "none"
                    blk = ", ".join(d["blockers"][:3]) if d["blockers"] else "none"
                    lines.append(f"    * {d['dungeon_id']} ({d['band']}): missing=[{miss}] blockers=[{blk}]")

    swaps = report.get("swap_suggestions") or []
    if swaps:
        lines.append("\n=== Suggested Cross-Shift Swaps ===")
        for s in swaps:
            parts = []
            if s["unlocked_a"]:
                parts.append(f"{s['shift_a']} unlocks {', '.join(s['unlocked_a'])}")
            if s["unlocked_b"]:
                parts.append(f"{s['shift_b']} unlocks {', '.join(s['unlocked_b'])}")
            lines.append(f"  * {s['swap']} -> {'; '.join(parts)}")
    return "\n".join(lines)


def live_guild_readiness_report(
    *,
    sql_query: Callable[[str], list[tuple[Any, ...]]],
    db_path: Path,
    dungeon_ids: Sequence[str] = DEFAULT_DUNGEONS,
) -> dict[str, Any]:
    enrolled_by_slug: dict[str, bool] = {}
    if db_path.is_file():
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        try:
            for slug, enr in conn.execute("SELECT lower(slug), enrolled_coop FROM personas"):
                enrolled_by_slug[str(slug)] = bool(enr)
        finally:
            conn.close()

    rows = sql_query(
        """
        SELECT c.guid, c.name, cs.shift_group, c.class, c.level,
               (SELECT COUNT(*) FROM acore_characters.character_inventory ci
                JOIN acore_characters.item_instance ii ON ii.guid = ci.item
                JOIN acore_world.item_template it ON it.entry = ii.itemEntry
                WHERE ci.guid = c.guid AND ci.bag = 0 AND ci.slot = 16
                  AND it.class = 4 AND it.subclass = 6) AS has_shield,
               (SELECT COUNT(*) FROM acore_characters.character_inventory ci
                WHERE ci.guid = c.guid AND ci.bag = 0 AND ci.slot = 15) AS has_mh
        FROM acore_characters.characters c
        JOIN acore_characters.companion_schedule cs ON cs.name = c.name
        WHERE cs.shift_group NOT LIKE 'core-%' AND cs.shift_group != 'dungeon-lab'
        ORDER BY cs.start_hour, cs.shift_group, c.level DESC, c.name
        """
    )
    members: list[ShiftMember] = []
    for row in rows:
        guid, name, shift_group, cls_id, level, has_shield, has_mh = row
        slug = str(name).strip().lower()
        cls_name = CLASS_ID_TO_NAME.get(int(cls_id), "unknown")
        shd = bool(int(has_shield or 0))
        members.append(
            ShiftMember(
                guid=int(guid),
                name=str(name),
                slug=slug,
                shift_group=str(shift_group),
                class_name=cls_name,
                level=int(level),
                role=_infer_role(cls_name, shd),
                has_shield=shd,
                has_main_hand=bool(int(has_mh or 0)),
                enrolled_coop=enrolled_by_slug.get(slug, True),
            )
        )
    return evaluate_guild_readiness(members, dungeon_ids=dungeon_ids)
