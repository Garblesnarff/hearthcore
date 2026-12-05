"""Measured bot presence and activity (adversarial review of #215: nominal bot counts hide inactivity).

Cost per bot-hour is only meaningful when the bots were really online AND really doing things. The nominal
"50 bots" of an experiment is a declaration. This module turns the 3-second ``live_positions.json`` snapshot that
master already writes (CompanionBotMgr.cpp, #194; companion units carry the ``combat`` key) into a presence CSV:

    # atlas-presence/1 interval_s=3
    epoch_s,online,active

online = companion units in the snapshot; active = companions that are in combat or moved >= MIN_MOVE_YD since
the previous sample while alive. A cheaper candidate whose bots stand still lowers ``active_fraction`` and is
caught by the guard in compare.py. Pure functions are testable offline; the sampler only READS the JSON file.
"""
from __future__ import annotations

import csv
import json
import math
import os
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

MIN_MOVE_YD = 2.0
MAX_GAP_FACTOR = 3.0       # a gap larger than 3x the median interval is a collection gap
BOT_COUNT_TOLERANCE = 0.10  # measured mean online vs declared bots
HEADER = "# atlas-presence/1"


def sample_snapshot(snap: dict, prev_pos: Dict[int, Tuple[float, float]]) -> Tuple[int, int, Dict[int, Tuple[float, float]]]:
    """(online, active, new_positions) for one parsed live_positions.json object. Raises ValueError if malformed."""
    if not isinstance(snap, dict) or not isinstance(snap.get("units"), list):
        raise ValueError("live_positions snapshot has no 'units' list")
    online = active = 0
    pos: Dict[int, Tuple[float, float]] = {}
    for u in snap["units"]:
        if not isinstance(u, dict) or "combat" not in u:      # only companions carry the 'combat' key
            continue
        guid = int(u["g"])
        online += 1
        xy = (float(u["x"]), float(u["y"]))
        pos[guid] = xy
        dead = bool(u.get("d", False))
        moved = guid in prev_pos and math.hypot(xy[0] - prev_pos[guid][0], xy[1] - prev_pos[guid][1]) >= MIN_MOVE_YD
        if not dead and (bool(u["combat"]) or moved):
            active += 1
    return online, active, pos


@dataclass
class PresenceSummary:
    samples: int
    wall_s: float
    bot_hours: float
    active_bot_hours: float
    mean_online: float
    active_fraction: float
    max_gap_s: float


def parse_presence_csv(lines: Iterable[str]) -> PresenceSummary:
    body: List[str] = []
    saw_header = False
    for ln in lines:
        if ln.startswith(HEADER):
            saw_header = True
        elif ln.startswith("#") or not ln.strip():
            continue
        else:
            body.append(ln)
    if not saw_header:
        raise ValueError("presence file has no atlas-presence/1 header")
    rows: List[Tuple[float, int, int]] = []
    for rec in csv.DictReader(body):
        try:
            t, on, ac = float(rec["epoch_s"]), int(rec["online"]), int(rec["active"])
        except (KeyError, ValueError, TypeError):
            continue    # truncated row
        if on < 0 or ac < 0 or ac > on:
            raise ValueError(f"impossible presence row: online={on} active={ac}")
        rows.append((t, on, ac))
    if len(rows) < 3:
        raise ValueError("need at least 3 presence samples")
    ts = [r[0] for r in rows]
    if any(b <= a for a, b in zip(ts, ts[1:])):
        raise ValueError("presence timestamps are not strictly increasing (duplicate or reused capture)")
    gaps = [b - a for a, b in zip(ts, ts[1:])]
    med = sorted(gaps)[len(gaps) // 2]
    if max(gaps) > MAX_GAP_FACTOR * med:
        raise ValueError(f"presence gap of {max(gaps):.0f}s (median interval {med:.0f}s): collection gap")
    bh = ah = 0.0
    for (t0, on0, ac0), (t1, _, _) in zip(rows, rows[1:]):     # step integral: each sample holds until the next
        dt = t1 - t0
        bh += on0 * dt
        ah += ac0 * dt
    wall = ts[-1] - ts[0]
    if bh <= 0:
        raise ValueError("no bot was online in the window")
    return PresenceSummary(len(rows), wall, bh / 3600.0, ah / 3600.0, bh / wall, ah / bh, max(gaps))


def check_declared(summary: PresenceSummary, declared_bots: int, tol: float = BOT_COUNT_TOLERANCE) -> Optional[str]:
    """Reason string when measured mean online differs from the declared bot count by more than tol."""
    if declared_bots <= 0:
        return "declared bots must be > 0"
    if abs(summary.mean_online - declared_bots) > tol * declared_bots:
        return (f"declared {declared_bots} bots but measured mean online {summary.mean_online:.1f} "
                f"(tolerance {tol:.0%})")
    return None


def sample_to_file(json_path: str, out_path: str, interval_s: float, duration_s: float,
                   clock=time.time, sleep=time.sleep) -> int:
    """Poll json_path, append rows to a NEW file. Returns the number of rows. Refuses an existing out_path.
    Only reads json_path. Skips a snapshot whose 't' did not advance (stale file) instead of double counting."""
    if os.path.exists(out_path):
        raise FileExistsError(f"{out_path} exists: presence output is never appended to or overwritten")
    prev: Dict[int, Tuple[float, float]] = {}
    last_t = None
    rows = 0
    end = clock() + duration_s
    with open(out_path, "x", encoding="utf-8") as out:
        out.write(f"{HEADER} interval_s={interval_s:g}\nepoch_s,online,active\n")
        while clock() < end:
            try:
                with open(json_path, "r", encoding="utf-8") as fh:
                    snap = json.load(fh)
                t = snap.get("t")
                if t != last_t:
                    online, active, prev = sample_snapshot(snap, prev)
                    out.write(f"{int(clock())},{online},{active}\n")
                    out.flush()
                    rows += 1
                    last_t = t
            except (OSError, ValueError, KeyError, TypeError):
                pass    # unreadable or half-written snapshot: leave a gap; parse_presence_csv reports gaps
            sleep(interval_s)
    return rows
