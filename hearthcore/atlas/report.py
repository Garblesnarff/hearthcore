"""Markdown reports from parsed perf summaries and scaling steps."""
from __future__ import annotations

from typing import List

from .perf_parse import PerfSummary
from .steps import StepResult, marginal

ACT = ("combat", "dungeon_raid", "hostile_explore", "questing", "safe_travel", "gathering", "crafting", "fishing",
       "resting", "idle")


def _us(ns: float) -> str:
    return f"{ns / 1000.0:,.1f}"


def perf_report(s: PerfSummary) -> str:
    lines = ["# Atlas native perf report", "",
             f"Evidence level: NATIVE-MEASUREMENT only if these lines came from a worldserver; synthetic input "
             f"is a tool test. Intervals: {s.intervals}, covered wall time: {s.wall_s:,.0f} s, "
             f"rejected lines: {len(s.rejected)}.", ""]
    if s.rejected:
        lines += ["Rejected lines (first 5):"] + [f"- {r}" for r in s.rejected[:5]] + [""]
    if not s.cats:
        return "\n".join(lines + ["No category data."])
    total = sum(h.sum for h in s.cats.values()) or 1
    lines += ["| category | calls | total ms | share of timed* | mean us | p50 us | p95 us | p99 us | max us |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|"]
    for name, h in sorted(s.cats.items(), key=lambda kv: -kv[1].sum):
        lines.append(f"| {name} | {h.count:,} | {h.sum / 1e6:,.1f} | {100.0 * h.sum / total:.1f}% | "
                     f"{_us(h.mean)} | {_us(h.percentile(.5))} | {_us(h.percentile(.95))} | "
                     f"{_us(h.percentile(.99))} | {_us(h.max)} |")
    lines += ["", "\\* Categories nest (for example `action_exec` inside `ai_update`), so shares do not add to the "
              "process total. Percentiles are bucket upper edges, within +25% of the true value.", ""]
    shadow = []
    for i, a in enumerate(ACT):
        tot = s.counters.get(f"shadow_total_{a}", 0)
        if tot:
            skip = s.counters.get(f"shadow_skip_{a}", 0)
            wake = s.counters.get(f"shadow_wake_{a}", 0)
            shadow.append(f"| {a} | {tot:,} | {skip:,} | {100.0 * skip / tot:.1f}% | {wake:,} |")
    if shadow:
        lines += ["## Adaptive scheduler SHADOW counters", "",
                  "Upper bound on evaluations the policy would skip. Nothing was skipped in the game.", "",
                  "| activity | evaluations | would skip | skip % | forced by wake |", "|---|---:|---:|---:|---:|"]
        lines += shadow + [""]
    return "\n".join(lines)


def steps_report(steps: List[StepResult]) -> str:
    lines = ["# Atlas scaling steps", "",
             "Research measurements on one host and one workload. Not a capacity promise.", "",
             "| step | bots | window s | CPU cores | core-s per bot-hour | RSS MB | swap-out pages | tick p50 / p95 / p99 ms | gameplay ok | valid |",
             "|---|---:|---:|---:|---:|---:|---:|---|---|---|"]
    for st in sorted(steps, key=lambda s: s.bots):
        t = "n/a" if st.tick_p50_ms is None else f"{st.tick_p50_ms:.0f} / {st.tick_p95_ms:.0f} / {st.tick_p99_ms:.0f}"
        lines.append(f"| {st.label} | {st.bots} | {st.wall_s:,.0f} | {st.cpu_cores:.2f} | "
                     f"{st.cpu_core_seconds_per_bot_hour:,.1f} | {st.rss_mb_median:,.0f} | {st.swapout_pages} | {t} | "
                     f"{st.gameplay_ok} | {'yes' if st.valid else 'NO'} |")
    bad = [s for s in steps if not s.valid]
    if bad:
        lines += ["", "## Invalid steps", ""] + [f"- {s.label}: " + "; ".join(s.reasons) for s in bad]
    m = marginal(steps)
    if m:
        lines += ["", "## Marginal cost per additional bot", "", "| from | to | CPU cores per bot | RSS MB per bot | valid |",
                  "|---:|---:|---:|---:|---|"]
        for r in m:
            lines.append(f"| {r['from_bots']} | {r['to_bots']} | {r['marginal_cpu_cores_per_bot']:.4f} | "
                         f"{r['marginal_rss_mb_per_bot']:.2f} | {'yes' if r['valid'] else 'NO'} |")
    return "\n".join(lines) + "\n"
