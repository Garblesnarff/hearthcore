"""Versioned DATA CONTRACT for Crucible telemetry captures (Lane C).

One definition of what a capture is, shared by the Crucible evidence checks, ``hearthcore.experience`` and
``hearthcore.atlas`` (through ``hearthcore.crucible.adapters``; those packages are not edited).

Versioning
  ``CONTRACT_VERSION`` is the version of THIS contract. It is not the native ``run_start.val_a`` schema number
  (``telemetry.TELEMETRY_SCHEMA_VERSION``); the two move independently and every exported capture records both.
  Rules: a new OPTIONAL field or event type is a minor addition and keeps the version; a new REQUIRED field, a unit
  change or a changed meaning bumps it. A capture that carries a higher version than this module knows is refused.

Contract 2 = the telemetry that was actually built (#283). Old captures keep validating: x, y, z are optional and nullable, and
everything else rides in existing fields (run_start/run_end ``detail`` = ``schema1|rev=..|core=..|realm=..|boot=..``,
``party_formed.detail`` = party signature, ``tank_pull.detail`` = normal|chain) or in guid-0 counters. ``None`` means "not
recorded". It never means zero: a position of (0, 0, 0) is a place, ``None`` is an absence. A human flag and a GM-command row
do NOT exist natively (no free event bit): ``counters["_humans_online_max"]`` is the partial substitute.

Pure functions, stdlib only, no network.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .telemetry import EVENT_TYPES, TELEMETRY_SCHEMA_VERSION

CONTRACT_VERSION = 2
CONTRACT_ID = f"crucible-telemetry-contract/{CONTRACT_VERSION}"
PROVENANCE = ("live", "synthetic")

# Event types the contract accepts but NO native build emits. Native event types are bits 0-31 of the run_start mask and all
# 32 are taken (door_near = 30, leg_path = 31, static_assert in CompanionTelemetryLogic.h), so these need a schema-2 mask.
# They are NOT AVAILABLE. A capture will not contain them today; the checks that would use them are exercised on synthetic rows only.
RESERVED_EVENT_TYPES = ("gm_command", "human_joined")
ALL_EVENT_TYPES = tuple(EVENT_TYPES) + RESERVED_EVENT_TYPES

PULL_KINDS = ("normal", "chain")   # tank_pull.detail; producers before #283 left it empty
MAX_ROWS_DEFAULT = 50_000          # native Telemetry.MaxRows default; configurable up to 200000 (record it in meta)
MAX_ABS_COORD = 1e7                # native writes NULL for a coordinate above this (CompanionTelemetryLogic.h)

# Guid-0 integrity counters written at run_end, ALWAYS, also when 0 (CompanionTelemetry.cpp, AddAlways). A producer from
# before #283 wrote only the non-zero ones and called _handed_to_db "_flushed_rows".
INTEGRITY_COUNTERS = ("_emitted", "_deduped", "_rate_limited", "_dropped_ring", "_dropped_rowcap", "_dropped_total",
                      "_counter_overflow", "_accum_dropped", "_handed_to_db", "_seq_max", "_humans_online_max")
LEGACY_COUNTER_NAMES = {"_handed_to_db": "_flushed_rows"}
# Per-guid counter used as reward evidence (items received from loot or a won roll while a run is active).
REWARD_COUNTER = "loot_items"

_SCENARIO = re.compile(r"\A[a-z0-9_.-]{3,64}\Z")


@dataclass(frozen=True)
class FieldSpec:
    name: str
    kind: str          # int | float | str
    required: bool
    unit: str
    doc: str
    minimum: float | None = None
    max_len: int | None = None


ROW_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("scenario_id", "str", True, "-", "Experiment id, [a-z0-9_.-]{3,64}."),
    FieldSpec("attempt_id", "int", True, "-", "Attempt counter chosen by the GM at `telemetry begin`.", 0),
    FieldSpec("seq", "int", True, "-", "Per-attempt row sequence, 1-based, gap-free in a complete capture.", 1),
    FieldSpec("ts_ms", "int", True, "ms since Unix epoch, UTC", "Worldserver wall clock when the row was emitted.", 0),
    FieldSpec("event_type", "str", True, "-", "One of ALL_EVENT_TYPES."),
    FieldSpec("guid", "int", True, "-", "Character guid, 0 for run-level rows.", 0),
    FieldSpec("group_id", "int", True, "-", "Group id, 0 when none.", 0),
    FieldSpec("instance_id", "int", True, "-", "Instance id, 0 when none.", 0),
    FieldSpec("map_id", "int", True, "-", "Map id, 0 when none.", 0),
    FieldSpec("val_a", "int", True, "per event, see NATIVE_TELEMETRY.md", "First payload number."),
    FieldSpec("val_b", "int", True, "per event, see NATIVE_TELEMETRY.md", "Second payload number."),
    FieldSpec("detail", "str", True, "-", "Short text, at most 96 characters.", None, 96),
    # ---- optional, nullable: migration 004 (#283). NULL = not recorded, never 0. All three or none.
    FieldSpec("x", "float", False, "yards, world", "X. Set on boss_killed (the boss), tank_pull (the tank), party_wipe (last member to die), nav_failure/door_near/leg_path (the bot)."),
    FieldSpec("y", "float", False, "yards, world", "Y. None = not recorded."),
    FieldSpec("z", "float", False, "yards, world", "Z. None = not recorded."),
)
COUNTER_FIELDS: tuple[FieldSpec, ...] = (
    FieldSpec("guid", "int", True, "-", "Character guid, 0 for integrity counters.", 0),
    FieldSpec("counter_key", "str", True, "-", "Counter name, at most 48 characters.", None, 48),
    FieldSpec("value", "int", True, "per counter", "Counter value, non-negative.", 0),
)
OPTIONAL_ROW_FIELDS = tuple(f.name for f in ROW_FIELDS if not f.required)
REQUIRED_ROW_FIELDS = tuple(f.name for f in ROW_FIELDS if f.required)
_ROW_SPEC = {f.name: f for f in ROW_FIELDS}


@dataclass(frozen=True)
class Problem:
    """A typed finding. ``severity``: invalid (cannot be evidence), inconclusive (cannot be judged),
    excluded (valid data, but not allowed in this evidence class, for example assisted runs), warning (caveat)."""
    code: str
    severity: str
    message: str
    seq: int | None = None
    field: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "severity": self.severity, "message": self.message, "seq": self.seq, "field": self.field}


class ContractError(ValueError):
    """The capture violates the contract. ``problems`` lists every finding."""

    def __init__(self, problems: list[Problem]):
        super().__init__("; ".join(f"{p.code}: {p.message}" for p in problems[:5]))
        self.problems = problems


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _check_value(spec: FieldSpec, v: Any) -> str | None:
    if v is None:
        return None if not spec.required else "is null"
    if spec.kind == "int":
        if not _is_int(v):
            return f"must be an integer, got {type(v).__name__}"
    elif spec.kind == "float":
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return "must be a finite number"
    elif spec.kind == "str":
        if not isinstance(v, str):
            return f"must be a string, got {type(v).__name__}"
        if spec.max_len is not None and len(v) > spec.max_len:
            return f"is longer than {spec.max_len} characters"
    if spec.minimum is not None and spec.kind in ("int", "float") and v < spec.minimum:
        return f"must be >= {spec.minimum}"
    return None


def validate_row(row: Mapping[str, Any]) -> list[Problem]:
    out: list[Problem] = []
    seq = row.get("seq") if _is_int(row.get("seq")) else None
    for spec in ROW_FIELDS:
        if spec.name not in row:
            if spec.required:
                out.append(Problem("missing_field", "invalid", f"required field {spec.name} is missing", seq, spec.name))
            continue
        err = _check_value(spec, row[spec.name])
        if err:
            out.append(Problem("bad_value", "invalid", f"{spec.name} {err}", seq, spec.name))
    et = row.get("event_type")
    if isinstance(et, str) and et not in ALL_EVENT_TYPES:
        out.append(Problem("unknown_event_type", "invalid", f"event type {et!r} is not in the contract", seq, "event_type"))
    if et == "tank_pull" and row.get("detail") not in (None, "") + PULL_KINDS:
        out.append(Problem("bad_value", "invalid", f"tank_pull detail must be one of {PULL_KINDS} or empty (older producer)", seq, "detail"))
    sc = row.get("scenario_id")
    if isinstance(sc, str) and not _SCENARIO.match(sc):
        out.append(Problem("bad_value", "invalid", "scenario_id must match [a-z0-9_.-]{3,64}", seq, "scenario_id"))
    for k in ("x", "y", "z"):
        v = row.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) > MAX_ABS_COORD:
            out.append(Problem("bad_value", "invalid", f"{k} is beyond +-{MAX_ABS_COORD:g}: the producer writes NULL there", seq, k))
    # x, y, z are all-or-none: a half position cannot be placed.
    present = [row.get(k) is not None for k in ("x", "y", "z")]
    if any(present) and not all(present):
        out.append(Problem("partial_position", "invalid", "x, y and z must be all present or all null", seq, "x"))
    return out


def validate_counter(c: Mapping[str, Any]) -> list[Problem]:
    out: list[Problem] = []
    for spec in COUNTER_FIELDS:
        if spec.name not in c:
            out.append(Problem("missing_field", "invalid", f"counter field {spec.name} is missing", None, spec.name))
            continue
        err = _check_value(spec, c[spec.name])
        if err:
            out.append(Problem("bad_value", "invalid", f"counter {c.get('counter_key')!r}: {spec.name} {err}", None, spec.name))
    return out


def validate_capture(rows: Iterable[Mapping[str, Any]], counters: Iterable[Mapping[str, Any]] = (), *,
                     contract_version: int | None = None, provenance: str | None = None) -> list[Problem]:
    """Structural validation only (types, ranges, vocabulary). Evidence-integrity rules live in ``integrity.py``.
    Returns every problem; an empty list means the capture is contract-valid."""
    out: list[Problem] = []
    if contract_version is not None and contract_version != CONTRACT_VERSION:
        out.append(Problem("unsupported_contract_version", "invalid",
                           f"capture has contract version {contract_version!r}, this module reads {CONTRACT_VERSION}"))
    if provenance is not None and provenance not in PROVENANCE:
        out.append(Problem("bad_provenance", "invalid", f"provenance must be one of {PROVENANCE}, got {provenance!r}"))
    n = 0
    for r in rows:
        n += 1
        if not isinstance(r, Mapping):
            out.append(Problem("bad_row", "invalid", f"row {n} is not an object"))
            continue
        out.extend(validate_row(r))
    if n == 0:
        out.append(Problem("no_rows", "inconclusive", "the capture has no event rows"))
    for c in counters:
        out.extend(validate_counter(c) if isinstance(c, Mapping) else [Problem("bad_row", "invalid", "counter is not an object")])
    return out


def normalize_row(row: Mapping[str, Any]) -> dict[str, Any]:
    """Every contract field present; optional ones default to ``None`` (never 0)."""
    out = {f.name: row.get(f.name) for f in ROW_FIELDS}
    for f in ROW_FIELDS:
        if f.required and f.name not in row:
            out[f.name] = None
    if out["detail"] is None and "detail" not in row:
        out["detail"] = ""
    return out


def export_capture(rows: Iterable[Mapping[str, Any]], counters: Iterable[Mapping[str, Any]], *, provenance: str,
                   meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The one export every consumer reads. Validates first and refuses an invalid capture (``ContractError``).

    ``provenance`` is mandatory and is 'live' or 'synthetic'. It is stamped on the capture, never inferred."""
    rows = [dict(r) for r in rows]
    counters = [dict(c) for c in counters]
    problems = [p for p in validate_capture(rows, counters, provenance=provenance) if p.severity != "warning"]
    blocking = [p for p in problems if p.severity in ("invalid",)]
    if blocking:
        raise ContractError(blocking)
    return {
        "contract": CONTRACT_ID, "contract_version": CONTRACT_VERSION, "native_schema_version": TELEMETRY_SCHEMA_VERSION,
        "provenance": provenance, "meta": dict(meta or {}),
        "rows": [normalize_row(r) for r in sorted(rows, key=lambda r: (r["seq"], r["ts_ms"]))],
        "counters": [{"guid": c["guid"], "counter_key": c["counter_key"], "value": c["value"]} for c in counters],
    }


def read_export(doc: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[Problem]]:
    """Read an exported capture back: (rows, counters, problems)."""
    probs: list[Problem] = []
    if doc.get("contract") != CONTRACT_ID:
        probs.append(Problem("unsupported_contract_version", "invalid",
                             f"expected {CONTRACT_ID!r}, got {doc.get('contract')!r}"))
    rows, counters = list(doc.get("rows") or []), list(doc.get("counters") or [])
    probs += validate_capture(rows, counters, contract_version=doc.get("contract_version"), provenance=doc.get("provenance"))
    return rows, counters, probs


def contract_table() -> list[dict[str, Any]]:
    """Machine-readable field table. ``docs/crucible/DATA_CONTRACT.md`` is checked against it by a test."""
    return [{"name": f.name, "kind": f.kind, "required": f.required, "unit": f.unit, "doc": f.doc} for f in ROW_FIELDS]
