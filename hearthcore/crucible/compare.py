"""Baseline-versus-candidate comparison with explicit statistical sanity limits."""
from __future__ import annotations

import itertools
import math
import random
import statistics
from statistics import NormalDist
from typing import Any

from . import SYNTHETIC_BANNER
from .spec import LOWER_IS_BETTER, PERF_METRICS, REPORT_ONLY_METRICS

MIN_N = 3
MIN_RUNS_NONINF = 6  # runs per side below which no non-inferiority claim is made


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


_T95 = (6.314, 2.920, 2.353, 2.132, 2.015, 1.943, 1.895, 1.860, 1.833, 1.812, 1.796, 1.782, 1.771, 1.761, 1.753, 1.746,
        1.740, 1.734, 1.729, 1.725, 1.721, 1.717, 1.714, 1.711, 1.708, 1.706, 1.703, 1.701, 1.699, 1.697)
_T975 = (12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228, 2.201, 2.179, 2.160, 2.145, 2.131, 2.120,
         2.110, 2.101, 2.093, 2.086, 2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042)


def t_quantile(p: float, df: float) -> float:
    """One-sided Student t quantile. Exact table for p in {0.95, 0.975} (df rounded DOWN: conservative); otherwise a
    Cornish-Fisher expansion that needs df >= 3. Returns inf when no safe value exists."""
    d = max(1, int(math.floor(df)))
    for q, table in ((0.95, _T95), (0.975, _T975)):
        if abs(p - q) < 1e-9:
            return table[d - 1] if d <= 30 else NormalDist().inv_cdf(p)
    if d < 3:
        return math.inf
    z = NormalDist().inv_cdf(p)
    return (z + (z ** 3 + z) / (4 * d) + (5 * z ** 5 + 16 * z ** 3 + 3 * z) / (96 * d ** 2)
            + (3 * z ** 7 + 19 * z ** 5 + 17 * z ** 3 - 15 * z) / (384 * d ** 3))


def noninferiority(a: list[float], b: list[float], *, margin: float, lower_better: bool, alpha: float = 0.05) -> dict[str, Any]:
    """Equivalence-style (one-sided TOST) non-inferiority of candidate ``b`` against baseline ``a``.

    ``worse`` = candidate minus baseline for lower-is-better, baseline minus candidate for higher-is-better, so a positive
    ``worse`` is a degradation. H0: worse >= margin. We conclude ``non_inferior`` only when the one-sided (1-alpha) upper
    confidence bound of ``worse`` is below ``margin``. Absence of a significant difference is NOT enough.
    ``candidate_worse`` means the lower confidence bound already reaches the margin (confidently beyond it).
    Welch standard error with the table t quantile. Needs n >= 2 per side, otherwise ``inconclusive``."""
    if margin <= 0:
        raise ValueError("a non-inferiority margin must be positive and declared in advance")
    na, nb = len(a), len(b)
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    worse = (mb - ma) if lower_better else (ma - mb)
    out: dict[str, Any] = {"margin": margin, "worse": round(worse, 6), "alpha": alpha}
    if na < 2 or nb < 2:
        return {**out, "verdict": "inconclusive", "reason": "need at least 2 runs per side"}
    va, vb = statistics.variance(a) / na, statistics.variance(b) / nb
    se = math.sqrt(va + vb)
    if se == 0:
        ub = lb = worse
        df = float(na + nb - 2)
    else:
        df = (va + vb) ** 2 / ((va ** 2) / (na - 1) + (vb ** 2) / (nb - 1))
        t = t_quantile(1 - alpha, df)
        ub, lb = worse + t * se, worse - t * se
    out.update(se=round(se, 6), df=round(df, 2), upper_bound=None if math.isinf(ub) else round(ub, 6),
               lower_bound=None if math.isinf(lb) else round(lb, 6))
    if ub < 0:
        out["verdict"] = "candidate_better"
    elif ub < margin:
        out["verdict"] = "non_inferior"
    elif lb >= margin:
        out["verdict"] = "candidate_worse"
    else:
        out["verdict"] = "inconclusive"
        out["reason"] = "the confidence interval overlaps the margin: more runs or a wider margin is needed"
    return out


# A gameplay verdict that proves nothing about quality. "No significant difference" is one of them: it is also what a
# tiny, noisy experiment shows for a candidate that is much worse.
UNPROVEN = frozenset({"insufficient_data", "inconclusive", "no_detectable_difference", "no_significant_change"})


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
        # Underpowered rows that already point past the predeclared margin are treated as degradation, not as silence.
        suspect = [r["metric"] for r in rows if r["kind"] == "gameplay" and r.get("observed_degradation_beyond_margin")
                   and r["metric"] not in degraded]
        unproven = [r["metric"] for r in rows if r["kind"] == "gameplay" and r["verdict"] in UNPROVEN
                    and r["metric"] not in suspect]
        label = f"point {pt}" if pt is not None else "run"
        if improved and (degraded or suspect):
            findings.append(f"{label}: improved {improved} but gameplay degraded {degraded + suspect}"
                            + (" (underpowered, beyond the predeclared margin)" if suspect else ""))
            bump("block")
        elif improved and result.get("correctness_regression"):
            findings.append(f"{label}: improved {improved} but the success rate dropped")
            bump("block")
        elif improved and unproven:
            findings.append(f"{label}: improved {improved}; gameplay quality is NOT shown non-inferior for {unproven} "
                            "(no significant difference is not evidence of no difference)")
            bump("inconclusive")
        elif degraded or suspect:
            findings.append(f"{label}: gameplay degraded {degraded + suspect}")
            bump("warn")
    if result.get("correctness_regression") and status == "ok":
        findings.append("success rate dropped")
        bump("warn")
    return {"status": status, "findings": findings}


def compare_runs(baseline: list[dict], candidate: list[dict], *, alpha: float = 0.05,
                 min_effect_rel: float = 0.05, margins: dict[str, dict[str, float]] | None = None) -> dict[str, Any]:
    """Compare repeated runs (different seeds) of the *same* scenario digest.

    ``margins`` (optional, predeclared before any run): ``{metric: {"abs": x} | {"rel": x}}``, the largest degradation of
    a gameplay metric the owner accepts. A gameplay metric with a margin gets an equivalence-style non-inferiority test
    (needs MIN_RUNS_NONINF runs per side). Without a margin "no detectable difference" stays UNPROVEN: the guard never
    reads it as "not worse"."""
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
            mg = (margins or {}).get(name)
            if mg and row["kind"] == "gameplay" and name not in REPORT_ONLY_METRICS:
                margin = mg["abs"] if "abs" in mg else abs(ma) * mg["rel"]
                lower = LOWER_IS_BETTER.get(name, True)
                worse = (mb - ma) if lower else (ma - mb)
                if margin <= 0:
                    row.update(verdict="inconclusive", reason="the predeclared margin resolves to zero")
                elif min(len(a), len(b)) < MIN_RUNS_NONINF:
                    row.update(verdict="insufficient_data", margin=margin,
                               reason=f"fewer than {MIN_RUNS_NONINF} runs per side: non-inferiority cannot be shown",
                               observed_degradation_beyond_margin=worse >= margin)
                else:
                    row.update(noninferiority(a, b, margin=margin, lower_better=lower, alpha=alpha))
            out["metrics"].append(row)
    out["guard"] = tradeoff_guard(out)
    out["notice"] = ("Synthetic inputs: differences reflect the injected fixture model only. "
                     "They prove the comparison workflow, never a gameplay or performance improvement."
                     if synthetic else
                     "Actual runs: n is small; repeat on identical workload before acting. Not a capacity guarantee.")
    return out
