"""Gameplay-quality counters for Atlas experiments, built only from sources master already writes.

A cost reduction is meaningless if the bots did less. These counters are the minimum guard:
  - companion_events rows (CompanionLife.cpp RecordEventInternal): quest_done, level_up, craft_done,
    work_order, skill_up, boss_kill, death, wipe
  - the stuck-recovery log lines (CompanionBotMgr.cpp): "idle-unstuck stage=" and "combat stuck unstuck"
They are COUNTS over a window. They are not a measure of competence; Crucible scenarios are.
Owner supplies events.tsv with ops/atlas/quality-events.sql (read-only SELECT) and the server log.
"""
from __future__ import annotations

import math
import re
from typing import Dict, Iterable, Optional

EVENT_TYPES = ("quest_done", "level_up", "craft_done", "work_order", "skill_up", "boss_kill", "death", "wipe")
_IDLE_STUCK = re.compile(r"Companion \S+: idle-unstuck stage=")
_COMBAT_STUCK = re.compile(r"Companion \S+: combat stuck unstuck sec=")

# metric -> direction ("higher" is better / "lower" is better). Only these are used by the A/B guard.
DIRECTION: Dict[str, str] = {
    "quests_per_bot_hour": "higher", "level_ups_per_bot_hour": "higher", "crafts_per_bot_hour": "higher",
    "work_order_events_per_bot_hour": "higher", "skill_ups_per_bot_hour": "higher",
    "deaths_per_bot_hour": "lower", "stuck_per_bot_hour": "lower",
    "boss_kills_per_bot_hour": "higher",   # was listed as an evidence source but never guarded (review of #215)
}
# Optional guard: share of measured bot-time that was ACTIVE (moving or fighting). Only exists when a presence
# capture was taken; a candidate that is cheap because its bots stand still shows up here.
OPTIONAL_DIRECTION: Dict[str, str] = {"active_fraction": "higher"}
ALL_DIRECTION: Dict[str, str] = {**DIRECTION, **OPTIONAL_DIRECTION}

EVENTS_HEADER = "event_type\tcount"
_TRAILER = re.compile(r"^#\s*atlas-events-end\s+rows=(\d+)\s*$")


class EventsChannelError(ValueError):
    """The events file is empty, unterminated or inconsistent: the collection channel failed.
    This is NOT the same as a window with zero events."""


def parse_events_tsv(lines: Iterable[str], strict: bool = False) -> Dict[str, int]:
    """Parse events.tsv.

    strict=True is what every experiment path uses. It requires the header line AND the terminator written by
    events_sql.events_tsv (``# atlas-events-end rows=N``, N = number of data rows). An empty, header-less,
    unterminated (truncated) or miscounted file raises EventsChannelError: it must never become zero counters.
    A terminated file with rows=0 is a real "no events in the window" and returns {}.
    strict=False keeps the old lenient parse for ad-hoc use.
    """
    out: Dict[str, int] = {}
    saw_header = False
    trailer_rows = None
    data_rows = 0
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        m = _TRAILER.match(line)
        if m:
            trailer_rows = int(m.group(1))
            continue
        if line.startswith("#"):
            continue
        if line.lower().startswith("event_type"):
            saw_header = True
            continue
        parts = line.split("\t")
        if len(parts) != 2:
            raise ValueError(f"bad events.tsv line: {line!r}")
        try:
            n = int(parts[1])
        except ValueError:
            raise ValueError(f"bad count in events.tsv line: {line!r}") from None
        if n < 0:
            raise ValueError(f"negative count in events.tsv line: {line!r}")
        out[parts[0]] = out.get(parts[0], 0) + n
        data_rows += 1
    if strict:
        if not saw_header:
            raise EventsChannelError("events file has no header: empty or foreign file, not a zero-event window")
        if trailer_rows is None:
            raise EventsChannelError("events file has no end marker: truncated or failed collection")
        if trailer_rows != data_rows:
            raise EventsChannelError(f"events file end marker says {trailer_rows} rows, found {data_rows}")
    return out


def count_stuck(lines: Iterable[str]) -> int:
    n = 0
    for line in lines:
        if _IDLE_STUCK.search(line) or _COMBAT_STUCK.search(line):
            n += 1
    return n


def quality_metrics(events: Dict[str, int], stuck_lines: int, bots: int, wall_s: float,
                    bot_hours: Optional[float] = None, active_fraction: Optional[float] = None) -> Dict[str, float]:
    """Counters per bot-hour. bot_hours (measured presence) wins over the nominal bots * wall_s."""
    if bots <= 0 or wall_s <= 0:
        raise ValueError("bots and wall_s must be > 0")
    if bot_hours is None:
        bot_hours = bots * wall_s / 3600.0
    if not (isinstance(bot_hours, (int, float)) and math.isfinite(bot_hours) and bot_hours > 0):
        raise ValueError("bot_hours must be a finite number > 0")
    g = lambda k: events.get(k, 0) / bot_hours  # noqa: E731
    out = {
        "boss_kills_per_bot_hour": g("boss_kill"),
        "quests_per_bot_hour": g("quest_done"), "level_ups_per_bot_hour": g("level_up"),
        "crafts_per_bot_hour": g("craft_done"), "work_order_events_per_bot_hour": g("work_order"),
        "skill_ups_per_bot_hour": g("skill_up"), "deaths_per_bot_hour": (events.get("death", 0) +
                                                                          events.get("wipe", 0)) / bot_hours,
        "stuck_per_bot_hour": stuck_lines / bot_hours,
    }
    if active_fraction is not None:
        out["active_fraction"] = float(active_fraction)
    return out
