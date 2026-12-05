"""Small deterministic statistics helpers (stdlib only): percentiles and percentile-bootstrap intervals.

Hardening (adversarial review of #215):
  * every sample must be a finite real number (no NaN, inf, bool, str, None);
  * a relative change against a ZERO baseline is undefined: it is refused, never turned into inf or 0;
    callers that may meet a zero baseline use ``relative=False`` (absolute difference) and a declared
    absolute margin instead.
"""
from __future__ import annotations

import math
import random
import statistics
from typing import Callable, List, Sequence, Tuple


def check_finite(xs: Sequence[object], what: str = "sample") -> List[float]:
    """Return xs as floats or raise ValueError. bool is rejected on purpose (True == 1 hides type errors)."""
    out: List[float] = []
    for i, x in enumerate(xs):
        if isinstance(x, bool) or not isinstance(x, (int, float)):
            raise ValueError(f"{what}[{i}] is not a real number: {x!r}")
        f = float(x)
        if not math.isfinite(f):
            raise ValueError(f"{what}[{i}] is not finite: {x!r}")
        out.append(f)
    return out


def percentile(xs: Sequence[float], q: float) -> float:
    if not xs:
        raise ValueError("empty sample")
    xs = check_finite(xs)
    if not (isinstance(q, (int, float)) and 0.0 <= q <= 1.0):
        raise ValueError(f"q must be in [0, 1]: {q!r}")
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
    repeats, not the number of samples inside a run. With fewer than 5 repeats the interval is only indicative:
    with n repeats there are only n**n distinct resamples per arm (n=3: 27), so the interval is close to the
    range of the observed medians. It cannot show a small effect; it can only show a large one.

    relative=True raises ValueError when the baseline statistic is zero (point or any resample). Use
    relative=False there. The function never returns inf or NaN.
    """
    base = check_finite(base, "base")
    cand = check_finite(cand, "cand")
    if len(base) < 2 or len(cand) < 2:
        raise ValueError("need at least 2 repeats per arm")
    if not (isinstance(iters, int) and iters >= 100) or not (0.0 < alpha < 1.0):
        raise ValueError("bad iters/alpha")
    rng = random.Random(seed)

    def delta(b: Sequence[float], c: Sequence[float]) -> float:
        sb, sc = stat(b), stat(c)
        if relative:
            if sb == 0:
                raise ValueError("relative change is undefined for a zero baseline; use relative=False")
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
