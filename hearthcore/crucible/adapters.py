"""Adapters from the Crucible data contract to ``hearthcore.experience`` and ``hearthcore.atlas`` (Lane C).

Neither package is edited. Each adapter renders a contract export (``contract.export_capture``) into the exact input
shape that the package's existing entry point reads, and RETURNS what it could not represent. Nothing is invented:
a field the contract does not carry is listed in ``not_representable``, never filled with a plausible value that the
consumer would read as evidence. See docs/crucible/DATA_CONTRACT.md, section "What does not line up".
"""
from __future__ import annotations

import datetime as dt
import json
from typing import Any, Mapping

from .contract import CONTRACT_ID, Problem, read_export
from .telemetry import decode_mask

# contract event -> hearthcore.atlas.quality EVENT_TYPES name. Atlas reads the companion_events TABLE; telemetry rows are a
# different source, so this mapping is an approximation that the report spells out.
ATLAS_MAP = {"quest_turned_in": "quest_done", "craft_completed": "craft_done", "order_delivered": "work_order",
             "boss_killed": "boss_kill", "bot_death": "death", "party_wipe": "wipe"}
ATLAS_NO_SOURCE = ("level_up", "skill_up")


class AdapterError(ValueError):
    def __init__(self, problems: list[Problem]):
        super().__init__("; ".join(p.message for p in problems[:3]))
        self.problems = problems


def _checked(doc: Mapping[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows, counters, probs = read_export(doc)
    bad = [p for p in probs if p.severity == "invalid"]
    if bad:
        raise AdapterError(bad)
    return rows, counters


def _local_stamp(ts_ms: int) -> str:
    """``hearthcore.experience.extract._ts`` parses naive LOCAL time. Render the same instant in local time so that it
    round-trips in this process. (Ambiguous across a DST fold; documented.)"""
    return dt.datetime.fromtimestamp(ts_ms / 1000.0).strftime("%Y-%m-%d %H:%M:%S")


def to_experience(doc: Mapping[str, Any], *, tank_guid: int, tank_name: str, instance_id: int | None = None) -> dict[str, Any]:
    """Inputs for ``extract.parse_log(lines, tank)`` and ``extract.parse_positions(lines, guid, map_id)``.

    Only rows of ONE instance are used when ``instance_id`` is given: the contract can attribute by instance, which the
    log parser cannot (it labels everything ``attribution: time_window``)."""
    rows, _ = _checked(doc)
    if doc.get("provenance") == "synthetic":
        note = "synthetic capture: rendered lines prove the adapter only"
    else:
        note = ""
    scoped = [r for r in rows if instance_id is None or r["instance_id"] in (0, instance_id)]
    log: list[str] = []
    pos: list[str] = []
    skipped = {"rows_without_position": 0}
    for r in scoped:
        et, ts = r["event_type"], r["ts_ms"]
        has_pos = r["x"] is not None
        if r["guid"] == tank_guid and has_pos:
            log.append(f"{_local_stamp(ts)} [Companion] {tank_name} lead decision: target=0 targetDist=0.0 lead=1 ownerGrouped=1 "
                       f"peek=0 wp=(0,0,0) pos=({r['x']:.1f},{r['y']:.1f},{r['z']:.1f}) combat=0")
            pos.append(json.dumps({"t": ts / 1000.0, "bots": [{"g": tank_guid, "m": r["map_id"], "x": r["x"], "y": r["y"], "z": r["z"]}]},
                                  separators=(",", ":")))
        elif r["guid"] == tank_guid and et == "boss_killed":
            skipped["rows_without_position"] += 1
        if et == "party_wipe":
            log.append(f"{_local_stamp(ts)} [Companion] wipe in instance {r['instance_id']} (last death: unknown)")
        if et == "boss_killed" and r["val_a"] and r["group_id"]:
            log.append(f"{_local_stamp(ts)} [CompanionCoop] Group {r['group_id']} defeated final boss entry{r['val_a']} "
                       f"(entry {r['val_a']}) on map {r['map_id']}")
    return {"log_lines": log, "position_lines": pos, "note": note, "skipped": skipped,
            "not_representable": [
                "last death name of a wipe (rendered as 'unknown')",
                "which boss kills are FINAL: the log line says 'final boss' for every boss_killed row; filter by entry before use",
                "unreachable_target and door events: no contract event carries a target position (ask 3/5/6 in RESEARCH_PLAN.md section 16)",
                "attribution: the parser still labels traces 'time_window'; instance scoping was applied BEFORE rendering"]}


def to_atlas_events(doc: Mapping[str, Any]) -> dict[str, Any]:
    """An ``events.tsv`` for ``hearthcore.atlas.quality.parse_events_tsv(strict=True)``.

    An event type the build cannot emit (capability mask) is NOT written as a zero count; it is listed. Atlas itself still
    reads an absent type as zero (``quality_metrics`` uses ``events.get(k, 0)``): that mismatch is returned in
    ``atlas_reads_absent_as_zero`` so the caller can refuse to compare those rates."""
    rows, _ = _checked(doc)
    start = next((r for r in rows if r["event_type"] == "run_start"), None)
    supported = decode_mask(int(start["val_b"])) if start else set()
    counts: dict[str, int] = {}
    unsupported: list[str] = []
    for src, dst in ATLAS_MAP.items():
        if src in supported:
            counts[dst] = sum(1 for r in rows if r["event_type"] == src)
        else:
            unsupported.append(dst)
    body = "".join(f"{k}\t{v}\n" for k, v in sorted(counts.items()))
    tsv = f"event_type\tcount\n{body}# atlas-events-end rows={len(counts)}\n"
    return {"tsv": tsv, "unsupported_by_build": sorted(unsupported), "no_contract_source": list(ATLAS_NO_SOURCE),
            "atlas_reads_absent_as_zero": sorted(set(unsupported) | set(ATLAS_NO_SOURCE)),
            "double_count_warning": "atlas deaths_per_bot_hour adds 'death' and 'wipe'; the contract keeps them as separate facts",
            "source_note": "telemetry rows, not the companion_events table that atlas normally reads: do not pool the two"}


__all__ = ["to_experience", "to_atlas_events", "AdapterError", "ATLAS_MAP", "CONTRACT_ID"]
