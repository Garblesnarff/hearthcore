"""Baseline-versus-candidate comparison with a gameplay-quality guard.

Design rules (docs/atlas/EXPERIMENTS_V2.md):
  * The unit of replication is a REPEAT (one warmed-up window). >= 3 repeats per arm and per bot count.
  * A cost drop only counts when the same runs show the gameplay counters are NON-INFERIOR (within a margin).
  * Invalid or aborted runs make the whole comparison INVALID; they are never silently dropped.
  * The quality counters are counts of events master already records. They catch "the bots did less";
    they do not prove the bots play as well. Crucible scenarios must back any competence claim.
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from . import quality as Q
from .stats import bootstrap_diff_ci
from .steps import RunMetrics

MIN_REPEATS = 3
DEFAULT_MARGIN = 0.10   # a 10 % worsening of a quality counter is tolerated only if the CI stays inside it

COST_METRICS: Tuple[str, ...] = ("cpu_core_s_per_bot_hour", "rss_mb_median", "tick_p95_ms", "tick_p99_ms",
                                 "tick_max_ms", "slow_ticks_per_bot_hour")
PRIMARY_COST = ("cpu_core_s_per_bot_hour", "tick_p99_ms", "slow_ticks_per_bot_hour")
TAIL_GUARD = ("tick_p99_ms", "tick_max_ms")


@dataclass
class MetricResult:
    name: str
    kind: str                # "cost" | "quality"
    n_base: int
    n_cand: int
    base: float
    cand: float
    rel_change: float
    ci_lo: float
    ci_hi: float
    status: str              # cost: improved|worse|no_difference ; quality: ok|inconclusive|degraded
    low_power: bool


def _vals(runs: List[RunMetrics], name: str) -> List[float]:
    out = []
    for r in runs:
        v = r.metric(name)
        if v is not None:
            out.append(float(v))
    return out


def _cost(name: str, b: List[float], c: List[float]) -> Optional[MetricResult]:
    if len(b) < 2 or len(c) < 2:
        return None
    pt, lo, hi = bootstrap_diff_ci(b, c)
    status = "improved" if hi < 0 else "worse" if lo > 0 else "no_difference"
    return MetricResult(name, "cost", len(b), len(c), statistics.median(b), statistics.median(c), pt, lo, hi,
                        status, min(len(b), len(c)) < 5)


def _quality(name: str, b: List[float], c: List[float], margin: float) -> Optional[MetricResult]:
    if len(b) < 2 or len(c) < 2:
        return None
    pt, lo, hi = bootstrap_diff_ci(b, c)
    sign = -1.0 if Q.DIRECTION[name] == "higher" else 1.0   # worsening w = sign * delta
    w_pt, w_a, w_b = sign * pt, sign * lo, sign * hi
    w_lo, w_hi = min(w_a, w_b), max(w_a, w_b)
    status = "degraded" if w_lo > margin else "ok" if w_hi <= margin else "inconclusive"
    return MetricResult(name, "quality", len(b), len(c), statistics.median(b), statistics.median(c), pt, lo, hi,
                        status, min(len(b), len(c)) < 5)


def compare_arm(runs: List[RunMetrics], bots: int, margin: float = DEFAULT_MARGIN) -> Dict[str, object]:
    base = [r for r in runs if r.bots == bots and r.arm == "baseline"]
    cand = [r for r in runs if r.bots == bots and r.arm == "candidate"]
    out: Dict[str, object] = {"bots": bots, "n_baseline": len(base), "n_candidate": len(cand), "margin": margin}
    problems: List[str] = []
    if len(base) < MIN_REPEATS or len(cand) < MIN_REPEATS:
        problems.append(f"need >= {MIN_REPEATS} repeats per arm (have {len(base)} / {len(cand)})")
    for r in base + cand:
        if not r.valid:
            problems.append(f"{r.arm} repeat {r.repeat} invalid: {'; '.join(r.reasons)}")
    metrics: List[MetricResult] = []
    if not problems:
        for name in COST_METRICS:
            m = _cost(name, _vals(base, name), _vals(cand, name))
            if m:
                metrics.append(m)
        for name in Q.DIRECTION:
            m = _quality(name, _vals(base, name), _vals(cand, name), margin)
            if m:
                metrics.append(m)
    out["metrics"] = [m.__dict__ for m in metrics]
    out["problems"] = problems
    out["verdict"] = verdict(metrics, problems)
    out["disclaimer"] = ("Counts-based guard on one host and workload. Not proof of gameplay quality: back every "
                         "competence claim with Crucible scenario evidence. Not a capacity promise.")
    return out


def verdict(metrics: List[MetricResult], problems: List[str]) -> str:
    if problems:
        return "INVALID_OR_UNDERPOWERED"
    quality = [m for m in metrics if m.kind == "quality"]
    cost = {m.name: m for m in metrics if m.kind == "cost"}
    if not quality:
        return "INVALID_OR_UNDERPOWERED"      # no quality evidence at all: never certify a cost change
    if any(m.status == "degraded" for m in quality):
        return "BLOCK_QUALITY_DEGRADED"
    improved = any(cost[n].status == "improved" for n in PRIMARY_COST if n in cost)
    tail_worse = any(cost[n].status == "worse" for n in TAIL_GUARD if n in cost)
    if improved and tail_worse:
        return "TRADEOFF_TAIL_WORSE"
    if improved and all(m.status == "ok" for m in quality):
        return "COST_IMPROVED_QUALITY_NON_INFERIOR"
    if improved:
        return "COST_IMPROVED_QUALITY_INCONCLUSIVE"
    if any(m.status == "worse" for m in cost.values()):
        return "COST_WORSE"
    return "NO_CONFIRMED_DIFFERENCE"


def compare_all(runs: List[RunMetrics], margin: float = DEFAULT_MARGIN) -> List[Dict[str, object]]:
    return [compare_arm(runs, b, margin) for b in sorted({r.bots for r in runs})]


def markdown(results: List[Dict[str, object]]) -> str:
    lines = ["# Atlas baseline vs candidate", "", "Evidence level: whatever produced the inputs. Synthetic inputs "
             "test the tool only.", ""]
    for res in results:
        lines += [f"## {res['bots']} bots: **{res['verdict']}**", "",
                  f"repeats: baseline {res['n_baseline']}, candidate {res['n_candidate']}; "
                  f"quality margin {res['margin']:.0%}", ""]
        for p in res["problems"]:  # type: ignore[union-attr]
            lines.append(f"- PROBLEM: {p}")
        if res["metrics"]:
            lines += ["| metric | kind | baseline | candidate | rel. change [95% CI] | status | low power |",
                      "|---|---|---:|---:|---|---|---|"]
            for m in res["metrics"]:  # type: ignore[union-attr]
                lines.append(f"| {m['name']} | {m['kind']} | {m['base']:.4g} | {m['cand']:.4g} | "
                             f"{m['rel_change']:+.1%} [{m['ci_lo']:+.1%}, {m['ci_hi']:+.1%}] | {m['status']} | "
                             f"{'yes' if m['low_power'] else 'no'} |")
        lines += ["", f"_{res['disclaimer']}_", ""]
    return "\n".join(lines)
