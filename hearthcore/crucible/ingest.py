"""Wrap an ACTUAL capture (a phase2 benchmark artifact plus an exported event log) as an evidence bundle.

This is the path for the first real native experiment: the owner runs the game locally, exports
events, and Crucible classifies them with the same checks used for synthetic runs.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..benchmark import benchmark_summary_for_admission
from .checks import evaluate_expected, evaluate_invariants, evaluate_metrics
from .runner import classify
from .executors import ExecResult
from .spec import scenario_sha256


class _Native:
    name = "native_capture"
    synthetic = False


def ingest_capture(scenario: dict[str, Any], benchmark_path: str | Path, events_path: str | Path, *,
                   run_label: str = "capture", event_map: dict[str, str] | None = None) -> dict[str, Any]:
    art = json.loads(Path(benchmark_path).read_text(encoding="utf-8"))
    summary = benchmark_summary_for_admission(art, min_duration_sec=0.0)
    events = []
    for line in Path(events_path).read_text(encoding="utf-8").splitlines():
        if line.strip():
            ev = json.loads(line)
            if event_map and ev.get("type") in event_map:
                ev["source_type"] = ev["type"]
                ev["type"] = event_map[ev["type"]]
            events.append(ev)
    duration = float((art.get("run") or {}).get("duration_sec") or 0.0)
    metrics = {**(art.get("metrics") or {})}
    ex = ExecResult("completed", events, [], duration)
    expected = evaluate_expected(scenario["expected_outcomes"], events)
    invariants = evaluate_invariants(scenario["invariants"], events)
    metrics_eval = evaluate_metrics(scenario["metrics"], metrics)
    cls, reasons = classify(scenario, ex, _Native(), [], art if summary["digest_verified"] else None,
                            expected, invariants, metrics_eval)
    if not summary["digest_verified"]:
        reasons = ["benchmark artifact digest mismatch"] + reasons
    sha = scenario_sha256(scenario)
    return {
        "run_id": sha[:8] + "-" + run_label[:7], "scenario_id": scenario["scenario_id"], "scenario_sha256": sha,
        "executor": "native_capture", "synthetic": False, "banner": "ACTUAL CAPTURE (owner-supplied; unverified provenance)",
        "build": {"label": run_label, "hearthcore_sha": art.get("builds", {}).get("hearthcore_sha", "unknown"),
                  "required_revision": scenario["requires"]["server_revision"]},
        "seed": int(scenario["seed"]), "classification": cls, "reasons": reasons, "reference_ts": None,
        "points": [{"point": None, "seed": int(scenario["seed"]), "classification": cls, "reasons": reasons,
                    "executor_status": "completed", "duration_sec": duration, "events": events, "expected": expected,
                    "invariants": invariants, "metrics": metrics_eval, "benchmark_artifact": art}],
    }
