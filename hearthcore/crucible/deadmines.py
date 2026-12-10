"""Autonomous Deadmines experiment: ingest one capture folder, score ten stages, compare two builds.

Evidence comes from channels that already exist on master (Playerbots.log, Server.log, live_positions.json) and from
the default-off Crucible telemetry. Each metric names its source in ``experiments/deadmines/stages.json``.
A missing channel gives ``None`` and a ``no_evidence`` verdict. It never gives a zero.

A capture is evidence only under the identity contract (``identity.py``, docs/crucible/EXPERIMENT_IDENTITY.md):
``capture.json`` carries an ``identity`` block (build, config, attempt, five participants, group, map instance, time window,
per-channel collection record with sha256). Every channel is then restricted to those five characters, that group, that
instance and that window. A foreign boss kill, an old log line or another instance never reaches a metric.

``final_boss_completion`` (VanCleef confirmed dead) and ``full_autonomous_success`` (the whole lifecycle, no GM or human
help) are separate results. Only the second is ``success``.

Capture folder:
  telemetry.jsonl       exported companion_telemetry_* rows        (hearthcore.crucible export-telemetry)
  capture.json          identity block (see identity.py) + legacy keys
  Playerbots.log        bounded, filtered extract of the worldserver module log for the run (capture.py)
  Server.log            bounded extract of the core log (the "Update time diff" lines)
  live_positions.jsonl  one live_positions.json snapshot per line, each with an epoch ``t``
"""
from __future__ import annotations

import json
import math
import statistics
from pathlib import Path
from typing import Any

from . import identity as ident_mod
from . import integrity as integrity_mod
from . import logchannel
from . import verdict as verdict_mod
from .compare import noninferiority, perm_pvalue, tradeoff_guard
from .telemetry import counters_to_dict, derive_events, load_telemetry_lenient, normalize_rows, validate_stream

SPEC_PATH = Path(__file__).resolve().parents[2] / "experiments" / "deadmines" / "stages.json"
FINAL_BOSS_ENTRY = 639
STRAGGLER_YD = 60.0

# Events whose group, instance and map must ALL equal the declared ones (a kill in another instance does not count).
DUNGEON_TYPES = frozenset({"dungeon_entered", "dungeon_exited", "boss_engaged", "boss_killed", "tank_pull", "party_wipe"})
# Events that only identify a group.
GROUP_TYPES = frozenset({"party_formed", "party_disbanded"})
# Event types the analysis needs the build to be able to emit.
REQUIRED_EVENTS = ("party_formed", "party_disbanded", "dungeon_entered", "dungeon_exited", "boss_engaged", "boss_killed",
                   "tank_pull", "party_wipe", "bot_death", "activity_selected")

# Direction for the baseline-versus-candidate comparison. Anything not listed is report-only.
LOWER_BETTER = {"deaths", "party_wipes", "pulls_without_healer", "stuck_events", "nav_failures", "completion_time_sec",
                "low_health_sample_share", "low_mana_sample_share", "spread_p95_yd", "straggler_sample_share",
                "max_dead_sec", "lease_stalls", "combat_stuck_lines", "healer_not_ready_events", "time_to_entry_sec"}
HIGHER_BETTER = {"damage_done", "healing_done", "bosses_killed", "distinct_route_bosses_killed",
                 "damage_per_member_sec", "members_entered"}
COST_METRICS = {"tick_diff_p50_ms", "tick_diff_p95_ms", "tick_diff_p99_ms", "tick_diff_max_ms", "slow_tick_count",
                "slow_tick_p95_ms"}
# Only meaningful for a run that completed the whole lifecycle: a run that skipped required activities is faster, not better.
CONDITIONAL_ON_SUCCESS = {"completion_time_sec"}

_OUTCOME = {"completed": "success", "final_boss_only": "legitimate_gameplay_failure",
            "partial": "legitimate_gameplay_failure", "wiped": "legitimate_gameplay_failure",
            "stalled": "legitimate_gameplay_failure", "no_evidence": "missing_telemetry",
            "inconclusive": "missing_telemetry", "invalid_evidence": "invalid_evidence"}
GUARD_EXIT = {"ok": 0, "warn": 0, "inconclusive": 3, "block": 4, "invalid": 5}


def load_spec(path: str | Path = SPEC_PATH) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def route_entries(spec: dict[str, Any]) -> set[int]:
    return {int(b["entry"]) for b in spec["route"]["bosses"]}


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


# Findings that compute_metrics already reports in its own words (kept once, not twice).
_LEGACY_COVERED = frozenset({"foreign_attempt_rows", "outside_declared_window", "clock_backwards", "undeclared_member"})


def _declared_metrics(spec: dict[str, Any]) -> list[str]:
    return [x["name"] for st in spec["stages"] for x in st["metrics"]]


def _i(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _scoped(e: dict[str, Any], guids: set[int], group: int, instance: int, map_id: int) -> bool:
    if e["type"] in ("run_start", "run_end"):
        return e["guid"] == 0
    if e["guid"] not in guids:
        return False
    if e["type"] in DUNGEON_TYPES:
        return e["group_id"] == group and e["instance_id"] == instance and e["map_id"] == map_id
    if e["type"] in GROUP_TYPES:
        return e["group_id"] == group
    return True


def _lifecycle(events: list[dict[str, Any]], guids: set[int], group: int, route: set[int], final_entry: int,
               loot_logged: int | None, intervened: bool) -> dict[str, Any]:
    """Which lifecycle conditions hold. ``None`` = no evidence for that condition (never a pass)."""
    checks: dict[str, bool | None] = {}
    kills = [e for e in events if e["type"] == "boss_killed"]
    final = [e for e in kills if e["a"] == final_entry]
    final_seq = min((e["seq"] for e in final), default=None)
    entered = {e["guid"]: e["seq"] for e in reversed([x for x in events if x["type"] == "dungeon_entered"])}
    formed = [e for e in events if e["type"] == "party_formed" and e["group_id"] == group]
    checks["group_formed"] = bool(formed)
    checks["all_participants_entered"] = guids <= set(entered)
    checks["all_route_bosses_killed"] = route <= {e["a"] for e in kills}
    # the final boss only counts when someone from the party was already inside when it died
    inside = final_seq is not None and any(s < final_seq for s in entered.values())
    disband_violation = False
    if final_seq is not None:
        for g in guids:
            seq = [e for e in events if e["guid"] == g and e["type"] in GROUP_TYPES and e["seq"] < final_seq]
            if seq and max(seq, key=lambda e: e["seq"])["type"] == "party_disbanded":
                disband_violation = True
    checks["no_disband_before_final_boss"] = (not disband_violation) if final_seq is not None else None
    checks["final_boss_confirmed"] = bool(final) and inside and not disband_violation
    exits: dict[int, int] = {}
    for e in events:
        if e["type"] == "dungeon_exited" and final_seq is not None and e["seq"] > final_seq:
            exits.setdefault(e["guid"], e["seq"])
    checks["all_participants_exited"] = (guids <= set(exits)) if final_seq is not None else False
    checks["individual_activity_resumed"] = guids <= set(exits) and all(
        any(e["type"] == "activity_selected" and e["guid"] == g and e["seq"] > exits[g] for e in events) for g in guids)
    checks["loot_handled"] = None if loot_logged is None else loot_logged > 0
    checks["no_gm_or_human_intervention"] = not intervened
    failed = sorted(k for k, v in checks.items() if v is False)
    unknown = sorted(k for k, v in checks.items() if v is None)
    return {"checks": checks, "failed": failed, "unknown": unknown, "passed": not failed and not unknown}


def compute_metrics(capture_dir: Path, spec: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """(metrics, facts). ``facts`` carries validity inputs, problems, scope counts and the lifecycle."""
    d = Path(capture_dir)
    m: dict[str, Any] = {n: None for n in _declared_metrics(spec)}
    m.update({"final_boss_killed": None, "final_boss_kill_logged": None, "loot_grace_logged": None,
              "full_autonomous_success": None, "completion_state": "no_evidence"})
    files = {name: (d / fname).is_file() for name, fname in ident_mod.CHANNELS.items()}
    facts: dict[str, Any] = {"channels": files, "meta": {}, "invalid": [], "inconclusive": [], "channel_health": {},
                             "empty": False, "unsupported": [], "telemetry_warnings": [], "lifecycle": None, "scope": {}, "has_end": False,
                             "final_boss_completion": {"confirmed": False, "telemetry_kill": False, "log_corroborated": None,
                                                       "reasons": []}, "identity": None}
    invalid, inconclusive = facts["invalid"], facts["inconclusive"]
    meta: dict[str, Any] = {}
    cj = d / "capture.json"
    if cj.is_file():
        try:
            loaded = json.loads(cj.read_text(encoding="utf-8"))
            meta = loaded if isinstance(loaded, dict) else {}
            if not meta:
                invalid.append("capture.json is not a JSON object")
        except ValueError:
            invalid.append("capture.json is not valid JSON")
    facts["meta"] = meta
    if not any(files.values()) and not cj.is_file():
        facts["empty"] = True
        return m, facts

    rep = ident_mod.validate_identity(meta, spec)
    invalid.extend(rep.invalid)
    if not rep.usable:
        m["completion_state"] = "invalid_evidence"
        return m, facts
    ident = rep.identity
    facts["identity"] = ident
    guids = set(rep.participants)
    names = {str(p["name"]).lower() for p in rep.participants.values()}
    group, instance, map_id = int(ident["group_id"]), int(ident["instance_id"]), int(ident["map_id"])
    lo, hi = rep.window  # type: ignore[misc]
    off = int(ident["log_utc_offset_minutes"])
    state, tamper = ident_mod.verify_channels(d, rep)
    invalid.extend(tamper)
    facts["channel_health"] = state
    for name, s in state.items():
        if s == "failed":
            inconclusive.append(f"channel {name} failed to collect (recorded by the capture tool)")
        elif s == "truncated":
            inconclusive.append(f"channel {name} is recorded as truncated")
    usable = {n for n, s in state.items() if s in ("usable", "empty")}
    contract = rep.contract

    # --- telemetry ---------------------------------------------------------------------------------------------
    events: list[dict[str, Any]] = []
    counters: dict[tuple[int, str], int] = {}
    tel_ok = False
    if "telemetry" in usable:
        cap = load_telemetry_lenient(d / "telemetry.jsonl")
        if cap["bad_lines"] or cap["torn_tail"]:
            inconclusive.append(f"telemetry.jsonl is truncated or corrupt ({cap['bad_lines']} unparseable line(s), "
                                f"cut-off last line: {cap['torn_tail']})")
        rows = cap["rows"]
        cdict = counters_to_dict(cap["counters"])
        foreign_attempt = any(r.get("scenario_id") != ident["scenario_id"] or _i(r.get("attempt_id")) != ident["attempt_id"]
                              for r in rows + cap["counters"])
        if foreign_attempt:
            invalid.append("telemetry contains rows of another scenario or attempt than the identity block declares")
        lo_ms, hi_ms = int(lo.timestamp() * 1000), int(hi.timestamp() * 1000)
        outside = sum(1 for r in rows if not lo_ms <= _i(r.get("ts_ms")) <= hi_ms)
        if outside:
            invalid.append(f"{outside} telemetry row(s) fall outside the declared run window ±{contract['max_clock_skew_sec']:.0f}s: "
                           "clocks disagree or rows belong to another run")
        prev = None
        for r in sorted(rows, key=lambda r: _i(r.get("seq"))):
            ts = _i(r.get("ts_ms"))
            if prev is not None and ts < prev - int(contract["max_backward_ms"]):
                invalid.append("telemetry timestamps run backwards (more than the allowed jitter) in seq order")
                break
            prev = ts if prev is None else max(prev, ts)
        # Lane C integrity layer (hearthcore/crucible/integrity.py): rebinding, restarts, entry events, drops, clocks.
        # It runs next to the older checks below; a finding from either blocks the capture.
        icx = integrity_mod.RunContext(
            scenario_id=ident["scenario_id"], attempt_id=ident["attempt_id"], participants=frozenset(guids), group_id=group,
            instance_id=instance, map_id=map_id, provenance="synthetic" if ident_mod.is_synthetic(meta) else "live",
            window_ms=(int(rep.start.timestamp() * 1000), int(rep.end.timestamp() * 1000)),
            skew_ms=int(float(contract["max_clock_skew_sec"]) * 1000), max_backward_ms=int(contract["max_backward_ms"]),
            max_rows=int(contract.get("max_rows", integrity_mod.MAX_ROWS_DEFAULT)),
            final_boss_entry=FINAL_BOSS_ENTRY, route_entries=frozenset(route_entries(spec)),
            gm_intervention=bool(ident["gm_intervention"]), human_intervention=bool(ident["human_intervention"]),
            expected_build_revision=ident["build_revision"])
        irep = integrity_mod.check_run(rows, cap["counters"], icx)
        humans = int(cdict.get((0, "_humans_online_max"), 0) or 0)
        facts["integrity"] = {"codes": sorted(irep.codes()), "assisted": irep.assisted, "humans_online_max": humans or None}
        if humans > 0 and not ident["human_intervention"]:
            # The native counter is evidence the operator's declaration did not give: count it as a human intervention.
            ident = {**ident, "human_intervention": True}
            facts["identity"] = ident
        known = {"assisted_run", "synthetic_capture", "assistance_unverified", "assistance_undeclared"}
        invalid.extend(f"integrity: {p.message}" for p in irep.problems if p.severity == "invalid" and p.code not in _LEGACY_COVERED)
        inconclusive.extend(f"integrity: {p.message}" for p in irep.problems
                            if p.severity == "inconclusive" and p.code not in known | _LEGACY_COVERED)
        srep = validate_stream(rows, cdict, scenario_id=ident["scenario_id"], attempt_id=ident["attempt_id"],
                               required_events=REQUIRED_EVENTS)
        if not foreign_attempt:
            inconclusive.extend(f"telemetry: {p}" for p in srep.problems)
        facts["unsupported"] = srep.unsupported
        facts["telemetry_warnings"] = list(srep.warnings)
        if srep.unsupported:
            inconclusive.append(f"build cannot emit required events: {srep.unsupported}")
        allev = derive_events(normalize_rows(rows))
        foreign = [e for e in allev if not _scoped(e, guids, group, instance, map_id)]
        subst = sorted({e["guid"] for e in foreign if e["guid"] not in guids and e["guid"] != 0
                        and e["group_id"] == group and e["instance_id"] == instance})
        if subst:
            invalid.append(f"characters {subst} act in the declared group and instance but are not declared participants "
                           "(substituted or extra party member)")
        events = [e for e in allev if _scoped(e, guids, group, instance, map_id)]
        counters = {(g, k): v for (g, k), v in cdict.items() if g in guids}
        seen = {e["guid"] for e in events} | {g for (g, _k) in counters}
        facts["scope"] = {"rows": len(rows), "events_in_scope": len(events), "events_excluded": len(foreign),
                          "participants_without_rows": sorted(guids - seen)}
        tel_ok = True
        facts["has_end"] = any(e["type"] == "run_end" for e in events)

    def n(t: str) -> int | None:
        return sum(1 for e in events if e["type"] == t) if tel_ok else None

    def csum(key: str, only: set[int] | None = None) -> float | None:
        vals = [v for (g, k), v in counters.items() if k == key and (only is None or g in only)]
        return float(sum(vals)) if vals else None

    roles = {g: p["role"] for g, p in rep.participants.items()}
    tank = {g for g, r in roles.items() if r == "tank"}
    healer = {g for g, r in roles.items() if r == "healer"}
    dps = {g for g, r in roles.items() if r == "damage"}

    # --- logs --------------------------------------------------------------------------------------------------
    pb: list[dict[str, Any]] | None = None
    slow: list[dict[str, Any]] | None = None
    if "playerbots_log" in usable:
        lines = logchannel.read_lines(d / "Playerbots.log")

        def in_window(t: Any) -> bool:
            return lo <= logchannel.log_time_to_utc(t, off) <= hi

        parsed = [e for e in logchannel.parse_playerbots_log(lines) if in_window(e["time"])]

        def log_scope(e: dict[str, Any]) -> bool:
            k, f = e["kind"], e["fields"]
            if k == "boss_kill":
                return f.get("group") == str(group) and f.get("map") == str(map_id)
            if k == "wipe":
                return f.get("instance") == str(instance)
            if k == "opp_final":
                return False
            return (e["bot"] or "").lower() in names

        pb = [e for e in parsed if log_scope(e)]
        slow = [e for e in logchannel.parse_slow_ticks(lines) if in_window(e["time"]) and e["bot"].lower() in names]

    def logn(kind: str) -> int | None:
        return sum(1 for e in pb if e["kind"] == kind) if pb is not None else None

    # --- telemetry-derived metrics --------------------------------------------------------------------------------
    entered = [e for e in events if e["type"] == "dungeon_entered"]
    end = next((e["t"] for e in events if e["type"] == "run_end"), None)
    m["lfg_accepts"] = logn("lfg_accepted")
    m["party_formed_events"] = n("party_formed")
    m["members_entered"] = len({e["guid"] for e in entered}) if tel_ok else None
    m["time_to_entry_sec"] = round(min(e["t"] for e in entered), 1) if entered else None
    m["pulls"] = n("tank_pull")
    m["pulls_without_healer"] = n("pull_without_healer")
    m["healer_tether_waits"] = logn("tether_wait")
    m["healer_not_ready_events"] = n("healer_not_ready")
    m["killorder_decisions"] = logn("killorder")
    m["chain_pulls"] = logn("chain_pull")
    total_taken = csum("damage_taken")
    tank_taken = csum("damage_taken", tank) if tank else None
    m["tank_damage_taken_share"] = round(tank_taken / total_taken, 4) if tank_taken is not None and total_taken else None
    m["damage_done"] = csum("damage_done")
    secs = end if end else (events[-1]["t"] if events else None)
    dd = csum("damage_done", dps) if dps else None
    m["damage_per_member_sec"] = round(dd / len(dps) / secs, 2) if dd is not None and secs else None
    m["pet_damage_done"] = csum("pet_damage_done")
    m["spell_casts"] = csum("spell_casts")
    m["healing_done"] = csum("heal_done")
    hs, hl = csum("hp_samples"), csum("hp_low_samples")
    m["low_health_sample_share"] = round((hl or 0.0) / hs, 4) if hs else None
    ms_, ml = csum("mana_samples"), csum("mana_low_samples")
    m["low_mana_sample_share"] = round((ml or 0.0) / ms_, 4) if ms_ else None
    hm_s, hm_sum = (csum("mana_samples", healer), csum("mana_pct_sum", healer)) if healer else (None, None)
    m["healer_mean_mana_pct"] = round(hm_sum / hm_s, 2) if hm_s and hm_sum is not None else None
    m["stuck_events"] = n("stuck_detected")
    m["nav_failures"] = n("nav_failure")
    m["combat_stuck_lines"] = logn("combat_stuck")
    m["lease_stalls"] = logn("lease_stall")
    m["deaths"] = n("bot_death")
    m["party_wipes"] = n("party_wipe")
    m["wipe_log_lines"] = logn("wipe")
    m["boss_engagements"] = n("boss_engaged")
    killed = [e for e in events if e["type"] == "boss_killed"]
    m["bosses_killed"] = len(killed) if tel_ok else None
    m["distinct_route_bosses_killed"] = len({e["a"] for e in killed} & route_entries(spec)) if tel_ok else None
    boss_lines = [e for e in pb if e["kind"] == "boss_kill" and e["fields"].get("entry") == str(FINAL_BOSS_ENTRY)] \
        if pb is not None else None
    m["final_boss_kill_logged"] = len(boss_lines) if boss_lines is not None else None
    m["loot_grace_logged"] = sum(1 for e in boss_lines if e["fields"].get("loot_grace") == "1") if boss_lines is not None else None
    m["completion_time_sec"] = round(end, 1) if end is not None else None

    # --- live positions ------------------------------------------------------------------------------------------
    if "live_positions" in usable:
        snaps, bad = logchannel.parse_live_positions_ex(d / "live_positions.jsonl")
        if bad:
            inconclusive.append(f"live_positions.jsonl has {bad} unparseable line(s): truncated or corrupt")
        sc: list[dict[str, Any]] = []
        for s in snaps:
            t = s.get("t")
            if isinstance(t, bool) or not isinstance(t, (int, float)) or not lo.timestamp() <= t <= hi.timestamp():
                continue
            sc.append({"t": float(t), "units": [u for u in s["units"] if isinstance(u, dict) and _i(u.get("g")) in guids
                                                 and _i(u.get("m", -1)) == map_id]})
        if snaps and not sc:
            inconclusive.append("every live_positions sample is outside the declared run window")
        m.update(_cohesion(sc, map_id) if sc else {"spread_p95_yd": None, "straggler_sample_share": None, "max_dead_sec": None})

    # --- worldserver cost ------------------------------------------------------------------------------------------
    if "server_log" in usable:
        timed, _untimed = logchannel.parse_tick_diffs_timed(logchannel.read_lines(d / "Server.log"))
        win = [ms for (t, ms) in timed if lo <= logchannel.log_time_to_utc(t, off) <= hi]
        if timed and not win:
            inconclusive.append("Server.log has tick samples but none inside the run window: wrong log clock offset or wrong file")
        for label, share in (("p50", 0.5), ("p95", 0.95), ("p99", 0.99)):
            m[f"tick_diff_{label}_ms"] = logchannel.percentile([float(x) for x in win], share)
        m["tick_diff_max_ms"] = float(max(win)) if win else None
    m["slow_tick_count"] = len(slow) if slow is not None else None
    sp = [float(s["ms"]) for s in slow if s["tag"] == "SlowTickBot"] if slow else []
    m["slow_tick_p95_ms"] = logchannel.percentile(sp, 0.95)

    # --- lifecycle, completion ---------------------------------------------------------------------------------------
    intervened = bool(ident["gm_intervention"] or ident["human_intervention"])
    life = _lifecycle(events, guids, group, route_entries(spec), FINAL_BOSS_ENTRY,
                      m["loot_grace_logged"], intervened) if tel_ok else None
    facts["lifecycle"] = life
    fb = facts["final_boss_completion"]
    if life is not None:
        fb["telemetry_kill"] = any(e["type"] == "boss_killed" and e["a"] == FINAL_BOSS_ENTRY for e in events)
        fb["confirmed"] = bool(life["checks"]["final_boss_confirmed"])
        fb["log_corroborated"] = ((m["final_boss_kill_logged"] or 0) > 0) if m["final_boss_kill_logged"] is not None else None
        if not fb["confirmed"]:
            fb["reasons"].append("no final-boss kill by the declared party in the declared instance, or the party was "
                                 "disbanded / not inside")
        m["final_boss_killed"] = 1 if fb["confirmed"] else 0
    else:
        fb["reasons"].append("telemetry unavailable: a log line alone cannot confirm completion")
    return m, facts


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
    meta, ident = facts["meta"], facts["identity"]
    problems = list(facts["invalid"]) + list(facts["inconclusive"])
    if facts["empty"]:
        validity, state, outcome = "inconclusive", "no_evidence", "missing_telemetry"
        problems.append("capture folder holds no evidence")
    elif facts["invalid"]:
        validity, state, outcome = "invalid", "invalid_evidence", "invalid_evidence"
    elif facts["inconclusive"]:
        validity, state = "inconclusive", "inconclusive"
        health = facts["channel_health"]
        outcome = ("infrastructure_failure" if "failed" in health.values()
                   else "unsupported_environment" if facts["unsupported"] else "missing_telemetry")
    else:
        validity = "valid"
        life = facts["lifecycle"]
        full = bool(life and life["passed"])
        fb = facts["final_boss_completion"]["confirmed"]
        if full:
            state = "completed"
        elif fb:
            state = "final_boss_only"
        elif (metrics["party_wipes"] or 0) > 0 or (metrics["wipe_log_lines"] or 0) > 0:
            state = "wiped"
        elif (metrics["bosses_killed"] or 0) > 0:
            state = "partial"
        else:
            state = "stalled"
        outcome = _OUTCOME[state]
        if ident and (ident["gm_intervention"] or ident["human_intervention"]):
            outcome = "aborted"
    full_success = validity == "valid" and state == "completed"
    metrics["completion_state"] = state
    metrics["full_autonomous_success"] = (1 if full_success else 0) if validity == "valid" else None
    stages = score_stages(spec, metrics)
    if validity != "valid":
        for s in stages:
            s["provisional_verdict"], s["verdict"] = s["verdict"], "no_evidence"
    synthetic = ident_mod.is_synthetic(meta) if meta else False
    if synthetic:
        level = "SYNTHETIC fixture (not gameplay evidence)"
    elif validity == "invalid":
        level = "INVALID evidence (identity or integrity violation; unusable)"
    elif validity == "inconclusive":
        level = "INCONCLUSIVE evidence (incomplete channels or telemetry)"
    else:
        level = "ACTUAL CAPTURE (identity contract satisfied; provenance as recorded)"
    sources = {x["name"]: {"source": x["source"], "channel": x["channel"]} for st in spec["stages"] for x in st["metrics"]}
    chans = (ident or {}).get("channels", {}) if ident else {}
    summary = {"attempt_id": (ident or {}).get("attempt_id"), "scenario_id": (ident or {}).get("scenario_id"),
               "build_revision": (ident or {}).get("build_revision"), "config_hash": (ident or {}).get("config_hash"),
               "group_id": (ident or {}).get("group_id"), "instance_id": (ident or {}).get("instance_id"),
               "gm_intervention": (ident or {}).get("gm_intervention"), "human_intervention": (ident or {}).get("human_intervention"),
               "channel_sha256": {k: (v or {}).get("sha256") for k, v in chans.items()} if isinstance(chans, dict) else {}}
    return {
        "experiment_id": spec["experiment_id"], "capture": str(capture_dir),
        "evidence_level": level, "synthetic": synthetic, "validity": validity,
        "counts_as_evidence": validity == "valid" and not synthetic,
        "problems": problems, "telemetry_warnings": facts["telemetry_warnings"], "channels_present": facts["channels"], "channel_health": facts["channel_health"],
        "identity_summary": summary, "scope": facts["scope"],
        "final_boss_completion": facts["final_boss_completion"], "lifecycle": facts["lifecycle"],
        "full_autonomous_success": full_success,
        "completion_state": state, "outcome_class": outcome,
        "metrics": metrics, "stages": stages, "sources": sources,
    }


def _attach_verdict(out: dict[str, Any], baseline: list[dict[str, Any]], candidate: list[dict[str, Any]], spec: dict[str, Any]) -> None:
    """One of SUPERIOR / NON_INFERIOR / INFERIOR / INCONCLUSIVE / INVALID, with the frozen evaluator hash. The legacy
    ``guard`` and ``guard_exit`` stay for existing callers; the verdict never reads 'no significant change' as equivalence."""
    res = verdict_mod.decide([verdict_mod.summary_from_analysis(a) for a in baseline],
                             [verdict_mod.summary_from_analysis(a) for a in candidate], verdict_mod.plan_from_spec(spec))
    out["verdict"] = res["verdict"]
    out["verdict_detail"] = res
    out["evaluator_sha256"] = res["evaluator_sha256"]


def compare_analyses(baseline: list[dict[str, Any]], candidate: list[dict[str, Any]], *, alpha: float | None = None,
                     min_effect_rel: float = 0.05, spec: dict[str, Any] | None = None) -> dict[str, Any]:
    """Baseline versus candidate with the cost-versus-gameplay guard (exit 3 inconclusive, 4 block, 5 invalid input).

    Gameplay metrics need a PREDECLARED margin (``comparison.margins`` in the spec) and an equivalence-style test: the
    verdict is ``non_inferior`` only when the one-sided confidence bound stays inside the margin. "Not significantly
    different" is never read as "not worse"; without power or margin the verdict is ``inconclusive``.
    Cost metrics keep the permutation test (an improvement claim needs significance AND a material effect).
    """
    if not baseline or not candidate:
        raise ValueError("need analyses on both sides")
    spec = spec or load_spec()
    cmp_spec = spec["comparison"]
    alpha = float(cmp_spec["alpha"] if alpha is None else alpha)
    min_runs = int(cmp_spec["min_runs_per_side"])
    invalid, inconclusive = ident_mod.validate_comparison_set({"baseline": baseline, "candidate": candidate})
    synthetic = any(r["synthetic"] for r in baseline + candidate)
    out: dict[str, Any] = {
        "experiment_id": baseline[0]["experiment_id"], "n_baseline": len(baseline), "n_candidate": len(candidate),
        "synthetic": synthetic, "alpha": alpha, "min_runs_per_side": min_runs,
        "banner": "SYNTHETIC fixture. Not gameplay evidence." if synthetic
        else "ACTUAL CAPTURE (identity contract satisfied; provenance as recorded)",
        "counts_as_evidence": not synthetic and not invalid and not inconclusive,
        "input_findings": {"invalid": invalid, "inconclusive": inconclusive}, "metrics": [],
    }
    if invalid:
        out["guard"] = {"status": "invalid", "findings": ["comparison refused: " + x for x in invalid]}
        out["guard_exit"] = GUARD_EXIT["invalid"]
        out["completion_rate"] = None
        out["correctness_regression"] = None
        _attach_verdict(out, baseline, candidate, spec)
        return out
    b_runs = [r for r in baseline if r["validity"] == "valid"]
    c_runs = [r for r in candidate if r["validity"] == "valid"]
    rate = lambda rs: (sum(1 for r in rs if r["outcome_class"] == "success") / len(rs)) if rs else None
    out["completion_rate"] = {"baseline": rate(baseline), "candidate": rate(candidate)}
    out["correctness_regression"] = bool(b_runs and c_runs and rate(c_runs) < rate(b_runs))

    def gameplay_row(name: str, a: list[float], b: list[float], lower: bool, margin_spec: dict[str, float], *,
                     missing_a: int, missing_b: int) -> dict[str, Any]:
        row: dict[str, Any] = {"metric": name, "point": None, "n_baseline": len(a), "n_candidate": len(b),
                               "kind": "gameplay", "missing_baseline": missing_a, "missing_candidate": missing_b}
        if not a or not b:
            row["verdict"] = "insufficient_data"
            return row
        ma = statistics.fmean(a)
        margin = margin_spec["abs"] if "abs" in margin_spec else abs(ma) * margin_spec["rel"]
        row.update(mean_baseline=round(ma, 4), mean_candidate=round(statistics.fmean(b), 4))
        if margin <= 0:
            row.update(verdict="inconclusive", reason="the predeclared margin resolves to zero for this baseline")
            return row
        worse = (statistics.fmean(b) - ma) if lower else (ma - statistics.fmean(b))
        row["margin"] = margin
        if missing_a or missing_b:
            row["verdict"] = "inconclusive"
            row["reason"] = (f"{missing_a + missing_b} run(s) lack evidence for this metric; dropping them would bias the "
                             "comparison")
            row["observed_degradation_beyond_margin"] = worse >= margin
            return row
        if min(len(a), len(b)) < min_runs:
            row["verdict"] = "insufficient_data"
            row["reason"] = f"fewer than {min_runs} valid runs per side: non-inferiority cannot be shown"
            row["observed_degradation_beyond_margin"] = worse >= margin
            return row
        row.update(noninferiority(a, b, margin=margin, lower_better=lower, alpha=alpha,
                                  rate=(name == "full_autonomous_success_rate")))
        return row

    # success rate is itself a gameplay metric with its own predeclared margin
    sa = [1.0 if r["outcome_class"] == "success" else 0.0 for r in b_runs]
    sb = [1.0 if r["outcome_class"] == "success" else 0.0 for r in c_runs]
    out["metrics"].append(gameplay_row("full_autonomous_success_rate", sa, sb, False,
                                       {"abs": float(cmp_spec["success_rate_margin_abs"])}, missing_a=0, missing_b=0))
    names = sorted({k for r in b_runs + c_runs for k, v in r["metrics"].items()
                    if isinstance(v, (int, float)) and not isinstance(v, bool)})
    for name in names:
        if name not in LOWER_BETTER | HIGHER_BETTER | COST_METRICS:
            continue
        cond = name in CONDITIONAL_ON_SUCCESS
        ra = [r for r in b_runs if not cond or r["full_autonomous_success"]]
        rb = [r for r in c_runs if not cond or r["full_autonomous_success"]]
        a = [float(r["metrics"][name]) for r in ra if r["metrics"].get(name) is not None]
        b = [float(r["metrics"][name]) for r in rb if r["metrics"].get(name) is not None]
        if name in COST_METRICS:
            row: dict[str, Any] = {"metric": name, "point": None, "n_baseline": len(a), "n_candidate": len(b), "kind": "cost"}
            if len(a) < 3 or len(b) < 3:
                row["verdict"] = "insufficient_data"
            else:
                ma, mb = statistics.fmean(a), statistics.fmean(b)
                p = perm_pvalue(a, b, seed=len(a) * 1000 + len(b))
                row.update(mean_baseline=round(ma, 4), mean_candidate=round(mb, 4), p_value=round(p, 5))
                material = (ma != 0 and abs((mb - ma) / ma) >= min_effect_rel) or (ma == 0 and mb != 0)
                row["verdict"] = ("candidate_better" if mb < ma else "candidate_worse") if p < alpha and material \
                    else "no_significant_change"
        else:
            row = gameplay_row(name, a, b, name in LOWER_BETTER, cmp_spec["margins"].get(name) or {"abs": 0.0},
                               missing_a=(0 if cond else len(ra) - len(a)), missing_b=(0 if cond else len(rb) - len(b)))
            if name not in cmp_spec["margins"]:
                row.update(verdict="inconclusive", reason="no predeclared margin for this metric")
            if cond:
                row["conditional_on_full_autonomous_success"] = True
        out["metrics"].append(row)
    out["guard"] = tradeoff_guard(out)
    status = out["guard"]["status"]
    if min(len(b_runs), len(c_runs)) < min_runs and status in {"ok", "warn"}:
        out["guard"]["findings"].append(f"fewer than {min_runs} valid runs per side: a regression of the predeclared size "
                                        "cannot be excluded; collect more runs")
        status = "inconclusive"
    if inconclusive:
        out["guard"]["findings"] += ["input not conclusive: " + x for x in inconclusive]
        if status in {"ok", "warn"}:
            status = "inconclusive"
    out["guard"]["status"] = status
    out["guard_exit"] = GUARD_EXIT[status]
    _attach_verdict(out, baseline, candidate, spec)
    return out
