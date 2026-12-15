#!/usr/bin/env python3
"""Report on the CSV written by ops/mem_sample.sh (stdlib only).

For each worldserver start (a new start is detected when process uptime goes down) it prints the first and last
total (RSS + swap), the hours covered, the growth in MiB per hour (least-squares fit) and the projected hours until
(SwapFree + MemAvailable) falls to a floor (default 512 MiB).

Usage: python3 ops/mem_report.py [CSV] [--floor-mib 512] [--json]
CSV defaults to $HEARTHCORE_MEM_CSV or ./runtime/mem_samples.csv.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any

KIB_PER_MIB = 1024.0


def parse_ts(value: str) -> float | None:
    try:
        return datetime.strptime(value.strip(), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    except (ValueError, AttributeError):
        return None


def _num(value: Any) -> float | None:
    try:
        s = str(value).strip()
        return float(s) if s else None
    except ValueError:
        return None


def load_rows(lines) -> list[dict[str, Any]]:
    """Parse CSV text lines into sample dicts. Rows without a process, a timestamp or a total are skipped."""
    rows: list[dict[str, Any]] = []
    for r in csv.DictReader(lines):
        if (r.get("status") or "").strip() != "ok":
            continue
        t = parse_ts(r.get("ts_utc") or "")
        total = _num(r.get("total_kb"))
        up = _num(r.get("uptime_s"))
        if t is None or total is None or up is None:
            continue
        rows.append({
            "t": t,
            "uptime_s": up,
            "total_mib": total / KIB_PER_MIB,
            "rss_mib": (_num(r.get("rss_kb")) or 0.0) / KIB_PER_MIB,
            "swap_mib": (_num(r.get("swap_kb")) or 0.0) / KIB_PER_MIB,
            "avail_mib": ((_num(r.get("swap_free_kb")) or 0.0) + (_num(r.get("mem_available_kb")) or 0.0)) / KIB_PER_MIB,
        })
    rows.sort(key=lambda x: x["t"])
    return rows


def split_runs(rows: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    """Split samples into worldserver runs: a run ends when uptime goes down between two samples."""
    runs: list[list[dict[str, Any]]] = []
    for r in rows:
        if runs and r["uptime_s"] >= runs[-1][-1]["uptime_s"]:
            runs[-1].append(r)
        else:
            runs.append([r])
    return runs


def fit_slope(xs: list[float], ys: list[float]) -> float | None:
    """Least-squares slope of ys over xs. None when fewer than 2 points or no spread in xs."""
    n = len(xs)
    if n < 2:
        return None
    mx = sum(xs) / n
    my = sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx


def summarize_run(run: list[dict[str, Any]], floor_mib: float = 512.0, min_points: int = 3) -> dict[str, Any]:
    first, last = run[0], run[-1]
    hours = (last["t"] - first["t"]) / 3600.0
    out: dict[str, Any] = {
        "start_ts": datetime.fromtimestamp(first["t"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "end_ts": datetime.fromtimestamp(last["t"], timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "samples": len(run),
        "first_total_mib": round(first["total_mib"], 1),
        "last_total_mib": round(last["total_mib"], 1),
        "hours": round(hours, 2),
        "growth_mib_per_hour": None,
        "headroom_mib": round(last["avail_mib"], 1),
        "hours_to_floor": None,
        "note": "",
    }
    if len(run) < min_points or hours <= 0:
        out["note"] = "too few points for a fit"
        return out
    slope = fit_slope([(r["t"] - first["t"]) / 3600.0 for r in run], [r["total_mib"] for r in run])
    if slope is None:
        out["note"] = "too few points for a fit"
        return out
    out["growth_mib_per_hour"] = round(slope, 1)
    if slope > 0:
        out["hours_to_floor"] = round(max(0.0, (last["avail_mib"] - floor_mib) / slope), 1)
    else:
        out["note"] = "no growth"
    return out


def build_report(rows: list[dict[str, Any]], floor_mib: float = 512.0) -> dict[str, Any]:
    runs = [summarize_run(run, floor_mib) for run in split_runs(rows)]
    return {"floor_mib": floor_mib, "runs": runs}


def format_report(report: dict[str, Any]) -> str:
    if not report["runs"]:
        return "No samples with a running worldserver."
    lines = [f"floor for SwapFree + MemAvailable: {report['floor_mib']:.0f} MiB"]
    for i, r in enumerate(report["runs"], 1):
        g = "n/a" if r["growth_mib_per_hour"] is None else f"{r['growth_mib_per_hour']:.1f} MiB/h"
        h = "n/a" if r["hours_to_floor"] is None else f"{r['hours_to_floor']:.1f} h"
        lines.append(
            f"run {i}: {r['start_ts']} .. {r['end_ts']}  samples={r['samples']}  hours={r['hours']}\n"
            f"  total first={r['first_total_mib']} MiB  last={r['last_total_mib']} MiB  growth={g}\n"
            f"  headroom={r['headroom_mib']} MiB  projected hours to floor={h}"
            + (f"  ({r['note']})" if r["note"] else "")
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("csv", nargs="?", default=os.getenv("HEARTHCORE_MEM_CSV") or "./runtime/mem_samples.csv")
    ap.add_argument("--floor-mib", "--floor-mb", dest="floor_mib", type=float, default=512.0,
                    help="floor in MiB (--floor-mb is an old alias)")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    try:
        with open(args.csv, newline="", encoding="utf-8") as fh:
            rows = load_rows(fh)
    except OSError as exc:
        print(f"cannot read {args.csv}: {exc}", file=sys.stderr)
        return 2
    report = build_report(rows, args.floor_mib)
    print(json.dumps(report, indent=2) if args.json else format_report(report))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
