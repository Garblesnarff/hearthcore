"""Native telemetry: vocabulary, row normalisation, integrity checks and derived gameplay metrics.

The worldserver writes transition events and aggregated counters (docs/crucible/NATIVE_TELEMETRY.md).
This module turns those rows into the event dicts that ``checks.py`` already understands and decides,
without trusting the producer, whether the stream is complete enough to judge a run.

Pure functions, stdlib only. Nothing here talks to the network.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

TELEMETRY_SCHEMA_VERSION = 1

# Same order as CompanionTelemetryLogic::EventType (tests/test_crucible_telemetry_native.py compares both).
EVENT_TYPES = (
    "run_start", "run_end", "bot_login", "bot_logout", "bot_death",
    "activity_selected", "activity_completed", "activity_failed", "activity_interrupted",
    "combat_engaged", "combat_ended", "tank_pull", "healer_ready", "healer_not_ready",
    "lfg_admitted", "party_formed", "party_disbanded", "dungeon_entered", "dungeon_exited",
    "boss_engaged", "boss_killed", "party_wipe", "stuck_detected", "nav_failure",
    "quest_turned_in", "craft_completed", "craft_failed", "order_delivered", "item_equipped",
    "scenario_mark", "door_near", "leg_path",
)

# Aggregate-counter capabilities, bits 32+ of the run_start capability mask. Implemented = emitted by the current hooks.
COUNTER_CAPS = (
    "counter:activity", "counter:nav_yards", "counter:abilities", "counter:damage_healing",
    "counter:decision_cost", "counter:threat", "counter:lease_outcomes", "counter:spell_casts",
    "counter:resource_samples",
)
IMPLEMENTED_COUNTER_CAPS = frozenset({"counter:activity", "counter:nav_yards", "counter:damage_healing",
                                      "counter:spell_casts", "counter:resource_samples"})
CAPABILITIES = frozenset(EVENT_TYPES) | frozenset(COUNTER_CAPS)
# Event types with an emitter in the current worldserver hooks (docs/crucible/NATIVE_HOOKS.md).
IMPLEMENTED_EVENTS = frozenset(EVENT_TYPES) - {"craft_failed", "lfg_admitted"}

# Gameplay metrics derived from telemetry. name -> (direction, group). direction: "lower" or "higher" is better.
GAMEPLAY_METRICS: dict[str, str] = {
    "activity_success_rate": "higher",
    "ability_success_rate": "higher",
    "completion_time_sec": "lower",
    "deaths": "lower",
    "party_wipes": "lower",
    "avoidable_failures": "lower",
    "stuck_events": "lower",
    "nav_failures": "lower",
    "nav_distance_yd": "lower",
    "pulls": "report",
    "pulls_without_healer": "lower",
    "bosses_killed": "higher",
    "quests_completed": "higher",
    "items_crafted": "higher",
    "orders_delivered": "higher",
    "items_equipped": "higher",
    "damage_done": "higher",
    "pet_damage_done": "report",
    "damage_taken": "lower",
    "damage_taken_creature": "report",
    "spell_casts": "report",
    "low_health_sample_share": "lower",
    "low_mana_sample_share": "lower",
    "mean_mana_pct": "report",
    "boss_engagements": "report",
    "healing_done": "higher",
    "resources_spent": "lower",
    "decision_cost_us": "lower",
}

_SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9_.-]{2,63}$")


def readiness(scenario: dict[str, Any]) -> dict[str, Any]:
    """Can the CURRENT worldserver hooks produce what this scenario needs? Static check, no server contact."""
    required = list((scenario.get("native") or {}).get("telemetry_required", []))
    have = IMPLEMENTED_EVENTS | IMPLEMENTED_COUNTER_CAPS | {"pull_without_healer"}
    missing = sorted(r for r in required if r not in have)
    return {"scenario_id": scenario["scenario_id"], "runnable": not missing, "missing_hooks": missing}


def decode_mask(mask: int) -> set[str]:
    """Event types a build can emit, from the ``run_start`` event's ``val_b``."""
    return ({name for i, name in enumerate(EVENT_TYPES) if mask >> i & 1}
            | {name for i, name in enumerate(COUNTER_CAPS) if mask >> (32 + i) & 1})


@dataclass
class TelemetryReport:
    """Integrity verdict for one telemetry stream."""
    problems: list[str] = field(default_factory=list)      # block a verdict: classification missing_telemetry
    unsupported: list[str] = field(default_factory=list)   # event types the build cannot emit
    warnings: list[str] = field(default_factory=list)
    supported: list[str] = field(default_factory=list)
    schema_version: int | None = None
    dropped: int = 0

    @property
    def ok(self) -> bool:
        return not self.problems and not self.unsupported

    def as_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "problems": self.problems, "unsupported": self.unsupported, "warnings": self.warnings,
                "supported": self.supported, "schema_version": self.schema_version, "dropped": self.dropped}


def _i(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def normalize_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Database or JSONL rows -> Crucible event dicts with ``t`` in seconds since ``run_start``."""
    ordered = sorted(rows, key=lambda r: (_i(r.get("seq")), _i(r.get("ts_ms"))))
    start = next((_i(r.get("ts_ms")) for r in ordered if r.get("event_type") == "run_start"), None)
    base = start if start is not None else (_i(ordered[0].get("ts_ms")) if ordered else 0)
    out: list[dict[str, Any]] = []
    for r in ordered:
        ev: dict[str, Any] = {
            "type": str(r.get("event_type")), "t": round((_i(r.get("ts_ms")) - base) / 1000.0, 3),
            "seq": _i(r.get("seq")), "guid": _i(r.get("guid")), "group_id": _i(r.get("group_id")),
            "instance_id": _i(r.get("instance_id")), "map_id": _i(r.get("map_id")),
            "a": _i(r.get("val_a")), "b": _i(r.get("val_b")), "detail": str(r.get("detail") or ""),
            "scenario_id": r.get("scenario_id"), "attempt_id": _i(r.get("attempt_id")),
        }
        for k in ("x", "y", "z"):  # optional position columns (migration 004); None = not recorded
            v = r.get(k)
            if v is not None:
                try:
                    ev[k] = float(v)
                except (TypeError, ValueError):
                    pass
        out.append(ev)
    return out


def derive_events(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Add events that are defined from others. The producer never emits these.

    ``pull_without_healer``: a ``tank_pull`` whose last pull-gate readiness (field ``b``) was 0.
    Unknown readiness (``b == -1``) is not flagged: absence of evidence is not a violation.
    """
    extra: list[dict[str, Any]] = []
    for e in events:
        if e["type"] == "tank_pull" and e.get("b") == 0:
            extra.append({**e, "type": "pull_without_healer", "derived_from": e["seq"]})
    return sorted(events + extra, key=lambda e: (e["t"], e.get("seq", 0)))


def counters_to_dict(counters: Iterable[dict[str, Any]]) -> dict[tuple[int, str], int]:
    return {(_i(c.get("guid")), str(c.get("counter_key"))): _i(c.get("value")) for c in counters}


def validate_stream(rows: list[dict[str, Any]], counters: dict[tuple[int, str], int], *,
                    scenario_id: str | None = None, attempt_id: int | None = None,
                    required_events: Iterable[str] = ()) -> TelemetryReport:
    """Decide whether a stream is complete enough to judge. Never raises."""
    rep = TelemetryReport()
    if not rows:
        rep.problems.append("no telemetry rows")
        return rep
    ordered = sorted(rows, key=lambda r: _i(r.get("seq")))
    starts = [r for r in ordered if r.get("event_type") == "run_start"]
    ends = [r for r in ordered if r.get("event_type") == "run_end"]
    if len(starts) != 1:
        rep.problems.append(f"expected one run_start, found {len(starts)}")
    if not ends:
        rep.problems.append("no run_end: the run was cut short or the server stopped before the attempt ended")
    if starts:
        rep.schema_version = _i(starts[0].get("val_a"))
        if rep.schema_version != TELEMETRY_SCHEMA_VERSION:
            rep.problems.append(f"unsupported telemetry schema {rep.schema_version}")
        rep.supported = sorted(decode_mask(_i(starts[0].get("val_b"))))
    unknown = sorted({str(r.get("event_type")) for r in ordered} - set(EVENT_TYPES))
    if unknown:
        rep.problems.append(f"unknown event types: {unknown}")
    seqs = [_i(r.get("seq")) for r in ordered]
    if len(set(seqs)) != len(seqs):
        rep.problems.append("duplicate seq values")
    elif seqs and seqs != list(range(seqs[0], seqs[0] + len(seqs))):
        gaps = sorted(set(range(seqs[0], seqs[-1] + 1)) - set(seqs))
        rep.problems.append(f"seq gap: {len(gaps)} row(s) missing, first at {gaps[0] if gaps else '?'}")
    elif seqs and seqs[0] != 1:
        rep.problems.append(f"stream starts at seq {seqs[0]}, not 1")
    for r in ordered:
        if scenario_id is not None and r.get("scenario_id") != scenario_id:
            rep.problems.append(f"row for scenario {r.get('scenario_id')!r}, expected {scenario_id!r}")
            break
    if attempt_id is not None and any(_i(r.get("attempt_id")) != attempt_id for r in ordered):
        rep.problems.append("rows from more than one attempt")
    # Boundaries: run_start must be the first row and run_end the last. A row outside them belongs to no run (a producer
    # race at begin/end) and the stream cannot say where the attempt starts or stops.
    if len(starts) == 1 and ordered[0] is not starts[0]:
        rep.problems.append("rows precede run_start: the attempt start boundary is ambiguous")
    if ends and ordered[-1] is not ends[-1]:
        rep.problems.append("rows follow run_end: the attempt end boundary is ambiguous")
    dropped = sum(v for (g, k), v in counters.items() if g == 0 and k in ("_dropped_ring", "_dropped_rowcap"))
    rep.dropped = dropped
    if dropped:
        rep.problems.append(f"{dropped} event(s) were dropped by the producer (ring full or row cap)")
    if counters.get((0, "_counter_overflow"), 0):
        rep.problems.append("counter key cap reached: aggregate counters are incomplete")
    if counters.get((0, "_accum_dropped"), 0):
        rep.problems.append(f"{counters[(0, '_accum_dropped')]} combat accumulator row(s) were dropped: "
                            "damage/healing/spell totals are incomplete")
    for key, what in (("_rate_limited", "rate-limited"), ("_deduped", "deduplicated")):
        if counters.get((0, key), 0):
            rep.warnings.append(f"{counters[(0, key)]} non-milestone event(s) were {what} by the producer: counts of pulls, "
                                "deaths, stuck, navigation and activity events are lower bounds")
    emitted = counters.get((0, "_emitted"))
    # Rows handed to the async DB queue (not acknowledged by the DB). Older producers wrote it as _flushed_rows.
    flushed = counters.get((0, "_handed_to_db"), counters.get((0, "_flushed_rows")))
    if emitted is not None and flushed is not None and flushed != emitted:
        rep.problems.append(f"producer emitted {emitted} rows but only {flushed} were handed to the database")
    seq_max = counters.get((0, "_seq_max"))
    if seq_max is not None and ordered and seq_max != max(_i(r.get("seq")) for r in ordered):
        rep.problems.append(f"producer's last seq is {seq_max}, database's highest seq is "
                            f"{max(_i(r.get('seq')) for r in ordered)}: rows are missing at the end")
    if emitted is None:
        rep.problems.append("integrity counter _emitted missing (run was not closed with 'telemetry end')")
    elif emitted != len(ordered):
        rep.problems.append(f"producer reports {emitted} emitted rows, database has {len(ordered)}")
    # A wipe without group and instance cannot be told from a proximity coincidence (issue #44).
    for r in ordered:
        if r.get("event_type") == "party_wipe" and not (_i(r.get("group_id")) and _i(r.get("instance_id"))):
            rep.warnings.append(f"party_wipe seq {_i(r.get('seq'))} lacks group/instance id: ambiguous")
    if rep.supported:
        rep.unsupported = sorted(e for e in required_events if e not in rep.supported and e not in ("pull_without_healer",))
    elif starts:
        rep.problems.append("run_start carries no capability mask")
    # derived event needs its source
    if "pull_without_healer" in set(required_events) and rep.supported and "tank_pull" not in rep.supported:
        rep.unsupported = sorted(set(rep.unsupported) | {"tank_pull"})
    return rep


def derive_metrics(events: list[dict[str, Any]], counters: dict[tuple[int, str], int] | None = None, *,
                   duration_sec: float | None = None) -> dict[str, float | None]:
    """Gameplay metrics from events and counters. ``None`` means there is no basis, never zero by default."""
    counters = counters or {}
    out: dict[str, float | None] = {k: None for k in GAMEPLAY_METRICS}
    if not events:
        return out

    def n(t: str) -> int:
        return sum(1 for e in events if e["type"] == t)

    done, failed = n("activity_completed"), n("activity_failed")
    out["activity_success_rate"] = round(done / (done + failed), 4) if done + failed else None
    end = next((e["t"] for e in events if e["type"] == "run_end"), None)
    out["completion_time_sec"] = float(end) if end is not None else (float(duration_sec) if duration_sec else None)
    out["deaths"] = n("bot_death")
    out["party_wipes"] = n("party_wipe")
    pwh = n("pull_without_healer")
    out["pulls"] = n("tank_pull")
    out["pulls_without_healer"] = pwh
    out["avoidable_failures"] = pwh + failed + n("nav_failure")
    out["stuck_events"] = n("stuck_detected")
    out["nav_failures"] = n("nav_failure")
    out["bosses_killed"] = n("boss_killed")
    out["quests_completed"] = n("quest_turned_in")
    out["items_crafted"] = n("craft_completed")
    out["orders_delivered"] = n("order_delivered")
    out["items_equipped"] = n("item_equipped")

    def csum(key: str) -> float | None:
        vals = [v for (g, k), v in counters.items() if k == key and g != 0]
        return float(sum(vals)) if vals else None

    out["nav_distance_yd"] = csum("nav_yards")
    out["damage_done"] = csum("damage_done")
    out["healing_done"] = csum("heal_done")
    out["pet_damage_done"] = csum("pet_damage_done")
    out["damage_taken"] = csum("damage_taken")
    out["damage_taken_creature"] = csum("damage_taken_creature")
    out["spell_casts"] = csum("spell_casts")
    out["boss_engagements"] = n("boss_engaged") or None
    hp_s, hp_l = csum("hp_samples"), csum("hp_low_samples")
    out["low_health_sample_share"] = round((hp_l or 0.0) / hp_s, 4) if hp_s else None
    m_s, m_l, m_sum = csum("mana_samples"), csum("mana_low_samples"), csum("mana_pct_sum")
    out["low_mana_sample_share"] = round((m_l or 0.0) / m_s, 4) if m_s else None
    out["mean_mana_pct"] = round(m_sum / m_s, 2) if m_s and m_sum is not None else None
    out["resources_spent"] = csum("copper_spent")
    out["decision_cost_us"] = csum("decision_us")
    attempts = sum(v for (g, k), v in counters.items() if k.startswith("spell:") and k.endswith(":attempt"))
    oks = sum(v for (g, k), v in counters.items() if k.startswith("spell:") and k.endswith(":ok"))
    out["ability_success_rate"] = round(oks / attempts, 4) if attempts else None
    return out


# ---- loading ---------------------------------------------------------------------------------------------------

def load_capture(directory: str | Path) -> dict[str, Any]:
    """Read an exported capture directory: ``telemetry.jsonl`` (+ optional ``benchmark.json``, ``capture.json``)."""
    d = Path(directory)
    tj = d / "telemetry.jsonl"
    if not tj.is_file():
        raise FileNotFoundError(f"{tj} not found")
    rows, counters = [], []
    for line in tj.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        obj = json.loads(line)
        kind = obj.pop("kind", "event")
        (counters if kind == "counter" else rows).append(obj)
    meta = json.loads((d / "capture.json").read_text(encoding="utf-8")) if (d / "capture.json").is_file() else {}
    art = json.loads((d / "benchmark.json").read_text(encoding="utf-8")) if (d / "benchmark.json").is_file() else None
    return {"rows": rows, "counters": counters, "meta": meta, "benchmark": art}


def load_telemetry_lenient(path: str | Path) -> dict[str, Any]:
    """Read ``telemetry.jsonl`` without ever raising on bad content.

    Returns rows, counters and ``bad_lines`` (lines that are not a JSON object). A file that does not end with a newline
    has a cut-off last line: ``torn_tail`` is True. Both mean the capture is incomplete."""
    rows: list[dict[str, Any]] = []
    counters: list[dict[str, Any]] = []
    bad = 0
    raw = Path(path).read_bytes().decode("utf-8", errors="replace")
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if not isinstance(obj, dict):
            bad += 1
            continue
        kind = obj.pop("kind", "event")
        (counters if kind == "counter" else rows).append(obj)
    return {"rows": rows, "counters": counters, "bad_lines": bad, "torn_tail": bool(raw) and not raw.endswith("\n")}


def fetch_telemetry(scenario_id: str, attempt_id: int, sql_exec: Callable[[str], list[list[str]]]) -> dict[str, Any]:
    """Read one attempt through a read-only SQL callable (``hearthcore.bridge.run_sql`` in production).

    Only two fixed SELECT statements are built; the identifiers are validated first, so nothing user supplied
    reaches SQL unchecked.
    """
    if not _SAFE_ID.match(scenario_id):
        raise ValueError("invalid scenario id")
    attempt = int(attempt_id)
    if not 0 <= attempt <= 2**31:
        raise ValueError("invalid attempt id")
    ev_cols = ("scenario_id", "attempt_id", "seq", "ts_ms", "event_type", "guid", "group_id", "instance_id",
               "map_id", "val_a", "val_b", "detail", "x", "y", "z")
    erows = sql_exec(f"SELECT {', '.join(ev_cols)} FROM companion_telemetry_events "
                     f"WHERE scenario_id = '{scenario_id}' AND attempt_id = {attempt} ORDER BY seq")
    crows = sql_exec("SELECT guid, counter_key, value FROM companion_telemetry_counters "
                     f"WHERE scenario_id = '{scenario_id}' AND attempt_id = {attempt}")
    return {"rows": [dict(zip(ev_cols, r)) for r in erows],
            "counters": [{"guid": r[0], "counter_key": r[1], "value": r[2]} for r in crows],
            "meta": {"scenario_id": scenario_id, "attempt_id": attempt, "source": "mysql"}, "benchmark": None}


def dump_capture(capture: dict[str, Any], directory: str | Path) -> Path:
    d = Path(directory)
    d.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps({**r, "kind": "event"}, sort_keys=True) for r in capture["rows"]]
    lines += [json.dumps({**c, "kind": "counter"}, sort_keys=True) for c in capture["counters"]]
    (d / "telemetry.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (d / "capture.json").write_text(json.dumps(capture.get("meta", {}), sort_keys=True, indent=1) + "\n", encoding="utf-8")
    if capture.get("benchmark"):
        (d / "benchmark.json").write_text(json.dumps(capture["benchmark"], sort_keys=True) + "\n", encoding="utf-8")
    return d
