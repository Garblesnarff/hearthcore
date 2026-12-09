"""Parse the native companion slow-path log lines that master already emits (no new native profiler).

Format source (master 5848056):
  CompanionBotMgr.cpp:2516   [SlowTickBot] {name} total={a}ms lease={b}ms combat={c}ms duty={d}ms quest={e}ms
                             optionally followed by PressureNote(): " psi_cpu=0.00 psi_memory=0.00 psi_io=0.00"
  CompanionDuty.cpp:1664     [SlowDuty] {name} craft={a}ms fish={b}ms gather={c}ms
  CompanionDuty.cpp (SlowEvalScope, this branch)  [SlowDutyEval] {name} total={a}ms pre={b}ms mid={c}ms post={d}ms
                             (whole duty evaluation; mid = the craft+fish+gather span of [SlowDuty])

Both lines are written ONLY when the measured span is >= 200 ms (see the `>= 200` guards). The data is therefore
CENSORED: it describes the slow tail, never the average cost of a bot tick. A share such as "duty = 83.9 % of
slow-tick time" means 83.9 % of the time inside the already slow ticks, not 83.9 % of server CPU.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional

SLOW_THRESHOLD_MS = 200   # both native guards are `>= 200`

_TS = re.compile(r"^\s*(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
_TICK = re.compile(
    r"\[SlowTickBot\]\s+(?P<name>\S+)\s+total=(?P<total>\d+)ms\s+lease=(?P<lease>\d+)ms\s+combat=(?P<combat>\d+)ms"
    r"\s+duty=(?P<duty>\d+)ms\s+quest=(?P<quest>\d+)ms(?P<psi>(?:\s+psi_\w+=[\d.]+)*)")
_DUTY = re.compile(r"\[SlowDuty\]\s+(?P<name>\S+)\s+craft=(?P<craft>\d+)ms\s+fish=(?P<fish>\d+)ms"
                   r"\s+gather=(?P<gather>\d+)ms")
_EVAL = re.compile(r"\[SlowDutyEval\]\s+(?P<name>\S+)\s+total=(?P<total>\d+)ms\s+pre=(?P<pre>\d+)ms\s+mid=(?P<mid>\d+)ms"
                   r"\s+post=(?P<post>\d+)ms")
_BREAKDOWN = re.compile(r"\[SlowDutyBreakdown\]\s+(?P<name>\S+)\s+(?P<rest>total=\d+ms.*)")
_STEP_MS = re.compile(r"(\w+)=(\d+)ms")
_ACTIVE = re.compile(r"\bactive=(\S+)")
_ANY_SLOW = re.compile(r"\[Slow[A-Za-z0-9_]+\]")
_PSI = re.compile(r"psi_(\w+)=([\d.]+)")

TICK_BRANCHES = ("lease", "combat", "duty", "quest")
DUTY_BRANCHES = ("craft", "fish", "gather")


@dataclass
class SlowTick:
    name: str
    total: int
    lease: int
    combat: int
    duty: int
    quest: int
    psi: Dict[str, float] = field(default_factory=dict)
    ts: Optional[str] = None


@dataclass
class SlowDuty:
    name: str
    craft: int
    fish: int
    gather: int
    ts: Optional[str] = None


@dataclass
class SlowDutyEval:
    name: str
    total: int
    pre: int
    mid: int
    post: int
    ts: Optional[str] = None


@dataclass
class SlowDutyBreakdown:
    name: str
    total: int
    eval_ms: int
    exec_ms: int
    steps: Dict[str, int] = field(default_factory=dict)
    active: str = "-"
    ts: Optional[str] = None


@dataclass
class SlowLog:
    ticks: List[SlowTick]
    duties: List[SlowDuty]
    rejected: int
    evals: List[SlowDutyEval] = field(default_factory=list)   # lines that contain a Slow tag but did not match the known format
    breakdowns: List[SlowDutyBreakdown] = field(default_factory=list)


def parse_slowlog(lines: Iterable[str]) -> SlowLog:
    ticks: List[SlowTick] = []
    duties: List[SlowDuty] = []
    evals: List[SlowDutyEval] = []
    breakdowns: List[SlowDutyBreakdown] = []
    rejected = 0
    for line in lines:
        if "[SlowTickBot]" in line:
            m = _TICK.search(line)
            if not m:
                rejected += 1
                continue
            ts = _TS.match(line)
            ticks.append(SlowTick(
                m["name"], int(m["total"]), int(m["lease"]), int(m["combat"]), int(m["duty"]), int(m["quest"]),
                {k: float(v) for k, v in _PSI.findall(m["psi"] or "")}, ts.group(1) if ts else None))
        elif "[SlowDutyBreakdown]" in line:
            m = _BREAKDOWN.search(line)
            if not m:
                rejected += 1
                continue
            kv = {k: int(v) for k, v in _STEP_MS.findall(m["rest"])}
            if "total" not in kv:
                rejected += 1
                continue
            ts = _TS.match(line)
            act = _ACTIVE.search(m["rest"])
            steps = {k: v for k, v in kv.items() if k not in ("total", "eval", "exec")}
            breakdowns.append(SlowDutyBreakdown(
                m["name"], kv["total"], kv.get("eval", 0), kv.get("exec", 0), steps,
                act.group(1) if act else "-", ts.group(1) if ts else None))
        elif "[SlowDutyEval]" in line:
            m = _EVAL.search(line)
            if not m:
                rejected += 1
                continue
            ts = _TS.match(line)
            evals.append(SlowDutyEval(m["name"], int(m["total"]), int(m["pre"]), int(m["mid"]), int(m["post"]),
                                      ts.group(1) if ts else None))
        elif "[SlowDuty]" in line:
            m = _DUTY.search(line)
            if not m:
                rejected += 1
                continue
            ts = _TS.match(line)
            duties.append(SlowDuty(m["name"], int(m["craft"]), int(m["fish"]), int(m["gather"]),
                                   ts.group(1) if ts else None))
        elif _ANY_SLOW.search(line):
            rejected += 1
    return SlowLog(ticks, duties, rejected, evals, breakdowns)


def _pct(xs: List[float], q: float) -> float:
    if not xs:
        return 0.0
    s = sorted(xs)
    k = (len(s) - 1) * q
    lo = int(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def summarize(log: SlowLog) -> Dict[str, object]:
    """Branch shares and tails of the slow lines. All numbers are about the CENSORED (>= 200 ms) sample."""
    out: Dict[str, object] = {
        "censored_at_ms": SLOW_THRESHOLD_MS,
        "slow_tick_lines": len(log.ticks), "slow_duty_lines": len(log.duties), "rejected_lines": log.rejected,
    }
    total = sum(t.total for t in log.ticks)
    out["slow_tick_total_ms"] = total
    out["tick_branch_ms"] = {b: sum(getattr(t, b) for t in log.ticks) for b in TICK_BRANCHES}
    out["tick_branch_share"] = {b: (out["tick_branch_ms"][b] / total if total else None) for b in TICK_BRANCHES}  # type: ignore[index]
    out["tick_total_ms_p50_p95_p99_max"] = [_pct([t.total for t in log.ticks], q) for q in (.5, .95, .99, 1.0)]
    dtot = sum(d.craft + d.fish + d.gather for d in log.duties)
    out["slow_duty_total_ms"] = dtot
    out["duty_branch_ms"] = {b: sum(getattr(d, b) for d in log.duties) for b in DUTY_BRANCHES}
    out["duty_branch_max_ms"] = {b: max((getattr(d, b) for d in log.duties), default=0) for b in DUTY_BRANCHES}
    out["duty_branch_share"] = {b: (out["duty_branch_ms"][b] / dtot if dtot else None) for b in DUTY_BRANCHES}  # type: ignore[index]
    etot = sum(e.total for e in log.evals)
    out["slow_duty_eval_lines"] = len(log.evals)
    out["eval_phase_ms"] = {b: sum(getattr(e, b) for e in log.evals) for b in ("pre", "mid", "post")}
    out["eval_phase_share"] = {b: (out["eval_phase_ms"][b] / etot if etot else None) for b in ("pre", "mid", "post")}  # type: ignore[index]
    btot = sum(b.total for b in log.breakdowns)
    bsteps: Dict[str, int] = {}
    bmax: Dict[str, int] = {}
    for b in log.breakdowns:
        for k, v in b.steps.items():
            bsteps[k] = bsteps.get(k, 0) + v
            if v > bmax.get(k, 0):
                bmax[k] = v
    out["slow_duty_breakdown_lines"] = len(log.breakdowns)
    out["slow_duty_breakdown_total_ms"] = btot
    out["breakdown_step_ms"] = bsteps
    out["breakdown_step_max_ms"] = bmax
    out["breakdown_step_share"] = {k: (v / btot if btot else None) for k, v in bsteps.items()}
    by_bot: Dict[str, int] = {}
    for t in log.ticks:
        by_bot[t.name] = by_bot.get(t.name, 0) + t.total
    out["top_bots_by_slow_ms"] = sorted(by_bot.items(), key=lambda kv: -kv[1])[:5]
    psi_mem = [t.psi.get("memory") for t in log.ticks if "memory" in t.psi]
    psi_cpu = [t.psi.get("cpu") for t in log.ticks if "cpu" in t.psi]
    out["psi_cpu_max"] = max(psi_cpu) if psi_cpu else None
    out["psi_memory_max"] = max(psi_mem) if psi_mem else None
    return out
