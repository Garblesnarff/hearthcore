"""Paired ABBA measurement and statistics (reuses hearthcore.atlas.stats for the bootstrap).

Ratio = candidate time / baseline time per Build. Below 1.0 means the candidate is faster.
Every block measures each workload as A B B A (or B A A B on odd blocks): drift that is linear in time cancels,
and the order effect cancels across blocks. A = baseline/champion binary, B = candidate binary.
"""
from __future__ import annotations

import math
import os
import resource
import shutil
import statistics
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence, Tuple

from hearthcore.atlas.stats import bootstrap_diff_ci


def abba_order(block: int) -> str:
    return "ABBA" if block % 2 == 0 else "BAAB"


def schedule(blocks: int, n_workloads: int) -> List[Tuple[int, int, str]]:
    """The exact run order: (block, workload_index, label). Deterministic. Workload order rotates per block."""
    out = []
    for b in range(blocks):
        for k in range(n_workloads):
            w = (k + b) % n_workloads
            for label in abba_order(b):
                out.append((b, w, label))
    return out


def run_pairs(run: Callable[[str, int], Tuple[float, str]], blocks: int, n_workloads: int,
              deadline_check: Callable[[], None] = lambda: None) -> Dict[str, Any]:
    """run(label, workload_index) -> (ns_per_build, checksum). Returns raw runs and checksum consistency."""
    raw: List[List[Any]] = []
    chk: Dict[int, set] = {}
    for b, w, label in schedule(blocks, n_workloads):
        deadline_check()
        ns, c = run(label, w)
        raw.append([b, w, label, ns])
        chk.setdefault(w, set()).add(c)
    return {"raw": raw, "checksums": {str(w): sorted(v) for w, v in chk.items()},
            "chk_consistent": all(len(v) == 1 for v in chk.values())}


def summarize(raw: Sequence[Sequence[Any]], blocks: int, n_workloads: int, alpha: float, iters: int) -> Dict[str, Any]:
    """Block-level paired log ratios, per workload and aggregated (mean of log ratios over workloads)."""
    cell: Dict[Tuple[int, int], Dict[str, List[float]]] = {}
    for b, w, label, ns in raw:
        cell.setdefault((b, w), {"A": [], "B": []})[label].append(float(ns))
    per_w_logs: List[List[float]] = [[] for _ in range(n_workloads)]
    agg_logs: List[float] = []
    for b in range(blocks):
        logs = []
        for w in range(n_workloads):
            c = cell.get((b, w))
            if not c or len(c["A"]) != 2 or len(c["B"]) != 2:
                raise ValueError(f"incomplete ABBA cell block={b} workload={w}")
            r = math.log((c["B"][0] + c["B"][1]) / (c["A"][0] + c["A"][1]))
            per_w_logs[w].append(r)
            logs.append(r)
        agg_logs.append(sum(logs) / len(logs))

    def ci(xs: List[float]) -> Dict[str, float]:
        point, lo, hi = bootstrap_diff_ci([0.0] * len(xs), xs, relative=False, iters=iters, alpha=alpha)
        return {"ratio": math.exp(point), "lo": math.exp(lo), "hi": math.exp(hi)}

    per_w = []
    for w in range(n_workloads):
        a = [ns for b_, w_, l, ns in raw if w_ == w and l == "A"]
        bb = [ns for b_, w_, l, ns in raw if w_ == w and l == "B"]
        d = ci(per_w_logs[w])
        d.update({"workload": w, "base_ns_median": statistics.median(a), "cand_ns_median": statistics.median(bb),
                  "base_ns_iqr": _iqr(a), "cand_ns_iqr": _iqr(bb)})
        per_w.append(d)
    return {"blocks": blocks, "agg": ci(agg_logs), "per_workload": per_w, "block_log_ratios": agg_logs}


def _iqr(xs: Sequence[float]) -> float:
    s = sorted(xs)
    if len(s) < 4:
        return max(s) - min(s)
    q = statistics.quantiles(s, n=4, method="inclusive")
    return q[2] - q[0]


def classify_perf(summary: Dict[str, Any], margin: float, regress_tol: float) -> Tuple[str, str]:
    """('WIN'|'NO_WIN'|'INCONCLUSIVE', reason). WIN needs the whole CI below 1 - margin and no workload regression."""
    agg = summary["agg"]
    for w in summary["per_workload"]:
        if w["lo"] > 1.0 + regress_tol:
            return "NO_WIN", f"workload {w['workload']} is slower (CI low {w['lo']:.3f} > {1 + regress_tol:.3f})"
    if agg["hi"] < 1.0 - margin:
        return "WIN", f"CI [{agg['lo']:.3f}, {agg['hi']:.3f}] is below {1 - margin:.3f}"
    if agg["lo"] >= 1.0 - margin:
        return "NO_WIN", f"CI [{agg['lo']:.3f}, {agg['hi']:.3f}] excludes a gain of {margin:.1%}"
    return "INCONCLUSIVE", f"CI [{agg['lo']:.3f}, {agg['hi']:.3f}] straddles {1 - margin:.3f}"


def noise_margin(aa_summary: Dict[str, Any], min_gain: float) -> Tuple[float, float]:
    """(margin, noise_floor). Floor = widest |CI end - 1| of the A/A run. margin = max(min_gain, floor)."""
    agg = aa_summary["agg"]
    floor = max(abs(agg["lo"] - 1.0), abs(agg["hi"] - 1.0))
    return max(min_gain, floor), floor


# ---- running one measurement of a built binary ------------------------------------------------------------------
def _limits(timeout_s: int):
    def apply():
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
        resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))         # a benchmark binary may not write files
        resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))
        resource.setrlimit(resource.RLIMIT_CPU, (timeout_s + 5, timeout_s + 5))
    return apply


def scrubbed_env() -> Dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "LC_ALL": "C", "HOME": "/nonexistent"}


def wrap_pinned(cmd: Sequence[str], core: int, nice: int) -> List[str]:
    pre: List[str] = []
    if shutil.which("nice"):
        pre += ["nice", "-n", str(nice)]
    if shutil.which("taskset") and 0 <= core < (os.cpu_count() or 1):
        pre = ["taskset", "-c", str(core)] + pre
    return pre + list(cmd)


def run_bench(exe: Path, w: Dict[str, Any], core: int, nice: int, timeout_s: float, cwd: Path) -> Tuple[float, str]:
    cmd = wrap_pinned([str(exe), str(w["seed"]), str(w["members"]), str(w["enemies"]), str(w["flavor"]), str(w["iters"])],
                      core, nice)
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_s, cwd=str(cwd), env=scrubbed_env(),
                       preexec_fn=_limits(int(timeout_s)))
    if r.returncode != 0:
        raise RuntimeError(f"bench exited {r.returncode}: {(r.stderr or r.stdout)[:200]}")
    toks = r.stdout.split()
    if len(toks) < 4 or toks[0] != "NS" or toks[2] != "CHK":
        raise RuntimeError(f"bench output not understood: {r.stdout[:120]!r}")
    ns = float(toks[1])
    if not math.isfinite(ns) or ns <= 0:
        raise RuntimeError(f"bench reported ns={ns}")
    return ns, toks[3]
