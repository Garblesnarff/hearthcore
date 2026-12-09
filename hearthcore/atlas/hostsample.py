"""Parse and summarise the CSV written by ops/atlas/sample-host.sh."""
from __future__ import annotations

import csv
import statistics
from dataclasses import dataclass
from typing import Iterable, List, Optional


@dataclass
class HostSummary:
    samples: int
    wall_s: float
    cpu_s: float
    cpu_cores_mean: float          # process CPU seconds / wall seconds (1.0 = one full core)
    rss_kb_median: float
    rss_kb_max: int
    mem_avail_kb_min: int
    swapin_pages: int
    swapout_pages: int
    swap_free_drop_kb: int
    psi_cpu_max: Optional[float]
    psi_mem_max: Optional[float]
    load1_max: float


def _num(x: str) -> Optional[float]:
    x = x.strip()
    if not x:
        return None
    try:
        return float(x)
    except ValueError:
        return None


def parse_host_csv(lines: Iterable[str]) -> HostSummary:
    clk = 100.0
    rows: List[dict] = []
    body: List[str] = []
    for line in lines:
        if line.startswith("#"):
            for tok in line[1:].split():
                if tok.startswith("clk_tck="):
                    clk = float(tok.split("=", 1)[1])
            continue
        body.append(line)
    for rec in csv.DictReader(body):
        vals = {k: _num(v or "") for k, v in rec.items()}
        if vals.get("epoch_s") is None or vals.get("cpu_ticks") is None:
            continue   # truncated row (process ended mid-write)
        rows.append(vals)
    if len(rows) < 2:
        raise ValueError("need at least 2 valid samples")
    rows.sort(key=lambda r: r["epoch_s"])
    first, last = rows[0], rows[-1]
    wall = last["epoch_s"] - first["epoch_s"]
    if wall <= 0:
        raise ValueError("non-increasing timestamps")
    for prev, cur in zip(rows, rows[1:]):
        if cur["cpu_ticks"] < prev["cpu_ticks"]:
            raise ValueError("cpu_ticks decreased: process restarted during the window")
    ticks = last["cpu_ticks"] - first["cpu_ticks"]
    cpu_s = ticks / clk

    def col(name: str) -> List[float]:
        return [r[name] for r in rows if r.get(name) is not None]

    rss = col("rss_kb")
    avail = col("mem_avail_kb")
    psi_c, psi_m = col("psi_cpu_some_avg10"), col("psi_mem_some_avg10")
    swapfree = col("swap_free_kb")
    return HostSummary(
        samples=len(rows),
        wall_s=wall,
        cpu_s=cpu_s,
        cpu_cores_mean=cpu_s / wall,
        rss_kb_median=statistics.median(rss) if rss else 0.0,
        rss_kb_max=int(max(rss)) if rss else 0,
        mem_avail_kb_min=int(min(avail)) if avail else 0,
        swapin_pages=int(last.get("pswpin") or 0) - int(first.get("pswpin") or 0),
        swapout_pages=int(last.get("pswpout") or 0) - int(first.get("pswpout") or 0),
        swap_free_drop_kb=int(max(swapfree) - min(swapfree)) if swapfree else 0,
        psi_cpu_max=max(psi_c) if psi_c else None,
        psi_mem_max=max(psi_m) if psi_m else None,
        load1_max=max(col("load1") or [0.0]),
    )
