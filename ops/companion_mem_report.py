#!/usr/bin/env python3
"""Find companion containers that grow without bound, from the `companion_mem:` lines in Playerbots.log (stdlib only).

Usage: python3 ops/companion_mem_report.py <Playerbots.log> [--mem-csv runtime/mem_samples.csv]
           [--log-utc-offset-minutes N] [--since ISO] [--top N] [--json] [--csv-out FILE]

Input format (mod-playerbots-companions/src/Bot/CompanionMemStatsLogic.h, FormatMemStatsLine; logged every 10 minutes
by CompanionBotMgr::LogMemoryStats): `companion_mem: bots=<n> humans=<n> maps=<n> grids_loaded=<n> creatures=<n>
gameobjects=<n> <container>=<size> ...`. All values are unsigned integers. Container values are ELEMENT COUNTS, not bytes.
Time: Playerbots.log lines start with a naive local time `YYYY-MM-DD HH:MM:SS` (same parse as hearthcore.crucible.logchannel).
The memory CSV written by ops/mem_sample.sh uses UTC (`ts_utc`). Correlation needs --log-utc-offset-minutes.
Exit codes: 0 ok, 2 no `companion_mem:` line, unreadable input or bad arguments.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import importlib.util
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Iterable

_HERE = Path(__file__).resolve().parent
try:  # Reuse the project's Playerbots.log timestamp parsing when it is importable (no side effects).
    sys.path.insert(0, str(_HERE.parent))
    from hearthcore.crucible.logchannel import _LINE as _TS_LINE  # type: ignore
    from hearthcore.crucible.logchannel import log_time_to_utc  # type: ignore
except Exception:  # pragma: no cover - fallback with the same semantics
    _TS_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$")

    def log_time_to_utc(naive: dt.datetime, utc_offset_minutes: int) -> dt.datetime:
        return naive.replace(tzinfo=dt.timezone(dt.timedelta(minutes=utc_offset_minutes)))
finally:
    if sys.path and sys.path[0] == str(_HERE.parent):
        sys.path.pop(0)

WORLD_KEYS = ("bots", "humans", "maps", "grids_loaded", "grids_continent", "grids_instance", "creatures", "gameobjects")
INTERVAL_S = 600.0
GAP_S = INTERVAL_S * 2.5          # restart rule "gap": no line for more than 25 minutes
MIN_SAMPLES = 4
MONO_MIN = 0.9
MIN_ABS_GROWTH = 3
MIN_REL_GROWTH = 0.01
GAP_RULE = "gap (restart or log hole)"
MEM_MATCH_S = 600.0
MIN_CORR_POINTS = 6
_MARK = re.compile(r"\bcompanion_mem:\s*(.*)$")
_PAIR = re.compile(r"^([A-Za-z_][A-Za-z0-9_]*)=([0-9]+)$")

CAUTIONS = (
    "Correlation is not cause: two series that rise together over time correlate even when neither drives the other.",
    "Container SIZES are element counts, not bytes: a growing count of small records may explain little memory.",
)


# ---------------------------------------------------------------- pure functions

def parse_companion_mem_lines(lines: Iterable[str]) -> tuple[list[dict[str, Any]], int]:
    """Return (samples, malformed). A sample is {"time": naive datetime, "values": {key: int}}.
    A line that has the `companion_mem:` marker but no timestamp, a non key=uint token, a duplicate key or no `bots`
    key is malformed: it is skipped and counted."""
    samples: list[dict[str, Any]] = []
    malformed = 0
    for line in lines:
        text = line.rstrip("\r\n")
        if "companion_mem:" not in text:
            continue
        m = _TS_LINE.match(text)
        mark = _MARK.search(m[2]) if m else None
        if not m or not mark:
            malformed += 1
            continue
        try:
            when = dt.datetime.fromisoformat(m[1])
        except ValueError:
            malformed += 1
            continue
        values: dict[str, int] = {}
        ok = True
        for tok in mark[1].split():
            p = _PAIR.match(tok)
            if not p or p[1] in values:
                ok = False
                break
            values[p[1]] = int(p[2])
        if not ok or "bots" not in values:
            malformed += 1
            continue
        samples.append({"time": when, "values": values})
    return samples, malformed


def detect_restart(prev: dict[str, Any], cur: dict[str, Any]) -> str | None:
    """Name of the rule that says a restart happened between two consecutive samples, or None.
    Rules: `gap (restart or log hole)` (more than 25 minutes between lines; a gap alone does not prove a restart),
    `drop` (bots fell to a small value AND most containers fell to half or less), `container_drop` (at least 60% of the
    containers that were >= 20 (at least 3 such containers) fell to half or less, whatever `bots` does), `time_backwards` (the clock went back). The line has no counter, so there is no counter-reset rule."""
    delta = (cur["time"] - prev["time"]).total_seconds()
    if delta < 0:
        return "time_backwards"
    if delta > GAP_S:
        return GAP_RULE
    pb, cb = prev["values"].get("bots", 0), cur["values"].get("bots", 0)
    if pb >= 4 and cb <= max(2, pb // 4):
        cont = [k for k in prev["values"] if k not in WORLD_KEYS and prev["values"][k] > 0 and k in cur["values"]]
        if cont:
            dropped = sum(1 for k in cont if cur["values"][k] * 2 <= prev["values"][k])
            if dropped * 10 >= len(cont) * 6:
                return "drop"
    big = [k for k, v in prev["values"].items() if k not in WORLD_KEYS and v >= 20 and k in cur["values"]]
    if len(big) >= 3 and sum(1 for k in big if cur["values"][k] * 2 <= prev["values"][k]) * 10 >= len(big) * 6:
        return "container_drop"
    return None


def split_runs(samples: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Split time-ordered samples into runs. Each run: {"index", "detected_by", "samples"}. The first run has detected_by 'start'."""
    runs: list[dict[str, Any]] = []
    for s in samples:
        if runs:
            why = detect_restart(runs[-1]["samples"][-1], s)
            if why:
                runs.append({"index": len(runs) + 1, "detected_by": why, "samples": [s]})
                continue
            runs[-1]["samples"].append(s)
        else:
            runs.append({"index": 1, "detected_by": "start", "samples": [s]})
    return runs


def lsq_slope(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx


def monotonic_score(ys: list[float]) -> float:
    """Fraction of consecutive steps that are non-decreasing (1.0 when fewer than 2 values)."""
    if len(ys) < 2:
        return 1.0
    return sum(1 for a, b in zip(ys, ys[1:]) if b >= a) / (len(ys) - 1)


def has_reset(ys: list[float]) -> bool:
    """True when the series falls back: one step drops by more than 50% (previous >= 4), or it returns to within 10% of
    its minimum after having reached within 10% of its maximum."""
    for a, b in zip(ys, ys[1:]):
        if a >= 4 and b < a * 0.5:
            return True
    lo, hi = min(ys), max(ys)
    span = hi - lo
    if span <= 0:
        return False
    top = next(i for i, v in enumerate(ys) if v >= hi - 0.1 * span)
    return any(v <= lo + 0.1 * span for v in ys[top + 1:])


def classify(n: int, first: float, last: float, lo: float, hi: float, slope: float | None, mono: float,
             ys: list[float] | None = None) -> str:
    if n < MIN_SAMPLES:
        return "TOO_FEW"
    if hi == lo:
        return "FLAT"
    if slope is None or slope <= 0 or last <= first or mono < MONO_MIN:
        return "BOUNDED"
    if ys is not None:
        third = max(1, len(ys) // 3)
        if sum(ys[-third:]) / third <= sum(ys[:third]) / third:
            return "BOUNDED"
        if has_reset(ys):
            return "BOUNDED"
        if sum(1 for a, b in zip(ys, ys[1:]) if b > a) < 2:
            return "BOUNDED"
    if last - first < max(MIN_ABS_GROWTH, MIN_REL_GROWTH * last):
        return "BOUNDED"
    return "GROWING"


def key_stats(times_h: list[float], ys: list[float], mean_bots: float | None) -> dict[str, Any]:
    n = len(ys)
    slope = lsq_slope(times_h, ys)
    mono = monotonic_score(ys)
    first, last, lo, hi = ys[0], ys[-1], min(ys), max(ys)
    return {
        "n": n, "first": first, "last": last, "min": lo, "max": hi,
        "hours": times_h[-1] - times_h[0] if n else 0.0,
        "slope_per_hour": slope, "monotonic": mono,
        "growth": last - first,
        "growth_per_bot_per_hour": (slope / mean_bots) if (slope is not None and mean_bots) else None,
        "class": classify(n, first, last, lo, hi, slope, mono, ys),
    }


def analyse_run(run: dict[str, Any]) -> dict[str, Any]:
    ss = run["samples"]
    t0 = ss[0]["time"]
    hours = [(s["time"] - t0).total_seconds() / 3600.0 for s in ss]
    keys: list[str] = []
    for s in ss:
        for k in s["values"]:
            if k not in keys:
                keys.append(k)
    mean_bots = sum(s["values"].get("bots", 0) for s in ss) / len(ss)
    stats: dict[str, Any] = {}
    for k in keys:
        pts = [(h, s["values"][k]) for h, s in zip(hours, ss) if k in s["values"]]
        stats[k] = key_stats([p[0] for p in pts], [float(p[1]) for p in pts], mean_bots)
    return {
        "run": run["index"], "detected_by": run["detected_by"],
        "start": ss[0]["time"].isoformat(sep=" "), "end": ss[-1]["time"].isoformat(sep=" "),
        "samples": len(ss), "mean_bots": mean_bots, "keys": stats,
    }


def growing_containers(analysis: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """GROWING non-world keys, largest absolute growth first."""
    items = [(k, v) for k, v in analysis["keys"].items() if k not in WORLD_KEYS and v["class"] == "GROWING"]
    return sorted(items, key=lambda kv: (-abs(kv[1]["growth"]), kv[0]))


def pearson(xs: list[float], ys: list[float]) -> float | None:
    n = len(xs)
    if n < 2:
        return None
    mx, my = sum(xs) / n, sum(ys) / n
    sxx = sum((x - mx) ** 2 for x in xs)
    syy = sum((y - my) ** 2 for y in ys)
    if sxx == 0 or syy == 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / math.sqrt(sxx * syy)


def sample_epoch(sample: dict[str, Any], utc_offset_minutes: int) -> float:
    return log_time_to_utc(sample["time"], utc_offset_minutes).timestamp()


def align_with_mem(run: dict[str, Any], mem_rows: list[dict[str, Any]], utc_offset_minutes: int) -> list[tuple[dict[str, Any], float]]:
    """Pair each sample with the nearest memory row within 10 minutes. Returns [(sample, total_mib)]."""
    out: list[tuple[dict[str, Any], float]] = []
    if not mem_rows:
        return out
    for s in run["samples"]:
        t = sample_epoch(s, utc_offset_minutes)
        best = min(mem_rows, key=lambda r: abs(r["t"] - t))
        if abs(best["t"] - t) <= MEM_MATCH_S:
            out.append((s, best["total_mib"]))
    return out


def correlate_run(run: dict[str, Any], analysis: dict[str, Any], mem_rows: list[dict[str, Any]],
                  utc_offset_minutes: int) -> dict[str, Any]:
    pairs = align_with_mem(run, mem_rows, utc_offset_minutes)
    res: dict[str, Any] = {"aligned": len(pairs), "keys": {}}
    wanted = ["grids_loaded", "grids_continent", "grids_instance", "creatures", "gameobjects", "bots"] + [k for k, _ in growing_containers(analysis)[:5]]
    for k in wanted:
        if len(pairs) < MIN_CORR_POINTS:
            res["keys"][k] = {"r": None, "note": "n too small"}
            continue
        sel = [(p[1], float(p[0]["values"][k])) for p in pairs if k in p[0]["values"]]
        if len(sel) < MIN_CORR_POINTS:
            res["keys"][k] = {"r": None, "note": "n too small"}
            continue
        r = pearson([a for a, _ in sel], [b for _, b in sel])
        res["keys"][k] = {"r": r, "note": "" if r is not None else "no variation"}
    return res


def conclusions(analyses: list[dict[str, Any]], correlations: list[dict[str, Any] | None]) -> list[str]:
    lines: list[str] = []
    usable = [a for a in analyses if a["samples"] >= MIN_SAMPLES]
    if not usable:
        return [f"Not enough data: no run has {MIN_SAMPLES} samples yet. Wait for more 10-minute lines (about 40 minutes)."]
    for a, c in zip(analyses, correlations):
        tag = f"Run {a['run']}"
        if a["samples"] < MIN_SAMPLES:
            lines.append(f"{tag}: too few samples ({a['samples']}); no conclusion.")
            continue
        grow = growing_containers(a)
        if grow:
            names = ", ".join(f"{k} (+{int(v['growth'])})" for k, v in grow[:8])
            lines.append(f"{tag}: {len(grow)} container key(s) grow without a return: {names}.")
        else:
            lines.append(f"{tag}: no companion container grows.")
        wc = [k for k in ("grids_loaded", "grids_continent", "grids_instance", "creatures", "gameobjects") if a["keys"].get(k, {}).get("class") == "GROWING"]
        lines.append(f"{tag}: world counters that grow: {', '.join(wc) if wc else 'none'}.")
        if c is None:
            lines.append(f"{tag}: memory correlation not assessed (no --mem-csv).")
            continue
        rs = {k: c["keys"][k]["r"] for k in ("grids_loaded", "creatures") if k in c["keys"]}
        if c["aligned"] < MIN_CORR_POINTS:
            lines.append(f"{tag}: only {c['aligned']} aligned memory points; n too small to say if grids and creatures follow memory.")
        elif not rs or any(r is None for r in rs.values()):
            lines.append(f"{tag}: grids_loaded or creatures show no variation, so a correlation with memory cannot be judged.")
        elif all(r >= 0.8 for r in rs.values()):
            lines.append(f"{tag}: grids_loaded and creatures rise in step with memory (r >= 0.8). This is a lead, not proof.")
        else:
            lines.append(f"{tag}: grids_loaded and creatures do not clearly move in step with memory.")
    lines.append("Reminder: " + CAUTIONS[0] + " " + CAUTIONS[1])
    return lines


def tidy_rows(runs: list[dict[str, Any]]) -> list[tuple[str, int, str, int]]:
    out = []
    for r in runs:
        for s in r["samples"]:
            ts = s["time"].isoformat(sep=" ")
            for k, v in s["values"].items():
                out.append((ts, r["index"], k, v))
    return out


# ---------------------------------------------------------------- formatting

def utc_label(minutes: int) -> str:
    sign = "-" if minutes < 0 else "+"
    h, m = divmod(abs(minutes), 60)
    return f"UTC{sign}{h:02d}:{m:02d} ({minutes} min)"


def _fmt(x: float | None, nd: int = 2) -> str:
    if x is None:
        return "n/a"
    if abs(x - round(x)) < 1e-9:
        return str(int(round(x)))
    return f"{x:.{nd}f}"


def format_text(result: dict[str, Any], top: int) -> str:
    out: list[str] = []
    out.append(f"companion_mem lines: {result['lines_used']} used, {result['malformed']} malformed (skipped)")
    out.append(f"runs: {len(result['runs'])}")
    for a, c in zip(result["runs"], result["correlations"]):
        out.append("")
        out.append(f"== Run {a['run']}  {a['start']} .. {a['end']}  samples={a['samples']}  mean bots={_fmt(a['mean_bots'], 1)}")
        out.append(f"   start detected by: {a['detected_by']}")
        grow = growing_containers(a)
        out.append(f"-- top {top} GROWING container keys (by absolute growth; counts, not bytes)")
        if not grow:
            out.append("   none")
        else:
            out.append(f"   {'key':<28}{'first':>9}{'last':>9}{'growth':>9}{'per hour':>10}{'per bot/h':>11}{'mono':>6}")
            for k, v in grow[:top]:
                out.append(f"   {k:<28}{_fmt(v['first']):>9}{_fmt(v['last']):>9}{_fmt(v['growth']):>9}"
                           f"{_fmt(v['slope_per_hour']):>10}{_fmt(v['growth_per_bot_per_hour'], 3):>11}{v['monotonic']:>6.2f}")
        counts: dict[str, int] = {}
        for k, v in a["keys"].items():
            if k not in WORLD_KEYS:
                counts[v["class"]] = counts.get(v["class"], 0) + 1
        out.append("   container classes: " + ", ".join(f"{k}={counts[k]}" for k in sorted(counts)))
        out.append("-- world counters")
        out.append(f"   {'key':<14}{'first':>9}{'last':>9}{'min':>9}{'max':>9}{'hours':>7}{'slope/h':>10}{'mono':>6}  class")
        for k in WORLD_KEYS:
            v = a["keys"].get(k)
            if v:
                out.append(f"   {k:<14}{_fmt(v['first']):>9}{_fmt(v['last']):>9}{_fmt(v['min']):>9}{_fmt(v['max']):>9}"
                           f"{v['hours']:>7.2f}{_fmt(v['slope_per_hour']):>10}{v['monotonic']:>6.2f}  {v['class']}")
        if c is not None:
            out.append(f"-- correlation with worldserver total (RSS + swap, MiB); aligned points={c['aligned']}")
            for k, v in c["keys"].items():
                val = "n too small" if v["note"] == "n too small" else ("undefined (no variation)" if v["r"] is None else f"{v['r']:+.3f}")
                out.append(f"   {k:<28}{val}")
    if result.get("mem_note"):
        out.append("")
        out.append(result["mem_note"])
    out.append("")
    out.append("Cautions:")
    for c in CAUTIONS:
        out.append(f"  - {c}")
    out.append("")
    out.append("Conclusion:")
    for line in result["conclusion"]:
        out.append(f"  - {line}")
    return "\n".join(out)


# ---------------------------------------------------------------- I/O

def _load_mem_rows(path: str) -> list[dict[str, Any]]:
    spec = importlib.util.spec_from_file_location("_mem_report_for_companion", _HERE / "mem_report.py")
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    with open(path, newline="", encoding="utf-8") as fh:
        return mod.load_rows(fh)


def run_analysis(samples: list[dict[str, Any]], malformed: int, mem_rows: list[dict[str, Any]] | None,
                 utc_offset_minutes: int | None) -> dict[str, Any]:
    runs = split_runs(samples)
    analyses = [analyse_run(r) for r in runs]
    corrs: list[dict[str, Any] | None] = []
    for r, a in zip(runs, analyses):
        if mem_rows is not None and utc_offset_minutes is not None:
            corrs.append(correlate_run(r, a, mem_rows, utc_offset_minutes))
        else:
            corrs.append(None)
    return {
        "lines_used": len(samples), "malformed": malformed, "runs": analyses, "correlations": corrs,
        "cautions": list(CAUTIONS), "conclusion": conclusions(analyses, corrs),
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Report which companion containers grow, from Playerbots.log companion_mem lines.")
    ap.add_argument("log", help="path to Playerbots.log")
    ap.add_argument("--mem-csv", help="CSV written by ops/mem_sample.sh (UTC)")
    ap.add_argument("--log-utc-offset-minutes", type=int, help="offset of the Playerbots.log clock from UTC, in minutes (needed with --mem-csv)")
    ap.add_argument("--since", help="ISO time on the log clock; older lines are ignored")
    ap.add_argument("--top", type=int, default=15)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--csv-out")
    args = ap.parse_args(argv)

    if args.mem_csv and args.log_utc_offset_minutes is None:
        print("refusing to correlate: Playerbots.log lines carry a local time without a zone, but the memory CSV is UTC. "
              "Pass --log-utc-offset-minutes (for example -360 for UTC-6) with --mem-csv.", file=sys.stderr)
        return 2
    since = None
    if args.since:
        try:
            since = dt.datetime.fromisoformat(args.since)
        except ValueError:
            print(f"bad --since value: {args.since}", file=sys.stderr)
            return 2
        if since.tzinfo is not None:
            if args.log_utc_offset_minutes is None:
                print("--since has a time zone: pass --log-utc-offset-minutes so it can be put on the log clock.", file=sys.stderr)
                return 2
            since = since.astimezone(dt.timezone(dt.timedelta(minutes=args.log_utc_offset_minutes))).replace(tzinfo=None)
    try:
        with open(args.log, encoding="utf-8", errors="replace") as fh:
            samples, malformed = parse_companion_mem_lines(fh)
    except OSError as exc:
        print(f"cannot read {args.log}: {exc}", file=sys.stderr)
        return 2
    if since is not None:
        samples = [s for s in samples if s["time"] >= since]
    if not samples:
        print(f"no companion_mem: line found in {args.log} ({malformed} malformed). "
              "The line is written every 10 minutes by a build that includes PR #316.", file=sys.stderr)
        return 2
    samples.sort(key=lambda s: s["time"])
    mem_rows = None
    if args.mem_csv:
        try:
            mem_rows = _load_mem_rows(args.mem_csv)
        except OSError as exc:
            print(f"cannot read {args.mem_csv}: {exc}", file=sys.stderr)
            return 2
    result = run_analysis(samples, malformed, mem_rows, args.log_utc_offset_minutes)
    if mem_rows is not None:
        result["mem_note"] = (f"Time zone assumption: Playerbots.log time is {utc_label(args.log_utc_offset_minutes)} "
                              "(as given); the memory CSV is UTC. Nearest memory sample within 10 minutes.")
    if args.csv_out:
        with open(args.csv_out, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["timestamp", "run", "key", "value"])
            w.writerows(tidy_rows(split_runs(samples)))
    print(json.dumps(result, indent=2) if args.json else format_text(result, args.top))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
