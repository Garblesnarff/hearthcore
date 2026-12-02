"""Deterministic experiment runner: spec + executor + build profile -> classified result."""
from __future__ import annotations

import hashlib
from typing import Any

from ..benchmark import _git_sha, build_benchmark_artifact
from ..core import ROOT
from . import OUTCOMES, SYNTHETIC_BANNER
from .checks import evaluate_counters, evaluate_expected, evaluate_invariants, evaluate_metrics
from .executors import REF_TS, ExecResult, Executor
from .spec import PERF_METRICS, SpecError, scenario_sha256, validate_scenario
from .telemetry import derive_metrics

SEVERITY = ["success", "legitimate_gameplay_failure", "missing_telemetry", "aborted",
            "unsupported_environment", "infrastructure_failure"]


def default_profile(label: str = "baseline") -> dict[str, Any]:
    return {"label": label}


def worst(classes: list[str]) -> str:
    return max(classes, key=SEVERITY.index) if classes else "aborted"


def classify(scenario: dict, ex: ExecResult, executor: Executor, env_problems: list[str], artifact: dict | None,
             expected: list[dict], invariants: list[dict], metrics_eval: list[dict]) -> tuple[str, list[str]]:
    """Single decision point for the six outcome classes. Order matters: environment first."""
    if env_problems:
        return "unsupported_environment", env_problems
    if ex.status == "unsupported":
        return "unsupported_environment", ex.reasons
    if ex.status == "infra_error":
        return "infrastructure_failure", ex.reasons
    timed_out = ex.duration_sec > float(scenario["max_duration_sec"])
    if ex.status == "aborted":
        return "aborted", ex.reasons
    tel = ex.telemetry
    if tel and tel.get("unsupported"):
        return "unsupported_environment", ["native build cannot emit required events: " + ", ".join(tel["unsupported"])]
    if tel and tel.get("problems"):
        return "missing_telemetry", ["telemetry stream: " + p for p in tel["problems"]]
    missing = [m["name"] for m in metrics_eval if m["required"] and m["value"] is None]
    # A telemetry-only native capture has no benchmark artifact; that is fine unless a cost metric is required.
    cost_required = any(m["required"] and m["name"] in PERF_METRICS for m in metrics_eval)
    if (artifact is None and cost_required) or (artifact is not None and artifact.get("telemetry_status") != "ok") or missing:
        return "missing_telemetry", [f"missing required metric: {n}" for n in missing] or ["telemetry not ok"]
    reasons: list[str] = []
    skipped = [x for x in list(invariants) + list(expected) if x.get("missing_input")]
    if skipped:
        return "missing_telemetry", [f"scenario procedure not followed: {x['missing_input']} ({x['id']})" for x in skipped]
    bad_inv = [i for i in invariants if not i["ok"]]
    bad_exp = [e for e in expected if not e["met"]]
    bad_met = [m for m in metrics_eval if m["ok"] is False]
    reasons += [f"invariant violated: {i['id']} ({i['detail']})" for i in bad_inv]
    reasons += [f"expected outcome unmet: {e['id']}" for e in bad_exp]
    reasons += [f"metric out of bounds: {m['name']}={m['value']}" for m in bad_met]
    if timed_out:
        reasons.append(f"duration {ex.duration_sec}s exceeds max_duration_sec")
        if scenario["classification"]["on_timeout"] == "aborted":
            return "aborted", reasons
    if reasons:
        return "legitimate_gameplay_failure", reasons
    return "success", []


def _run_point(scenario, executor, profile, seed, point, now_ts_override=None) -> dict[str, Any]:
    problems = executor.preflight(scenario)
    envs = scenario["requires"]["environments"]
    if executor.name not in envs:
        problems = [f"scenario does not allow executor '{executor.name}' (allowed: {envs})"] + problems
    ex = ExecResult("unsupported", reasons=problems) if problems else executor.execute(
        scenario, seed=seed, profile=profile, point=point)
    events = [e for e in ex.events if e["t"] <= float(scenario["max_duration_sec"])]
    artifact = None
    metrics: dict[str, Any] = {}
    if ex.status == "completed" and ex.artifact is not None:
        artifact = ex.artifact
        metrics = {**artifact.get("metrics", {})}
    elif ex.status == "completed" and executor.synthetic:
        artifact = build_benchmark_artifact(
            scenario=scenario["scenario_id"], samples=ex.samples, correctness={},
            hearthcore_sha=profile.get("hearthcore_sha") or _git_sha(ROOT),
            mod_playerbots_sha=profile.get("mod_playerbots_sha", "n/a"),
            config_snapshot=scenario["requires"]["config"], now_ts=ex.now_ts,
            run_info={"duration_sec": ex.duration_sec},
        )
        metrics = {**artifact["metrics"]}
    if ex.status == "completed":
        metrics.update({k: v for k, v in derive_metrics(events, ex.counters, duration_sec=ex.duration_sec).items()
                        if v is not None})
    expected = evaluate_expected(scenario["expected_outcomes"], events)
    expected += evaluate_counters(scenario.get("expected_counters", []), ex.counters)
    invariants = evaluate_invariants(scenario["invariants"], events)
    metrics_eval = evaluate_metrics(scenario["metrics"], metrics)
    cls, reasons = classify(scenario, ex, executor, [] if not problems else problems,
                            artifact, expected, invariants, metrics_eval)
    return {
        "point": point, "seed": seed, "classification": cls, "reasons": reasons,
        "executor_status": ex.status, "duration_sec": ex.duration_sec, "events": events,
        "expected": expected, "invariants": invariants, "metrics": metrics_eval,
        "benchmark_artifact": artifact, "telemetry": ex.telemetry,
        "counters": [{"guid": g, "key": k, "value": v} for (g, k), v in sorted((ex.counters or {}).items())],
        "capture_meta": ex.meta,
    }


def run_scenario(scenario: dict[str, Any], executor: Executor, *, profile: dict[str, Any] | None = None,
                 seed_offset: int = 0) -> dict[str, Any]:
    errs = validate_scenario(scenario)
    if errs:
        raise SpecError(errs)
    profile = profile or default_profile()
    seed = int(scenario["seed"]) + int(seed_offset)
    sha = scenario_sha256(scenario)
    points = scenario.get("sweep", {}).get("values") or [None]
    results = [_run_point(scenario, executor, profile, seed, p) for p in points]
    overall = worst([r["classification"] for r in results])
    assert overall in OUTCOMES
    run_id = hashlib.sha256(f"{sha}|{profile.get('label')}|{seed}|{executor.name}|{getattr(executor, 'identity', '')}".encode()).hexdigest()[:16]
    return {
        "run_id": run_id, "scenario_id": scenario["scenario_id"], "scenario_sha256": sha,
        "executor": executor.name, "synthetic": executor.synthetic,
        "banner": SYNTHETIC_BANNER if executor.synthetic else getattr(executor, "banner", "ACTUAL EXECUTION (see executor and bundle)"),
        "build": {"label": profile.get("label", "baseline"), "hearthcore_sha": profile.get("hearthcore_sha") or _git_sha(ROOT),
                  "required_revision": scenario["requires"]["server_revision"]},
        "seed": seed, "classification": overall,
        "reasons": [x for r in results for x in r["reasons"]], "points": results,
        "reference_ts": REF_TS if executor.synthetic else None,
    }
