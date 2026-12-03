"""Per-run metrics and scaling steps (50 -> 100 -> 200 bots).

One RunMetrics = ONE measured window on ONE host with ONE workload. Never a capacity promise. A run is
`valid=False` (with reasons) whenever its data cannot support a scaling or A/B claim.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional

from . import quality as Q
from .hostsample import HostSummary, parse_host_csv
from .presence import PresenceSummary, check_declared, parse_presence_csv
from .slowlog import SlowLog, parse_slowlog
from .stats import percentile
from .ticklog import TickSample, parse_ticklog

MIN_WALL_S = 600.0        # window after warm-up; shorter is not steady state
MIN_TICK_SAMPLES = 3
TICK_P99_BUDGET_MS = 600  # core guidance: a diff above 600 ms is bad (worldserver.conf.dist)


@dataclass
class RunMetrics:
    arm: str
    bots: int
    repeat: int
    wall_s: float
    cpu_core_s_per_bot_hour: float
    cpu_cores: float
    rss_mb_median: float
    rss_mb_max: float
    mem_avail_mb_min: float
    swapout_pages: int
    psi_cpu_max: Optional[float]
    psi_mem_max: Optional[float]
    tick_p50_ms: Optional[float]
    tick_p95_ms: Optional[float]
    tick_p99_ms: Optional[float]
    tick_max_ms: Optional[float]
    tick_samples: int
    slow_ticks_per_bot_hour: Optional[float]
    slow_duty_ms_per_bot_hour: Optional[Dict[str, float]]
    quality: Optional[Dict[str, float]]
    aborted: bool
    valid: bool
    reasons: List[str] = field(default_factory=list)
    # --- identity and provenance (adversarial review of #215); all optional for the exploratory path ---
    bot_hours_basis: str = "nominal"          # "measured" only when a presence capture was parsed
    bot_hours: Optional[float] = None
    cpu_core_s_per_active_bot_hour: Optional[float] = None
    workload_id: Optional[str] = None
    build_revision: Optional[str] = None
    config_sha256: Optional[str] = None
    capture_sha256: Optional[str] = None
    window_meta_ok: Optional[bool] = None     # None = no window metadata was supplied

    def metric(self, name: str) -> Optional[float]:
        v = getattr(self, name, None)
        if v is None and self.quality:
            v = self.quality.get(name)
        return None if isinstance(v, dict) else v


_RATE_KEYS = ("quests_per_bot_hour", "level_ups_per_bot_hour", "crafts_per_bot_hour", "skill_ups_per_bot_hour",
              "work_order_events_per_bot_hour", "boss_kills_per_bot_hour", "deaths_per_bot_hour")


def analyse_run(arm: str, bots: int, repeat: int, host: HostSummary, ticks: List[TickSample],
                slow: Optional[SlowLog], quality: Optional[Dict[str, float]], aborted: bool = False, *,
                presence: Optional[PresenceSummary] = None, workload_id: Optional[str] = None,
                build_revision: Optional[str] = None, config_sha256: Optional[str] = None,
                capture_sha256: Optional[str] = None, extra_reasons: Optional[List[str]] = None,
                window_meta_ok: Optional[bool] = None, allow_zero_events: bool = False) -> RunMetrics:
    if bots <= 0:
        raise ValueError("bots must be > 0")
    reasons: List[str] = list(extra_reasons or [])
    if aborted:
        reasons.append("run was aborted by the operator or the abort guard")
    if host.wall_s < MIN_WALL_S:
        reasons.append(f"window {host.wall_s:.0f}s < {MIN_WALL_S:.0f}s")
    if host.swapout_pages > 0:
        reasons.append(f"swap-out {host.swapout_pages} pages during window")
    if len(ticks) < MIN_TICK_SAMPLES:
        reasons.append(f"only {len(ticks)} tick samples (set MinRecordUpdateTimeDiff=0)")
    if quality is None:
        reasons.append("gameplay quality counters missing: cost is not comparable")
    elif not allow_zero_events and all(float(quality.get(k, 0.0)) == 0.0 for k in _RATE_KEYS):
        reasons.append("zero gameplay events in the window: the workload was inert or the event channel is dead; "
                       "an idle bot is not an efficient bot")
    bot_hours = bots * host.wall_s / 3600.0
    basis = "nominal"
    active_cost = None
    if presence is not None:
        basis = "measured"
        bot_hours = presence.bot_hours
        why = check_declared(presence, bots)
        if why:
            reasons.append(why)
        if abs(presence.wall_s - host.wall_s) > 0.10 * host.wall_s:
            reasons.append(f"presence window {presence.wall_s:.0f}s differs from host window {host.wall_s:.0f}s")
        if presence.active_bot_hours > 0:
            active_cost = host.cpu_s / presence.active_bot_hours
    slow_rate = None
    duty_ms = None
    if slow is not None:
        slow_rate = len(slow.ticks) / bot_hours
        duty_ms = {b: sum(getattr(d, b) for d in slow.duties) / bot_hours for b in ("craft", "fish", "gather")}
    t50 = percentile([t.p50_ms for t in ticks], .5) if ticks else None
    t95 = percentile([t.p95_ms for t in ticks], .5) if ticks else None
    t99 = float(max(t.p99_ms for t in ticks)) if ticks else None     # tail: the worst reported p99
    tmax = float(max(t.max_ms for t in ticks)) if ticks else None
    if t99 is not None and t99 > TICK_P99_BUDGET_MS:
        reasons.append(f"tick p99 {t99:.0f} ms exceeds {TICK_P99_BUDGET_MS} ms")
    return RunMetrics(
        arm=arm, bots=bots, repeat=repeat, wall_s=host.wall_s,
        cpu_core_s_per_bot_hour=host.cpu_s / bot_hours, cpu_cores=host.cpu_cores_mean,
        rss_mb_median=host.rss_kb_median / 1024.0, rss_mb_max=host.rss_kb_max / 1024.0,
        mem_avail_mb_min=host.mem_avail_kb_min / 1024.0, swapout_pages=host.swapout_pages,
        psi_cpu_max=host.psi_cpu_max, psi_mem_max=host.psi_mem_max, tick_p50_ms=t50, tick_p95_ms=t95,
        tick_p99_ms=t99, tick_max_ms=tmax, tick_samples=len(ticks), slow_ticks_per_bot_hour=slow_rate,
        slow_duty_ms_per_bot_hour=duty_ms, quality=quality, aborted=aborted, valid=not reasons, reasons=reasons)


def marginal(runs: List[RunMetrics]) -> List[Dict[str, object]]:
    """Marginal CPU cores and RSS per additional bot between consecutive bot counts (arm-matched, valid only)."""
    out: List[Dict[str, object]] = []
    ordered = sorted(runs, key=lambda r: r.bots)
    for a, b in zip(ordered, ordered[1:]):
        if a.bots == b.bots or a.arm != b.arm:
            continue
        d = b.bots - a.bots
        ok = a.valid and b.valid
        out.append({"arm": a.arm, "from_bots": a.bots, "to_bots": b.bots,
                    "marginal_cpu_cores_per_bot": (b.cpu_cores - a.cpu_cores) / d,
                    "marginal_rss_mb_per_bot": (b.rss_mb_median - a.rss_mb_median) / d, "valid": ok,
                    "note": "" if ok else "a step is invalid: do not quote this marginal cost"})
    return out


def _sha(*blobs: bytes) -> str:
    h = hashlib.sha256()
    for b in blobs:
        h.update(hashlib.sha256(b).digest())
    return h.hexdigest()


def _read_bytes(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()


def _meta_reasons(meta_path: str) -> List[str]:
    """Reasons a window is not usable, read from <label>.meta.json written by run-window.sh."""
    try:
        with open(meta_path, "r", encoding="utf-8") as fh:
            m = json.load(fh)
    except (OSError, ValueError) as exc:
        return [f"window metadata unreadable: {exc}"]
    out: List[str] = []
    if m.get("schema") != "atlas-window/2":
        out.append(f"window metadata schema {m.get('schema')!r} is not atlas-window/2")
    if m.get("aborted") is not False:
        out.append("window metadata says the window was aborted")
    if m.get("valid") is not True:
        out.append("window metadata says the window is not valid: " + "; ".join(map(str, m.get("errors") or ["unknown"])))
    for k in ("log_truncated", "pid_changed", "sampler_failed"):
        if m.get(k):
            out.append(f"window metadata: {k}")
    return out


def load_experiment_full(path: str):
    """Returns (runs, plan_dict_or_None, declared_plan_sha256_or_None).

    experiment.json: {"plan": {...}, "plan_sha256": "...", "runs":[{"arm","bots","repeat","host_csv","ticklog",
    "slowlog"(opt),"events_tsv"(opt),"presence"(opt),"meta"(opt),"workload_id","build_revision","config_sha256",
    "allow_zero_events"(opt),"aborted"(opt)}]}. Relative paths resolve against the file's directory.
    Events files are parsed STRICTLY: an empty or unterminated file makes the run invalid, never zero counters.
    An <label>.ABORT sentinel next to the host CSV marks the run aborted even when the spec says otherwise.
    """
    base = os.path.dirname(os.path.abspath(path))
    rp = lambda p: p if os.path.isabs(p) else os.path.join(base, p)  # noqa: E731
    with open(path, "r", encoding="utf-8") as fh:
        spec = json.load(fh)
    runs: List[RunMetrics] = []
    for r in spec["runs"]:
        extra: List[str] = []
        host_path = rp(r["host_csv"])
        blobs = [_read_bytes(host_path)]
        host = parse_host_csv(blobs[0].decode("utf-8", "replace").splitlines())
        tick_blob = _read_bytes(rp(r["ticklog"]))
        blobs.append(tick_blob)
        tick_lines = tick_blob.decode("utf-8", "replace").splitlines(keepends=True)
        ticks = parse_ticklog(tick_lines)
        slow = None
        slow_lines: List[str] = []
        if r.get("slowlog"):
            slow_blob = _read_bytes(rp(r["slowlog"]))
            blobs.append(slow_blob)
            slow_lines = slow_blob.decode("utf-8", "replace").splitlines(keepends=True)
            slow = parse_slowlog(slow_lines, require_timestamp=True)
        presence = None
        if r.get("presence"):
            pblob = _read_bytes(rp(r["presence"]))
            blobs.append(pblob)
            try:
                presence = parse_presence_csv(pblob.decode("utf-8", "replace").splitlines())
            except ValueError as exc:
                extra.append(f"presence capture unusable: {exc}")
        qual = None
        if r.get("events_tsv"):
            eblob = _read_bytes(rp(r["events_tsv"]))
            blobs.append(eblob)
            try:
                ev = Q.parse_events_tsv(eblob.decode("utf-8", "replace").splitlines(), strict=True)
                stuck = Q.count_stuck(slow_lines if r.get("slowlog") else tick_lines)
                qual = Q.quality_metrics(ev, stuck, int(r["bots"]), host.wall_s,
                                         bot_hours=presence.bot_hours if presence else None,
                                         active_fraction=presence.active_fraction if presence else None)
            except Q.EventsChannelError as exc:
                extra.append(f"events channel failed: {exc}")
        meta_ok = None
        if r.get("meta"):
            mr = _meta_reasons(rp(r["meta"]))
            meta_ok = not mr
            extra += mr
        aborted = bool(r.get("aborted", False))
        if host_path.endswith(".host.csv") and os.path.exists(host_path[:-len(".host.csv")] + ".ABORT"):
            aborted = True
        runs.append(analyse_run(r["arm"], int(r["bots"]), int(r.get("repeat", 1)), host, ticks, slow, qual, aborted,
                                presence=presence, workload_id=r.get("workload_id"),
                                build_revision=r.get("build_revision"), config_sha256=r.get("config_sha256"),
                                capture_sha256=_sha(*blobs), extra_reasons=extra, window_meta_ok=meta_ok,
                                allow_zero_events=bool(r.get("allow_zero_events", False))))
    return runs, spec.get("plan"), spec.get("plan_sha256")


def load_experiment(path: str) -> List[RunMetrics]:
    return load_experiment_full(path)[0]


def to_json(runs: List[RunMetrics]) -> str:
    return json.dumps({"runs": [asdict(r) for r in runs], "marginal": marginal(runs),
                       "disclaimer": "Research measurements on one host and workload; not a capacity promise."},
                      indent=2, sort_keys=True)
