"""Small deterministic statistics helpers (stdlib only): percentiles and percentile-bootstrap intervals."""
from __future__ import annotations

import random
import statistics
from typing import Callable, List, Optional, Sequence, Tuple


def percentile(xs: Sequence[float], q: float) -> float:
    if not xs:
        raise ValueError("empty sample")
    s = sorted(xs)
    k = (len(s) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def bootstrap_diff_ci(base: Sequence[float], cand: Sequence[float], *, stat: Callable[[Sequence[float]], float] =
                      statistics.median, relative: bool = True, iters: int = 4000, alpha: float = 0.05,
                      seed: int = 20261203) -> Tuple[float, float, float]:
    """Point estimate and (1-alpha) percentile-bootstrap CI of stat(cand) - stat(base) (or relative to base).

    Deterministic for a fixed seed. Resampling is over independent REPEATS of a run, so n is the number of
    repeats, not the number of samples inside a run. With fewer than 5 repeats the interval is only indicative.
    """
    if len(base) < 2 or len(cand) < 2:
        raise ValueError("need at least 2 repeats per arm")
    rng = random.Random(seed)

    def delta(b: Sequence[float], c: Sequence[float]) -> float:
        sb, sc = stat(b), stat(c)
        if relative:
            if sb == 0:
                return 0.0 if sc == 0 else float("inf")
            return (sc - sb) / abs(sb)
        return sc - sb

    point = delta(base, cand)
    draws: List[float] = []
    for _ in range(iters):
        b = [base[rng.randrange(len(base))] for _ in base]
        c = [cand[rng.randrange(len(cand))] for _ in cand]
        draws.append(delta(b, c))
    draws.sort()
    lo = draws[int((alpha / 2) * (len(draws) - 1))]
    hi = draws[int((1 - alpha / 2) * (len(draws) - 1))]
    return point, lo, hi
