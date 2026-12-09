"""Extract normalized experience traces from evidence that master already writes.

Sources (all verified as format strings on master; none confirmed in a live log
from this cloud session):

* Playerbots.log lines from CompanionLeadStrategy.cpp / CompanionBotMgr.cpp /
  CompanionBrain.cpp (formats quoted beside each regex below).
* live_positions JSONL from the #214 sampler (`ops/crucible/sample-live-positions.sh`
  on the draft branch): one JSON object per line holding a list of bots with
  `g` (guid), `m` (map), `x`, `y`, `z`, `hp`, `combat`, `grp`.

When #213 telemetry lands, `dungeon_entered` (instance id) and `tank_pull`
rows should replace the time-window attribution used here. Until then every
trace built from logs is labelled ``attribution: time_window``.
"""

from __future__ import annotations

import json
import math
import re
from datetime import datetime
from typing import Any, Iterable

_TS = r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})"
_F = r"(-?\d+(?:\.\d+)?)"

# CompanionLeadStrategy.cpp: "[Companion] {} lead decision: target={} targetDist={:.1f} lead={} ownerGrouped={} peek={} wp=(..) pos=(..) combat={}"
LEAD_DECISION = re.compile(_TS + r".*\[Companion\] (\S+) lead decision: .*?pos=\(" + _F + "," + _F + "," + _F + r"\)")
# CompanionLeadStrategy.cpp: "[Companion] {} waypoint ({:.0f},{:.0f},{:.0f}) dist={:.0f} moveStarted={} pathType={}"
WAYPOINT = re.compile(_TS + r".*\[Companion\] (\S+) waypoint \(" + _F + "," + _F + "," + _F + r"\) dist=" + _F + r" moveStarted=(\w+) pathType=(\S+)")
# CompanionLeadStrategy.cpp: "[Companion] {} pull target {} unreachable, set aside for {} s"
UNREACH = re.compile(_TS + r".*\[Companion\] (\S+) pull target (.+?) unreachable, set aside for (\d+) s")
# CompanionLeadStrategy.cpp: "[Companion] wipe in instance {} (last death: {})"
WIPE = re.compile(_TS + r".*\[Companion\] wipe in instance (\d+) \(last death: (.+?)\)")
# CompanionBotMgr.cpp: "[Companion] {} opened unlocked dungeon door/lever '{}' (entry {})"
DOOR = re.compile(_TS + r".*\[Companion\] (\S+) opened unlocked dungeon door/lever '(.+?)' \(entry (\d+)\)")
# CompanionBotMgr.cpp: "... braked stale pull path on combat entry (attackers={})"
BRAKE = re.compile(_TS + r".*\[Companion\] (\S+) braked stale pull path on combat entry \(attackers=(\d+)\)")
# CompanionBrain.cpp: "[CompanionCoop] Group {} defeated final boss {} (entry {}) on map {} ..."
FINAL = re.compile(_TS + r".*\[CompanionCoop\] Group (\d+) defeated final boss (.+?) \(entry (\d+)\) on map (\d+)")
# CompanionBrain.cpp: "[CompanionCoop] Opportunity #{} finalized as '{}' ({})"
FINALIZED = re.compile(_TS + r".*Opportunity #(\d+) finalized as '(\w+)' \((.*)\)")


def _ts(s: str) -> float:
    return datetime.strptime(s, "%Y-%m-%d %H:%M:%S").timestamp()


def parse_log(lines: Iterable[str], tank: str) -> dict[str, Any]:
    """Collect one tank's positions and events from log lines already scoped to one attempt."""
    samples: list[list[float]] = []
    events: list[dict[str, Any]] = []
    last_pos: tuple[float, float, float] | None = None
    unparsed_related = 0
    for line in lines:
        if m := LEAD_DECISION.match(line):
            if m.group(2) == tank:
                last_pos = (float(m.group(3)), float(m.group(4)), float(m.group(5)))
                samples.append([_ts(m.group(1)), *last_pos])
        elif m := UNREACH.match(line):
            if m.group(2) == tank and last_pos is not None:
                # The line has no target position, so it cannot become a blocked edge (topo ignores it);
                # it still counts as a nav_unreachable failure. Telemetry ask: target x/y/z.
                events.append({"t": _ts(m.group(1)), "type": "unreachable_target",
                               "target": m.group(3), "x": last_pos[0], "y": last_pos[1], "z": last_pos[2]})
        elif m := WIPE.match(line):
            ev = {"t": _ts(m.group(1)), "type": "wipe", "instance": int(m.group(2))}
            if last_pos:
                ev.update(x=last_pos[0], y=last_pos[1], z=last_pos[2])
            events.append(ev)
        elif m := DOOR.match(line):
            if last_pos is not None:
                kind = "lever" if "lever" in m.group(3).lower() else "door"
                events.append({"t": _ts(m.group(1)), "type": kind, "entry": int(m.group(4)),
                               "name": m.group(3), "x": last_pos[0], "y": last_pos[1], "z": last_pos[2]})
        elif m := BRAKE.match(line):
            events.append({"t": _ts(m.group(1)), "type": "brake", "attackers": int(m.group(3))})
        elif m := FINAL.match(line):
            ev = {"t": _ts(m.group(1)), "type": "boss_kill", "entry": int(m.group(4)), "final": True}
            if last_pos:
                ev.update(x=last_pos[0], y=last_pos[1], z=last_pos[2])
            events.append(ev)
        elif m := FINALIZED.match(line):
            events.append({"t": _ts(m.group(1)), "type": "outcome", "state": m.group(3),
                           "reason": m.group(4)})
        elif "[Companion" in line and tank in line:
            unparsed_related += 1
    return {"samples": samples, "events": events, "attribution": "time_window",
            "unparsed_related_lines": unparsed_related,
            "position_source": "lead_decision_15s"}


def parse_positions(jsonl_lines: Iterable[str], guid: int, map_id: int) -> list[list[float]]:
    """Tank samples from the #214 live_positions sampler. Unknown or malformed rows are skipped and counted."""
    out: list[list[float]] = []
    for raw in jsonl_lines:
        try:
            snap = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(snap, dict):
            continue
        t = snap.get("t", snap.get("ts"))
        bots = snap.get("bots", snap.get("players", []))
        if not isinstance(bots, list):
            continue
        for b in bots:
            if isinstance(b, dict) and b.get("g") == guid and b.get("m") == map_id and t is not None:
                try:
                    row = [float(t), float(b["x"]), float(b["y"]), float(b["z"])]
                except (KeyError, TypeError, ValueError):
                    continue
                if all(math.isfinite(v) for v in row):
                    out.append(row)
    return out
