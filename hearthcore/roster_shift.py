"""Publish-time roster guard: every confirmed member must stay on shift for the whole run (issue #228).

companion_schedule holds start_hour/end_hour (local hours, end exclusive; 24 = midnight) and a 7-bit
days_mask (bit 0 = Sunday). always_online = 1 means no window.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Callable


def _covers_minute(start_hour: int, end_hour: int, days_mask: int, when: datetime) -> bool:
    if not (days_mask >> ((when.weekday() + 1) % 7)) & 1:
        return False
    hour = when.hour + when.minute / 60.0
    if start_hour == 0 and end_hour == 24:
        return True
    return start_hour <= hour < end_hour


def shift_covers_run(
    schedule: dict[str, Any] | None,
    now_ts: int,
    until_ts: int,
    step_minutes: int = 5,
) -> bool:
    """True when the schedule row covers every step from now until the run's end."""
    if schedule is None:
        return False
    if int(schedule.get("always_online") or 0) == 1:
        return True
    start_hour = int(schedule["start_hour"])
    end_hour = int(schedule["end_hour"])
    days_mask = int(schedule["days_mask"])
    t = datetime.fromtimestamp(int(now_ts))
    end = datetime.fromtimestamp(int(until_ts))
    step = timedelta(minutes=step_minutes)
    while t <= end:
        if not _covers_minute(start_hour, end_hour, days_mask, t):
            return False
        t += step
    return True


def roster_shift_gaps(
    guids_to_names: dict[int, str],
    sql_exec: Callable[[str], Any],
    now_ts: int,
    until_ts: int,
) -> list[str]:
    """Names of roster members whose shift does not cover [now, until]. Empty list means publishable."""
    if not guids_to_names:
        return []
    names = ", ".join("'" + str(n).replace("'", "''") + "'" for n in guids_to_names.values())
    rows = sql_exec(
        "SELECT name, shift_group, start_hour, end_hour, days_mask, always_online "
        f"FROM acore_characters.companion_schedule WHERE name IN ({names});"
    ) or []
    by_name = {
        str(r[0]): {
            "start_hour": r[2], "end_hour": r[3], "days_mask": r[4], "always_online": r[5],
        }
        for r in rows if r and r[0] is not None
    }
    gaps = []
    for name in guids_to_names.values():
        if not shift_covers_run(by_name.get(str(name)), now_ts, until_ts):
            gaps.append(str(name))
    return gaps
