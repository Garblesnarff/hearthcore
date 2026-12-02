"""Log histogram identical to CompanionPerf.h (4 sub-buckets per octave, 160 buckets, nanoseconds).

The bucket function is cross-checked against the compiled C++ in tests/test_atlas_native.py.
"""
from __future__ import annotations

SUB_BITS = 2
SUB = 1 << SUB_BITS
BUCKETS = 160


def bucket_index(v: int) -> int:
    if v < 0:
        raise ValueError("negative duration")
    if v < SUB:
        return v
    msb = v.bit_length() - 1
    idx = ((msb - SUB_BITS + 1) << SUB_BITS) + ((v >> (msb - SUB_BITS)) & (SUB - 1))
    return min(idx, BUCKETS - 1)


def bucket_lower(idx: int) -> int:
    if idx < SUB:
        return idx
    msb = (idx >> SUB_BITS) + SUB_BITS - 1
    return (1 << msb) + ((idx & (SUB - 1)) << (msb - SUB_BITS))


def bucket_upper(idx: int) -> int:
    if idx < SUB:
        return idx
    msb = (idx >> SUB_BITS) + SUB_BITS - 1
    return bucket_lower(idx) + (1 << (msb - SUB_BITS)) - 1


class Hist:
    __slots__ = ("count", "sum", "max", "b")

    def __init__(self) -> None:
        self.count = 0
        self.sum = 0
        self.max = 0
        self.b = [0] * BUCKETS

    def record(self, ns: int) -> None:
        self.count += 1
        self.sum += ns
        self.max = max(self.max, ns)
        self.b[bucket_index(ns)] += 1

    def merge_sparse(self, n: int, sum_ns: int, max_ns: int, sparse) -> None:
        """Merge one interval from a perf line. Raises ValueError if the pieces disagree."""
        total = 0
        for idx, cnt in sparse:
            if not (0 <= idx < BUCKETS) or cnt < 0:
                raise ValueError(f"bad bucket {idx},{cnt}")
            total += cnt
        # Drain() can straddle an interval boundary by a sample or two (documented in CompanionPerf.h).
        if abs(total - n) > max(2, n // 1000):
            raise ValueError(f"bucket total {total} disagrees with n {n}")
        for idx, cnt in sparse:
            self.b[idx] += cnt
        self.count += n
        self.sum += sum_ns
        self.max = max(self.max, max_ns)

    def percentile(self, q: float) -> int:
        n = sum(self.b)
        if not n:
            return 0
        rank = max(1, -int(-q * n // 1))   # ceil
        cum = 0
        for i, c in enumerate(self.b):
            cum += c
            if cum >= rank:
                return min(bucket_upper(i), self.max)
        return self.max

    @property
    def mean(self) -> float:
        return self.sum / self.count if self.count else 0.0
