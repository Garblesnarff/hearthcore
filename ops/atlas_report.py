#!/usr/bin/env python3
"""Summarise ops/atlas_sample.sh CSV into a markdown table + per-bot cost baseline (#336 N8)."""
from __future__ import annotations

import argparse
import csv
import statistics
import sys
from pathlib import Path
from typing import Any


def _float(v: str | None) -> float | None:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _int(v: str | None) -> int | None:
    if v is None or v == "":
        return None
    try:
        return int(v)
    except ValueError:
        return None


def load_rows(path: Path) -> list[dict[str, Any]]:
    with path.open("r", encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def summarise(rows: list[dict[str, Any]]) -> dict[str, Any]:
    ok = [r for r in rows if r.get("status") == "ok"]
    totals_mib = [_float(r.get("total_kb")) / 1024.0 for r in ok if _float(r.get("total_kb")) is not None]
    rss_mib = [_float(r.get("rss_kb")) / 1024.0 for r in ok if _float(r.get("rss_kb")) is not None]
    swap_mib = [_float(r.get("swap_kb")) / 1024.0 for r in ok if _float(r.get("swap_kb")) is not None]
    cpus = [_float(r.get("cpu_pct")) for r in ok if _float(r.get("cpu_pct")) is not None]
    means = [_float(r.get("diff_mean_ms")) for r in ok if _float(r.get("diff_mean_ms")) is not None]
    maxes = [_float(r.get("diff_max_ms")) for r in ok if _float(r.get("diff_max_ms")) is not None]
    bots_vals = [_int(r.get("bots")) for r in ok if (_int(r.get("bots")) or 0) > 0]
    median_bots = statistics.median(bots_vals) if bots_vals else None
    mean_total_mib = statistics.mean(totals_mib) if totals_mib else None
    mean_diff_ms = statistics.mean(means) if means else None
    mean_cpu = statistics.mean(cpus) if cpus else None
    return {
        "samples": len(ok),
        "median_bots": median_bots,
        "mean_rss_mib": statistics.mean(rss_mib) if rss_mib else None,
        "mean_swap_mib": statistics.mean(swap_mib) if swap_mib else None,
        "mean_total_mib": mean_total_mib,
        "mean_cpu_pct": mean_cpu,
        "mean_diff_ms": mean_diff_ms,
        "max_diff_ms": max(maxes) if maxes else None,
        "mib_per_bot": (mean_total_mib / median_bots) if (mean_total_mib is not None and median_bots) else None,
        "ms_per_bot": (mean_diff_ms / median_bots) if (mean_diff_ms is not None and median_bots) else None,
        "cpu_pct_per_bot": (mean_cpu / median_bots) if (mean_cpu is not None and median_bots) else None,
    }


def format_markdown(rows: list[dict[str, Any]], stats: dict[str, Any]) -> str:
    lines = [
        "| UTC | Bots | Humans | CPU % | RSS (MiB) | Swap (MiB) | Total (MiB) | Diff mean (ms) | Diff max (ms) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for r in rows:
        rss = _float(r.get("rss_kb"))
        swp = _float(r.get("swap_kb"))
        tot = _float(r.get("total_kb"))
        lines.append(
            f"| {r.get('ts_utc', '')} | {r.get('bots', '')} | {r.get('humans', '')} "
            f"| {r.get('cpu_pct', '')} "
            f"| {f'{rss/1024:.0f}' if rss is not None else ''} "
            f"| {f'{swp/1024:.0f}' if swp is not None else ''} "
            f"| {f'{tot/1024:.0f}' if tot is not None else ''} "
            f"| {r.get('diff_mean_ms', '')} | {r.get('diff_max_ms', '')} |"
        )
    lines.append("")
    if stats["samples"] == 0:
        lines.append("No `status=ok` samples.")
        return "\n".join(lines) + "\n"
    bots_s = f"{stats['median_bots']:.0f}" if stats["median_bots"] is not None else "n/a"
    mib_pb = f"{stats['mib_per_bot']:.2f} MiB/bot" if stats["mib_per_bot"] is not None else "n/a"
    ms_pb = f"{stats['ms_per_bot']:.3f} ms/bot" if stats["ms_per_bot"] is not None else "n/a"
    cpu_pb = f"{stats['cpu_pct_per_bot']:.2f}%/bot" if stats["cpu_pct_per_bot"] is not None else "n/a"
    lines.append(
        f"**Baseline ({stats['samples']} samples, median {bots_s} bots):** "
        f"mean total `{stats['mean_total_mib']:.0f} MiB` (`{mib_pb}`), "
        f"mean update diff `{stats['mean_diff_ms']:.2f} ms` (max `{stats['max_diff_ms']:.0f} ms`, `{ms_pb}`), "
        f"mean CPU `{stats['mean_cpu_pct']:.1f}%` (`{cpu_pb}`)."
    )
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Format Atlas baseline CSV report")
    ap.add_argument("csv_path", type=Path)
    a = ap.parse_args(argv)
    rows = load_rows(a.csv_path)
    stats = summarise(rows)
    sys.stdout.write(format_markdown(rows, stats))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
