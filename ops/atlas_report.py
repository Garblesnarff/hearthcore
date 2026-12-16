#!/usr/bin/env python3
"""Summarise ops/atlas_sample.sh CSV into a markdown table + honest average & marginal per-bot report (#336 N8)."""
from __future__ import annotations

import argparse
import csv
import statistics
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any

MIN_MARGINAL_SAMPLES = 3
MARGINAL_CAVEAT = (
    "the higher bot-count level coincides with an active lab dungeon run, "
    "so this marginal cost includes the lab run's own load and is an upper bound"
)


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
    maxes = [_float(r.get("diff_max_ms")) for r in ok if _float(r.get("diff_max_ms")) is not None]

    # Weight diff_mean_ms by diff_samples (number of 500-diff blocks in each interval).
    w_sum = 0.0
    w_cnt = 0
    for r in ok:
        m = _float(r.get("diff_mean_ms"))
        n = _int(r.get("diff_samples")) or 0
        if m is not None and n > 0:
            w_sum += m * n
            w_cnt += n
    weighted_diff_ms = (w_sum / w_cnt) if w_cnt > 0 else None

    bots_vals = [_int(r.get("bots")) for r in ok if (_int(r.get("bots")) or 0) > 0]
    median_bots = statistics.median(bots_vals) if bots_vals else None
    mean_total_mib = statistics.mean(totals_mib) if totals_mib else None
    mean_cpu = statistics.mean(cpus) if cpus else None

    # Marginal step comparison across distinct bot counts (requires >= MIN_MARGINAL_SAMPLES per level).
    by_bots: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for r in ok:
        b = _int(r.get("bots"))
        if b is not None and b > 0:
            by_bots[b].append(r)

    levels = []
    for b in sorted(by_bots):
        grp = by_bots[b]
        t_vals = [_float(r.get("total_kb")) / 1024.0 for r in grp if _float(r.get("total_kb")) is not None]
        c_vals = [_float(r.get("cpu_pct")) for r in grp if _float(r.get("cpu_pct")) is not None]
        levels.append({
            "bots": b,
            "n": len(grp),
            "mean_total_mib": statistics.mean(t_vals) if t_vals else None,
            "mean_cpu_pct": statistics.mean(c_vals) if c_vals else None,
        })

    # Compare ADJACENT bot-count levels (consecutive in sorted order). A pair needs n >= MIN_MARGINAL_SAMPLES on both sides.
    marginals: list[dict[str, Any]] = []
    for lo, hi in zip(levels, levels[1:]):
        pair: dict[str, Any] = {
            "lo_bots": lo["bots"], "lo_n": lo["n"], "hi_bots": hi["bots"], "hi_n": hi["n"],
            "refused": False, "lo_mib": lo["mean_total_mib"], "hi_mib": hi["mean_total_mib"],
            "mib_per_bot": None, "cpu_pct_per_bot": None,
        }
        ok_pair = (
            lo["n"] >= MIN_MARGINAL_SAMPLES and hi["n"] >= MIN_MARGINAL_SAMPLES
            and lo["mean_total_mib"] is not None and hi["mean_total_mib"] is not None
        )
        if not ok_pair:
            pair["refused"] = True
        else:
            db = hi["bots"] - lo["bots"]
            pair["mib_per_bot"] = (hi["mean_total_mib"] - lo["mean_total_mib"]) / db
            if hi["mean_cpu_pct"] is not None and lo["mean_cpu_pct"] is not None:
                pair["cpu_pct_per_bot"] = (hi["mean_cpu_pct"] - lo["mean_cpu_pct"]) / db
        marginals.append(pair)

    return {
        "samples": len(ok),
        "median_bots": median_bots,
        "mean_rss_mib": statistics.mean(rss_mib) if rss_mib else None,
        "mean_swap_mib": statistics.mean(swap_mib) if swap_mib else None,
        "mean_total_mib": mean_total_mib,
        "mean_cpu_pct": mean_cpu,
        "weighted_diff_ms": weighted_diff_ms,
        "diff_blocks_total": w_cnt,
        "max_diff_ms": max(maxes) if maxes else None,
        "avg_mib_per_bot_incl_fixed": (mean_total_mib / median_bots) if (mean_total_mib is not None and median_bots) else None,
        "avg_cpu_pct_per_bot_incl_fixed": (mean_cpu / median_bots) if (mean_cpu is not None and median_bots) else None,
        "levels": levels,
        "marginals": marginals,
    }


def format_markdown(rows: list[dict[str, Any]], stats: dict[str, Any]) -> str:
    lines = [
        "| UTC | Bots | Humans | CPU % (1-core) | RSS (MiB) | Swap (MiB) | Total (MiB) | Diff mean (ms) | Diff max (ms) |",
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
    mib_pb = (
        f"{stats['avg_mib_per_bot_incl_fixed']:.2f} MiB/bot (average per bot, including fixed server cost; not marginal)"
        if stats["avg_mib_per_bot_incl_fixed"] is not None
        else "n/a"
    )
    cpu_s = f"{stats['mean_cpu_pct']:.1f}%" if stats["mean_cpu_pct"] is not None else "n/a"
    diff_s = (
        f"{stats['weighted_diff_ms']:.2f} ms (block-weighted over {stats['diff_blocks_total']} blocks, max {stats['max_diff_ms']:.0f} ms)"
        if stats["weighted_diff_ms"] is not None
        else "n/a"
    )
    lines.append(
        f"**Summary ({stats['samples']} samples, median {bots_s} bots):** "
        f"mean total `{stats['mean_total_mib']:.0f} MiB` (`{mib_pb}`), "
        f"update diff `{diff_s}`, mean interval CPU `{cpu_s}` (one-core %)."
    )
    valid = [m for m in stats["marginals"] if not m["refused"]]
    for m in stats["marginals"]:
        if m["refused"]:
            lines.append(
                f"**Marginal step (`{m['lo_bots']}` bots n={m['lo_n']} -> `{m['hi_bots']}` bots n={m['hi_n']}):** refused — "
                f"each level needs n >= {MIN_MARGINAL_SAMPLES} samples."
            )
            continue
        cpu_m = f", `{m['cpu_pct_per_bot']:+.2f}%/bot`" if m["cpu_pct_per_bot"] is not None else ""
        lines.append(
            f"**Marginal step (`{m['lo_bots']}` bots n={m['lo_n']} -> `{m['hi_bots']}` bots n={m['hi_n']}):** "
            f"`{m['mib_per_bot']:+.2f} MiB/bot`{cpu_m}"
        )
    if valid:
        lines.append(f"Caveat: {MARGINAL_CAVEAT}.")
    if not valid:
        lvl_desc = ", ".join(f"{lv['bots']} bots (n={lv['n']})" for lv in stats["levels"]) or "none"
        lines.append(
            f"**Marginal step:** refused — requires two adjacent bot-count levels with n >= {MIN_MARGINAL_SAMPLES} samples each "
            f"(observed: {lvl_desc})."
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
