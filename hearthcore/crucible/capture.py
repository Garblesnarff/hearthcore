"""Bounded, filtered evidence capture for one Deadmines attempt (replaces ``cp`` of whole server logs).

Why: copying ``Playerbots.log`` and ``Server.log`` whole puts every player's chat-adjacent lines, account and IP
fragments and weeks of old attempts into the evidence folder, and lets an old boss kill pass for this run's.
Instead:

  ``begin``     records the run start (UTC), and for each source log its inode, size and byte offset;
  ``finalize``  reads ONLY the bytes appended since ``begin`` (hard cap), keeps ONLY the lines the analysis can use
                (recognised line kinds of the five declared characters / their group, map and instance, inside the
                window), writes those, and records in ``capture.json`` an identity block with, per channel, the status
                (collected | empty | failed | truncated), the source byte range, the sha256 of the source range and of
                the written file.

Nothing here touches a database, a server or the network. Pure stdlib.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
from pathlib import Path
from typing import Any

from . import identity, logchannel
from .telemetry import load_telemetry_lenient

DEFAULT_MAX_LOG_BYTES = 64 * 1024 * 1024
_DIFF_LINE = re.compile(r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d .*Update time diff:\s*\d+")


class CaptureError(RuntimeError):
    """The capture cannot be made honestly. Nothing is written as 'collected'."""


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def begin(out_dir: str | Path, *, playerbots_log: str | Path | None, server_log: str | Path | None,
          now: dt.datetime | None = None) -> dict[str, Any]:
    """Record the start boundary. Call immediately before ``.companion telemetry begin``."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    rec: dict[str, Any] = {"start_wall": (now or _utcnow()).isoformat(), "logs": {}}
    for name, src in (("playerbots_log", playerbots_log), ("server_log", server_log)):
        p = Path(src) if src else None
        if p and p.is_file():
            st = p.stat()
            rec["logs"][name] = {"path": str(p), "inode": st.st_ino, "offset": st.st_size}
        else:
            rec["logs"][name] = {"path": str(p) if p else None, "inode": None, "offset": None}
    (out / "begin.json").write_text(json.dumps(rec, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    return rec


def _read_range(src: Path, start: dict[str, Any], max_bytes: int) -> tuple[bytes, dict[str, Any]]:
    """Bytes appended since ``begin``. Returns (data, record) with status failed/truncated/collected set by the caller."""
    rec: dict[str, Any] = {"source_byte_range": None}
    if start.get("offset") is None or not src.is_file():
        return b"", {**rec, "status": "failed", "reason": "source log missing at begin or finalize"}
    st = src.stat()
    if st.st_ino != start["inode"] or st.st_size < start["offset"]:
        return b"", {**rec, "status": "failed", "reason": "source log was rotated or truncated during the run"}
    end = min(st.st_size, start["offset"] + max_bytes)
    with open(src, "rb") as f:
        f.seek(start["offset"])
        data = f.read(end - start["offset"])
    rec["source_byte_range"] = [start["offset"], start["offset"] + len(data)]
    rec["source_bytes_read"] = len(data)
    rec["status"] = "truncated" if end < st.st_size else "collected"
    if rec["status"] == "truncated":
        rec["reason"] = f"run produced more than {max_bytes} log bytes; the rest was not read"
    return data, rec


def keep_playerbots_line(line: str, names: set[str], group: int, instance: int, map_id: int) -> bool:
    ev = logchannel.parse_playerbots_log([line])
    if ev:
        e = ev[0]
        k, f = e["kind"], e["fields"]
        if k == "boss_kill":
            return f.get("group") == str(group) and f.get("map") == str(map_id)
        if k == "wipe":
            return f.get("instance") == str(instance)
        if k == "opp_final":
            return False
        return (e["bot"] or "").lower() in names
    slow = logchannel.parse_slow_ticks([line])
    return bool(slow) and slow[0]["bot"].lower() in names


def _extract(data: bytes, keep: Any, lo: dt.datetime, hi: dt.datetime, offset_min: int) -> tuple[list[str], int]:
    kept: list[str] = []
    n = 0
    for raw in data.decode("utf-8", errors="replace").splitlines():
        n += 1
        m = logchannel._LINE.match(raw)
        if not m:
            continue
        try:
            when = logchannel.log_time_to_utc(dt.datetime.fromisoformat(m[1]), offset_min)
        except ValueError:
            continue
        if lo <= when <= hi and keep(raw):
            kept.append(raw)
    return kept, n


def finalize(out_dir: str | Path, *, participants: list[dict[str, Any]], build_revision: str, config_hash: str,
             gm_intervention: bool, human_intervention: bool, log_utc_offset_minutes: int,
             positions_src: str | Path | None, scenario_id: str = "deadmines-autonomous", map_id: int = 36,
             max_log_bytes: int = DEFAULT_MAX_LOG_BYTES, skew_sec: float = 120.0,
             now: dt.datetime | None = None, origin: str = "worldserver_log_extract") -> dict[str, Any]:
    """Write the identity block and the bounded channel files. ``telemetry.jsonl`` must already be exported."""
    out = Path(out_dir)
    b = json.loads((out / "begin.json").read_text(encoding="utf-8"))
    start = identity.parse_wall(b["start_wall"])
    if start is None:
        raise CaptureError("begin.json has no valid start_wall")
    tel = out / "telemetry.jsonl"
    guids = {int(p["guid"]) for p in participants}
    names = {str(p["name"]).lower() for p in participants}
    chans: dict[str, dict[str, Any]] = {}
    group = instance = None
    end = now or _utcnow()
    if tel.is_file():
        cap = load_telemetry_lenient(tel)
        rows = cap["rows"]
        scopes = {(int(r.get("group_id") or 0), int(r.get("instance_id") or 0), int(r.get("map_id") or 0))
                  for r in rows if r.get("event_type") == "dungeon_entered" and int(r.get("guid") or 0) in guids}
        if len(scopes) == 1:
            group, instance, mp = next(iter(scopes))
            if mp != map_id:
                raise CaptureError(f"participants entered map {mp}, expected {map_id}")
        elif len(scopes) > 1:
            raise CaptureError(f"participants entered more than one group/instance/map: {sorted(scopes)}")
        ends = [int(r["ts_ms"]) for r in rows if r.get("event_type") == "run_end" and "ts_ms" in r]
        if ends:
            end = dt.datetime.fromtimestamp(max(ends) / 1000.0, dt.timezone.utc)
        chans["telemetry"] = {"status": "collected" if rows else "empty", "origin": "mysql_export", "file": "telemetry.jsonl",
                              "rows": len(rows)}
        if cap["bad_lines"] or cap["torn_tail"]:
            chans["telemetry"]["status"] = "truncated"
    else:
        chans["telemetry"] = {"status": "failed", "origin": "mysql_export", "file": "telemetry.jsonl", "reason": "export produced no file"}
    if group is None or instance is None:
        raise CaptureError("no participant has a dungeon_entered event: the group and instance cannot be established "
                           "(record this attempt as a failed attempt by hand; it cannot be a valid capture)")
    skew = dt.timedelta(seconds=skew_sec)
    lo, hi = start - skew, end + skew
    keepers = {"playerbots_log": lambda ln: keep_playerbots_line(ln, names, group, instance, map_id),
               "server_log": lambda ln: bool(_DIFF_LINE.match(ln))}
    files = {"playerbots_log": "Playerbots.log", "server_log": "Server.log"}
    for name in ("playerbots_log", "server_log"):
        src = (b["logs"].get(name) or {})
        data, rec = _read_range(Path(src["path"]) if src.get("path") else Path("/nonexistent"), src, max_log_bytes)
        rec.update(origin=origin, file=files[name], filter="declared characters + group + map + instance, run window")
        if rec["status"] != "failed":
            kept, n = _extract(data, keepers[name], lo, hi, log_utc_offset_minutes)
            (out / files[name]).write_text("".join(x + "\n" for x in kept), encoding="utf-8")
            rec.update(lines_read=n, lines_kept=len(kept), source_sha256=_sha(data))
            if not kept and rec["status"] == "collected":
                rec["status"] = "empty"
        chans[name] = rec
    pos = Path(positions_src) if positions_src else None
    if pos and pos.is_file():
        snaps, bad = logchannel.parse_live_positions_ex(pos)
        kept_snaps = []
        for s in snaps:
            t = s.get("t")
            if isinstance(t, (int, float)) and not isinstance(t, bool) and lo.timestamp() <= t <= hi.timestamp():
                kept_snaps.append({"t": t, "units": [u for u in s["units"] if isinstance(u, dict)
                                                     and int(u.get("g", 0) or 0) in guids]})
        (out / "live_positions.jsonl").write_text("".join(json.dumps(s, separators=(",", ":")) + "\n" for s in kept_snaps),
                                                  encoding="utf-8")
        chans["live_positions"] = {"status": ("truncated" if bad else "collected" if kept_snaps else "empty"),
                                   "origin": "sample-live-positions", "file": "live_positions.jsonl",
                                   "lines_read": len(snaps) + bad, "lines_kept": len(kept_snaps),
                                   "filter": "declared characters only; other players' positions are dropped"}
    else:
        chans["live_positions"] = {"status": "failed", "origin": "sample-live-positions", "file": "live_positions.jsonl",
                                   "reason": "no sampler output"}
    cj = out / "capture.json"
    meta = json.loads(cj.read_text(encoding="utf-8")) if cj.is_file() else {}
    meta["synthetic"] = False
    meta["identity"] = {
        "schema": identity.IDENTITY_SCHEMA, "build_revision": build_revision, "config_hash": config_hash,
        "attempt_id": int(meta.get("attempt_id", 0)) or _attempt_from_rows(tel), "scenario_id": scenario_id,
        "participants": [{"guid": int(p["guid"]), "role": p["role"], "name": p["name"]} for p in participants],
        "group_id": group, "map_id": map_id, "instance_id": instance,
        "start_wall": start.isoformat(), "end_wall": end.isoformat(),
        "log_utc_offset_minutes": log_utc_offset_minutes, "gm_intervention": gm_intervention,
        "human_intervention": human_intervention, "synthetic": False, "channels": chans}
    cj.write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    identity.reseal_capture(out)
    return json.loads(cj.read_text(encoding="utf-8"))["identity"]


def _attempt_from_rows(tel: Path) -> int:
    if not tel.is_file():
        return 0
    for r in load_telemetry_lenient(tel)["rows"]:
        if r.get("attempt_id"):
            return int(r["attempt_id"])
    return 0


def _sha(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def flush_complete(out_dir: str | Path) -> tuple[bool, str]:
    """Is the exported telemetry complete? The server flushes asynchronously after ``telemetry end``, so an export made
    too early has fewer rows than the producer's own ``_emitted`` count. Returns (complete, reason)."""
    tel = Path(out_dir) / "telemetry.jsonl"
    if not tel.is_file():
        return False, "no telemetry export"
    cap = load_telemetry_lenient(tel)
    emitted = [int(c["value"]) for c in cap["counters"] if c.get("counter_key") == "_emitted" and int(c.get("guid") or 0) == 0]
    if not emitted:
        return False, "integrity counter _emitted not exported yet (the server flushes asynchronously)"
    if emitted[0] != len(cap["rows"]):
        return False, f"producer emitted {emitted[0]} rows, export has {len(cap['rows'])}: export again after the flush"
    if not any(r.get("event_type") == "run_end" for r in cap["rows"]):
        return False, "no run_end row yet"
    return True, "complete"


def env_flag(name: str) -> bool:
    """A mandatory 0/1 declaration. No default: the operator must say it."""
    v = os.environ.get(name)
    if v not in ("0", "1"):
        raise CaptureError(f"set {name}=0 or {name}=1 explicitly (was GM or human help given during the run?)")
    return v == "1"
