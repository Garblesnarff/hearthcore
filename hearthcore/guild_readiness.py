"""Deterministic read-only guild shift dungeon readiness & swap-suggestion audit.

Evaluates every non-core, non-lab guild shift against supported dungeons (`hearthcore.dungeons.DUNGEON_BY_ID`):
  - Live talent spec -> role via `data/talent_tabs_dbc.csv` + `SPEC_TAB_PRIMARY_ROLE` in `hearthcore.dungeons`
    (unknown/empty spec -> `unknown`, which does not count toward any role)
  - Role coverage (1 tank, 1 healer, 3 damage)
  - Level band fit (`recommended_min - MAX_LEVELS_BELOW_RECOMMENDED <= level <= max_level`)
  - Tank shield readiness for shield-using tank classes (Warrior / Paladin)
  - Route availability from `hearthcore.crucible.routes.ROUTES` (`no route` and `route not proven` dungeons
    are never marked READY and never receive swap suggestions)
  - Actionable 1-for-1 cross-shift swap suggestions when swapping an out-of-band member with an
    in-band member from another shift unlocks a routed dungeon for one or both shifts.

Pure core (`evaluate_guild_readiness`, `format_readiness_report`, `resolve_role_from_talents`) has zero
DB/network dependencies so unit tests cover every rule deterministically; `live_guild_readiness_report`
queries live MySQL + `brain.db`.
"""
from __future__ import annotations

import csv
import re
import sqlite3
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

from .crucible.routes import ROUTES as CRUCIBLE_ROUTES
from .dungeons import (
    DRUID_THICK_HIDE_TALENTS,
    DUNGEON_BY_ID,
    SPEC_TAB_PRIMARY_ROLE,
    DungeonSpec,
)
from .guild_nightly import MAX_LEVELS_BELOW_RECOMMENDED

DEFAULT_DUNGEONS: tuple[str, ...] = (
    "deadmines_n",
    "sfk_n",
    "stockade_n",
    "razorfen_kraul_n",
    "scarlet_monastery_graveyard_n",
)
SHIELD_TANK_CLASSES = frozenset({"warrior", "paladin"})
TALENT_DBC_CSV = Path(__file__).resolve().parents[1] / "data" / "talent_tabs_dbc.csv"

# Multi-wing maps where only specific LFG dungeon IDs have a hand-authored route in LookupDungeonRoute.
ROUTED_MULTI_WING_LFG_IDS: dict[int, frozenset[int]] = {
    189: frozenset({18, 163, 164, 165}),  # All 4 Scarlet Monastery wings
}

# Dungeons that require at least one fitting shift member to own a specific key item (e.g. The Scarlet Key 7146).
DUNGEON_REQUIRED_KEYS: dict[str, tuple[int, ...]] = {
    "scarlet_monastery_armory_n": (7146,),
    "scarlet_monastery_cathedral_n": (7146,),
}

# Dungeons whose scripted route + door/gate/lever path has been proven and cleared for live runs.
# Newly added routes stay `route not proven` (not READY, no swap suggestions) until cleared.
PROVEN_ROUTE_DUNGEONS: frozenset[str] = frozenset({
    "deadmines_n",
    "stockade_n",
    "scarlet_monastery_graveyard_n",
    # Door audit 2026-12-30 (#367): no closed door within 30 yd of any leg.
    "razorfen_kraul_n",
    "scarlet_monastery_library_n",
})

CLASS_ID_TO_NAME = {
    1: "warrior",
    2: "paladin",
    3: "hunter",
    4: "rogue",
    5: "priest",
    6: "death knight",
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
    role: str  # "tank", "healer", "damage", or "unknown"
    has_shield: bool = False
    has_main_hand: bool = True
    enrolled_coop: bool = True
    spec_tab: int | None = None
    owned_keys: frozenset[int] = frozenset()


@lru_cache(maxsize=1)
def load_talent_tab_map(csv_path: Path = TALENT_DBC_CSV) -> dict[int, tuple[int, int]]:
    """Return {spell_id: (spec_tab_0_1_2, rank_points)} from committed WotLK Talent.dbc + TalentTab.dbc CSV."""
    out: dict[int, tuple[int, int]] = {}
    with csv_path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            out[int(row["spell_id"])] = (int(row["spec_tab"]), int(row["rank"]))
    return out


def resolve_spec_tab_from_talents(
    talent_spells: Iterable[int],
    talent_map: dict[int, tuple[int, int]] | None = None,
) -> int | None:
    """Return dominant talent tab (0, 1, or 2) from active character_talent spell IDs, or None if unknown/tied."""
    tmap = talent_map if talent_map is not None else load_talent_tab_map()
    pts = [0, 0, 0]
    for sp in talent_spells:
        entry = tmap.get(int(sp))
        if entry is not None:
            tab, rank = entry
            if 0 <= tab <= 2:
                pts[tab] += rank
    best = max(pts)
    if best <= 0:
        return None
    winners = [i for i, p in enumerate(pts) if p == best]
    return winners[0] if len(winners) == 1 else None


def resolve_role_from_talents(
    class_name: str,
    talent_spells: Iterable[int],
    *,
    spec_tab: int | None = None,
    talent_map: dict[int, tuple[int, int]] | None = None,
) -> tuple[str, int | None]:
    """Return (role, spec_tab) using SPEC_TAB_PRIMARY_ROLE from dungeons.py. Unknown spec -> ('unknown', None)."""
    cls = class_name.strip().lower()
    sp_set = {int(s) for s in talent_spells}
    tab = spec_tab if spec_tab is not None else resolve_spec_tab_from_talents(sp_set, talent_map=talent_map)
    if tab is None:
        return "unknown", None
    if cls == "druid" and tab == 1 and (sp_set & DRUID_THICK_HIDE_TALENTS):
        return "tank", tab
    role = SPEC_TAB_PRIMARY_ROLE.get((cls, tab))
    return (role, tab) if role else ("unknown", tab)


def dungeon_has_route(spec: DungeonSpec) -> bool:
    """True iff the dungeon has a scripted route in crucible/routes.py (and LookupDungeonRoute)."""
    if spec.map_id not in CRUCIBLE_ROUTES:
        return False
    allowed_wings = ROUTED_MULTI_WING_LFG_IDS.get(spec.map_id)
    if allowed_wings is not None:
        return int(spec.lfg_dungeon_id) in allowed_wings
    return True


def dungeon_route_proven(spec: DungeonSpec) -> bool:
    """True iff the dungeon has a scripted route AND its door/gate/route path has been proven."""
    return dungeon_has_route(spec) and spec.dungeon_id in PROVEN_ROUTE_DUNGEONS


def _member_fits_dungeon(m: ShiftMember, spec: DungeonSpec) -> tuple[bool, str]:
    if not m.enrolled_coop:
        return False, "not_enrolled_coop"
    if m.role not in ("tank", "healer", "damage"):
        return False, "role_unknown"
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
        elif m.role == "damage":
            dps.append(m)

    flex_dps = list(dps)
    if len(healers) > 1 and len(flex_dps) < 3:
        flex_dps.extend(healers[1:])

    has_route = dungeon_has_route(spec)
    route_proven = dungeon_route_proven(spec)
    required_keys = DUNGEON_REQUIRED_KEYS.get(spec.dungeon_id, ())
    fitting_members = tanks + healers + flex_dps
    missing_keys = [
        int(key_id)
        for key_id in required_keys
        if not any(int(key_id) in m.owned_keys for m in fitting_members)
    ]
    for key_id in missing_keys:
        blockers.append(f"missing_key({key_id})")
    has_keys = not missing_keys
    team_fits = len(tanks) >= 1 and len(healers) >= 1 and len(flex_dps) >= 3
    ready = route_proven and team_fits and has_keys
    missing_roles: list[str] = []
    if len(tanks) < 1:
        missing_roles.append("tank")
    if len(healers) < 1:
        missing_roles.append("healer")
    if len(flex_dps) < 3:
        missing_roles.append(f"damage({len(flex_dps)}/3)")

    if ready:
        status = "ready"
    elif not has_route:
        status = "no_route"
    elif not route_proven:
        status = "route_not_proven"
    else:
        status = "not_ready"

    return {
        "dungeon_id": spec.dungeon_id,
        "dungeon_name": spec.name,
        "band": f"{spec.min_level}-{spec.max_level}",
        "has_route": has_route,
        "route_proven": route_proven,
        "status": status,
        "ready": ready,
        "team_fits": team_fits,
        "has_keys": has_keys,
        "missing_keys": missing_keys,
        "tanks": [m.name for m in tanks],
        "healers": [m.name for m in healers],
        "damage": [m.name for m in flex_dps],
        "missing_roles": missing_roles,
        "blockers": blockers,
    }


def _find_swap_suggestions(
    by_shift: dict[str, list[ShiftMember]],
    routed_specs: Sequence[DungeonSpec],
    baseline_ready: dict[str, set[str]],
) -> list[dict[str, Any]]:
    """Find 1-for-1 same-role swaps across two shifts that strictly increase total ready (shift, routed_dungeon)
    pairs without breaking any already-ready shift. Never suggests swaps for dungeons without a route."""
    suggestions: list[dict[str, Any]] = []
    shifts = sorted(by_shift.keys())
    base_total = sum(len(v) for v in baseline_ready.values())

    for i, s1 in enumerate(shifts):
        for s2 in shifts[i + 1 :]:
            m1_list = by_shift[s1]
            m2_list = by_shift[s2]
            for a in m1_list:
                if a.role not in ("tank", "healer", "damage"):
                    continue
                for b in m2_list:
                    if b.role != a.role or a.level == b.level:
                        continue
                    new_m1 = [b if x.guid == a.guid else x for x in m1_list]
                    new_m2 = [a if x.guid == b.guid else x for x in m2_list]
                    r1 = {sp.dungeon_id for sp in routed_specs if evaluate_shift_for_dungeon(new_m1, sp)["ready"]}
                    r2 = {sp.dungeon_id for sp in routed_specs if evaluate_shift_for_dungeon(new_m2, sp)["ready"]}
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
    specs: list[DungeonSpec] = []
    for d in dungeon_ids:
        if d not in DUNGEON_BY_ID:
            raise ValueError(f"unknown dungeon id: {d}")
        specs.append(DUNGEON_BY_ID[d])
    proven_specs = [sp for sp in specs if dungeon_route_proven(sp)]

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
        no_route_ids = [e["dungeon_id"] for e in evals if not e["has_route"]]
        unproven_ids = [e["dungeon_id"] for e in evals if e["has_route"] and not e["route_proven"]]
        baseline_ready[sg] = set(ready_ids)
        levels = [m.level for m in roster]
        shift_reports[sg] = {
            "count": len(roster),
            "level_range": f"{min(levels)}-{max(levels)}" if levels else "none",
            "ready_dungeons": ready_ids,
            "no_route_dungeons": no_route_ids,
            "unproven_route_dungeons": unproven_ids,
            "members": [
                {
                    "name": m.name,
                    "class": m.class_name,
                    "level": m.level,
                    "role": m.role,
                    "spec_tab": m.spec_tab,
                    "has_shield": m.has_shield,
                    "enrolled_coop": m.enrolled_coop,
                }
                for m in roster
            ],
            "dungeons": evals,
        }

    swaps = _find_swap_suggestions(by_shift, proven_specs, baseline_ready)
    return {"shifts": shift_reports, "swap_suggestions": swaps}


def format_readiness_report(report: dict[str, Any]) -> str:
    lines: list[str] = ["=== Guild Shift Dungeon Readiness ==="]
    for sg, info in report.get("shifts", {}).items():
        ready_str = ", ".join(info["ready_dungeons"]) if info["ready_dungeons"] else "NONE"
        lines.append(f"\n[{sg}] ({info['count']} bots, Lv {info['level_range']}) -> READY: {ready_str}")
        for m in info["members"]:
            shd = " [shield]" if m["has_shield"] else ""
            enr = "" if m["enrolled_coop"] else " [UNENROLLED]"
            lines.append(f"  - {m['name']:<14} Lv{m['level']:<2} {m['class']:<8} role={m['role']:<7}{shd}{enr}")
        for d in info["dungeons"]:
            key_notes = [f"missing_key({k})" for k in d.get("missing_keys", ())]
            if not d["has_route"]:
                notes = (["team fits"] if d["team_fits"] else []) + key_notes
                fit_note = f" ({'; '.join(notes)})" if notes else ""
                lines.append(f"    * {d['dungeon_id']} ({d['band']}): no route{fit_note}")
            elif not d.get("route_proven", True):
                notes = (["team fits"] if d["team_fits"] else []) + key_notes
                fit_note = f" ({'; '.join(notes)})" if notes else ""
                lines.append(f"    * {d['dungeon_id']} ({d['band']}): route not proven{fit_note}")
            elif not d["ready"] and (not info["ready_dungeons"] or key_notes):
                miss = ", ".join(d["missing_roles"]) if d["missing_roles"] else "none"
                shown_blockers = list(d["blockers"][:3])
                for kn in key_notes:
                    if kn not in shown_blockers:
                        shown_blockers.append(kn)
                blk = ", ".join(shown_blockers) if shown_blockers else "none"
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

    parity = report.get("config_parity")
    if parity is not None:
        lines.append("\n=== Coop Config Parity (.env vs playerbots.conf) ===")
        if parity.get("ok"):
            lines.append(
                f"  OK: {len(parity.get('env_dungeons', []))} dungeon(s) match between .env and playerbots.conf"
            )
        else:
            for err in parity.get("errors", []):
                lines.append(f"  ERROR: {err}")
    return "\n".join(lines)


_CONF_MAPS_RE = re.compile(r'^\s*AiPlayerbot\.Companion\.Coop\.EnabledDungeonMaps\s*=\s*"?([^"#\r\n]*)"?', re.M)
_CONF_LFGS_RE = re.compile(r'^\s*AiPlayerbot\.Companion\.Coop\.EnabledLfgDungeons\s*=\s*"?([^"#\r\n]*)"?', re.M)
_ENV_DUNGEONS_RE = re.compile(r'^\s*HEARTHCORE_COOP_DUNGEONS\s*=\s*"?([^"#\r\n]*)"?', re.M)


def _parse_int_csv(raw: str) -> tuple[list[int], list[str]]:
    vals: list[int] = []
    bad: list[str] = []
    for tok in raw.split(","):
        t = tok.strip().strip('"').strip("'")
        if not t:
            continue
        if t.isdigit():
            vals.append(int(t))
        else:
            bad.append(t)
    return vals, bad


def check_coop_config_parity(
    env_dungeons: Sequence[str],
    conf_maps: Iterable[int],
    conf_lfg_ids: Iterable[int],
) -> dict[str, Any]:
    """Compare HEARTHCORE_COOP_DUNGEONS (.env) against playerbots.conf EnabledDungeonMaps & EnabledLfgDungeons.

    Returns ``{"ok": bool, "env_dungeons": [...], "conf_maps": [...], "conf_lfg_ids": [...], "errors": [...]}``
    reporting an error for any dungeon enabled in only one of the two files.
    """
    cmap_set = {int(x) for x in conf_maps}
    clfg_set = {int(x) for x in conf_lfg_ids}
    errors: list[str] = []

    env_specs: list[DungeonSpec] = []
    clean_env: list[str] = []
    for raw_id in env_dungeons:
        d = raw_id.strip()
        if not d:
            continue
        clean_env.append(d)
        spec = DUNGEON_BY_ID.get(d)
        if spec is None:
            errors.append(f"unknown dungeon {d!r} in HEARTHCORE_COOP_DUNGEONS (.env)")
            continue
        env_specs.append(spec)
        missing_parts: list[str] = []
        if int(spec.map_id) not in cmap_set:
            missing_parts.append(f"map {spec.map_id}")
        if int(spec.lfg_dungeon_id) not in clfg_set:
            missing_parts.append(f"lfg {spec.lfg_dungeon_id}")
        if missing_parts:
            errors.append(
                f"{d} (map={spec.map_id}, lfg={spec.lfg_dungeon_id}): enabled in .env only; "
                f"missing from playerbots.conf ({', '.join(missing_parts)})"
            )

    env_map_set = {int(sp.map_id) for sp in env_specs}
    env_lfg_set = {int(sp.lfg_dungeon_id) for sp in env_specs}
    lfg_to_dungeon = {int(sp.lfg_dungeon_id): sp.dungeon_id for sp in DUNGEON_BY_ID.values()}

    for lfg_id in sorted(clfg_set - env_lfg_set):
        dname = lfg_to_dungeon.get(lfg_id, f"lfg={lfg_id}")
        errors.append(f"{dname} (lfg={lfg_id}): enabled in playerbots.conf only; missing from .env HEARTHCORE_COOP_DUNGEONS")

    for map_id in sorted(cmap_set - env_map_set):
        errors.append(f"map {map_id}: enabled in playerbots.conf EnabledDungeonMaps only; missing from .env HEARTHCORE_COOP_DUNGEONS")

    return {
        "ok": len(errors) == 0,
        "env_dungeons": clean_env,
        "conf_maps": sorted(cmap_set),
        "conf_lfg_ids": sorted(clfg_set),
        "errors": errors,
    }


def check_coop_config_parity_files(env_path: Path, conf_path: Path) -> dict[str, Any]:
    """Read `.env` and `playerbots.conf` from disk and compare their enabled coop dungeon lists."""
    errors: list[str] = []
    if not env_path.is_file():
        errors.append(f".env file not found: {env_path}")
    if not conf_path.is_file():
        errors.append(f"playerbots.conf not found: {conf_path}")
    if errors:
        return {"ok": False, "env_dungeons": [], "conf_maps": [], "conf_lfg_ids": [], "errors": errors}

    env_text = env_path.read_text(encoding="utf-8", errors="replace")
    conf_text = conf_path.read_text(encoding="utf-8", errors="replace")

    m_env = _ENV_DUNGEONS_RE.search(env_text)
    env_dungeons = [x.strip() for x in m_env.group(1).split(",") if x.strip()] if m_env else []

    m_maps = _CONF_MAPS_RE.search(conf_text)
    m_lfgs = _CONF_LFGS_RE.search(conf_text)
    conf_maps, bad_maps = _parse_int_csv(m_maps.group(1)) if m_maps else ([], [])
    conf_lfgs, bad_lfgs = _parse_int_csv(m_lfgs.group(1)) if m_lfgs else ([], [])

    res = check_coop_config_parity(env_dungeons, conf_maps, conf_lfgs)
    for tok in bad_maps:
        res["errors"].append(f"non-numeric token {tok!r} in playerbots.conf EnabledDungeonMaps")
    for tok in bad_lfgs:
        res["errors"].append(f"non-numeric token {tok!r} in playerbots.conf EnabledLfgDungeons")
    res["ok"] = len(res["errors"]) == 0
    return res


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

    tracked_keys = sorted({k for ks in DUNGEON_REQUIRED_KEYS.values() for k in ks})
    key_in_clause = ",".join(str(int(k)) for k in tracked_keys) or "0"
    rows = sql_query(
        f"""
        SELECT c.guid, c.name, cs.shift_group, c.class, c.level,
               (SELECT COUNT(*) FROM acore_characters.character_inventory ci
                JOIN acore_characters.item_instance ii ON ii.guid = ci.item
                JOIN acore_world.item_template it ON it.entry = ii.itemEntry
                WHERE ci.guid = c.guid AND ci.bag = 0 AND ci.slot = 16
                  AND it.class = 4 AND it.subclass = 6) AS has_shield,
               (SELECT COUNT(*) FROM acore_characters.character_inventory ci
                WHERE ci.guid = c.guid AND ci.bag = 0 AND ci.slot = 15) AS has_mh,
               (SELECT GROUP_CONCAT(ct.spell)
                FROM acore_characters.character_talent ct
                WHERE ct.guid = c.guid
                  AND (ct.specMask = 0 OR (ct.specMask & (1 << c.activeTalentGroup)) != 0)) AS talent_spells,
               (SELECT GROUP_CONCAT(DISTINCT ii.itemEntry)
                FROM acore_characters.character_inventory ci
                JOIN acore_characters.item_instance ii ON ii.guid = ci.item
                WHERE ci.guid = c.guid AND ii.itemEntry IN ({key_in_clause})) AS owned_keys
        FROM acore_characters.characters c
        JOIN acore_characters.companion_schedule cs ON cs.name = c.name
        WHERE cs.shift_group NOT LIKE 'core-%' AND cs.shift_group != 'dungeon-lab'
        ORDER BY cs.start_hour, cs.shift_group, c.level DESC, c.name
        """
    )
    tmap = load_talent_tab_map()
    members: list[ShiftMember] = []
    for row in rows:
        guid, name, shift_group, cls_id, level, has_shield, has_mh, talent_csv = row[:8]
        owned_keys_csv = row[8] if len(row) > 8 else None
        slug = str(name).strip().lower()
        cls_name = CLASS_ID_TO_NAME.get(int(cls_id), "unknown")
        shd = bool(int(has_shield or 0))
        talents = [int(x) for x in str(talent_csv).split(",") if x.strip().isdigit()] if talent_csv else []
        owned_keys = frozenset(
            int(x) for x in str(owned_keys_csv).split(",") if x.strip().isdigit()
        ) if owned_keys_csv else frozenset()
        role, spec_tab = resolve_role_from_talents(cls_name, talents, talent_map=tmap)
        members.append(
            ShiftMember(
                guid=int(guid),
                name=str(name),
                slug=slug,
                shift_group=str(shift_group),
                class_name=cls_name,
                level=int(level),
                role=role,
                has_shield=shd,
                has_main_hand=bool(int(has_mh or 0)),
                enrolled_coop=enrolled_by_slug.get(slug, False),
                spec_tab=spec_tab,
                owned_keys=owned_keys,
            )
        )
    return evaluate_guild_readiness(members, dungeon_ids=dungeon_ids)
