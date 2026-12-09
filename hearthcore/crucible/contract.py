"""Versioned DATA CONTRACT for Crucible telemetry captures (Lane C).

One definition of what a capture is, shared by the Crucible evidence checks, ``hearthcore.experience`` and
``hearthcore.atlas`` (through ``hearthcore.crucible.adapters``; those packages are not edited).

Versioning
  ``CONTRACT_VERSION`` is the version of THIS contract. It is not the native ``run_start.val_a`` schema number
  (``telemetry.TELEMETRY_SCHEMA_VERSION``); the two move independently and every exported capture records both.
  Rules: a new OPTIONAL field or event type is a minor addition and keeps the version; a new REQUIRED field, a unit
  change or a changed meaning bumps it. A capture that carries a higher version than this module knows is refused.

Old captures keep validating. Position, party, revision, boot and pull-kind columns are OPTIONAL and nullable. ``None``
means "not recorded". It never means zero: a position of (0, 0, 0) is a place, ``None`` is an absence.

Pure functions, stdlib only, no network.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping

from .telemetry import EVENT_TYPES, TELEMETRY_SCHEMA_VERSION

CONTRACT_VERSION = 1
CONTRACT_ID = f"crucible-telemetry-contract/{CONTRACT_VERSION}"
PROVENANCE = ("live", "synthetic")

# Event types that the contract knows but the current native build does NOT emit. They are the asks for Lane A
# (docs/crucible/EVIDENCE_INTEGRITY.md). A capture that lacks them is valid but cannot prove what they would prove.
RESERVED_EVENT_TYPES = ("gm_command", "human_joined", "loot_received", "server_restart")
ALL_EVENT_TYPES = tuple(EVENT_TYPES) + RESERVED_EVENT_TYPES

PULL_KINDS = ("normal", "chain")
MAX_ROWS_DEFAULT = 50_000  # native Telemetry.MaxRows default; the build may configure up to 200000 (record it in meta)

# Integrity counters, guid 0. Never gameplay evidence.
INTEGRITY_COUNTERS = ("_emitted", "_flushed_rows", "_dropped_ring", "_dropped_rowcap", "_counter_overflow",
                      "_accum_dropped", "_rate_limited", "_deduped")
# Requested from native, optional today.
RESERVED_COUNTERS = ("_seq_max", "_dropped_total")

_HEX16 = re.compile(r"\A[0-9a-f]{16}\Z")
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
    # ---- optional, nullable: absent in old captures, requested from native ----
    FieldSpec("x", "float", False, "yards, world", "X position of the actor (or of the boss for boss_killed). None = not recorded."),
    FieldSpec("y", "float", False, "yards, world", "Y position. None = not recorded."),
    FieldSpec("z", "float", False, "yards, world", "Z position. None = not recorded."),
    FieldSpec("party_sig", "str", False, "-", "First 16 lowercase hex chars of sha256 over the sorted decimal member guids joined by ','."),
    FieldSpec("build_revision", "str", False, "-", "Build revision that emitted the row (core + module).", None, 64),
    FieldSpec("boot_id", "str", False, "-", "Changes on every worldserver start. A change inside one attempt is a restart.", None, 64),
    FieldSpec("realm_id", "int", False, "-", "Realm id of the worldserver that emitted the row (run_start/run_end at least). Proves where a capture was made.", 0),
    FieldSpec("pull_kind", "str", False, "-", "tank_pull only: 'normal' or 'chain'. None = not attributed."),
    FieldSpec("is_human", "int", False, "0/1", "1 when the actor is a human player, 0 for a bot. None = not recorded."),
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
    ps = row.get("party_sig")
    if isinstance(ps, str) and not _HEX16.match(ps):
        out.append(Problem("bad_value", "invalid", "party_sig must be 16 lowercase hex characters", seq, "party_sig"))
    pk = row.get("pull_kind")
    if pk is not None and pk not in PULL_KINDS:
        out.append(Problem("bad_value", "invalid", f"pull_kind must be one of {PULL_KINDS} or null", seq, "pull_kind"))
    if row.get("is_human") not in (None, 0, 1) or isinstance(row.get("is_human"), bool):
        out.append(Problem("bad_value", "invalid", "is_human must be 0, 1 or null", seq, "is_human"))
    sc = row.get("scenario_id")
    if isinstance(sc, str) and not _SCENARIO.match(sc):
        out.append(Problem("bad_value", "invalid", "scenario_id must match [a-z0-9_.-]{3,64}", seq, "scenario_id"))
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
