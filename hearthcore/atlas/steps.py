"""Per-run metrics and scaling steps (50 -> 100 -> 200 bots).

One RunMetrics = ONE measured window on ONE host with ONE workload. Never a capacity promise. A run is
`valid=False` (with reasons) whenever its data cannot support a scaling or A/B claim.
"""
from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from . import quality as Q
from .hostsample import HostSummary, parse_host_csv
from .slowlog import SlowLog, parse_slowlog
from .stats import percentile
from .ticklog import TickSample, parse_ticklog

MIN_WALL_S = 600.0        # window after warm-up; shorter is not steady state
MIN_TICK_SAMPLES = 3
TICK_P99_BUDGET_MS = 600  # core guidance: a diff above 600 ms is bad (worldserver.conf.dist)


@dataclass
class RunMetrics:
    arm: str
    bots: int
    repeat: int
    wall_s: float
    cpu_core_s_per_bot_hour: float
    cpu_cores: float
    rss_mb_median: float
    rss_mb_max: float
    mem_avail_mb_min: float
    swapout_pages: int
    psi_cpu_max: Optional[float]
    psi_mem_max: Optional[float]
    tick_p50_ms: Optional[float]
    tick_p95_ms: Optional[float]
    tick_p99_ms: Optional[float]
    tick_max_ms: Optional[float]
    tick_samples: int
    slow_ticks_per_bot_hour: Optional[float]
    slow_duty_ms_per_bot_hour: Optional[Dict[str, float]]
    quality: Optional[Dict[str, float]]
    aborted: bool
    valid: bool
    reasons: List[str] = field(default_factory=list)

    def metric(self, name: str) -> Optional[float]:
        v = getattr(self, name, None)
        if v is None and self.quality:
            v = self.quality.get(name)
        return None if isinstance(v, dict) else v


def analyse_run(arm: str, bots: int, repeat: int, host: HostSummary, ticks: List[TickSample],
                slow: Optional[SlowLog], quality: Optional[Dict[str, float]], aborted: bool = False) -> RunMetrics:
    if bots <= 0:
        raise ValueError("bots must be > 0")
    reasons: List[str] = []
    if aborted:
        reasons.append("run was aborted by the operator or the abort guard")
    if host.wall_s < MIN_WALL_S:
        reasons.append(f"window {host.wall_s:.0f}s < {MIN_WALL_S:.0f}s")
    if host.swapout_pages > 0:
        reasons.append(f"swap-out {host.swapout_pages} pages during window")
    if len(ticks) < MIN_TICK_SAMPLES:
        reasons.append(f"only {len(ticks)} tick samples (set MinRecordUpdateTimeDiff=0)")
    if quality is None:
        reasons.append("gameplay quality counters missing: cost is not comparable")
    bot_hours = bots * host.wall_s / 3600.0
    slow_rate = None
    duty_ms = None
    if slow is not None:
        slow_rate = len(slow.ticks) / bot_hours
        duty_ms = {b: sum(getattr(d, b) for d in slow.duties) / bot_hours for b in ("craft", "fish", "gather")}
    t50 = percentile([t.p50_ms for t in ticks], .5) if ticks else None
    t95 = percentile([t.p95_ms for t in ticks], .5) if ticks else None
    t99 = float(max(t.p99_ms for t in ticks)) if ticks else None     # tail: the worst reported p99
    tmax = float(max(t.max_ms for t in ticks)) if ticks else None
    if t99 is not None and t99 > TICK_P99_BUDGET_MS:
        reasons.append(f"tick p99 {t99:.0f} ms exceeds {TICK_P99_BUDGET_MS} ms")
    return RunMetrics(
        arm=arm, bots=bots, repeat=repeat, wall_s=host.wall_s,
        cpu_core_s_per_bot_hour=host.cpu_s / bot_hours, cpu_cores=host.cpu_cores_mean,
        rss_mb_median=host.rss_kb_median / 1024.0, rss_mb_max=host.rss_kb_max / 1024.0,
        mem_avail_mb_min=host.mem_avail_kb_min / 1024.0, swapout_pages=host.swapout_pages,
        psi_cpu_max=host.psi_cpu_max, psi_mem_max=host.psi_mem_max, tick_p50_ms=t50, tick_p95_ms=t95,
        tick_p99_ms=t99, tick_max_ms=tmax, tick_samples=len(ticks), slow_ticks_per_bot_hour=slow_rate,
        slow_duty_ms_per_bot_hour=duty_ms, quality=quality, aborted=aborted, valid=not reasons, reasons=reasons)


def marginal(runs: List[RunMetrics]) -> List[Dict[str, object]]:
    """Marginal CPU cores and RSS per additional bot between consecutive bot counts (arm-matched, valid only)."""
    out: List[Dict[str, object]] = []
    ordered = sorted(runs, key=lambda r: r.bots)
    for a, b in zip(ordered, ordered[1:]):
        if a.bots == b.bots or a.arm != b.arm:
            continue
        d = b.bots - a.bots
        ok = a.valid and b.valid
        out.append({"arm": a.arm, "from_bots": a.bots, "to_bots": b.bots,
                    "marginal_cpu_cores_per_bot": (b.cpu_cores - a.cpu_cores) / d,
                    "marginal_rss_mb_per_bot": (b.rss_mb_median - a.rss_mb_median) / d, "valid": ok,
                    "note": "" if ok else "a step is invalid: do not quote this marginal cost"})
    return out


def load_experiment(path: str) -> List[RunMetrics]:
    """experiment.json: {"runs":[{"arm","bots","repeat","host_csv","ticklog","slowlog"(opt),
    "events_tsv"(opt),"aborted"(opt)}]}. Relative paths resolve against the file's directory.
    `slowlog` and `ticklog` may be the same server log slice. events_tsv + (slowlog or stuck_log) feed quality."""
    base = os.path.dirname(os.path.abspath(path))
    rp = lambda p: p if os.path.isabs(p) else os.path.join(base, p)  # noqa: E731
    with open(path, "r", encoding="utf-8") as fh:
        spec = json.load(fh)
    runs: List[RunMetrics] = []
    for r in spec["runs"]:
        with open(rp(r["host_csv"]), "r", encoding="utf-8") as fh:
            host = parse_host_csv(fh)
        with open(rp(r["ticklog"]), "r", encoding="utf-8", errors="replace") as fh:
            tick_lines = fh.readlines()
        ticks = parse_ticklog(tick_lines)
        slow = None
        if r.get("slowlog"):
            with open(rp(r["slowlog"]), "r", encoding="utf-8", errors="replace") as fh:
                slow_lines = fh.readlines()
            slow = parse_slowlog(slow_lines)
        qual = None
        if r.get("events_tsv"):
            with open(rp(r["events_tsv"]), "r", encoding="utf-8") as fh:
                ev = Q.parse_events_tsv(fh)
            stuck = Q.count_stuck(slow_lines if r.get("slowlog") else tick_lines)
            qual = Q.quality_metrics(ev, stuck, int(r["bots"]), host.wall_s)
        runs.append(analyse_run(r["arm"], int(r["bots"]), int(r.get("repeat", 1)), host, ticks, slow, qual,
                                bool(r.get("aborted", False))))
    return runs


def to_json(runs: List[RunMetrics]) -> str:
    return json.dumps({"runs": [asdict(r) for r in runs], "marginal": marginal(runs),
                       "disclaimer": "Research measurements on one host and workload; not a capacity promise."},
                      indent=2, sort_keys=True)
