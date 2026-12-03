"""Parse the evidence channels that ALREADY exist on master: Playerbots.log, Server.log and live_positions samples.

Nothing here needs a native hook. Every pattern comes from a ``LOG_INFO`` / ``LOG_WARN`` line in
``mod-playerbots-companions`` (or the core "Update time diff" line that ``azeroth-watch`` also reads).
A line that does not match is ignored; a missing channel yields empty lists, never zeros.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any, Iterable

from .. import stall_report

_LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$")
_KV = re.compile(r"(\w+)=([^\s,]+)")
_DIFF = re.compile(r"Update time diff:\s*(\d+)")

# (kind, regex). Order matters only for readability; the first match wins.
_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("lease_end", re.compile(r"Companion (\w+): lease end (.*)")),
    ("lease_refused", re.compile(r"Companion (\w+): lease refused (.*)")),
    ("lease_stall", re.compile(r"Companion (\w+): lease stall (.*)")),
    ("lease_interrupt", re.compile(r"Companion (\w+): lease interrupt (.*)")),
    ("lfg_accepted", re.compile(r"\[CompanionCoop\] (\w+) accepted native LFG proposal (\d+) for opp #(\d+) \(lfgId=(\d+)\)")),
    ("lfg_declined", re.compile(r"\[CompanionCoop\] (\w+) (?:deferred )?LFG proposal (\d+) declined \((.*)\)")),
    ("lfg_blocked", re.compile(r"\[CompanionCoop\] (\w+) LFG queue join blocked \((.*)\)")),
    ("boss_kill", re.compile(r"\[CompanionCoop\] Group (\d+) defeated final boss (.+?) \(entry (\d+)\) on map (\d+)")),
    ("opp_final", re.compile(r"\[CompanionCoop\] Opportunity #(\d+) finalized as '([^']*)' \((.*)\)")),
    ("wipe", re.compile(r"\[Companion\] wipe in instance (\d+) \(last death: (.*)\)")),
    ("chain_pull", re.compile(r"\[Companion\] (\w+) chain pull (.*?) \(engaged (\d+), owner mana (-?\d+)%\)")),
    ("tether_wait", re.compile(r"\[Companion\] (\w+) healer tether(?: wait)?: (.*)")),
    ("killorder", re.compile(r"\[Companion\] (\w+) killorder (.*)")),
    ("lead_change", re.compile(r"\[Companion\] (\w+) lead: (\S+) -> (\S+) (.*)")),
    ("combat_stuck", re.compile(r"Companion (\w+): combat stuck unstuck (\d+) times")),
)

CHANNEL_PATTERN_KINDS = tuple(k for k, _ in _PATTERNS)


def parse_playerbots_log(lines: Iterable[str]) -> list[dict[str, Any]]:
    """One dict per recognised line: ``{time, kind, bot, fields, text}``. ``time`` is a datetime."""
    out: list[dict[str, Any]] = []
    for line in lines:
        m = _LINE.match(line.rstrip("\n"))
        if not m:
            continue
        rest = m[2]
        for kind, rx in _PATTERNS:
            hit = rx.search(rest)
            if not hit:
                continue
            fields = {k: v for k, v in _KV.findall(rest)}
            bot = hit.group(1) if hit.lastindex and kind not in {"boss_kill", "opp_final", "wipe"} else None
            if kind == "boss_kill":
                fields.update(group=hit.group(1), boss=hit.group(2), entry=hit.group(3), map=hit.group(4))
            elif kind == "wipe":
                fields.update(instance=hit.group(1), last_death=hit.group(2))
            elif kind == "opp_final":
                fields.update(opportunity=hit.group(1), state=hit.group(2))
            elif kind == "lfg_accepted":
                fields.update(proposal=hit.group(2), opportunity=hit.group(3), lfg_id=hit.group(4))
            elif kind == "chain_pull":
                fields.update(engaged=hit.group(3), owner_mana_pct=hit.group(4))
            out.append({"time": dt.datetime.fromisoformat(m[1]), "kind": kind, "bot": bot,
                        "fields": fields, "text": rest})
            break
    return out


def parse_slow_ticks(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Reuse ``hearthcore.stall_report.parse``: slow-tick events (tag, bot, ms, phases)."""
    events, _ = stall_report.parse(lines)
    return events


def parse_tick_diffs(lines: Iterable[str]) -> list[int]:
    """Server.log ``Update time diff: N`` samples in ms."""
    return [int(m[1]) for m in (_DIFF.search(x) for x in lines) if m]


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return float(s[min(len(s) - 1, int(share * len(s)))])


def parse_live_positions(path: Path) -> list[dict[str, Any]]:
    """A JSONL file where each line is one ``live_positions.json`` snapshot, optionally with a ``ts`` (epoch s)."""
    if not path.is_file():
        return []
    snaps = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("units"), list):
            snaps.append(obj)
    return snaps


def read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8", errors="replace").splitlines() if path.is_file() else []
