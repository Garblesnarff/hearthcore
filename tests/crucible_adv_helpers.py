"""Helpers for the adversarial Crucible tests. Each attack edits a capture folder the way an accident or a mistake would.

The helpers only touch plain files, so the same attacks run against any version of the analysis code.
``reseal`` re-computes channel hashes after an edit when the identity contract exists, so a test can model
"consistent but wrong evidence" (hash matches) as well as "tampered evidence" (hash mismatch, no reseal).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable

from hearthcore.crucible import deadmines_fixture as fx

TANK, HEALER = 101, 102
PARTICIPANTS = tuple(fx.ROLES)
FOREIGN_GUID = 901
GROUP, INSTANCE, MAP = 7, 55, 36


def reseal(d: Path | str) -> None:
    try:
        from hearthcore.crucible import identity
    except ImportError:  # old code: nothing to re-seal
        return
    getattr(identity, "reseal_capture", lambda p: None)(Path(d))


def read_rows(d: Path | str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    ev, ct = [], []
    for line in (Path(d) / "telemetry.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        o = json.loads(line)
        (ct if o.get("kind") == "counter" else ev).append(o)
    return ev, ct


def write_rows(d: Path | str, ev: list[dict[str, Any]], ct: list[dict[str, Any]], *, fix_emitted: bool = True) -> None:
    ev.sort(key=lambda r: r["seq"])
    if fix_emitted:
        for c in ct:
            if c["counter_key"] in ("_emitted", "_handed_to_db", "_flushed_rows") and c["guid"] == 0:
                c["value"] = len(ev)
            if c["counter_key"] == "_seq_max" and c["guid"] == 0:
                c["value"] = max((r["seq"] for r in ev), default=0)
    lines = [json.dumps({**r, "kind": "event"}, sort_keys=True) for r in ev]
    lines += [json.dumps({**c, "kind": "counter"}, sort_keys=True) for c in ct]
    (Path(d) / "telemetry.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


def edit_rows(d: Path | str, fn: Callable[[list, list], None], *, seal: bool = True, fix_emitted: bool = True) -> None:
    ev, ct = read_rows(d)
    fn(ev, ct)
    write_rows(d, ev, ct, fix_emitted=fix_emitted)
    if seal:
        reseal(d)


def add_event(ev: list[dict[str, Any]], etype: str, *, guid: int, group_id: int = GROUP, instance_id: int = INSTANCE,
              map_id: int = MAP, a: int = 0, b: int = 0, dt_ms: int | None = None) -> dict[str, Any]:
    last = max(ev, key=lambda r: r["seq"])
    prev_ts = max(r["ts_ms"] for r in ev)
    row = {"scenario_id": last["scenario_id"], "attempt_id": last["attempt_id"], "seq": last["seq"] + 1,
           "ts_ms": prev_ts + 1 if dt_ms is None else prev_ts + dt_ms, "event_type": etype, "guid": guid, "group_id": group_id,
           "instance_id": instance_id, "map_id": map_id, "val_a": a, "val_b": b, "detail": ""}
    ev.append(row)
    return row


def edit_capture_json(d: Path | str, fn: Callable[[dict[str, Any]], None], *, seal: bool = False) -> None:
    p = Path(d) / "capture.json"
    meta = json.loads(p.read_text(encoding="utf-8"))
    fn(meta)
    p.write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    if seal:
        reseal(d)


def append_log(d: Path | str, name: str, lines: list[str], *, seal: bool = True) -> None:
    p = Path(d) / name
    p.write_text(p.read_text(encoding="utf-8") + "\n".join(lines) + "\n", encoding="utf-8")
    if seal:
        reseal(d)


def log_time(d: Path | str, offset_sec: float = 0.0) -> str:
    """A server-log timestamp inside the run (offset from the fixture's run start) in the capture's log clock."""
    import datetime as dt
    base = dt.datetime(2026, 1, 1, 20, 0, 0) + dt.timedelta(seconds=offset_sec)
    return base.strftime("%Y-%m-%d %H:%M:%S")
