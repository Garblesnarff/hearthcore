"""Parse and merge `companion_perf.jsonl` produced by CompanionPerf (schema hc-perf/1)."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Dict, Iterable, List

from .histogram import Hist

SCHEMA = "hc-perf/1"
CATEGORIES = (
    "ai_update", "strategy_eval", "trigger_eval", "action_exec", "target_select", "spell_check", "aura_check",
    "path_move", "inventory_scan", "equip_score", "recipe_select", "bank_inspect", "sql", "companion_planner",
    "telemetry",
)


@dataclass
class PerfSummary:
    intervals: int = 0
    interval_ms_total: int = 0
    first_t_ms: int = 0
    last_t_ms: int = 0
    rejected: List[str] = field(default_factory=list)   # one reason per rejected line (bounded)
    cats: Dict[str, Hist] = field(default_factory=dict)
    counters: Dict[str, int] = field(default_factory=dict)

    @property
    def wall_s(self) -> float:
        return self.interval_ms_total / 1000.0


def parse_lines(lines: Iterable[str]) -> PerfSummary:
    s = PerfSummary()
    for no, raw in enumerate(lines, 1):
        raw = raw.strip()
        if not raw:
            continue
        try:
            obj = json.loads(raw)
            if obj.get("schema") != SCHEMA:
                raise ValueError(f"schema {obj.get('schema')!r}")
            interval = int(obj["interval_ms"])
            t_ms = int(obj["t_ms"])
            if interval <= 0:
                raise ValueError("interval_ms <= 0")
            staged: Dict[str, Hist] = {}
            for name, c in obj["cats"].items():
                if name not in CATEGORIES:
                    raise ValueError(f"unknown category {name!r}")
                h = Hist()
                h.merge_sparse(int(c["n"]), int(c["sum_ns"]), int(c["max_ns"]), c["b"])
                staged[name] = h
            ctr = {str(k): int(v) for k, v in obj.get("ctr", {}).items()}
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            if len(s.rejected) < 50:
                s.rejected.append(f"line {no}: {exc}")
            continue
        # only commit a line after it validated completely
        for name, h in staged.items():
            dst = s.cats.setdefault(name, Hist())
            dst.count += h.count
            dst.sum += h.sum
            dst.max = max(dst.max, h.max)
            for i, v in enumerate(h.b):
                dst.b[i] += v
        for k, v in ctr.items():
            s.counters[k] = s.counters.get(k, 0) + v
        s.intervals += 1
        s.interval_ms_total += interval
        s.first_t_ms = t_ms if s.intervals == 1 else min(s.first_t_ms, t_ms)
        s.last_t_ms = max(s.last_t_ms, t_ms)
    return s


def parse_file(path: str) -> PerfSummary:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return parse_lines(fh)
