"""Gameplay-quality counters for Atlas experiments, built only from sources master already writes.

A cost reduction is meaningless if the bots did less. These counters are the minimum guard:
  - companion_events rows (CompanionLife.cpp RecordEventInternal): quest_done, level_up, craft_done,
    work_order, skill_up, boss_kill, death, wipe
  - the stuck-recovery log lines (CompanionBotMgr.cpp): "idle-unstuck stage=" and "combat stuck unstuck"
They are COUNTS over a window. They are not a measure of competence; Crucible scenarios are.
Owner supplies events.tsv with ops/atlas/quality-events.sql (read-only SELECT) and the server log.
"""
from __future__ import annotations

import re
from typing import Dict, Iterable

EVENT_TYPES = ("quest_done", "level_up", "craft_done", "work_order", "skill_up", "boss_kill", "death", "wipe")
_IDLE_STUCK = re.compile(r"Companion \S+: idle-unstuck stage=")
_COMBAT_STUCK = re.compile(r"Companion \S+: combat stuck unstuck sec=")

# metric -> direction ("higher" is better / "lower" is better). Only these are used by the A/B guard.
DIRECTION: Dict[str, str] = {
    "quests_per_bot_hour": "higher", "level_ups_per_bot_hour": "higher", "crafts_per_bot_hour": "higher",
    "work_order_events_per_bot_hour": "higher", "skill_ups_per_bot_hour": "higher",
    "deaths_per_bot_hour": "lower", "stuck_per_bot_hour": "lower",
}


def parse_events_tsv(lines: Iterable[str]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or line.lower().startswith("event_type"):
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise ValueError(f"bad events.tsv line: {line!r}")
        out[parts[0]] = out.get(parts[0], 0) + int(parts[1])
    return out


def count_stuck(lines: Iterable[str]) -> int:
    n = 0
    for line in lines:
        if _IDLE_STUCK.search(line) or _COMBAT_STUCK.search(line):
            n += 1
    return n


def quality_metrics(events: Dict[str, int], stuck_lines: int, bots: int, wall_s: float) -> Dict[str, float]:
    if bots <= 0 or wall_s <= 0:
        raise ValueError("bots and wall_s must be > 0")
    bot_hours = bots * wall_s / 3600.0
    g = lambda k: events.get(k, 0) / bot_hours  # noqa: E731
    return {
        "quests_per_bot_hour": g("quest_done"), "level_ups_per_bot_hour": g("level_up"),
        "crafts_per_bot_hour": g("craft_done"), "work_order_events_per_bot_hour": g("work_order"),
        "skill_ups_per_bot_hour": g("skill_up"), "deaths_per_bot_hour": (events.get("death", 0) +
                                                                          events.get("wipe", 0)) / bot_hours,
        "stuck_per_bot_hour": stuck_lines / bot_hours,
    }
