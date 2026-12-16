"""Analyse a real run from FILES, with no database (Lane C).

A real run happens on the Acer. Lane A (not Crucible) dumps one attempt there with read-only SELECTs (see
``docs/crucible/DUMP_ROUTE.md``) and copies three files here:

  events.tsv    header row + one line per companion_telemetry_events row, ORDER BY seq
  counters.tsv  header row + one line per companion_telemetry_counters row
  dump.json     sidecar: scenario_id, attempt_id, source, dumped_at, row counts, sha256 of both files

This module reads them, refuses anything that does not match the sidecar, and returns the SAME capture object that
``telemetry.fetch_telemetry`` returns (rows, counters, meta). It never opens a network connection or a database.
Format: ``mysql --batch`` output (tab separated; NULL is the text NULL, only legal in x, y, z; backslash escapes
\\t \\n \\r \\0 \\\\ in text).
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

DUMP_SCHEMA = "crucible-dump/1"
SOURCE = "acer-production"
# Exact column order of the tables on master (ops/sql/companion_schema.sql, migration 004 + x,y,z).
EVENT_COLUMNS = ("id", "scenario_id", "attempt_id", "seq", "ts_ms", "event_type", "guid", "group_id", "instance_id",
                 "map_id", "val_a", "val_b", "detail", "x", "y", "z")
COUNTER_COLUMNS = ("scenario_id", "attempt_id", "guid", "counter_key", "value")
_INT_EVENT = ("id", "attempt_id", "seq", "ts_ms", "guid", "group_id", "instance_id", "map_id", "val_a", "val_b")
_SIDECAR_KEYS = ("schema", "scenario_id", "attempt_id", "source", "dumped_at", "events_file", "counters_file",
                 "events_rows", "counters_rows", "events_sha256", "counters_sha256")
_HEX = re.compile(r"\A[0-9a-f]{64}\Z")
_SAFE_ID = re.compile(r"\A[a-z0-9_.-]{3,64}\Z")
_ESC = {"t": "\t", "n": "\n", "r": "\r", "0": "\0", "\\": "\\"}


class DumpError(ValueError):
    """The dump cannot be used. The analysis does not start."""


def _unescape(s: str) -> str:
    if "\\" not in s:
        return s
    out, i = [], 0
    while i < len(s):
        c = s[i]
        if c == "\\" and i + 1 < len(s) and s[i + 1] in _ESC:
            out.append(_ESC[s[i + 1]])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _int(v: str, col: str, where: str) -> int:
    if not re.fullmatch(r"-?\d{1,20}", v):
        raise DumpError(f"{where}: column {col} is not an integer: {v!r}")
    return int(v)


def _read_tsv(path: Path, columns: tuple[str, ...]) -> list[list[str]]:
    data = path.read_bytes()
    if not data:
        raise DumpError(f"{path.name} is empty (no header row)")
    if not data.endswith(b"\n"):
        raise DumpError(f"{path.name} does not end with a newline: the file is cut off")
    try:
        lines = data.decode("utf-8").split("\n")[:-1]
    except UnicodeDecodeError as exc:
        raise DumpError(f"{path.name} is not UTF-8: {exc}") from None
    if tuple(lines[0].rstrip("\r").split("\t")) != columns:
        raise DumpError(f"{path.name} header must be exactly: {chr(9).join(columns)}")
    out = []
    for n, line in enumerate(lines[1:], 2):
        cells = line.rstrip("\r").split("\t")
        if len(cells) != len(columns):
            raise DumpError(f"{path.name} line {n}: {len(cells)} columns, expected {len(columns)}")
        out.append(cells)
    return out


def read_sidecar(directory: str | Path) -> dict[str, Any]:
    p = Path(directory) / "dump.json"
    if not p.is_file():
        raise DumpError("dump.json (the sidecar) is missing: without it nothing proves which attempt these files are or that they are whole")
    try:
        side = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise DumpError(f"dump.json is not valid JSON: {exc}") from None
    if not isinstance(side, dict):
        raise DumpError("dump.json must be a JSON object")
    missing = [k for k in _SIDECAR_KEYS if k not in side]
    if missing:
        raise DumpError(f"dump.json lacks {missing}")
    if side["schema"] != DUMP_SCHEMA:
        raise DumpError(f"dump.json schema is {side['schema']!r}, this reader handles {DUMP_SCHEMA!r}")
    if side["source"] != SOURCE:
        raise DumpError(f"dump.json source must be {SOURCE!r}, got {side['source']!r}")
    if not (isinstance(side["scenario_id"], str) and _SAFE_ID.match(side["scenario_id"])):
        raise DumpError("dump.json scenario_id is not a valid scenario id")
    if not (isinstance(side["attempt_id"], int) and not isinstance(side["attempt_id"], bool) and side["attempt_id"] > 0):
        raise DumpError("dump.json attempt_id must be a positive integer")
    for k in ("events_rows", "counters_rows"):
        if not (isinstance(side[k], int) and not isinstance(side[k], bool) and side[k] >= 0):
            raise DumpError(f"dump.json {k} must be a non-negative integer")
    for k in ("events_sha256", "counters_sha256"):
        if not (isinstance(side[k], str) and _HEX.match(side[k])):
            raise DumpError(f"dump.json {k} must be a lowercase sha256 hex digest")
    for k in ("events_file", "counters_file"):
        if side[k] != Path(str(side[k])).name or not side[k]:
            raise DumpError(f"dump.json {k} must be a plain file name in the dump directory")
    if "sidecar_sha256" not in side and any(k in side for k in ("participants", "lifecycle_state", "classes")):
        raise DumpError("dump.json has run keys but no sidecar_sha256: possible tampering")
    if "sidecar_sha256" in side:
        got_h = side["sidecar_sha256"]
        if not (isinstance(got_h, str) and _HEX.match(got_h)):
            raise DumpError("dump.json sidecar_sha256 must be a lowercase sha256 hex digest")
        payload = {k: v for k, v in side.items() if k != "sidecar_sha256"}
        want_h = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        if got_h != want_h:
            raise DumpError(f"dump.json sidecar_sha256 mismatch ({got_h} != {want_h}): sidecar metadata changed after dump")
    return side


def read_dump(directory: str | Path) -> dict[str, Any]:
    """Validate the three files against each other and return ``{"rows", "counters", "meta", "benchmark"}``.

    Raises ``DumpError`` for a missing sidecar or file, a hash or row-count mismatch, a wrong header, an unparsable
    line, or a row of another scenario or attempt. A dump that is whole but describes a damaged RUN (rows missing in the
    producer's stream) is NOT refused here: the integrity checks decide that."""
    d = Path(directory)
    side = read_sidecar(d)
    ev_path, ct_path = d / side["events_file"], d / side["counters_file"]
    for p in (ev_path, ct_path):
        if not p.is_file():
            raise DumpError(f"{p.name} is missing")
    for p, key in ((ev_path, "events_sha256"), (ct_path, "counters_sha256")):
        got = sha256_file(p)
        if got != side[key]:
            raise DumpError(f"{p.name} sha256 {got} does not match the sidecar ({side[key]}): the file changed after the dump")
    ev_cells, ct_cells = _read_tsv(ev_path, EVENT_COLUMNS), _read_tsv(ct_path, COUNTER_COLUMNS)
    if len(ev_cells) != side["events_rows"]:
        raise DumpError(f"{ev_path.name} has {len(ev_cells)} rows, the sidecar says {side['events_rows']}")
    if len(ct_cells) != side["counters_rows"]:
        raise DumpError(f"{ct_path.name} has {len(ct_cells)} rows, the sidecar says {side['counters_rows']}")
    rows = []
    for n, cells in enumerate(ev_cells, 2):
        where = f"{ev_path.name} line {n}"
        r: dict[str, Any] = {}
        for col, v in zip(EVENT_COLUMNS, cells):
            if col in _INT_EVENT:
                r[col] = _int(v, col, where)
            elif col in ("x", "y", "z"):
                if v == "NULL":
                    r[col] = None
                else:
                    try:
                        r[col] = float(v)
                    except ValueError:
                        raise DumpError(f"{where}: column {col} is not a number or NULL: {v!r}") from None
            else:
                r[col] = _unescape(v)
        if r["scenario_id"] != side["scenario_id"] or r["attempt_id"] != side["attempt_id"]:
            raise DumpError(f"{where}: row belongs to {r['scenario_id']}/{r['attempt_id']}, the sidecar says {side['scenario_id']}/{side['attempt_id']}")
        r.pop("id")
        rows.append(r)
    counters = []
    for n, cells in enumerate(ct_cells, 2):
        where = f"{ct_path.name} line {n}"
        c = {"scenario_id": _unescape(cells[0]), "attempt_id": _int(cells[1], "attempt_id", where), "guid": _int(cells[2], "guid", where),
             "counter_key": _unescape(cells[3]), "value": _int(cells[4], "value", where)}
        if c["scenario_id"] != side["scenario_id"] or c["attempt_id"] != side["attempt_id"]:
            raise DumpError(f"{where}: counter belongs to {c['scenario_id']}/{c['attempt_id']}, the sidecar says {side['scenario_id']}/{side['attempt_id']}")
        counters.append({"guid": c["guid"], "counter_key": c["counter_key"], "value": c["value"]})
    meta = {"scenario_id": side["scenario_id"], "attempt_id": side["attempt_id"], "source": side["source"],
            "dumped_at": side["dumped_at"], "provenance": "live", "dump_sha256": {"events": side["events_sha256"], "counters": side["counters_sha256"]}}
    return {"rows": rows, "counters": counters, "meta": meta, "benchmark": None}


def analyze_dump(dump_dir: str | Path, out_dir: str | Path, *, identity: dict[str, Any] | None = None,
                 participants: frozenset[int] = frozenset(), gm_help: bool | None = None,
                 human_help: bool | None = None) -> dict[str, Any]:
    """Dump files -> capture folder (the layout ``export-telemetry`` writes) -> contract check -> integrity -> Deadmines.

    ``identity`` is the operator's identity block (what ``deadmines-finalize`` writes). Without it the Deadmines analysis
    cannot run (it needs participants, group, instance and the declared build) and only the integrity checks do.
    ``gm_help`` / ``human_help`` are the operator's declarations; left None the run stays INCONCLUSIVE ("nobody declared")."""
    from . import integrity
    from .contract import validate_capture
    from .telemetry import dump_capture
    cap = read_dump(dump_dir)               # raises DumpError: nothing is analysed
    if identity is not None:
        cap["meta"]["identity"] = identity
    out = dump_capture(cap, out_dir)
    problems = validate_capture(cap["rows"], cap["counters"], provenance="live")
    res: dict[str, Any] = {"capture": str(out), "provenance": "live", "rows": len(cap["rows"]), "counters": len(cap["counters"]),
                           "contract_problems": [p.as_dict() for p in problems if p.severity != "warning"]}
    if identity is not None:
        from .deadmines import analyze_capture
        a = analyze_capture(out)
        res["deadmines"] = {k: a.get(k) for k in ("validity", "completion_state", "outcome_class", "evidence_level", "problems")}
        res["valid_and_conclusive"] = a.get("validity") == "valid"
    else:
        ctx = integrity.RunContext(scenario_id=cap["meta"]["scenario_id"], attempt_id=cap["meta"]["attempt_id"],
                                   participants=participants, provenance="live",
                                   gm_intervention=gm_help, human_intervention=human_help)
        rep = integrity.check_run(cap["rows"], cap["counters"], ctx)
        res["integrity"] = {"attempt_state": rep.attempt_state, "valid": rep.valid, "conclusive": rep.conclusive, "legacy": rep.legacy,
                            "problems": [p.as_dict() for p in rep.problems], "facts": {k: v.as_dict() for k, v in rep.facts.items()}}
        res["deadmines"] = {"run": False, "reason": "no identity block: pass --identity (the file deadmines-finalize writes) to run the Deadmines analysis"}
        res["valid_and_conclusive"] = rep.valid and rep.conclusive and not res["contract_problems"]
    return res


def write_sidecar(directory: str | Path, scenario_id: str, attempt_id: int, dumped_at: str, *,
                  participants: Any = None, lifecycle_state: str | None = None,
                  classes: dict[str, int] | None = None) -> Path:
    """Write ``dump.json`` for the two files in ``directory`` (counts the lines, hashes the bytes). Reads files only.

    Optional ``participants`` (non-empty distinct positive GUIDs), ``lifecycle_state`` (final opportunity
    lifecycle string, e.g. ``completed (boss_killed:e639:b7:l4)`` or ``aborted (stalled)``), and ``classes``
    (mapping of ``"<guid>"`` -> WoW class id 1..11) are recorded in ``dump.json`` so ``summarize-run --participants auto``,
    ``check-run``, and ``wipe-forensics`` need no operator flags.

    Run it on the dump directory right after the SELECTs finish. It trusts the files as they are: it cannot tell
    that a SELECT was cut off, the integrity checks do that."""
    d = Path(directory)
    counts = {}
    for name in ("events.tsv", "counters.tsv"):
        p = d / name
        if not p.is_file():
            raise DumpError(f"{name} is missing in {d}")
        counts[name] = p.read_bytes().count(b"\n") - 1
    side: dict[str, Any] = {
        "schema": DUMP_SCHEMA, "scenario_id": scenario_id, "attempt_id": int(attempt_id), "source": SOURCE,
        "dumped_at": dumped_at, "events_file": "events.tsv", "counters_file": "counters.tsv",
        "events_rows": counts["events.tsv"], "counters_rows": counts["counters.tsv"],
        "events_sha256": sha256_file(d / "events.tsv"), "counters_sha256": sha256_file(d / "counters.tsv"),
    }
    if participants is not None:
        plist = list(participants)
        if not plist or any(not isinstance(g, int) or isinstance(g, bool) or g <= 0 for g in plist) or len(set(plist)) != len(plist):
            raise DumpError("participants must be a non-empty list of distinct positive integers")
        side["participants"] = sorted(plist)
    if lifecycle_state is not None:
        if not isinstance(lifecycle_state, str) or not lifecycle_state.strip():
            raise DumpError("lifecycle_state must be a non-empty string")
        side["lifecycle_state"] = lifecycle_state.strip()
    if classes is not None:
        if not isinstance(classes, dict) or not classes:
            raise DumpError("classes must be a non-empty dict of guid -> class_id")
        clean_cls: dict[str, int] = {}
        for k, v in classes.items():
            ks = str(k).strip()
            if not re.fullmatch(r"[1-9][0-9]{0,9}", ks) or not isinstance(v, int) or isinstance(v, bool) or not (1 <= v <= 11):
                raise DumpError(f"invalid classes entry {k!r}: {v!r}")
            clean_cls[ks] = v
        side["classes"] = dict(sorted(clean_cls.items(), key=lambda kv: int(kv[0])))
    if any(k in side for k in ("participants", "lifecycle_state", "classes")):
        side["sidecar_sha256"] = hashlib.sha256(
            json.dumps(side, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    out = d / "dump.json"
    out.write_text(json.dumps(side, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return out
