"""Repeatable baseline of slow companion ticks, from the server's Playerbots.log (read-only, Issue #49).

The server logs a line only when something is slow, each tag above its own threshold. So this describes slow events:
it is not a tick-time distribution, and a quiet hour means "nothing crossed a threshold".
"""
from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable

TAGS = ("SlowTickBot", "SlowDoNext", "SlowBot", "SlowDuty", "SlowDutyBreakdown")
PHASES = ("lease", "combat", "duty", "quest")
START_MARK = "duty spawns:"          # logged once per server start
AFTER_START_SEC, BEFORE_START_SEC = 600, 120
CLUSTER_SEC = 2
LONG_MS = 1000

_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$")
_TAG = re.compile(r"\[(Slow\w+)\] (\S+)")
_TOTAL = re.compile(r"(?:total=|took )(\d+)ms")
_PHASE = re.compile(r"\b(lease|combat|duty|quest|craft|fish|gather)=(\d+)ms")
_PRESSURE = re.compile(r"\bpsi_(cpu|memory|io)=([\d.]+)")
_STEP = re.compile(r"\b(\w+)=(\d+)ms")
_ACTIVE = re.compile(r"\bactive=(\S+)")
_BREAKDOWN_GROUPS = {"total", "eval", "exec"}   # [SlowDutyBreakdown] fields that are sums, not steps


def parse(lines: Iterable[str]) -> tuple[list[dict[str, Any]], list[dt.datetime]]:
    """(slow events, server start times)."""
    events: list[dict[str, Any]] = []
    starts: list[dt.datetime] = []
    for line in lines:
        match = _LINE.match(line)
        if not match:
            continue
        rest = match[2]
        if START_MARK in rest:
            starts.append(dt.datetime.fromisoformat(match[1]))
            continue
        tag = _TAG.search(rest)
        if not tag or tag[1] not in TAGS:
            continue
        phases = {name: int(ms) for name, ms in _PHASE.findall(rest)}
        total = _TOTAL.search(rest)
        steps: dict[str, int] = {}
        active = ""
        if tag[1] == "SlowDutyBreakdown":
            # "<bot> total=.. eval=.. exec=.. <step>=..ms ... other=..ms active=<duty>": steps keep their own names.
            phases = {}
            steps = {name: int(ms) for name, ms in _STEP.findall(rest) if name not in _BREAKDOWN_GROUPS}
            found = _ACTIVE.search(rest)
            active = found[1] if found else ""
        if tag[1] == "SlowDuty":
            ms = sum(phases.values())
        elif total:
            ms = int(total[1])
        else:
            continue
        events.append({"time": dt.datetime.fromisoformat(match[1]), "tag": tag[1], "bot": tag[2], "ms": ms,
                       "phases": phases, "pressure": {k: float(v) for k, v in _PRESSURE.findall(rest)},
                       "steps": steps, "active": active})
    return events, starts


MEM_TAG = "[MemCoverage]"
_MEM_FIELD = re.compile(r"\b(\w+)=(\d+)")


def parse_mem_coverage(lines: Iterable[str]) -> list[dict[str, Any]]:
    """[MemCoverage] lines (periodic, not slow events): loaded grids and created cells per continent, online, instances."""
    rows: list[dict[str, Any]] = []
    for line in lines:
        match = _LINE.match(line)
        if not match or MEM_TAG not in match[2]:
            continue
        fields = {name: int(value) for name, value in _MEM_FIELD.findall(match[2])}
        rows.append({"time": dt.datetime.fromisoformat(match[1]), **fields})
    return rows


def near_start(when: dt.datetime, starts: list[dt.datetime]) -> bool:
    return any(-BEFORE_START_SEC <= (when - start).total_seconds() < AFTER_START_SEC for start in starts)


def percentile(values: list[int], share: float) -> int:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(len(ordered) * share))] if ordered else 0


def summarize(events: list[dict[str, Any]]) -> dict[str, Any]:
    by_tag: dict[str, list[int]] = defaultdict(list)
    for event in events:
        by_tag[event["tag"]].append(event["ms"])
    tags = {tag: {"events": len(v), "median": percentile(v, 0.5), "p95": percentile(v, 0.95), "max": max(v),
                  "long": sum(ms >= LONG_MS for ms in v)} for tag, v in by_tag.items()}
    ticks = [e for e in events if e["tag"] == "SlowTickBot"]
    spent = sum(e["ms"] for e in ticks) or 1
    phases = {}
    for name in PHASES:
        values = [e["phases"].get(name, 0) for e in ticks]
        phases[name] = {"share": round(100.0 * sum(values) / spent, 1), "max": max(values, default=0),
                        "largest_in": sum(1 for e in ticks if e["phases"] and e["phases"].get(name, 0)
                                          == max(e["phases"].values()) > 0)}
    clusters: list[list[dict[str, Any]]] = []
    for event in sorted(ticks, key=lambda e: e["time"]):
        if clusters and (event["time"] - clusters[-1][-1]["time"]).total_seconds() <= CLUSTER_SEC:
            clusters[-1].append(event)
        else:
            clusters.append([event])
    long_ticks = [e for e in ticks if e["ms"] >= LONG_MS]
    shared = sum(1 for c in clusters if len({e["bot"] for e in c}) > 1 for e in c if e["ms"] >= LONG_MS)
    pressured = [e for e in long_ticks if e["pressure"]]
    pressure = {key: round(sum(e["pressure"].get(key, 0.0) for e in pressured) / len(pressured), 1)
                for key in ("cpu", "memory", "io")} if pressured else {}
    return {"tags": tags, "phases": phases, "long_ticks": len(long_ticks), "long_ticks_shared": shared,
            "top_bots": Counter(e["bot"] for e in long_ticks).most_common(5),
            "pressure_samples": len(pressured), "pressure": pressure, "duty_steps": duty_steps(events)}


def duty_steps(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Share of [SlowDutyBreakdown] time per step ('other' is the unnamed remainder). Empty when no such lines."""
    breakdowns = [e for e in events if e["tag"] == "SlowDutyBreakdown"]
    if not breakdowns:
        return {}
    spent = sum(e["ms"] for e in breakdowns) or 1
    sums: Counter[str] = Counter()
    lines: Counter[str] = Counter()
    for event in breakdowns:
        for name, ms in event["steps"].items():
            sums[name] += ms
            if ms > 0:
                lines[name] += 1
    return {"lines": len(breakdowns), "spent_ms": spent,
            "steps": {name: {"sum_ms": ms, "share": round(100.0 * ms / spent, 1), "lines": lines[name]}
                      for name, ms in sums.most_common()},
            "active": Counter(e["active"] for e in breakdowns).most_common(5)}


def render(events: list[dict[str, Any]], starts: list[dt.datetime], windows: list[tuple[str, str, str]] = ()) -> str:
    """Markdown report. windows: (label, 'YYYY-MM-DD HH:MM', 'YYYY-MM-DD HH:MM') to compare side by side."""
    steady = [e for e in events if not near_start(e["time"], starts)]
    lines = ["# Slow companion ticks", ""]
    if not events:
        return "\n".join(lines + ["No slow events in the log."])
    lines.append(f"{events[0]['time']} to {events[-1]['time']}; {len(starts)} server starts. 'Steady' leaves out "
                 f"{AFTER_START_SEC // 60} minutes after and {BEFORE_START_SEC // 60} before each start.")
    summary = summarize(steady)
    lines += ["", "| Tag (steady) | events | median ms | p95 ms | max ms | >= 1 s |", "|---|---|---|---|---|---|"]
    for tag in TAGS:
        if tag in summary["tags"]:
            row = summary["tags"][tag]
            lines.append(f"| {tag} | {row['events']} | {row['median']} | {row['p95']} | {row['max']} | {row['long']} |")
    lines += ["", "| SlowTickBot phase | share of slow time | largest in | max ms |", "|---|---|---|---|"]
    for name, row in summary["phases"].items():
        lines.append(f"| {name} | {row['share']}% | {row['largest_in']} | {row['max']} |")
    lines += ["", f"{summary['long_ticks_shared']} of {summary['long_ticks']} ticks of 1 s or more happened within "
                  f"{CLUSTER_SEC} s of a slow tick on another companion."]
    if summary["top_bots"]:
        lines.append("Most 1 s+ ticks: " + ", ".join(f"{bot} {n}" for bot, n in summary["top_bots"]) + ".")
    if summary["duty_steps"]:
        duty = summary["duty_steps"]
        lines += ["", f"| SlowDutyBreakdown step | share of {duty['spent_ms']} ms duty time | lines with it |",
                  "|---|---|---|"]
        for name, row in duty["steps"].items():
            lines.append(f"| {name} | {row['share']}% | {row['lines']} |")
        lines.append("Active duty on those lines: " + ", ".join(f"{name} {n}" for name, n in duty["active"]) + ".")
    if summary["pressure"]:
        p = summary["pressure"]
        lines.append(f"Mean Linux pressure (some avg10) during {summary['pressure_samples']} of them: CPU {p['cpu']}%, "
                     f"memory {p['memory']}%, IO {p['io']}%.")
    if windows:
        lines += ["", "| Window | from | to | slow events | per minute | >= 1 s | max ms | starts inside |",
                  "|---|---|---|---|---|---|---|---|"]
        for label, begin, end in windows:
            a, b = dt.datetime.fromisoformat(begin), dt.datetime.fromisoformat(end)
            inside = [e["ms"] for e in events if a <= e["time"] < b]
            minutes = max((b - a).total_seconds() / 60.0, 1.0)
            lines.append(f"| {label} | {begin} | {end} | {len(inside)} | {len(inside) / minutes:.2f} | "
                         f"{sum(ms >= LONG_MS for ms in inside)} | {max(inside, default=0)} | "
                         f"{sum(a <= s < b for s in starts)} |")
    return "\n".join(lines) + "\n"


def stall_report(log: Path, since: str = "", windows: list[str] = ()) -> str:
    """Report for a log file. since: ISO date or datetime. windows: 'label,begin,end' strings."""
    if not log.is_file():
        raise FileNotFoundError(f"No log at {log}")
    parsed = []
    for text in windows:
        parts = [p.strip() for p in text.split(",")]
        if len(parts) != 3:
            raise ValueError(f"--window wants 'label,begin,end', got {text!r}")
        parsed.append((parts[0], parts[1], parts[2]))
    with log.open(encoding="utf-8", errors="replace") as handle:
        lines = handle.readlines()
    events, starts = parse(lines)
    mem_rows = parse_mem_coverage(lines)
    if since:
        floor = dt.datetime.fromisoformat(since)
        events = [e for e in events if e["time"] >= floor]
        starts = [s for s in starts if s >= floor]
        mem_rows = [r for r in mem_rows if r["time"] >= floor]
    text = render(events, starts, parsed)
    if mem_rows:
        text += mem_coverage_table(mem_rows)
    return text


def mem_coverage_table(rows: list[dict[str, Any]]) -> str:
    """Markdown table of [MemCoverage] lines: grids per continent (cells in brackets), online and instance counts."""
    lines = ["", "| Time | online | instances | Kalimdor grids (cells) | Eastern Kingdoms grids (cells) | "
                  "Outland grids (cells) | Northrend grids (cells) |", "|---|---|---|---|---|---|---|"]
    for row in rows:
        continents = [f"{row.get(f'm{m}_grids', 0)} ({row.get(f'm{m}_cells', 0)})" for m in (1, 0, 530, 571)]
        lines.append(f"| {row['time']} | {row.get('online', 0)} | {row.get('instances', 0)} | " + " | ".join(continents) + " |")
    return "\n".join(lines) + "\n"
