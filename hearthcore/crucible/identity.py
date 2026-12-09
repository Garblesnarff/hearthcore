"""Strict experiment-identity contract for Deadmines captures.

A capture folder is evidence only if ``capture.json`` carries an ``identity`` block that says exactly WHICH build,
configuration, attempt, five characters, group, map instance and time window the files belong to, and how each evidence
channel was collected. Everything here is pure stdlib and never touches the network.

Rules (see docs/crucible/EXPERIMENT_IDENTITY.md):
  * Missing or malformed mandatory identity            -> INVALID   (never success)
  * A channel file that does not match its recorded hash/size -> INVALID (tampered, substituted or re-used)
  * A channel that failed, was truncated or is incomplete   -> INCONCLUSIVE (never success)
  * Any synthetic origin on any channel taints the whole capture: it never counts as evidence.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

IDENTITY_SCHEMA = 1
CHANNELS: dict[str, str] = {"telemetry": "telemetry.jsonl", "playerbots_log": "Playerbots.log",
                            "server_log": "Server.log", "live_positions": "live_positions.jsonl"}
STATUSES = ("collected", "empty", "failed", "truncated")
USABLE = ("collected", "empty")
ROLES = ("tank", "healer", "damage")
MANDATORY = ("build_revision", "config_hash", "attempt_id", "scenario_id", "participants", "group_id", "map_id",
             "instance_id", "start_wall", "end_wall", "log_utc_offset_minutes", "gm_intervention", "human_intervention",
             "channels")
DEFAULT_CONTRACT = {"max_clock_skew_sec": 120.0, "max_backward_ms": 2000, "max_run_hours": 6.0}
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


@dataclass
class IdentityReport:
    invalid: list[str] = field(default_factory=list)
    inconclusive: list[str] = field(default_factory=list)
    identity: dict[str, Any] = field(default_factory=dict)
    start: dt.datetime | None = None
    end: dt.datetime | None = None
    contract: dict[str, Any] = field(default_factory=lambda: dict(DEFAULT_CONTRACT))

    @property
    def usable(self) -> bool:
        return not self.invalid and bool(self.identity)

    @property
    def participants(self) -> dict[int, dict[str, Any]]:
        return {int(p["guid"]): p for p in self.identity.get("participants", [])} if self.usable else {}

    @property
    def window(self) -> tuple[dt.datetime, dt.datetime] | None:
        if not self.usable or not self.start or not self.end:
            return None
        skew = dt.timedelta(seconds=float(self.contract["max_clock_skew_sec"]))
        return self.start - skew, self.end + skew


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_wall(value: Any) -> dt.datetime | None:
    """ISO-8601 with an explicit UTC offset. A naive time is rejected: it cannot be placed on the timeline."""
    if not isinstance(value, str):
        return None
    try:
        t = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo is not None and t.utcoffset() is not None else None


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_identity(meta: dict[str, Any], spec: dict[str, Any]) -> IdentityReport:
    """Structural validation of ``capture.json['identity']`` against the experiment spec. Never raises."""
    rep = IdentityReport()
    rep.contract = {**DEFAULT_CONTRACT, **(spec.get("identity_contract") or {})}
    ident = meta.get("identity") if isinstance(meta, dict) else None
    if not isinstance(ident, dict) or not ident:
        rep.invalid.append("capture.json has no identity block: the capture cannot be tied to a build, attempt or party")
        return rep
    rep.identity = ident
    bad = rep.invalid.append
    for key in MANDATORY:
        if key not in ident or ident[key] is None:
            bad(f"identity.{key} is missing")
    if rep.invalid:
        return rep
    if ident.get("schema", IDENTITY_SCHEMA) != IDENTITY_SCHEMA:
        bad(f"unsupported identity schema {ident.get('schema')!r}")
    if not (isinstance(ident["build_revision"], str) and len(ident["build_revision"].strip()) >= 7):
        bad("identity.build_revision must be a revision string of at least 7 characters")
    if not (isinstance(ident["config_hash"], str) and _HEX64.match(ident["config_hash"])):
        bad("identity.config_hash must be a lowercase sha256 hex digest")
    if not (_is_int(ident["attempt_id"]) and ident["attempt_id"] > 0):
        bad("identity.attempt_id must be a positive integer")
    if ident["scenario_id"] != spec["experiment_id"]:
        bad(f"identity.scenario_id {ident['scenario_id']!r} is not {spec['experiment_id']!r}")
    for key in ("group_id", "instance_id"):
        if not (_is_int(ident[key]) and ident[key] > 0):
            bad(f"identity.{key} must be a positive integer")
    if ident["map_id"] != spec["route"]["map_id"]:
        bad(f"identity.map_id {ident['map_id']!r} is not the experiment map {spec['route']['map_id']}")
    for key in ("gm_intervention", "human_intervention"):
        if not isinstance(ident[key], bool):
            bad(f"identity.{key} must be a boolean")
    off = ident["log_utc_offset_minutes"]
    if not (_is_int(off) and -14 * 60 <= off <= 14 * 60):
        bad("identity.log_utc_offset_minutes must be an integer between -840 and 840")
    _validate_party(ident["participants"], spec, bad)
    rep.start, rep.end = parse_wall(ident["start_wall"]), parse_wall(ident["end_wall"])
    if rep.start is None:
        bad("identity.start_wall must be ISO-8601 with an explicit UTC offset")
    if rep.end is None:
        bad("identity.end_wall must be ISO-8601 with an explicit UTC offset")
    if rep.start and rep.end:
        span = (rep.end - rep.start).total_seconds()
        if span <= 0:
            bad("identity.end_wall is not after identity.start_wall")
        elif span > float(rep.contract["max_run_hours"]) * 3600:
            bad(f"identity window is {span / 3600:.1f} h, above the {rep.contract['max_run_hours']} h limit")
    chans = ident["channels"]
    if not isinstance(chans, dict):
        bad("identity.channels must be an object")
        return rep
    for name in CHANNELS:
        rec = chans.get(name)
        if not isinstance(rec, dict):
            bad(f"identity.channels.{name} is missing: every channel needs a collection record")
            continue
        if rec.get("status") not in STATUSES:
            bad(f"identity.channels.{name}.status must be one of {STATUSES}")
        if not (isinstance(rec.get("origin"), str) and rec["origin"]):
            bad(f"identity.channels.{name}.origin is missing")
        if rec.get("status") in USABLE + ("truncated",):
            if not (_is_int(rec.get("bytes")) and rec["bytes"] >= 0 and isinstance(rec.get("sha256"), str)
                    and _HEX64.match(rec["sha256"])):
                bad(f"identity.channels.{name} lacks bytes/sha256")
        br = rec.get("source_byte_range")
        if br is not None and not (isinstance(br, list) and len(br) == 2 and all(_is_int(x) for x in br) and 0 <= br[0] <= br[1]):
            bad(f"identity.channels.{name}.source_byte_range must be [start, end] with 0 <= start <= end")
    return rep


def _validate_party(parts: Any, spec: dict[str, Any], bad: Any) -> None:
    want = spec["party"]["roles"]
    if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
        bad("identity.participants must be a list of {guid, role, name}")
        return
    guids = [p.get("guid") for p in parts]
    if not all(_is_int(g) and g > 0 for g in guids) or len(set(guids)) != len(guids):
        bad("identity.participants need unique positive integer guids")
    names = [str(p.get("name", "")).lower() for p in parts]
    if not all(names) or len(set(names)) != len(names):
        bad("identity.participants need unique non-empty names")
    roles = {r: sum(1 for p in parts if p.get("role") == r) for r in ROLES}
    if len(parts) != spec["party"]["size"] or roles != {r: want.get(r, 0) for r in ROLES}:
        bad(f"identity.participants must be {spec['party']['size']} characters with roles {want}; got {roles}")


def verify_channels(directory: Path, rep: IdentityReport) -> tuple[dict[str, str], list[str]]:
    """(state per channel, tamper problems). state: usable | empty | failed | truncated | missing."""
    state: dict[str, str] = {}
    problems: list[str] = []
    chans = rep.identity.get("channels", {}) if rep.usable else {}
    for name, fname in CHANNELS.items():
        rec = chans.get(name) or {}
        status, f = rec.get("status"), Path(directory) / (rec.get("file") or fname)
        if rec.get("file") not in (None, fname):
            problems.append(f"channel {name} names an unexpected file {rec.get('file')!r}")
        if status == "failed":
            state[name] = "failed"
            continue
        if status not in USABLE + ("truncated",):
            state[name] = "missing"
            continue
        if not f.is_file():
            state[name] = "missing"
            problems.append(f"channel {name} is recorded as {status} but {fname} is absent")
            continue
        if f.stat().st_size != rec.get("bytes") or sha256_file(f) != rec.get("sha256"):
            state[name] = "missing"
            problems.append(f"channel {name}: {fname} does not match its recorded size/sha256 (edited, replaced or re-used)")
            continue
        state[name] = {"collected": "usable", "empty": "empty", "truncated": "truncated"}[status]
    return state, problems


def reseal_capture(directory: str | Path) -> None:
    """Record the actual size and sha256 of every present channel file. Used by the capture tools and by tests that
    model 'consistent but wrong' evidence. A real tamper is an edit WITHOUT this call."""
    d = Path(directory)
    p = d / "capture.json"
    if not p.is_file():
        return
    meta = json.loads(p.read_text(encoding="utf-8"))
    chans = (meta.get("identity") or {}).get("channels")
    if not isinstance(chans, dict):
        return
    for name, fname in CHANNELS.items():
        rec = chans.get(name)
        f = d / ((rec or {}).get("file") or fname)
        if isinstance(rec, dict) and rec.get("status") in USABLE + ("truncated",) and f.is_file():
            rec["bytes"], rec["sha256"] = f.stat().st_size, sha256_file(f)
    p.write_text(json.dumps(meta, indent=1, sort_keys=True) + "\n", encoding="utf-8")


def is_synthetic(meta: dict[str, Any]) -> bool:
    """Any synthetic marker anywhere taints the whole capture. A false claim on one field does not clear another."""
    ident = meta.get("identity") if isinstance(meta.get("identity"), dict) else {}
    chans = ident.get("channels") if isinstance(ident.get("channels"), dict) else {}
    origins = [str((r or {}).get("origin", "")) for r in chans.values() if isinstance(r, dict)]
    return bool(meta.get("synthetic") or ident.get("synthetic") or "variant" in meta or "seed" in meta
                or any(o.startswith("synthetic") for o in origins))


def validate_comparison_set(sets: dict[str, list[dict[str, Any]]]) -> tuple[list[str], list[str]]:
    """(invalid, inconclusive) findings across analyses. ``sets`` maps side name -> analysis dicts.

    Checks: every run valid; unique attempt ids across ALL runs; no capture file used twice; one build revision and one
    configuration hash per side; the same configuration hash on both sides (the workload must not differ)."""
    invalid: list[str] = []
    inconclusive: list[str] = []
    seen_attempts: dict[Any, str] = {}
    seen_hash: dict[str, str] = {}
    for side, runs in sets.items():
        revs, cfgs = set(), set()
        for r in runs:
            ident = r.get("identity_summary") or {}
            label = f"{side}:{r.get('capture')}"
            if r.get("validity") == "invalid":
                invalid.append(f"{label} has invalid evidence: {'; '.join((r.get('problems') or [])[:2])}")
            elif r.get("validity") != "valid":
                inconclusive.append(f"{label} has inconclusive evidence: {'; '.join((r.get('problems') or [])[:2])}")
            aid = ident.get("attempt_id")
            key = (ident.get("scenario_id"), aid)
            if aid is not None:
                if key in seen_attempts:
                    invalid.append(f"duplicate attempt id {aid}: {seen_attempts[key]} and {label}")
                seen_attempts[key] = label
            for ch, digest in (ident.get("channel_sha256") or {}).items():
                if ch == "telemetry" and digest:
                    if digest in seen_hash:
                        invalid.append(f"the same telemetry file was submitted twice: {seen_hash[digest]} and {label}")
                    seen_hash[digest] = label
            if ident.get("build_revision"):
                revs.add(ident["build_revision"])
            if ident.get("config_hash"):
                cfgs.add(ident["config_hash"])
        if len(revs) > 1:
            invalid.append(f"{side}: runs come from more than one build revision {sorted(revs)}")
        if len(cfgs) > 1:
            invalid.append(f"{side}: runs use more than one configuration hash")
    # distinct build identities: candidate and baseline must have been built differently, or it is no experiment
    side_revs = {side: {r.get("identity_summary", {}).get("build_revision") for r in runs} - {None} for side, runs in sets.items()}
    if len(side_revs) == 2:
        (sa, ra), (sb, rb) = side_revs.items()
        if ra and ra == rb:
            invalid.append(f"{sa} and {sb} have the same build identity {sorted(ra)}: a self-comparison, not an experiment")
    for side, runs in sets.items():
        if any(not (r.get("identity_summary") or {}).get("build_revision") for r in runs if r.get("validity") == "valid"):
            invalid.append(f"{side}: a run has no recorded build revision")
    provs = {bool(r.get("synthetic")) for runs in sets.values() for r in runs}
    if len(provs) > 1:
        invalid.append("synthetic and live captures are mixed: they can never be pooled or compared")
    all_cfg = {r.get("identity_summary", {}).get("config_hash") for runs in sets.values() for r in runs} - {None}
    if len(all_cfg) > 1:
        invalid.append("baseline and candidate use different configuration hashes: the workloads are not comparable")
    return invalid, inconclusive
