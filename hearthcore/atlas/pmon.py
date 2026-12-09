"""Parse upstream mod-playerbots PerfMonitor log tables (`.playerbots pmon`, config AiPlayerbot.PerfMonEnabled).

Format source: src/Bot/Debug/PerfMonitor.cpp PrintStats (module revision 7bae1b5, pinned):
    "{:7.3f}% {:10.3f}s | {:7.1f} .. {:7.1f} ({:10.3f} of {:10d}) - {:6}    : {}"
          pct     total_s      min_ms     max_ms      avg_ms        count    type          name
Types seen: Trigger, Value, Action, Mult, RndBot, Total. The `Total` row of each type is a sum and is kept
separately. Percent is relative to total PlayerbotAI::UpdateAIInternal time, so nested metrics (a Value
inside a Trigger) double count: use rows for RANKING within a type, never add types together.
Note: upstream PerfMonitor itself costs time (mutex per sample, string building); numbers are inflated while
it is enabled. See docs/atlas/COST_MODEL.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, Iterable, List

_ROW = re.compile(
    r"\s*(?P<pct>-?[\d.]+|nan|inf)%\s+(?P<sec>[\d.]+)s \|\s+(?P<min>[\d.]+) \.\.\s+(?P<max>[\d.]+) "
    r"\(\s*(?P<avg>[\d.]+|nan|inf) of\s+(?P<count>\d+)\) - (?P<type>\w+)\s+: (?P<name>.+?)\s*$")


@dataclass
class PmonRow:
    type: str
    name: str
    pct: float
    total_s: float
    min_ms: float
    max_ms: float
    avg_ms: float
    count: int


def _f(x: str) -> float:
    try:
        return float(x)
    except ValueError:
        return 0.0


def parse_pmon(lines: Iterable[str]) -> Dict[str, List[PmonRow]]:
    """Return rows by type, sorted by total seconds descending. The `Total` pseudo-row is under 'Total:<type>'."""
    out: Dict[str, List[PmonRow]] = {}
    for line in lines:
        m = _ROW.search(line)
        if not m:
            continue
        row = PmonRow(m["type"], m["name"], _f(m["pct"]), _f(m["sec"]), _f(m["min"]), _f(m["max"]),
                      _f(m["avg"]), int(m["count"]))
        key = f"Total:{row.type}" if row.name.startswith("Total") else row.type
        out.setdefault(key, []).append(row)
    for rows in out.values():
        rows.sort(key=lambda r: -r.total_s)
    return out


def top(rows: Dict[str, List[PmonRow]], kind: str, n: int = 20) -> List[PmonRow]:
    return rows.get(kind, [])[:n]
