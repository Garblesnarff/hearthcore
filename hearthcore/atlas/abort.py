"""Abort guard for Acer experiments. READ-ONLY: it reports; the owner stops the step.

Thresholds are PROPOSALS for owner approval (docs/atlas/EXPERIMENTS_V2.md). Defaults are deliberately conservative
for a 7.2 GiB, 4-core host that also runs the WoW client (docs/SERVER_STATE.md).
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from typing import Iterable, List, Optional

from .hostsample import parse_host_csv
from .ticklog import parse_ticklog


@dataclass
class AbortThresholds:
    max_swapout_pages: int = 1000          # ~4 MiB written to swap during the window
    min_mem_avail_mb: float = 500.0
    max_psi_mem_some_avg10: float = 10.0   # percent of time some task stalled on memory
    max_psi_cpu_some_avg10: float = 85.0
    max_last_tick_p99_ms: float = 600.0    # worldserver.conf.dist guidance: >600 ms is bad
    max_last_tick_ms: float = 2000.0       # a single huge diff: stop and look


def check_abort(host_lines: Iterable[str], tick_lines: Iterable[str], t: AbortThresholds = AbortThresholds()
                ) -> List[str]:
    reasons: List[str] = []
    try:
        h = parse_host_csv(host_lines)
    except ValueError as exc:
        return [f"host samples unusable: {exc}"]   # fail closed: no data is not "healthy"
    if h.swapout_pages > t.max_swapout_pages:
        reasons.append(f"swap-out {h.swapout_pages} pages > {t.max_swapout_pages}")
    if h.mem_avail_kb_min / 1024.0 < t.min_mem_avail_mb:
        reasons.append(f"MemAvailable min {h.mem_avail_kb_min / 1024.0:.0f} MB < {t.min_mem_avail_mb:.0f} MB")
    if h.psi_mem_max is not None and h.psi_mem_max > t.max_psi_mem_some_avg10:
        reasons.append(f"memory PSI {h.psi_mem_max} > {t.max_psi_mem_some_avg10}")
    if h.psi_cpu_max is not None and h.psi_cpu_max > t.max_psi_cpu_some_avg10:
        reasons.append(f"cpu PSI {h.psi_cpu_max} > {t.max_psi_cpu_some_avg10}")
    ticks = parse_ticklog(tick_lines)
    if ticks:
        last = ticks[-1]
        if last.p99_ms > t.max_last_tick_p99_ms:
            reasons.append(f"latest tick p99 {last.p99_ms} ms > {t.max_last_tick_p99_ms:.0f} ms")
        if last.last_ms > t.max_last_tick_ms:
            reasons.append(f"latest tick diff {last.last_ms} ms > {t.max_last_tick_ms:.0f} ms")
    return reasons


def read_log_window(path: str, offset: int = 0, inode: Optional[int] = None) -> List[str]:
    """Server-log lines written SINCE the window started (byte offset). Older history is never returned.

    Raises ValueError (fail closed) when the log was rotated (different inode) or truncated (smaller than the
    start offset): the measurement window is no longer valid.
    """
    if offset < 0:
        raise ValueError("log offset must be >= 0")
    st = os.stat(path)
    if inode is not None and st.st_ino != inode:
        raise ValueError("server log was rotated during the window (inode changed)")
    if st.st_size < offset:
        raise ValueError("server log was truncated during the window (smaller than the start offset)")
    with open(path, "rb") as fh:
        fh.seek(offset)
        data = fh.read(st.st_size - offset)
    return data.decode("utf-8", errors="replace").splitlines(keepends=True)
