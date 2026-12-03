"""Autonomous Deadmines experiment: ingest one capture folder, score ten stages, compare two builds.

Evidence comes from channels that already exist on master (Playerbots.log, Server.log, live_positions.json) and from
the default-off Crucible telemetry. Each metric names its source in ``experiments/deadmines/stages.json``.
A missing channel gives ``None`` and a ``no_evidence`` verdict. It never gives a zero.

Capture folder (every file optional; absence is reported, never invented):
  telemetry.jsonl       exported companion_telemetry_* rows        (hearthcore.crucible export-telemetry)
  capture.json          provenance + {"roles": {"<guid>": "tank|healer|damage"}, "synthetic": bool,
                        "start_wall"/"end_wall": ISO times to window the logs}
  Playerbots.log        copy of the worldserver module log for the run
  Server.log            copy of the core log (the "Update time diff" lines)
  live_positions.jsonl  one live_positions.json snapshot per line (ops/crucible/sample-live-positions.sh)
"""
from __future__ import annotations

import datetime as dt
import json
import math
import statistics
from pathlib import Path
from typing import Any

from . import logchannel
from .compare import MIN_N, perm_pvalue, tradeoff_guard
from .telemetry import counters_to_dict, derive_events, load_capture, normalize_rows

SPEC_PATH = Path(__file__).resolve().parents[2] / "experiments" / "deadmines" / "stages.json"
FINAL_BOSS_ENTRY = 639
STRAGGLER_YD = 60.0
MIN_RUNS_FOR_SIGNIFICANCE = 4

# Direction for the baseline-versus-candidate comparison. Anything not listed is report-only.
LOWER_BETTER = {"deaths", "party_wipes", "pulls_without_healer", "stuck_events", "nav_failures", "completion_time_sec",
                "low_health_sample_share", "low_mana_sample_share", "spread_p95_yd", "straggler_sample_share",
                "max_dead_sec", "lease_stalls", "combat_stuck_lines", "healer_not_ready_events", "time_to_entry_sec"}
HIGHER_BETTER = {"damage_done", "healing_done", "bosses_killed", "distinct_route_bosses_killed",
                 "damage_per_member_sec", "members_entered"}
COST_METRICS = {"tick_diff_p50_ms", "tick_diff_p95_ms", "tick_diff_p99_ms", "tick_diff_max_ms", "slow_tick_count",
                "slow_tick_p95_ms"}

_OUTCOME = {"completed": "success", "partial": "legitimate_gameplay_failure", "wiped": "legitimate_gameplay_failure",
            "stalled": "legitimate_gameplay_failure", "no_evidence": "missing_telemetry"}


def load_spec(path: str | Path = SPEC_PATH) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def route_entries(spec: dict[str, Any]) -> set[int]:
    return {int(b["entry"]) for b in spec["route"]["bosses"]}


def _window(entries: list[dict[str, Any]], meta: dict[str, Any]) -> list[dict[str, Any]]:
    lo, hi = meta.get("start_wall"), meta.get("end_wall")
    if not (lo or hi):
        return entries
    a = dt.datetime.fromisoformat(lo) if lo else dt.datetime.min
    b = dt.datetime.fromisoformat(hi) if hi else dt.datetime.max
    return [e for e in entries if a <= e["time"] <= b]


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _cohesion(snaps: list[dict[str, Any]], map_id: int) -> dict[str, float | None]:
    spreads: list[float] = []
    stragglers = 0
    dead_since: dict[int, float] = {}
    longest: dict[int, float] = {}
    for i, s in enumerate(snaps):
        t = float(s.get("t", s.get("ts", i * 3.0)))
        units = [u for u in s["units"] if int(u.get("m", -1)) == map_id]
        for u in s["units"]:
            g = int(u.get("g", 0))
            if u.get("d") is True:
                dead_since.setdefault(g, t)
                longest[g] = max(longest.get(g, 0.0), t - dead_since[g])
            else:
                dead_since.pop(g, None)
        alive = [(float(u["x"]), float(u["y"])) for u in units if u.get("d") is not True and "x" in u and "y" in u]
        if len(alive) < 2:
            continue
        med = (statistics.median(p[0] for p in alive), statistics.median(p[1] for p in alive))
        far = max(_dist(p, med) for p in alive)
        spreads.append(far)
        stragglers += far > STRAGGLER_YD
    return {
        "spread_p95_yd": round(logchannel.percentile(spreads, 0.95), 1) if spreads else None,
        "straggler_sample_share": round(stragglers / len(spreads), 4) if spreads else None,
        "max_dead_sec": round(max(longest.values()), 1) if snaps and longest else (0.0 if snaps else None),
    }


def compute_metrics(capture_dir: Path, spec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(metrics, facts). ``facts`` carries diagnostics such as which channels were present."""
    d = Path(capture_dir)
    m: dict[str, Any] = {}
    channels = {"telemetry": (d / "telemetry.jsonl").is_file(), "playerbots_log": (d / "Playerbots.log").is_file(),
                "server_log": (d / "Server.log").is_file(), "live_positions": (d / "live_positions.jsonl").is_file()}
    meta: dict[str, Any] = {}
    events: list[dict[str, Any]] = []
    counters: dict[tuple[int, str], int] = {}
    if channels["telemetry"]:
        cap = load_capture(d)
        meta = cap["meta"]
        events = derive_events(normalize_rows(cap["rows"]))
        counters = counters_to_dict(cap["counters"])
    elif (d / "capture.json").is_file():
        meta = json.loads((d / "capture.json").read_text(encoding="utf-8"))
    roles = {int(k): v for k, v in (meta.get("roles") or {}).items()}

    def n(t: str) -> int | None:
        return sum(1 for e in events if e["type"] == t) if events else None

    def csum(key: str, guids: set[int] | None = None) -> float | None:
        vals = [v for (g, k), v in counters.items() if k == key and g != 0 and (guids is None or g in guids)]
        return float(sum(vals)) if vals else None

    pb = _window(logchannel.parse_playerbots_log(logchannel.read_lines(d / "Playerbots.log")), meta) \
        if channels["playerbots_log"] else None

    def logn(kind: str) -> int | None:
        return sum(1 for e in pb if e["kind"] == kind) if pb is not None else None

    # --- telemetry-derived (existing master events and this lane's hooks) -------------------------------------
    entered = [e for e in events if e["type"] == "dungeon_entered"]
    formed = [e for e in events if e["type"] == "party_formed"]
    end = next((e["t"] for e in events if e["type"] == "run_end"), None)
    m["lfg_accepts"] = logn("lfg_accepted")
    m["party_formed_events"] = n("party_formed")
    m["members_entered"] = len({e["guid"] for e in entered}) if events else None
    m["time_to_entry_sec"] = round(min(e["t"] for e in entered), 1) if entered else None
    m["pulls"] = n("tank_pull")
    m["pulls_without_healer"] = n("pull_without_healer")
    m["healer_tether_waits"] = logn("tether_wait")
    m["healer_not_ready_events"] = n("healer_not_ready")
    m["killorder_decisions"] = logn("killorder")
    m["chain_pulls"] = logn("chain_pull")
    m["threat_table_samples"] = None  # MISSING: no hook on this build
    tank = {g for g, r in roles.items() if r == "tank"}
    healer = {g for g, r in roles.items() if r == "healer"}
    dps = {g for g, r in roles.items() if r == "damage"}
    total_taken = csum("damage_taken")
    tank_taken = csum("damage_taken", tank) if tank else None
    m["tank_damage_taken_share"] = round(tank_taken / total_taken, 4) if tank_taken is not None and total_taken else None
    m["damage_done"] = csum("damage_done")
    secs = end if end else (events[-1]["t"] if events else None)
    dd = csum("damage_done", dps) if dps else None
    m["damage_per_member_sec"] = round(dd / len(dps) / secs, 2) if dd is not None and secs else None
    m["pet_damage_done"] = csum("pet_damage_done")
    m["spell_casts"] = csum("spell_casts")
    m["ability_success_rate"] = None  # MISSING
    m["healing_done"] = csum("heal_done")
    hs, hl = csum("hp_samples"), csum("hp_low_samples")
    m["low_health_sample_share"] = round((hl or 0.0) / hs, 4) if hs else None
    ms_, ml = csum("mana_samples"), csum("mana_low_samples")
    m["low_mana_sample_share"] = round((ml or 0.0) / ms_, 4) if ms_ else None
    hm_s, hm_sum = (csum("mana_samples", healer), csum("mana_pct_sum", healer)) if healer else (None, None)
    m["healer_mean_mana_pct"] = round(hm_sum / hm_s, 2) if hm_s and hm_sum is not None else None
    m["overheal_share"] = None  # MISSING
    m["stuck_events"] = n("stuck_detected")
    m["nav_failures"] = n("nav_failure")
    m["combat_stuck_lines"] = logn("combat_stuck")
    m["lease_stalls"] = logn("lease_stall")
    m["deaths"] = n("bot_death")
    m["party_wipes"] = n("party_wipe")
    m["wipe_log_lines"] = logn("wipe")
    m["boss_engagements"] = n("boss_engaged")
    killed = [e for e in events if e["type"] == "boss_killed"]
    m["bosses_killed"] = len(killed) if events else None
    m["distinct_route_bosses_killed"] = len({e["a"] for e in killed} & route_entries(spec)) if events else None
    log_final = None
    if pb is not None:
        log_final = sum(1 for e in pb if e["kind"] == "boss_kill" and e["fields"].get("entry") == str(FINAL_BOSS_ENTRY))
    m["final_boss_kill_logged"] = log_final
    tel_final = sum(1 for e in killed if e["a"] == FINAL_BOSS_ENTRY) if events else None
    m["final_boss_killed"] = (1 if (tel_final or log_final) else 0) if (events or pb is not None) else None
    m["completion_time_sec"] = round(end, 1) if end is not None else None

    # --- live_positions (existing) -----------------------------------------------------------------------------
    snaps = logchannel.parse_live_positions(d / "live_positions.jsonl")
    m.update(_cohesion(snaps, int(spec["route"]["map_id"])) if snaps else
             {"spread_p95_yd": None, "straggler_sample_share": None, "max_dead_sec": None})

    # --- worldserver cost (existing) ----------------------------------------------------------------------------
    diffs = logchannel.parse_tick_diffs(logchannel.read_lines(d / "Server.log")) if channels["server_log"] else []
    for label, share in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99)):
        m[f"tick_diff_{label}_ms"] = logchannel.percentile([float(x) for x in diffs], share)
    m["tick_diff_max_ms"] = float(max(diffs)) if diffs else None
    slow = logchannel.parse_slow_ticks(logchannel.read_lines(d / "Playerbots.log")) if channels["playerbots_log"] else None
    if slow is not None:
        slow = _window(slow, meta)
    m["slow_tick_count"] = len(slow) if slow is not None else None
    sp = [float(s["ms"]) for s in slow if s["tag"] == "SlowTickBot"] if slow else []
    m["slow_tick_p95_ms"] = logchannel.percentile(sp, 0.95)
    m["decision_cost_us"] = None  # MISSING

    # --- completion ---------------------------------------------------------------------------------------------
    if not events and pb is None:
        state = "no_evidence"
    elif m["final_boss_killed"]:
        state = "completed"
    elif (m["party_wipes"] or 0) > 0 or (m["wipe_log_lines"] or 0) > 0:
        state = "wiped"
    elif (m["bosses_killed"] or 0) > 0:
        state = "partial"
    else:
        state = "stalled" if events else "no_evidence"
    m["completion_state"] = state
    return m, {"channels": channels, "meta": meta, "has_end": end is not None}


def _check(c: dict[str, Any], metrics: dict[str, Any]) -> dict[str, Any]:
    v = metrics.get(c["metric"])
    if v is None:
        return {**c, "value": None, "ok": None}
    ops = {"ge": v >= c["value"], "le": v <= c["value"], "gt": v > c["value"], "eq": v == c["value"]}
    return {**c, "value": v, "threshold": c["value"], "ok": bool(ops[c["op"]])}


def score_stages(spec: dict[str, Any], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for st in spec["stages"]:
        checks = []
        for c in st["checks"]:
            r = _check(c, metrics)
            r["threshold"] = c["value"]
            checks.append(r)
        names = [x["name"] for x in st["metrics"]]
        present = [x for x in names if metrics.get(x) is not None]
        missing_decl = [x["name"] for x in st["metrics"] if x["source"] == "missing"]
        if any(c["ok"] is False for c in checks):
            verdict = "fail"
        elif checks and any(c["ok"] is None for c in checks):
            verdict = "no_evidence"
        elif checks:
            verdict = "pass"
        else:
            verdict = "observed" if present else "no_evidence"
        out.append({"id": st["id"], "verdict": verdict,
                    "checks": [{"id": c["id"], "metric": c["metric"], "op": c["op"], "threshold": c["threshold"],
                                "value": c["value"], "ok": c["ok"]} for c in checks],
                    "metrics_present": present, "metrics_absent": [x for x in names if x not in present],
                    "metrics_missing_by_design": missing_decl})
    return out


def analyze_capture(capture_dir: str | Path, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    spec = spec or load_spec()
    metrics, facts = compute_metrics(Path(capture_dir), spec)
    stages = score_stages(spec, metrics)
    state = metrics["completion_state"]
    synthetic = bool(facts["meta"].get("synthetic"))
    sources = {x["name"]: {"source": x["source"], "channel": x["channel"]} for st in spec["stages"] for x in st["metrics"]}
    return {
        "experiment_id": spec["experiment_id"], "capture": str(capture_dir),
        "evidence_level": "SYNTHETIC fixture (not gameplay evidence)" if synthetic
        else "ACTUAL CAPTURE (owner-supplied; unverified provenance)",
        "synthetic": synthetic, "channels_present": facts["channels"],
        "completion_state": state, "outcome_class": _OUTCOME[state],
        "metrics": metrics, "stages": stages, "sources": sources,
    }


def compare_analyses(baseline: list[dict[str, Any]], candidate: list[dict[str, Any]], *, alpha: float = 0.05,
                     min_effect_rel: float = 0.05) -> dict[str, Any]:
    """Baseline versus candidate with the #182 cost-versus-gameplay guard (exit 3 inconclusive, 4 block)."""
    if not baseline or not candidate:
        raise ValueError("need analyses on both sides")
    rate = lambda rs: sum(r["outcome_class"] == "success" for r in rs) / len(rs)
    rows = []
    names = sorted({k for r in baseline + candidate for k, v in r["metrics"].items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)})
    for name in names:
        if name not in LOWER_BETTER | HIGHER_BETTER | COST_METRICS:
            continue
        a = [float(r["metrics"][name]) for r in baseline if r["metrics"].get(name) is not None]
        b = [float(r["metrics"][name]) for r in candidate if r["metrics"].get(name) is not None]
        row: dict[str, Any] = {"metric": name, "point": None, "n_baseline": len(a), "n_candidate": len(b),
                               "kind": "cost" if name in COST_METRICS else "gameplay"}
        if len(a) < MIN_N or len(b) < MIN_N:
            row["verdict"] = "insufficient_data"
        else:
            ma, mb = statistics.fmean(a), statistics.fmean(b)
            p = perm_pvalue(a, b, seed=len(a) * 1000 + len(b))
            row.update(mean_baseline=round(ma, 4), mean_candidate=round(mb, 4), p_value=round(p, 5))
            material = (ma != 0 and abs((mb - ma) / ma) >= min_effect_rel) or (ma == 0 and mb != 0)
            if p < alpha and material:
                lower = name in LOWER_BETTER or name in COST_METRICS
                row["verdict"] = "candidate_better" if (mb < ma) == lower else "candidate_worse"
            else:
                row["verdict"] = "no_significant_change"
        rows.append(row)
    out = {"experiment_id": baseline[0]["experiment_id"], "n_baseline": len(baseline), "n_candidate": len(candidate),
           "synthetic": any(r["synthetic"] for r in baseline + candidate),
           "banner": "SYNTHETIC fixture. Not gameplay evidence." if any(r["synthetic"] for r in baseline + candidate)
           else "ACTUAL CAPTURE (owner-supplied; unverified provenance)",
           "completion_rate": {"baseline": rate(baseline), "candidate": rate(candidate)},
           "correctness_regression": rate(candidate) < rate(baseline), "metrics": rows}
    out["guard"] = tradeoff_guard(out)
    # An exact permutation test cannot reach p < 0.05 with fewer than 4 runs per side (2 / C(6,3) = 0.1).
    # Without power the guard cannot say "ok": it says "inconclusive".
    if min(len(baseline), len(candidate)) < MIN_RUNS_FOR_SIGNIFICANCE and out["guard"]["status"] in {"ok", "warn"}:
        out["guard"]["findings"].append(
            f"fewer than {MIN_RUNS_FOR_SIGNIFICANCE} runs per side: a difference cannot reach p<{alpha}; collect more runs")
        out["guard"]["status"] = "inconclusive"
    out["guard_exit"] = {"ok": 0, "warn": 0, "inconclusive": 3, "block": 4}[out["guard"]["status"]]
    return out
