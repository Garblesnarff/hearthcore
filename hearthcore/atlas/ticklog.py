"""Parse AzerothCore world update-time summaries (logger `time.update`).

Source of the format: UpdateTime.cpp WorldUpdateTime::RecordUpdateTime in the pinned core (e7e2e288):
    Update time diff: {N}ms with {M} players online
    Last {K} diffs summary:
    |- Mean: {a}ms
    |- Median: {b}ms
    |- Percentiles (95, 99, max): {c}ms, {d}ms, {e}ms
Lines are only written when the current diff exceeds MinRecordUpdateTimeDiff (default 100 ms). A staging
experiment must set MinRecordUpdateTimeDiff = 0 and RecordUpdateTimeDiffInterval to the sample interval, else
a healthy server writes no lines and the absence of data is NOT evidence of good performance.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, List

_HEAD = re.compile(r"Update time diff: (\d+)ms with (\d+) players online")
_SIZE = re.compile(r"Last (\d+) diffs summary")
_MEAN = re.compile(r"\|- Mean: (\d+)ms")
_MED = re.compile(r"\|- Median: (\d+)ms")
_PCT = re.compile(r"\|- Percentiles \(95, 99, max\): (\d+)ms, (\d+)ms, (\d+)ms")


@dataclass
class TickSample:
    last_ms: int
    players: int
    window: int
    mean_ms: int
    p50_ms: int
    p95_ms: int
    p99_ms: int
    max_ms: int


def parse_ticklog(lines: Iterable[str]) -> List[TickSample]:
    out: List[TickSample] = []
    cur: dict = {}
    for line in lines:
        m = _HEAD.search(line)
        if m:
            cur = {"last_ms": int(m.group(1)), "players": int(m.group(2))}
            continue
        if not cur:
            continue
        if (m := _SIZE.search(line)):
            cur["window"] = int(m.group(1))
        elif (m := _MEAN.search(line)):
            cur["mean_ms"] = int(m.group(1))
        elif (m := _MED.search(line)):
            cur["p50_ms"] = int(m.group(1))
        elif (m := _PCT.search(line)):
            cur["p95_ms"], cur["p99_ms"], cur["max_ms"] = (int(m.group(i)) for i in (1, 2, 3))
            try:
                out.append(TickSample(**cur))
            except TypeError:
                pass   # incomplete block: dropped, never half-used
            cur = {}
    return out
