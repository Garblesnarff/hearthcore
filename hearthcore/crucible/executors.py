"""Pluggable executors. The synthetic executor is deterministic; the native executor is honest."""
from __future__ import annotations

import hashlib
import json
import os
import random
from pathlib import Path
from dataclasses import dataclass, field
from typing import Any, Protocol

from ..benchmark import _find_worldserver_pid
from .telemetry import (counters_to_dict, derive_events, load_capture, normalize_rows, validate_stream)

REF_TS = 1_700_000_000  # fixed reference clock for synthetic telemetry (determinism)


@dataclass
class ExecResult:
    status: str  # completed | infra_error | unsupported | aborted
    events: list[dict[str, Any]] = field(default_factory=list)
    samples: list[dict[str, Any]] = field(default_factory=list)
    duration_sec: float = 0.0
    reasons: list[str] = field(default_factory=list)
    now_ts: int = REF_TS
    artifact: dict[str, Any] | None = None   # a real benchmark artifact (native captures only)
    counters: dict[tuple[int, str], int] | None = None
    telemetry: dict[str, Any] | None = None  # TelemetryReport.as_dict()
    meta: dict[str, Any] = field(default_factory=dict)


class Executor(Protocol):
    name: str
    synthetic: bool

    def preflight(self, scenario: dict[str, Any]) -> list[str]: ...
    def execute(self, scenario: dict[str, Any], *, seed: int, profile: dict[str, Any],
                point: int | None) -> ExecResult: ...


class SyntheticExecutor:
    """Generates events and telemetry from the scenario's ``synthetic`` model.

    Output is fabricated by design. It exercises the framework and correctness logic only.
    A build *profile* perturbs the model so baseline/candidate comparisons can be demonstrated.
    """

    name = "synthetic"
    synthetic = True

    def preflight(self, scenario: dict[str, Any]) -> list[str]:
        return [] if isinstance(scenario.get("synthetic"), dict) else ["scenario has no 'synthetic' model"]

    def execute(self, scenario, *, seed, profile, point):
        faults = profile.get("faults") or {}
        if faults.get("unsupported"):
            return ExecResult("unsupported", reasons=[str(faults["unsupported"])])
        if faults.get("infra_error"):
            return ExecResult("infra_error", reasons=[str(faults["infra_error"])])
        rng = random.Random(seed)
        model = scenario["synthetic"]
        events = self._events(model, rng, profile)
        duration = float(model.get("duration_sec", 600))
        abort_at = faults.get("abort_at_sec")
        if abort_at is not None:
            events = [e for e in events if e["t"] <= abort_at]
            return ExecResult("aborted", events, [], float(abort_at), [f"aborted at {abort_at}s by fault injection"])
        samples = [] if faults.get("drop_telemetry") else self._samples(model, rng, profile, duration, point)
        return ExecResult("completed", events, samples, duration)

    @staticmethod
    def _events(model, rng, profile):
        drop = set(profile.get("drop_event_types") or [])
        out = []
        for tpl in list(model.get("events", [])) + list(profile.get("extra_events") or []):
            if tpl["type"] in drop:
                continue
            for i in range(int(tpl.get("repeat", 1))):
                ev = {k: v for k, v in tpl.items() if k not in ("t", "repeat", "every", "jitter")}
                t = float(tpl["t"]) + i * float(tpl.get("every", 0)) + rng.uniform(0, float(tpl.get("jitter", 0)))
                ev["t"] = round(t, 3)
                out.append(ev)
        out.sort(key=lambda e: (e["t"], e["type"]))
        for n, e in enumerate(out):
            e["seq"] = n
        return out

    @staticmethod
    def _samples(model, rng, profile, duration, point):
        perf = dict(model.get("perf", {}))
        perf.update(profile.get("perf_overrides") or {})
        bots = int(point if point is not None else perf.get("bots", 50))
        scale = float(profile.get("perf_scale", 1.0))
        mean = (float(perf.get("tick_mean_ms", 12)) + float(perf.get("per_bot_ms", 0.0)) * bots) * scale
        sd = float(perf.get("tick_sd_ms", 2))
        n = max(2, min(40, int(duration // 15)))
        samples = []
        for i in range(n):
            t0 = REF_TS - (n - i) * 5
            series = [{"t": t0 + j, "ms": round(max(1.0, rng.gauss(mean, sd)), 2)} for j in range(5)]
            samples.append({
                "tick_series": series,
                "connected_humans": 0,
                "companions_online": 5,
                "random_bots_online": max(0, bots - 5),
                "active_ai_bots": bots,
                "managed_groups": int(perf.get("managed_groups", 1)),
                "active_instances": int(perf.get("active_instances", 1)),
                "worldserver_rss_mib": float(perf.get("rss_mib", 2000)) + bots * float(perf.get("rss_per_bot_mib", 0.0)),
                "worldserver_cpu_pct": min(100.0, float(perf.get("cpu_pct", 30)) + bots * float(perf.get("cpu_per_bot", 0.0))),
                "mem_avail_mib": float(perf.get("mem_avail_mib", 1800)) - bots * float(perf.get("rss_per_bot_mib", 0.0)),
                "swap_used_mib": 0.0,
                "sql_query_ms": float(perf.get("sql_ms", 3.0)) * scale,
            })
        return samples


class NativeExecutor:
    """Native gameplay evidence. It never fabricates results.

    Without a capture it reports ``unsupported_environment`` with the exact missing prerequisites.
    With ``capture_dir`` it reads an ACTUAL capture exported from a staging realm
    (``telemetry.jsonl`` from ``companion_telemetry_*``, ``benchmark.json`` from ``hearthcore.benchmark``,
    ``capture.json`` provenance) and classifies it with the same checks as every other run.
    Provenance is owner supplied: the bundle says so. For a sweep scenario each point reads ``point-<n>/``.
    """

    name = "native"
    synthetic = False
    banner = "ACTUAL CAPTURE (owner-supplied; unverified provenance)"

    def __init__(self, capture_dir: str | os.PathLike | None = None):
        self.capture_dir = Path(capture_dir) if capture_dir else (
            Path(os.environ["HEARTHCORE_CRUCIBLE_CAPTURE_DIR"]) if os.environ.get("HEARTHCORE_CRUCIBLE_CAPTURE_DIR") else None)
        self.identity = ""

    def _dir(self, scenario, point):
        d = self.capture_dir
        if d is not None and scenario.get("sweep") and point is not None:
            d = d / f"point-{point}"
        return d

    def preflight(self, scenario):
        if self.capture_dir is not None:
            return []
        problems = []
        if os.environ.get("HEARTHCORE_CRUCIBLE_NATIVE") != "1":
            problems.append("HEARTHCORE_CRUCIBLE_NATIVE=1 not set (explicit opt-in to an isolated staging realm)")
        if _find_worldserver_pid() is None:
            problems.append("no local 'worldserver' process found")
        problems.append("no capture given: run the scenario on a staging realm, export it with "
                        "ops/crucible/export-telemetry.sh, then pass --capture-dir (see docs/crucible/NATIVE_EXPERIMENT_GUIDE.md)")
        return problems

    def execute(self, scenario, *, seed, profile, point):
        d = self._dir(scenario, point)
        if d is None:
            return ExecResult("unsupported", reasons=self.preflight(scenario))
        try:
            cap = load_capture(d)
        except (OSError, json.JSONDecodeError) as exc:
            return ExecResult("unsupported", reasons=[f"capture unreadable: {exc}"])
        meta = cap["meta"]
        if meta.get("scenario_id") not in (None, scenario["scenario_id"]):
            return ExecResult("unsupported", reasons=[f"capture is for scenario {meta.get('scenario_id')!r}, not {scenario['scenario_id']!r}"])
        pins = scenario["requires"]["server_revision"]
        bad = [f"{k}: capture {meta.get(k + '_sha')!r} != required {v!r}" for k, v in pins.items()
               if v != "any" and meta.get(k + "_sha") != v]
        if bad:
            return ExecResult("unsupported", reasons=["revision pin not met: " + "; ".join(bad)])
        required = list((scenario.get("native") or {}).get("telemetry_required", []))
        counters = counters_to_dict(cap["counters"])
        rep = validate_stream(cap["rows"], counters, scenario_id=scenario["scenario_id"], required_events=required)
        events = derive_events(normalize_rows(cap["rows"]))
        end = next((e["t"] for e in events if e["type"] == "run_end"), 0.0)
        raw = (d / "telemetry.jsonl").read_bytes()
        self.identity = hashlib.sha256(raw).hexdigest()[:12]
        return ExecResult("completed", events, [], float(end), artifact=cap["benchmark"], counters=counters,
                          telemetry=rep.as_dict(), meta=meta)
