"""Scaling-step analysis: cost per active bot-hour and marginal cost per additional bot.

These numbers describe ONE measured host and ONE workload. They are research milestones, never a capacity
promise. A step is reported as `valid=False` (with reasons) whenever its data cannot support a scaling claim.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from .hostsample import HostSummary, parse_host_csv
from .perf_parse import PerfSummary, parse_file
from .ticklog import TickSample, parse_ticklog

MIN_WALL_S = 600.0       # a step shorter than 10 minutes is not a steady-state measurement
MIN_TICK_SAMPLES = 3
TICK_P99_BUDGET_MS = 600  # core guidance: diff > 600 ms is bad (worldserver.conf.dist RecordUpdateTimeDiffInterval)


@dataclass
class StepResult:
    label: str
    bots: int
    wall_s: float
    cpu_cores: float
    cpu_core_seconds_per_bot_hour: float
    rss_mb_median: float
    swapout_pages: int
    mem_avail_mb_min: float
    tick_p50_ms: Optional[float]
    tick_p95_ms: Optional[float]
    tick_p99_ms: Optional[float]
    tick_samples: int
    gameplay_ok: Optional[bool]
    companion_cost_share: Optional[float]   # sum of companion perf categories / process CPU (if perf present)
    valid: bool
    reasons: List[str] = field(default_factory=list)


def _median(xs: List[float]) -> Optional[float]:
    if not xs:
        return None
    s = sorted(xs)
    m = len(s) // 2
    return float(s[m]) if len(s) % 2 else (s[m - 1] + s[m]) / 2.0


def analyse_step(label: str, bots: int, host: HostSummary, ticks: List[TickSample],
                 perf: Optional[PerfSummary], gameplay_ok: Optional[bool]) -> StepResult:
    reasons: List[str] = []
    if bots <= 0:
        raise ValueError("bots must be > 0")
    if host.wall_s < MIN_WALL_S:
        reasons.append(f"window {host.wall_s:.0f}s < {MIN_WALL_S:.0f}s")
    if host.swapout_pages > 0:
        reasons.append(f"swap-out {host.swapout_pages} pages during window")
    if len(ticks) < MIN_TICK_SAMPLES:
        reasons.append(f"only {len(ticks)} tick samples (set MinRecordUpdateTimeDiff=0)")
    if gameplay_ok is None:
        reasons.append("gameplay correctness not recorded")
    elif not gameplay_ok:
        reasons.append("gameplay correctness check FAILED: cost is not comparable")
    share: Optional[float] = None
    if perf is not None and perf.wall_s > 0 and host.cpu_s > 0:
        busy_ns = sum(h.sum for n, h in perf.cats.items() if n in ("companion_planner", "telemetry", "sql"))
        share = (busy_ns / 1e9) / (host.cpu_s * (perf.wall_s / host.wall_s)) if host.wall_s else None
    t50 = _median([float(t.p50_ms) for t in ticks])
    t95 = _median([float(t.p95_ms) for t in ticks])
    t99 = max((float(t.p99_ms) for t in ticks), default=None)   # worst reported p99: tail is what hurts
    if t99 is not None and t99 > TICK_P99_BUDGET_MS:
        reasons.append(f"tick p99 {t99:.0f} ms exceeds {TICK_P99_BUDGET_MS} ms")
    return StepResult(
        label=label, bots=bots, wall_s=host.wall_s, cpu_cores=host.cpu_cores_mean,
        cpu_core_seconds_per_bot_hour=host.cpu_s / (bots * host.wall_s / 3600.0),
        rss_mb_median=host.rss_kb_median / 1024.0, swapout_pages=host.swapout_pages,
        mem_avail_mb_min=host.mem_avail_kb_min / 1024.0, tick_p50_ms=t50, tick_p95_ms=t95, tick_p99_ms=t99,
        tick_samples=len(ticks), gameplay_ok=gameplay_ok, companion_cost_share=share,
        valid=not reasons, reasons=reasons)


def marginal(steps: List[StepResult]) -> List[Dict[str, object]]:
    """Marginal CPU cores (and MB RSS) per additional bot between consecutive steps by bot count."""
    out: List[Dict[str, object]] = []
    ordered = sorted(steps, key=lambda s: s.bots)
    for a, b in zip(ordered, ordered[1:]):
        if b.bots == a.bots:
            continue
        d = b.bots - a.bots
        both_valid = a.valid and b.valid
        out.append({
            "from_bots": a.bots, "to_bots": b.bots,
            "marginal_cpu_cores_per_bot": (b.cpu_cores - a.cpu_cores) / d,
            "marginal_rss_mb_per_bot": (b.rss_mb_median - a.rss_mb_median) / d,
            "valid": both_valid,
            "note": "" if both_valid else "at least one step invalid: do not quote this marginal cost",
        })
    return out


def load_step_file(path: str) -> List[StepResult]:
    """steps.json: {"steps":[{"label","bots","host_csv","ticklog","perf"(opt),"gameplay_ok"(opt)}...]}.
    Relative paths resolve against the file's directory."""
    base = os.path.dirname(os.path.abspath(path))
    with open(path, "r", encoding="utf-8") as fh:
        spec = json.load(fh)
    results: List[StepResult] = []
    for st in spec["steps"]:
        def rp(p: str) -> str:
            return p if os.path.isabs(p) else os.path.join(base, p)
        with open(rp(st["host_csv"]), "r", encoding="utf-8") as fh:
            host = parse_host_csv(fh)
        with open(rp(st["ticklog"]), "r", encoding="utf-8", errors="replace") as fh:
            ticks = parse_ticklog(fh)
        perf = parse_file(rp(st["perf"])) if st.get("perf") else None
        results.append(analyse_step(st["label"], int(st["bots"]), host, ticks, perf, st.get("gameplay_ok")))
    return results


def to_json(steps: List[StepResult]) -> str:
    return json.dumps({"steps": [asdict(s) for s in steps], "marginal": marginal(steps),
                       "disclaimer": "Research measurements on one host and workload; not a capacity promise."},
                      indent=2, sort_keys=True)
