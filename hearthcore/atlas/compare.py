"""Baseline-versus-candidate comparison with a gameplay-quality guard.

Design rules (docs/atlas/EXPERIMENTS_V2.md), hardened by the adversarial review of #215:
  * The unit of replication is a REPEAT (one warmed-up window). >= 3 repeats per arm and per bot count; the
    low-level helpers refuse fewer, they do not quietly return nothing.
  * The set of REQUIRED metrics is declared up front (the plan). A required metric that is missing in any run makes the
    comparison INVALID. A metric that no run has is listed under ``not_evaluated`` and never silently dropped.
    A metric that only some runs have is INVALID.
  * Invalid, aborted, duplicated or capture-reusing runs make the whole comparison INVALID. Never silently dropped.
  * Changes are judged on ABSOLUTE differences against a margin of ``margin * max(|baseline|, floor)``, so a zero
    baseline can never become an infinite or NaN "improvement". Baseline 0 and candidate > 0 is a regression.
  * Two grades. EXPLORATORY is the default and is never a basis for adopting a change. ADOPTION_GRADE needs a
    predeclared plan (hash declared in the experiment file), >= 3 repeats, measured bot-hours, matched workloads and
    a conclusive non-inferiority result on every guard metric. See ``grade_reasons``.
  * The quality counters are counts of events master already records. They catch "the bots did less";
    they do not prove the bots play as well. Crucible scenarios must back any competence claim.
"""
from __future__ import annotations

import hashlib
import json
import math
import statistics
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from . import quality as Q
from .stats import bootstrap_diff_ci, check_finite
from .steps import RunMetrics

MIN_REPEATS = 3
DEFAULT_MARGIN = 0.10   # a 10 % worsening of a quality counter is tolerated only if the CI stays inside it

COST_METRICS: Tuple[str, ...] = ("cpu_core_s_per_bot_hour", "rss_mb_median", "tick_p95_ms", "tick_p99_ms",
                                 "tick_max_ms", "slow_ticks_per_bot_hour")
PRIMARY_COST = ("cpu_core_s_per_bot_hour", "tick_p99_ms", "slow_ticks_per_bot_hour")
TAIL_GUARD = ("tick_p99_ms", "tick_max_ms")
MEMORY_GUARD = ("rss_mb_median",)
GUARD_COST = TAIL_GUARD + MEMORY_GUARD + ("tick_p95_ms",)

# Smallest meaningful scale per metric. margin_abs = margin * max(|baseline median|, floor).
FLOORS: Dict[str, float] = {
    "cpu_core_s_per_bot_hour": 1.0, "rss_mb_median": 1.0, "tick_p95_ms": 1.0, "tick_p99_ms": 1.0, "tick_max_ms": 1.0,
    "slow_ticks_per_bot_hour": 0.01, "active_fraction": 0.05,
}
QUALITY_FLOOR = 0.01    # events per bot-hour

ALL_METRICS = set(COST_METRICS) | set(Q.ALL_DIRECTION)


@dataclass(frozen=True)
class Plan:
    """The predeclared analysis plan. Its sha256 is written into the experiment file BEFORE the runs."""
    name: str = "exploratory-default"
    required_cost: Tuple[str, ...] = ("cpu_core_s_per_bot_hour", "rss_mb_median", "tick_p95_ms", "tick_p99_ms",
                                      "tick_max_ms")
    required_quality: Tuple[str, ...] = tuple(Q.DIRECTION)
    primary_cost: Tuple[str, ...] = PRIMARY_COST
    quality_margin: float = DEFAULT_MARGIN
    guard_margin: float = DEFAULT_MARGIN
    min_repeats: int = MIN_REPEATS
    require_measured_bot_hours: bool = False
    require_matched_workload: bool = False

    def to_dict(self) -> Dict[str, object]:
        return {k: (list(v) if isinstance(v, tuple) else v) for k, v in self.__dict__.items()}

    @staticmethod
    def from_dict(d: Dict[str, object]) -> "Plan":
        allowed = set(Plan.__dataclass_fields__)  # type: ignore[attr-defined]
        unknown = set(d) - allowed
        if unknown:
            raise ValueError(f"unknown plan keys: {sorted(unknown)}")
        kw: Dict[str, object] = {}
        for k, v in d.items():
            kw[k] = tuple(v) if isinstance(v, list) else v
        p = Plan(**kw)  # type: ignore[arg-type]
        p.validate()
        return p

    def validate(self) -> None:
        for n in self.required_cost + self.primary_cost:
            if n not in COST_METRICS:
                raise ValueError(f"plan names unknown cost metric {n!r}")
        for n in self.required_quality:
            if n not in Q.ALL_DIRECTION:
                raise ValueError(f"plan names unknown quality metric {n!r}")
        if not isinstance(self.min_repeats, int) or self.min_repeats < MIN_REPEATS:
            raise ValueError(f"plan.min_repeats must be an integer >= {MIN_REPEATS}")
        for m in (self.quality_margin, self.guard_margin):
            if not (isinstance(m, (int, float)) and math.isfinite(m) and 0 < m < 1):
                raise ValueError("margins must be finite numbers in (0, 1)")
        if not self.required_quality:
            raise ValueError("a plan must require at least one quality metric")


def plan_sha256(plan: "Plan | Dict[str, object]") -> str:
    d = plan.to_dict() if isinstance(plan, Plan) else dict(plan)
    return hashlib.sha256(json.dumps(d, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


# What an ADOPTION_GRADE plan must at least require.
ADOPTION_MIN_COST = set(COST_METRICS)
ADOPTION_MIN_QUALITY = set(Q.ALL_DIRECTION)


@dataclass
class MetricResult:
    name: str
    kind: str                # "cost" | "quality"
    n_base: int
    n_cand: int
    base: float
    cand: float
    rel_change: Optional[float]      # None when the baseline median is 0 (a relative change does not exist)
    ci_lo: Optional[float]
    ci_hi: Optional[float]
    status: str              # cost: improved|worse|no_difference ; quality: ok|inconclusive|degraded
    low_power: bool
    abs_change: float = 0.0
    abs_ci_lo: float = 0.0
    abs_ci_hi: float = 0.0
    margin_abs: float = 0.0
    non_inferior: Optional[bool] = None   # guard metrics: CI of the worsening stays within the margin


def _vals(runs: List[RunMetrics], name: str) -> List[float]:
    out = []
    for r in runs:
        v = r.metric(name)
        if v is not None:
            out.append(float(v))
    return out


def _floor(name: str) -> float:
    return FLOORS.get(name, QUALITY_FLOOR)


def _rel(point: float, lo: float, hi: float, base_med: float):
    if base_med == 0:
        return None, None, None
    d = abs(base_med)
    return point / d, lo / d, hi / d


def _cost(name: str, b: List[float], c: List[float], guard_margin: float = DEFAULT_MARGIN) -> MetricResult:
    if len(b) < MIN_REPEATS or len(c) < MIN_REPEATS:
        raise ValueError(f"{name}: need >= {MIN_REPEATS} repeats per arm (have {len(b)} / {len(c)})")
    pt, lo, hi = bootstrap_diff_ci(b, c, relative=False)
    mb = statistics.median(b)
    status = "improved" if hi < 0 else "worse" if lo > 0 else "no_difference"
    margin_abs = guard_margin * max(abs(mb), _floor(name))
    r = _rel(pt, lo, hi, mb)
    return MetricResult(name, "cost", len(b), len(c), mb, statistics.median(c), r[0], r[1], r[2], status,
                        min(len(b), len(c)) < 5, pt, lo, hi, margin_abs, hi <= margin_abs)


def _quality(name: str, b: List[float], c: List[float], margin: float) -> MetricResult:
    if len(b) < MIN_REPEATS or len(c) < MIN_REPEATS:
        raise ValueError(f"{name}: need >= {MIN_REPEATS} repeats per arm (have {len(b)} / {len(c)})")
    pt, lo, hi = bootstrap_diff_ci(b, c, relative=False)
    mb = statistics.median(b)
    sign = -1.0 if Q.ALL_DIRECTION[name] == "higher" else 1.0   # worsening w = sign * delta
    w_a, w_b = sign * lo, sign * hi
    w_lo, w_hi = min(w_a, w_b), max(w_a, w_b)
    margin_abs = margin * max(abs(mb), _floor(name))
    status = "degraded" if w_lo > margin_abs else "ok" if w_hi <= margin_abs else "inconclusive"
    r = _rel(pt, lo, hi, mb)
    return MetricResult(name, "quality", len(b), len(c), mb, statistics.median(c), r[0], r[1], r[2], status,
                        min(len(b), len(c)) < 5, pt, lo, hi, margin_abs, w_hi <= margin_abs)


def _finite_problem(runs: List[RunMetrics]) -> List[str]:
    out: List[str] = []
    for r in runs:
        for n in ALL_METRICS:
            v = r.metric(n)
            if v is None:
                continue
            try:
                check_finite([v], n)
            except ValueError as exc:
                out.append(f"{r.arm} repeat {r.repeat}: {exc}")
            else:
                if v < 0:
                    out.append(f"{r.arm} repeat {r.repeat}: {n} is negative ({v})")
    return out


def _problems(base: List[RunMetrics], cand: List[RunMetrics], plan: Plan) -> List[str]:
    problems: List[str] = []
    if len(base) < plan.min_repeats or len(cand) < plan.min_repeats:
        problems.append(f"need >= {plan.min_repeats} repeats per arm (have {len(base)} / {len(cand)})")
    allruns = base + cand
    seen: Dict[Tuple[str, int, int], int] = {}
    for r in allruns:
        k = (r.arm, r.bots, r.repeat)
        seen[k] = seen.get(k, 0) + 1
    for k, n in sorted(seen.items()):
        if n > 1:
            problems.append(f"duplicate repeat: {k[0]} repeat {k[2]} appears {n} times")
    caps: Dict[str, List[str]] = {}
    for r in allruns:
        if r.capture_sha256:
            caps.setdefault(r.capture_sha256, []).append(f"{r.arm}#{r.repeat}")
    for h, who in caps.items():
        if len(who) > 1:
            problems.append(f"reused capture {h[:12]} in {', '.join(who)}: repeats must be independent windows")
    for r in allruns:
        if r.aborted:
            problems.append(f"{r.arm} repeat {r.repeat} was aborted; an aborted window is never compared")
        if not r.valid:
            problems.append(f"{r.arm} repeat {r.repeat} invalid: {'; '.join(r.reasons)}")
    problems += _finite_problem(allruns)
    for name in plan.required_cost + plan.required_quality:
        for r in allruns:
            if r.metric(name) is None:
                problems.append(f"required metric {name} missing in {r.arm} repeat {r.repeat}")
    wl = {r.workload_id for r in allruns}
    if len(wl) > 1:
        problems.append(f"workloads differ across runs: {sorted(map(str, wl))}")
    elif plan.require_matched_workload and None in wl:
        problems.append("plan requires matched workloads but runs carry no workload_id")
    cfg = {r.config_sha256 for r in allruns if r.config_sha256}
    if len(cfg) > 1:
        problems.append("config_sha256 differs across runs: one change at a time")
    for arm, rs in (("baseline", base), ("candidate", cand)):
        revs = {r.build_revision for r in rs if r.build_revision}
        if len(revs) > 1:
            problems.append(f"{arm} runs come from several builds: {sorted(revs)}")
    if plan.require_measured_bot_hours:
        for r in allruns:
            if r.bot_hours_basis != "measured":
                problems.append(f"{r.arm} repeat {r.repeat}: bot-hours are nominal, plan requires measured presence")
    return problems


def compare_arm(runs: List[RunMetrics], bots: int, margin: float = DEFAULT_MARGIN, plan: Optional[Plan] = None,
                declared_plan_sha256: Optional[str] = None) -> Dict[str, object]:
    explicit_plan = plan is not None
    if plan is None:
        plan = Plan(quality_margin=margin, guard_margin=margin)
    plan.validate()
    base = [r for r in runs if r.bots == bots and r.arm == "baseline"]
    cand = [r for r in runs if r.bots == bots and r.arm == "candidate"]
    out: Dict[str, object] = {"bots": bots, "n_baseline": len(base), "n_candidate": len(cand),
                              "margin": plan.quality_margin, "plan_sha256": plan_sha256(plan)}
    problems = _problems(base, cand, plan)
    metrics: List[MetricResult] = []
    not_evaluated: List[str] = []
    if not problems:
        allruns = base + cand
        for name in COST_METRICS:
            have = [r for r in allruns if r.metric(name) is not None]
            if not have:
                not_evaluated.append(name)
                continue
            if len(have) != len(allruns):
                problems.append(f"metric {name} present in only {len(have)} of {len(allruns)} runs")
                continue
            metrics.append(_cost(name, _vals(base, name), _vals(cand, name), plan.guard_margin))
        for name in Q.ALL_DIRECTION:
            have = [r for r in allruns if r.metric(name) is not None]
            if not have:
                not_evaluated.append(name)
                continue
            if len(have) != len(allruns):
                problems.append(f"metric {name} present in only {len(have)} of {len(allruns)} runs")
                continue
            metrics.append(_quality(name, _vals(base, name), _vals(cand, name), plan.quality_margin))
        if problems:
            metrics = []
    out["metrics"] = [m.__dict__ for m in metrics]
    out["not_evaluated"] = not_evaluated
    out["problems"] = problems
    out["verdict"] = verdict(metrics, problems, plan)
    grade, why = grade_of(out, metrics, plan, explicit_plan, declared_plan_sha256, base + cand)
    out["grade"], out["grade_reasons"] = grade, why
    out["power_note"] = ("n repeats give only n**n distinct bootstrap resamples per arm (n=3: 27): the interval is "
                         "close to the observed range, so only large effects are conclusive. n >= 5 is advisable.")
    out["disclaimer"] = ("Counts-based guard on one host and workload. Not proof of gameplay quality: back every "
                         "competence claim with Crucible scenario evidence. Not a capacity promise.")
    return out


def verdict(metrics: List[MetricResult], problems: List[str], plan: Optional[Plan] = None) -> str:
    plan = plan or Plan()
    if problems:
        return "INVALID_OR_UNDERPOWERED"
    quality = [m for m in metrics if m.kind == "quality"]
    cost = {m.name: m for m in metrics if m.kind == "cost"}
    if not quality:
        return "INVALID_OR_UNDERPOWERED"      # no quality evidence at all: never certify a cost change
    if any(m.status == "degraded" for m in quality):
        return "BLOCK_QUALITY_DEGRADED"
    improved = any(cost[n].status == "improved" for n in plan.primary_cost if n in cost)
    tail_worse = any(cost[n].status == "worse" for n in TAIL_GUARD if n in cost)
    mem_worse = any(cost[n].status == "worse" for n in MEMORY_GUARD if n in cost)
    if improved and tail_worse:
        return "TRADEOFF_TAIL_WORSE"
    if improved and mem_worse:
        return "TRADEOFF_MEMORY_WORSE"
    if improved and all(m.status == "ok" for m in quality):
        return "COST_IMPROVED_QUALITY_NON_INFERIOR"
    if improved:
        return "COST_IMPROVED_QUALITY_INCONCLUSIVE"
    if any(m.status == "worse" for m in cost.values()):
        return "COST_WORSE"
    return "NO_CONFIRMED_DIFFERENCE"


def grade_of(res: Dict[str, object], metrics: List[MetricResult], plan: Plan, explicit_plan: bool,
             declared_hash: Optional[str], runs: List[RunMetrics]) -> Tuple[str, List[str]]:
    """ADOPTION_GRADE | EXPLORATORY | INVALID, with the reasons it is not ADOPTION_GRADE."""
    if res["problems"]:
        return "INVALID", ["comparison is invalid"]
    why: List[str] = []
    if not explicit_plan:
        why.append("no predeclared plan in the experiment file")
    elif declared_hash is None:
        why.append("experiment file declares no plan_sha256")
    elif declared_hash != plan_sha256(plan):
        why.append("plan_sha256 does not match the plan in the file (plan changed after declaration?)")
    if not set(plan.required_cost) >= ADOPTION_MIN_COST:
        why.append("plan does not require every cost metric (incl. slow_ticks_per_bot_hour)")
    if not set(plan.required_quality) >= ADOPTION_MIN_QUALITY:
        why.append("plan does not require every quality metric (incl. boss_kills and active_fraction)")
    if not plan.require_measured_bot_hours:
        why.append("plan does not require measured bot-hours")
    if not plan.require_matched_workload:
        why.append("plan does not require matched workloads")
    if res["not_evaluated"]:
        why.append(f"metrics not evaluated: {res['not_evaluated']}")
    if any(r.window_meta_ok is not True for r in runs):
        why.append("not every run carries clean window metadata (run-window.sh meta.json)")
    if res["verdict"] != "COST_IMPROVED_QUALITY_NON_INFERIOR":
        why.append(f"verdict {res['verdict']} is not an adoption basis")
    for m in metrics:
        if (m.kind == "quality" or m.name in GUARD_COST) and m.non_inferior is not True:
            why.append(f"guard metric {m.name} is not conclusively non-inferior (CI upper {m.abs_ci_hi:+.4g} vs "
                       f"margin {m.margin_abs:.4g})")
    return ("ADOPTION_GRADE" if not why else "EXPLORATORY"), why


def compare_all(runs: List[RunMetrics], margin: float = DEFAULT_MARGIN, plan: Optional[Plan] = None,
                declared_plan_sha256: Optional[str] = None) -> List[Dict[str, object]]:
    return [compare_arm(runs, b, margin, plan, declared_plan_sha256) for b in sorted({r.bots for r in runs})]


def _pct(x: Optional[float]) -> str:
    return "n/a (zero baseline)" if x is None else f"{x:+.1%}"


def markdown(results: List[Dict[str, object]]) -> str:
    lines = ["# Atlas baseline vs candidate", "", "Evidence level: whatever produced the inputs. Synthetic inputs "
             "test the tool only.", ""]
    for res in results:
        lines += [f"## {res['bots']} bots: **{res['verdict']}** ({res.get('grade', 'EXPLORATORY')})", "",
                  f"repeats: baseline {res['n_baseline']}, candidate {res['n_candidate']}; "
                  f"quality margin {res['margin']:.0%}", ""]
        for p in res["problems"]:  # type: ignore[union-attr]
            lines.append(f"- PROBLEM: {p}")
        for n in res.get("not_evaluated", []):  # type: ignore[union-attr]
            lines.append(f"- NOT EVALUATED (no run has it): {n}")
        for w in res.get("grade_reasons", []):  # type: ignore[union-attr]
            lines.append(f"- not adoption grade: {w}")
        if res["metrics"]:
            lines += ["", "| metric | kind | baseline | candidate | change [95% CI] | abs change [CI] | status | "
                      "low power |", "|---|---|---:|---:|---|---|---|---|"]
            for m in res["metrics"]:  # type: ignore[union-attr]
                ci = ("" if m["ci_lo"] is None else f" [{_pct(m['ci_lo'])}, {_pct(m['ci_hi'])}]")
                lines.append(f"| {m['name']} | {m['kind']} | {m['base']:.4g} | {m['cand']:.4g} | "
                             f"{_pct(m['rel_change'])}{ci} | {m['abs_change']:+.4g} [{m['abs_ci_lo']:+.4g}, "
                             f"{m['abs_ci_hi']:+.4g}] | {m['status']} | {'yes' if m['low_power'] else 'no'} |")
        lines += ["", f"_{res['disclaimer']}_", ""]
    return "\n".join(lines)
