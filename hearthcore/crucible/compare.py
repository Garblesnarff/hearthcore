"""Baseline-versus-candidate comparison with explicit statistical sanity limits."""
from __future__ import annotations

import itertools
import random
import statistics
from typing import Any

from . import SYNTHETIC_BANNER
from .spec import LOWER_IS_BETTER, PERF_METRICS, REPORT_ONLY_METRICS

MIN_N = 3


def _metric_values(runs: list[dict], name: str, point) -> list[float]:
    out = []
    for r in runs:
        for p in r["points"]:
            if p["point"] == point:
                for m in p["metrics"]:
                    if m["name"] == name and m["value"] is not None:
                        out.append(float(m["value"]))
    return out


def perm_pvalue(a: list[float], b: list[float], *, seed: int = 0, max_exact: int = 20000, mc: int = 20000) -> float:
    """Two-sided permutation test on the difference of means. Exact when feasible, else seeded Monte Carlo."""
    obs = abs(statistics.fmean(a) - statistics.fmean(b))
    pool, na = a + b, len(a)
    from math import comb
    total = comb(len(pool), na)
    ge = 0
    if total <= max_exact:
        for idx in itertools.combinations(range(len(pool)), na):
            s = set(idx)
            x = [pool[i] for i in s]
            y = [pool[i] for i in range(len(pool)) if i not in s]
            ge += abs(statistics.fmean(x) - statistics.fmean(y)) >= obs - 1e-12
        return ge / total
    rng = random.Random(seed)
    for _ in range(mc):
        rng.shuffle(pool)
        ge += abs(statistics.fmean(pool[:na]) - statistics.fmean(pool[na:])) >= obs - 1e-12
    return (ge + 1) / (mc + 1)


def tradeoff_guard(result: dict[str, Any]) -> dict[str, Any]:
    """Flag a candidate that improves cost metrics while degrading, or not measuring, gameplay quality.

    ``block``: a cost metric improved and a gameplay metric (or the success rate) got worse.
    ``inconclusive``: a cost metric improved but no gameplay metric had enough data to judge.
    ``warn``: gameplay got worse with no cost gain. ``ok``: neither problem.
    A cheaper bot that plays worse is not an optimisation.
    """
    findings: list[str] = []
    by_point: dict[Any, list[dict]] = {}
    for r in result["metrics"]:
        by_point.setdefault(r["point"], []).append(r)
    status = "ok"
    rank = {"ok": 0, "warn": 1, "inconclusive": 2, "block": 3}

    def bump(s: str) -> None:
        nonlocal status
        if rank[s] > rank[status]:
            status = s

    for pt, rows in by_point.items():
        improved = [r["metric"] for r in rows if r["kind"] == "cost" and r["verdict"] == "candidate_better"]
        degraded = [r["metric"] for r in rows if r["kind"] == "gameplay" and r["verdict"] == "candidate_worse"]
        measured = [r for r in rows if r["kind"] == "gameplay" and r["verdict"] != "insufficient_data"]
        label = f"point {pt}" if pt is not None else "run"
        if improved and degraded:
            findings.append(f"{label}: improved {improved} but degraded gameplay {degraded}")
            bump("block")
        elif improved and result.get("correctness_regression"):
            findings.append(f"{label}: improved {improved} but the success rate dropped")
            bump("block")
        elif improved and not measured:
            findings.append(f"{label}: improved {improved}; no gameplay metric had enough data to judge quality")
            bump("inconclusive")
        elif degraded:
            findings.append(f"{label}: gameplay degraded {degraded}")
            bump("warn")
    if result.get("correctness_regression") and status == "ok":
        findings.append("success rate dropped")
        bump("warn")
    return {"status": status, "findings": findings}


def compare_runs(baseline: list[dict], candidate: list[dict], *, alpha: float = 0.05,
                 min_effect_rel: float = 0.05) -> dict[str, Any]:
    """Compare repeated runs (different seeds) of the *same* scenario digest."""
    if not baseline or not candidate:
        raise ValueError("need runs on both sides")
    shas = {r["scenario_sha256"] for r in baseline + candidate}
    if len(shas) != 1:
        raise ValueError("runs use different scenario digests; workloads are not comparable")
    synthetic = any(r["synthetic"] for r in baseline + candidate)
    classes = lambda rs: {c: sum(1 for r in rs if r["classification"] == c) for c in sorted({r["classification"] for r in rs})}
    out: dict[str, Any] = {
        "scenario_id": baseline[0]["scenario_id"], "scenario_sha256": next(iter(shas)),
        "banner": SYNTHETIC_BANNER if synthetic else "ACTUAL EXECUTION",
        "synthetic": synthetic, "alpha": alpha, "min_effect_rel": min_effect_rel, "min_n": MIN_N,
        "n_baseline": len(baseline), "n_candidate": len(candidate),
        "classification_counts": {"baseline": classes(baseline), "candidate": classes(candidate)},
        "metrics": [],
    }
    successes = lambda rs: sum(r["classification"] == "success" for r in rs) / len(rs)
    out["correctness_regression"] = successes(candidate) < successes(baseline)
    names = sorted({m["name"] for r in baseline + candidate for p in r["points"] for m in p["metrics"]})
    points = sorted({p["point"] for r in baseline for p in r["points"]}, key=lambda x: (x is None, x))
    for pt in points:
        for name in names:
            a, b = _metric_values(baseline, name, pt), _metric_values(candidate, name, pt)
            row: dict[str, Any] = {"metric": name, "point": pt, "n_baseline": len(a), "n_candidate": len(b),
                                   "kind": "cost" if name in PERF_METRICS else "gameplay"}
            if len(a) < MIN_N or len(b) < MIN_N:
                row["verdict"] = "insufficient_data"
                out["metrics"].append(row)
                continue
            ma, mb = statistics.fmean(a), statistics.fmean(b)
            row.update(mean_baseline=round(ma, 4), mean_candidate=round(mb, 4),
                       var_baseline=round(statistics.variance(a), 6), var_candidate=round(statistics.variance(b), 6),
                       delta=round(mb - ma, 4), delta_rel=round((mb - ma) / ma, 4) if ma else None)
            p = perm_pvalue(a, b, seed=len(a) * 1000 + len(b))
            row["p_value"] = round(p, 5)
            material = ma != 0 and abs((mb - ma) / ma) >= min_effect_rel
            if p < alpha and material:
                if name in REPORT_ONLY_METRICS:
                    row["verdict"] = "changed_report_only"
                else:
                    better = (mb < ma) == LOWER_IS_BETTER.get(name, True)
                    row["verdict"] = "candidate_better" if better else "candidate_worse"
            else:
                row["verdict"] = "no_detectable_difference"
            out["metrics"].append(row)
    out["guard"] = tradeoff_guard(out)
    out["notice"] = ("Synthetic inputs: differences reflect the injected fixture model only. "
                     "They prove the comparison workflow, never a gameplay or performance improvement."
                     if synthetic else
                     "Actual runs: n is small; repeat on identical workload before acting. Not a capacity guarantee.")
    return out
