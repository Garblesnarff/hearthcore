"""Per-opportunity run report for native cooperative dungeon runs (issue #228). Read-only.

MySQL is the authority for the run record; the Playerbots.log window adds pull, wipe and bind evidence.
"""
from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

_LOG_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_BOUND = re.compile(r"(?:Bound|Rebound) opportunity #(\d+) \(rev \d+\) to native (?:LFG )?group (\d+)")
_FINALIZED = re.compile(r"Opportunity #(\d+) finalized as ")
_EXITING = re.compile(r"exiting cooperative group \d+ \(opp #(\d+),")
_CHAIN = re.compile(r"chain pull ")
_WIPE = re.compile(r"wipe in instance ")
_BOSS_FINAL = re.compile(r"defeated final boss")


def _log_window(log_path: Path, opp_id: int) -> dict[str, Any]:
    bound_at = None
    ended_at = None
    group = None
    chain = 0
    wipes = 0
    with log_path.open(errors="replace") as fh:
        lines = fh.readlines()
    for line in lines:
        ts_m = _LOG_TS.match(line)
        ts_val = ts_m.group(1) if ts_m else None
        m = _BOUND.search(line)
        if m and int(m.group(1)) == opp_id:
            bound_at = ts_val
            group = int(m.group(2))
            continue
        fm = _FINALIZED.search(line) or _EXITING.search(line)
        if fm and int(fm.group(1)) == opp_id and ts_val is not None:
            if ended_at is None or ts_val > ended_at:
                ended_at = ts_val
    if bound_at is None:
        return {"bound_at": None, "ended_at": None, "group": None, "chain_pulls": 0, "wipes": 0}
    for line in lines:
        ts = _LOG_TS.match(line)
        if not ts or ts.group(1) < bound_at:
            continue
        if ended_at is not None and ts.group(1) > ended_at:
            continue
        if _CHAIN.search(line):
            chain += 1
        if _WIPE.search(line):
            wipes += 1
    return {"bound_at": bound_at, "ended_at": ended_at, "group": group, "chain_pulls": chain, "wipes": wipes}


def coop_report(
    opp_id: int,
    sql_exec: Callable[[str], Any],
    log_path: Path,
) -> str:
    """Return a plain-text run record for one published opportunity."""
    rows = sql_exec(
        "SELECT state, outcome_reason, dungeon_map_id, lfg_dungeon_id, group_guid "
        f"FROM acore_characters.companion_opportunities WHERE id = {int(opp_id)};"
    )
    if not rows or not rows[0]:
        return f"opportunity #{opp_id}: not found in MySQL"
    state, reason, map_id, lfg, group_guid = rows[0]
    members = sql_exec(
        "SELECT DISTINCT character_guid FROM acore_characters.companion_opportunity_interests "
        f"WHERE opportunity_id = {int(opp_id)};"
    )
    win = _log_window(log_path, int(opp_id))
    since = 0
    if win["bound_at"]:
        # The log is written in host local time, the same clock the DB event rows use.
        since = int(datetime.strptime(win["bound_at"], "%Y-%m-%d %H:%M:%S").timestamp())
    guids = ",".join(str(int(r[0])) for r in members if r and r[0] is not None) or "0"
    # A run that never bound has no window; counting events then would report each character's whole history.
    events = [] if not since else sql_exec(
        "SELECT event_type, summary FROM acore_characters.companion_events "
        f"WHERE guid IN ({guids}) AND event_type IN ('death', 'boss_kill') AND created_at >= {since} ORDER BY id;"
    )
    deaths = sum(1 for e in events if e and e[0] == "death")
    bosses = sorted({str(e[1]).replace("Defeated ", "") for e in events if e and e[0] == "boss_kill"})
    lines = [
        f"opportunity #{opp_id}",
        f"  state: {state}  outcome_reason: {reason}",
        f"  map: {map_id}  lfg: {lfg}  mysql_group: {group_guid}",
        f"  bound: {win['bound_at']}  native_group: {win['group']}",
        f"  members: {len(members)}",
        f"  deaths: {deaths if since else 'n/a (never bound)'}",
        f"  bosses: {(', '.join(bosses) if bosses else 'none') if since else 'n/a (never bound)'}",
        f"  chain_pulls_since_bind: {win['chain_pulls']}",
        f"  wipe_lines_since_bind: {win['wipes']}",
    ]
    return "\n".join(lines)
