"""Summarise lab dungeon runs from FILE dumps into the per-run report table (read-only, no database, no network).

Input is a dump directory that ``dumpfile.read_dump`` accepts (``events.tsv``, ``counters.tsv``, ``dump.json``; see
``docs/crucible/DUMP_ROUTE.md``) and, optionally, the ``Playerbots.log`` of the same run. Parsing (``summarize_run``
and the pure helpers) is separate from formatting (``format_markdown``, ``format_json``).

What the dump format does NOT carry, and this summary therefore does not invent:
  * member names: the dump has guids only (the summary reports guids);
  * the healer role: pass ``healer_guids`` to test "the healer died"; without it that half of the near-wipe rule is off;
  * spirit releases: there is no telemetry event and the release line is ``LOG_DEBUG`` only, so ``spirit_releases`` is
    reported as ``None`` ("not recorded"), never as zero;
  * ``time_limit``: no row or log line of that name exists. The final state comes from the log's
    ``Opportunity #N finalized as '<state>' (<reason>)`` line when a log is given, else it is derived from telemetry.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
from pathlib import Path
from typing import Any, Iterable, Sequence

from .dumpfile import read_dump, read_sidecar
from .integrity import parse_identity
from .logchannel import parse_playerbots_log
from . import routes as _routes
from .telemetry import decode_mask

CLUSTER_YD = 15.0
NEAR_WIPE_WINDOW_S = 60.0
_LEAD_BRANCH = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) .*\blead decision: .*?\bbranch=(\S*?)@(\d+)s")
_BRANCH_NOTE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*?)\bbranch=(\w+)(?=\s|$)(.*)$")
_KV = re.compile(r"(\w+)=(\S+)")
RATE_NOTE = ("These log lines are rate-limited in the game (lead decision: once per 15 s per bot; coop lines: once per 5 s; "
             "dz_skip: once per 10 s). The numbers are samples, not occurrences.")
_OPP_REASON = re.compile(r"\(([^()]*)\)\s*$")
_TARGET_XYZ = re.compile(r"^\s*(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)\s*$")


class SummaryError(ValueError):
    """The run cannot be summarised (empty dump, no run_start). The CLI prints it and exits 1."""


class ParticipantsError(ValueError):
    """``--participants`` is malformed, or ``auto`` was asked and the dump does not record its party members. The CLI exits 2."""


# Event types whose ``guid`` column is the ACTOR, and which the summary counts (native emitters, mod-playerbots-companions/src/Bot/
# CompanionTelemetry.cpp: bot_death :361 victim, party_wipe :369 last dead member, boss_killed :377 the killer, stuck_detected :450
# the stuck bot, nav_failure :460 the tank). Every ``PushFor`` row carries the player's low guid in ``guid`` (:113-119).
# Rows with guid 0 have no actor: run_start, run_end (CompanionTelemetry.cpp:629-656 push guid 0) and scenario_mark (:690).
NO_LISTED = "no listed participant appears in the dump: check the list"
ACTOR_EVENTS = ("bot_death", "party_wipe", "boss_killed", "stuck_detected", "nav_failure")
_GUID_LIST = re.compile(r"[0-9]{1,10}", re.ASCII)
AUTO_UNRECORDED = ("--participants auto: this dump does not record the party members of the run. run_start carries only the build identity "
                   "(schema1|rev=|core=|realm=|boot=), dump.json has no 'participants' list, and party_formed rows carry a hash of the "
                   "party, not its members. Nothing is guessed: pass the guids, for example --participants 1670,1671,1672,1673,1674")


def parse_participants(text: str) -> frozenset[int]:
    """``"1670,1671"`` -> ``frozenset({1670, 1671})``. Strict: decimal digits only, no empty item, no zero, no duplicate."""
    if not isinstance(text, str) or not text.strip():
        raise ParticipantsError("--participants is empty: give guids like 1670,1671 or auto")
    out: list[int] = []
    for item in text.split(","):
        item = item.strip()
        if not _GUID_LIST.fullmatch(item) or int(item) == 0:
            raise ParticipantsError(f"--participants: {item!r} is not a positive guid (use comma separated decimal numbers, or auto)")
        out.append(int(item))
    if len(set(out)) != len(out):
        raise ParticipantsError("--participants: a guid is listed twice")
    return frozenset(out)


def recorded_participants(dump_dir: str | Path) -> frozenset[int]:
    """The party members the dump itself records: the optional ``participants`` list of ``dump.json`` (written by the operator
    who dumped the run; the native producer does not write it). Raises ``ParticipantsError`` when absent or malformed."""
    side = read_sidecar(dump_dir)
    if "participants" not in side:
        raise ParticipantsError(AUTO_UNRECORDED)
    v = side["participants"]
    if (not isinstance(v, list) or not v or any(not isinstance(g, int) or isinstance(g, bool) or g <= 0 for g in v)
            or len(set(v)) != len(v)):
        raise ParticipantsError("dump.json 'participants' must be a non-empty list of distinct positive integers")
    return frozenset(v)


def resolve_participants(participants: Iterable[int] | str | None, dump_dir: str | Path) -> tuple[frozenset[int] | None, str]:
    """``None`` -> ``(None, "none")``; ``"auto"`` -> the party the dump records; guids -> ``(frozenset, "given")``."""
    if participants is None:
        return None, "none"
    if isinstance(participants, str):
        if participants != "auto":
            raise ParticipantsError("participants must be guids or 'auto'")
        return recorded_participants(dump_dir), "auto"
    return frozenset(participants), "given"


def filter_participant_rows(all_rows: Sequence[dict[str, Any]], pset: frozenset[int] | None) -> list[dict[str, Any]]:
    """The participant filter of every report: with a set, a row with an actor counts only if its guid is in the set.
    ``boss_killed`` is NEVER filtered (a boss kill counts whoever landed it: pet owner, stray companion or guid 0).
    Rows with guid 0 have no actor and are kept. Without a set every row is kept."""
    if pset is None:
        return list(all_rows)
    return [r for r in all_rows if r["guid"] == 0 or r["guid"] in pset or r["event_type"] == "boss_killed"]


def boss_names(map_id: int | None = 36) -> dict[int, str]:
    """Boss entry -> name of the REQUIRED bosses of the map's route (``routes.py``). Empty when ``map_id`` is None (entries are then
    shown). Default 36 = Deadmines, for callers written before the table existed."""
    return {} if map_id is None else _routes.required_bosses(map_id)


class SummaryMapError(SummaryError, _routes.MapError):
    """The dungeon evidence conflicts. Is a SummaryError (summarize-run, wipe-forensics) and a MapError (check-run exits 2)."""


def map_for_rows(rows: Sequence[dict[str, Any]], explicit: int | None = None, pset: frozenset[int] | None = None) -> int | None:
    """The dungeon of a dump (``routes.resolve_map``) or None when nothing tells it. A conflict is a ``SummaryError``.
    With a participant set, rows of other actors do not count (boss_killed and boss_engaged count whatever the actor)."""
    if pset is not None:
        rows = [r for r in rows if r["guid"] == 0 or r["guid"] in pset or r["event_type"] in ("boss_killed", "boss_engaged")]
    try:
        return _routes.resolve_map(rows, explicit)[0]
    except _routes.MapError as exc:
        raise SummaryMapError(str(exc)) from None


def route_for_rows(
    rows: Sequence[dict[str, Any]],
    explicit_map: int | None = None,
    pset: frozenset[int] | None = None,
    explicit_route: str | None = None,
) -> tuple[int | None, dict[str, Any] | None]:
    """The dungeon map and route spec of a dump (``routes.resolve_route``), or ``(None, None)`` when nothing tells it."""
    if pset is not None:
        rows = [r for r in rows if r["guid"] == 0 or r["guid"] in pset or r["event_type"] in ("boss_killed", "boss_engaged")]
    try:
        m, spec, _how = _routes.resolve_route(rows, explicit_map=explicit_map, explicit_route=explicit_route)
        return m, spec
    except _routes.MapError as exc:
        raise SummaryMapError(str(exc)) from None


def _pos(r: dict[str, Any]) -> tuple[float, float, float] | None:
    if r.get("x") is None or r.get("y") is None or r.get("z") is None:
        return None
    return (float(r["x"]), float(r["y"]), float(r["z"]))


def _round(p: tuple[float, float, float] | None) -> list[float] | None:
    return None if p is None else [round(v, 1) for v in p]


def _iso(ts_ms: int) -> str:
    return dt.datetime.fromtimestamp(ts_ms / 1000.0, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cluster_positions(points: Sequence[tuple[float, float, float]], radius: float = CLUSTER_YD) -> list[list[int]]:
    """Group point indexes greedily in input order: a point joins the first cluster whose FIRST point is within
    ``radius`` yards (3-D distance), else it starts a new cluster. Deterministic; returns lists of indexes."""
    clusters: list[list[int]] = []
    for i, p in enumerate(points):
        for c in clusters:
            if math.dist(points[c[0]], p) <= radius:
                c.append(i)
                break
        else:
            clusters.append([i])
    return clusters


def find_near_wipes(deaths: Sequence[dict[str, Any]], wipe_times_ms: Sequence[int], *, window_s: float = NEAR_WIPE_WINDOW_S,
                    healer_guids: Iterable[int] = ()) -> list[dict[str, Any]]:
    """Fights where the party was hurt badly but did not wipe.

    ``deaths`` are dicts with ``ts_ms`` and ``guid`` (``bot_death`` rows, any order). Deaths are grouped into one fight
    when each follows the previous one by at most ``window_s`` seconds. A fight is a NEAR-WIPE when it has 2 or more
    DISTINCT members dead, or when one of ``healer_guids`` is among them (the healer-died rule is off when no healer
    guid is given), AND no ``party_wipe`` (``wipe_times_ms``) falls between the first death and ``window_s`` seconds after
    the last death of that fight. Returns ``{start_ms, end_ms, guids, healer_died}`` per near-wipe, in time order."""
    healers = set(healer_guids)
    win = int(window_s * 1000)
    fights: list[list[dict[str, Any]]] = []
    for d in sorted(deaths, key=lambda r: r["ts_ms"]):
        if fights and d["ts_ms"] - fights[-1][-1]["ts_ms"] <= win:
            fights[-1].append(d)
        else:
            fights.append([d])
    out = []
    for f in fights:
        guids = sorted({d["guid"] for d in f})
        healer_died = bool(healers & set(guids))
        start, end = f[0]["ts_ms"], f[-1]["ts_ms"]
        if len(guids) < 2 and not healer_died:
            continue
        if any(start <= w <= end + win for w in wipe_times_ms):
            continue
        out.append({"start_ms": start, "end_ms": end, "guids": guids, "healer_died": healer_died})
    return out


def count_branches(lines: Iterable[str], window: tuple[dt.datetime, dt.datetime] | None = None) -> dict[str, int]:
    """Count the ``branch=<kind>@<N>s`` value of every ``lead decision`` line. Every value is counted as found. An empty
    value is counted as ``(none)``. ``window`` (naive log-clock times) keeps only lines inside it."""
    out: dict[str, int] = {}
    for line in lines:
        m = _LEAD_BRANCH.match(line.rstrip("\n"))
        if not m:
            continue
        if window is not None:
            t = dt.datetime.fromisoformat(m[1])
            if not window[0] <= t <= window[1]:
                continue
        k = m[2] or "(none)"
        out[k] = out.get(k, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))


def count_branch_notes(lines: Iterable[str], window: tuple[dt.datetime, dt.datetime] | None = None) -> dict[str, Any]:
    """Count the separate log lines of the shape ``branch=<kind> key=value ...`` (NOT the ``lead decision`` lines, which
    carry ``branch=<kind>@<N>s``). Returns ``{"counts": {kind: n}, "hold_far_reasons": {reason: n}}``; the reason split
    covers ``coop_hold_far`` lines (``reason=`` key, ``(none)`` when absent)."""
    counts: dict[str, int] = {}
    reasons: dict[str, int] = {}
    for line in lines:
        m = _BRANCH_NOTE.match(line.rstrip("\n"))
        if not m or "lead decision:" in m[2]:
            continue
        if window is not None and not window[0] <= dt.datetime.fromisoformat(m[1]) <= window[1]:
            continue
        counts[m[3]] = counts.get(m[3], 0) + 1
        if m[3] == "coop_hold_far":
            r = dict(_KV.findall(m[4])).get("reason", "(none)")
            reasons[r] = reasons.get(r, 0) + 1
    order = lambda d: dict(sorted(d.items(), key=lambda kv: (-kv[1], kv[0])))  # noqa: E731
    return {"counts": order(counts), "hold_far_reasons": order(reasons)}


def summarize_log(lines: Sequence[str]) -> dict[str, Any]:
    """Branch counts of a whole log, NOT scoped to any run."""
    return {"branches": count_branches(lines), "branch_notes": count_branch_notes(lines)}


def log_final_state(lines: Sequence[str], window: tuple[dt.datetime, dt.datetime] | None = None) -> str | None:
    """The last ``Opportunity #N finalized as '<state>' (<reason>)`` line: ``"<state> (<reason>)"``, or None."""
    last = None
    for e in parse_playerbots_log(lines):
        if e["kind"] != "opp_final":
            continue
        if window is not None and not window[0] <= e["time"] <= window[1]:
            continue
        m = _OPP_REASON.search(e["text"])
        last = e["fields"].get("state", "?") + (f" ({m[1]})" if m else "")
    return last


def _telemetry_state(has_end: bool, final_kill: bool, wipes: int, kills: int) -> str:
    if final_kill:
        return "completed"
    if not has_end:
        return "no_run_end"
    return "wiped" if wipes else "partial" if kills else "stalled"


_COUNT_EVENTS = {"bosses_killed": "boss_killed", "wipes": "party_wipe", "deaths": "bot_death", "stalls": "stuck_detected",
                 "nav_failures": "nav_failure"}


def summarize_run(dump_dir: str | Path, *, log_lines: Sequence[str] | None = None, window_s: float = NEAR_WIPE_WINDOW_S,
                  healer_guids: Iterable[int] = (), log_utc_offset_minutes: int | None = None, apply_log: bool = True,
                  participants: Iterable[int] | str | None = None, map_id: int | None = None,
                  route_name: str | None = None) -> dict[str, Any]:
    """See ``summarize_run_map`` (same arguments); returns the summary only."""
    return summarize_run_map(dump_dir, log_lines=log_lines, window_s=window_s, healer_guids=healer_guids,
                             log_utc_offset_minutes=log_utc_offset_minutes, apply_log=apply_log,
                             participants=participants, map_id=map_id, route_name=route_name)[0]


def summarize_run_map(dump_dir: str | Path, *, log_lines: Sequence[str] | None = None, window_s: float = NEAR_WIPE_WINDOW_S,
                  healer_guids: Iterable[int] = (), log_utc_offset_minutes: int | None = None, apply_log: bool = True,
                  participants: Iterable[int] | str | None = None, map_id: int | None = None,
                  route_name: str | None = None) -> tuple[dict[str, Any], int | None]:
    """One dump directory (and optional log lines) -> the summary dict. Raises ``DumpError`` (a ``ValueError``) when the
    dump is refused and ``SummaryError`` when it holds no events or no ``run_start``. Reads files only.

    ``participants`` (None, ``"auto"`` or guids): when given, every row whose ``guid`` is an actor counts only if that guid is in the
    set; rows with guid 0 (no actor) are kept. ``"auto"`` uses the party the dump records (``ParticipantsError`` when it records none).
    Integrity facts (``_seq_max``, rows after run_end, the ``events`` count) always cover the WHOLE dump.

    ``map_id`` (``--map``): the dungeon, when the rows do not show it (``routes.resolve_map``).

    ``apply_log=False`` ignores the log for this run (use it when several runs share one log and no offset scopes it).
    Counts of event types whose bit is not set in the run's capability mask (``run_start.val_b``) are ``None``
    ("not recorded"); a mask of 0 is "missing" and keeps every count."""
    cap = read_dump(dump_dir)
    all_rows = sorted(cap["rows"], key=lambda r: r["seq"])
    rows = all_rows
    if not rows:
        raise SummaryError("the dump holds no events")
    start = next((r for r in rows if r["event_type"] == "run_start"), None)
    if start is None:
        raise SummaryError("the dump has no run_start event: it is not a whole run")
    pset, pmode = resolve_participants(participants, dump_dir)
    pinfo = _participant_info(all_rows, cap["counters"], pset, pmode)
    rows = filter_participant_rows(all_rows, pset)
    end = next((r for r in reversed(all_rows) if r["event_type"] == "run_end"), None)
    ident = parse_identity(start["detail"]) or {}
    dungeon, route_spec = route_for_rows(all_rows, map_id, pset, explicit_route=route_name)  # None: nothing in the dump tells it
    final_entry = None if route_spec is None else route_spec["final"]
    names = {} if route_spec is None else dict(route_spec["required"])
    meta = cap["meta"]
    mask = start["val_b"]
    mask_missing = mask == 0
    can = decode_mask(mask) if not mask_missing else None

    def recorded(etype: str) -> bool:
        return can is None or etype in can

    use_log = log_lines is not None and apply_log
    window = None
    if use_log and log_utc_offset_minutes is not None:
        off = dt.timedelta(minutes=log_utc_offset_minutes)
        t0 = dt.datetime.fromtimestamp(start["ts_ms"] / 1000.0, dt.timezone.utc).replace(tzinfo=None) + off
        t1 = dt.datetime.fromtimestamp((end or all_rows[-1])["ts_ms"] / 1000.0, dt.timezone.utc).replace(tzinfo=None) + off
        window = (t0, t1)

    bosses = [{"entry": r["val_a"], "name": names.get(r["val_a"], f"entry {r['val_a']}"), "t": _iso(r["ts_ms"])}
              for r in rows if r["event_type"] == "boss_killed"]
    wipe_rows = [r for r in rows if r["event_type"] == "party_wipe"]
    wipes = [{"t": _iso(r["ts_ms"]), "pos": _round(_pos(r))} for r in wipe_rows]
    deaths = [r for r in rows if r["event_type"] == "bot_death"]
    near = find_near_wipes(deaths, [r["ts_ms"] for r in wipe_rows], window_s=window_s, healer_guids=healer_guids)
    by_member: dict[str, int] = {}
    for d in deaths:
        by_member[str(d["guid"])] = by_member.get(str(d["guid"]), 0) + 1
    located = [d for d in deaths if _pos(d) is not None]
    clusters = []
    for c in cluster_positions([_pos(d) for d in located]):  # type: ignore[misc]
        if len(c) < 2:
            continue
        pts = [_pos(located[i]) for i in c]
        centre = tuple(round(sum(p[k] for p in pts) / len(pts), 1) for k in range(3))  # type: ignore[index]
        clusters.append({"center": list(centre), "deaths": len(c), "guids": sorted({located[i]["guid"] for i in c})})
    clusters.sort(key=lambda c: -c["deaths"])
    navs = []
    for r in rows:
        if r["event_type"] != "nav_failure":
            continue
        tgt = _TARGET_XYZ.match(r["detail"])
        tpos = tuple(float(v) for v in tgt.groups()) if tgt else None
        bpos = _pos(r)
        navs.append({"t": _iso(r["ts_ms"]), "target_entry": r["val_a"], "kind": {1: "pull_unreachable", 2: "other"}.get(r["val_b"], str(r["val_b"])),
                     "tank_guid": r["guid"], "tank_pos": _round(bpos), "target_pos": _round(tpos),
                     "abs_dz": round(abs(tpos[2] - bpos[2]), 1) if tpos and bpos else None})
    cnt = {(c["guid"], c["counter_key"]): c["value"] for c in cap["counters"]}
    seqs = [r["seq"] for r in all_rows]
    dropped = cnt.get((0, "_dropped_total"))
    seq_max = cnt.get((0, "_seq_max"))
    humans_max = cnt.get((0, "_humans_online_max"))
    late = [r for r in all_rows if end is not None and r["seq"] > end["seq"]]  # run-scoped rows that follow the last run_end
    warnings = []
    if dropped:
        warnings.append(f"{dropped} events were dropped by the producer: counts below are lower bounds")
    if seq_max is not None and seq_max != seqs[-1]:
        warnings.append(f"_seq_max is {seq_max} but the dump ends at seq {seqs[-1]}: rows are missing or extra")
    if end is None:
        warnings.append("no run_end event: the run is cut off or still going")
    log_state = log_final_state(log_lines, window) if use_log else None
    final_kill = final_entry is not None and any(b["entry"] == final_entry for b in bosses)
    tel_state = _telemetry_state(end is not None, final_kill, len(wipes), len(bosses))
    disagree = log_state is not None and (tel_state == "completed") != log_state.startswith("completed")
    if log_state is None:
        final, source = tel_state, "telemetry"
    elif disagree:
        final, source = f"DISAGREE: telemetry says {tel_state}, log says {log_state}", "telemetry and log"
    else:
        final, source = log_state, "log"
    last = end or all_rows[-1]
    out = {
        "scenario": meta["scenario_id"], "run_id": meta["attempt_id"], "build_rev": ident.get("rev"), "core": ident.get("core"),
        "start": _iso(start["ts_ms"]), "end": _iso(end["ts_ms"]) if end else None,
        "duration_min": round((last["ts_ms"] - start["ts_ms"]) / 60000.0, 1),
        "final_state": final, "final_state_source": source, "telemetry_state": tel_state, "log_state": log_state,
        "state_disagree": disagree,
        "capability_mask": "missing" if mask_missing else mask,
        "bosses_killed": {"count": len(bosses), "list": bosses},
        "wipes": {"count": len(wipes), "list": wipes},
        "near_wipes": {"count": len(near), "window_s": window_s, "healer_rule": bool(set(healer_guids)),
                       "list": [{"t": _iso(n["start_ms"]), "guids": n["guids"], "healer_died": n["healer_died"]} for n in near]},
        "deaths": {"total": len(deaths), "by_member": dict(sorted(by_member.items(), key=lambda kv: -kv[1])),
                   "null_position": len(deaths) - len(located), "clusters": clusters, "cluster_radius_yd": CLUSTER_YD},
        "stalls": sum(r["event_type"] == "stuck_detected" for r in rows),
        "nav_failures": {"count": len(navs), "list": navs},
        "participants": pinfo,
        "log_scoped": (window is not None) if use_log else None,
        "branches": count_branches(log_lines, window) if use_log else None,
        "branch_notes": count_branch_notes(log_lines, window) if use_log else None,
        "spirit_releases": None,
        "not_recorded": [],
        "integrity": {"events": len(all_rows), "seq_max": seq_max, "dropped_total": dropped, "warnings": warnings,
                      "humans_online_max": humans_max, "identity": ident or None,
                      "rows_after_run_end": len(late), "boss_entries_before_end": [r["val_a"] for r in rows if r["event_type"] == "boss_killed" and r not in late],
                      "route_name": None if route_spec is None else route_spec["name"]},
    }
    for field, etype in _COUNT_EVENTS.items():
        if recorded(etype):
            continue
        out["not_recorded"].append(field)
        if field == "stalls":
            out["stalls"] = None
        else:
            out[field]["count"], out[field]["list"] = None, []
        if field == "deaths":
            out["deaths"].update(total=None, by_member={}, null_position=None, clusters=[])
            out["near_wipes"].update(count=None, list=[])
            out["not_recorded"].append("near_wipes")
    return out, dungeon


def _participant_info(all_rows: Sequence[dict[str, Any]], counters: Sequence[dict[str, Any]], pset: frozenset[int] | None,
                      mode: str) -> dict[str, Any]:
    """What the participant filter did, so the output can state it: rows and counters excluded, zero-row participants, notes."""
    actors = {r["guid"] for r in all_rows if r["guid"] != 0}
    info: dict[str, Any] = {"mode": mode, "guids": None if pset is None else sorted(pset), "rows_total": len(all_rows),
                            "rows_excluded": 0, "excluded_by_type": {}, "counter_rows_excluded": 0, "distinct_actors": len(actors),
                            "distinct_actors_excluded": 0, "zero_row_guids": [], "notes": [], "warning": None, "listed": None,
                            "with_rows": None, "none_listed_present": False, "problem": None}
    if pset is None:
        if actors:
            info["warning"] = f"{len(actors)} distinct actors in dump; verdict covers all of them; use --participants"
        return info
    out: dict[str, int] = {}
    for r in all_rows:
        if r["guid"] != 0 and r["guid"] not in pset and r["event_type"] != "boss_killed":
            out[r["event_type"]] = out.get(r["event_type"], 0) + 1
    info["excluded_by_type"] = dict(sorted(out.items(), key=lambda kv: (-kv[1], kv[0])))
    info["rows_excluded"] = sum(out.values())
    info["distinct_actors_excluded"] = len(actors - pset)
    info["counter_rows_excluded"] = sum(1 for c in counters if c["guid"] != 0 and c["guid"] not in pset)
    info["zero_row_guids"] = sorted(pset - actors - {c["guid"] for c in counters})
    info["listed"] = len(pset)
    info["with_rows"] = len(pset & (actors | {c["guid"] for c in counters}))
    info["none_listed_present"] = info["with_rows"] == 0
    if info["none_listed_present"]:
        info["problem"] = NO_LISTED
    for r in all_rows:
        if r["event_type"] == "boss_killed" and r["guid"] != 0 and r["guid"] not in pset:
            info["notes"].append(f"boss {r['val_a']} killed by non-participant guid {r['guid']} (counted)")
    for g in info["zero_row_guids"]:
        info["notes"].append(f"participant {g} has no event rows in this dump (wrong guid, or the bot never produced an event)")
    for etype in ACTOR_EVENTS:
        if etype == "boss_killed":
            continue
        n = sum(1 for r in all_rows if r["event_type"] == etype and r["guid"] == 0)
        if n:
            info["notes"].append(f"{n} {etype} row(s) have guid 0 (no actor): they cannot be attributed to a participant and ARE counted")
    return info


def _tsum(vals: Sequence[int | None]) -> int | str:
    """Sum of known values; ``?`` with the number of unknown runs when any value is unknown (unknown is not 0)."""
    known = [v for v in vals if v is not None]
    return sum(known) if len(known) == len(vals) else f"? ({len(vals) - len(known)} of {len(vals)} unknown)"


def totals(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Totals row. A field that is unknown or not recorded in any run is ``?`` in the total, never 0. Branch counts are summed
    only when every run's counts are scoped to that run."""
    br: dict[str, int] = {}
    scoped = all(r["branches"] is not None and r["log_scoped"] for r in runs)
    if scoped:
        for r in runs:
            for k, v in r["branches"].items():
                br[k] = br.get(k, 0) + v
    return {"runs": len(runs), "duration_min": round(sum(r["duration_min"] for r in runs), 1),
            "bosses_killed": _tsum([r["bosses_killed"]["count"] for r in runs]), "wipes": _tsum([r["wipes"]["count"] for r in runs]),
            "near_wipes": _tsum([r["near_wipes"]["count"] for r in runs]), "deaths": _tsum([r["deaths"]["total"] for r in runs]),
            "null_position": _tsum([r["deaths"]["null_position"] for r in runs]), "stalls": _tsum([r["stalls"] for r in runs]),
            "nav_failures": _tsum([r["nav_failures"]["count"] for r in runs]), "events": _tsum([r["integrity"]["events"] for r in runs]),
            "dropped_total": _tsum([r["integrity"]["dropped_total"] for r in runs]),
            "branches": dict(sorted(br.items(), key=lambda kv: (-kv[1], kv[0]))) if scoped else None,
            "warnings": sum(len(r["integrity"]["warnings"]) for r in runs)}


def format_json(runs: Sequence[dict[str, Any]], whole_log: dict[str, Any] | None = None) -> str:
    doc: dict[str, Any] = {"runs": list(runs), "totals": totals(runs), "rate_limit_note": RATE_NOTE}
    if whole_log is not None:
        doc["whole_log"] = {**whole_log, "scope": "whole log, not scoped to a run"}
    return json.dumps(doc, indent=2, sort_keys=True)


def describe_filter(p: dict[str, Any]) -> str:
    """One line: the participant filter used and how many rows it excluded."""
    if p["mode"] == "none":
        return f"Participant filter: none (all actors); rows excluded: 0 of {p['rows_total']}"
    by = ", ".join(f"{t}={n}" for t, n in p["excluded_by_type"].items()) or "none"
    return (f"Participant filter: {p['mode']} {','.join(map(str, p['guids']))}; rows excluded: {p['rows_excluded']} of {p['rows_total']} "
            f"({p['distinct_actors_excluded']} other actors; by type: {by}); counter rows excluded: {p['counter_rows_excluded']}; "
            f"participants with rows: {p['with_rows']} of {p['listed']}")


def _xyz(p: list[float] | None) -> str:
    return "no position" if p is None else f"({p[0]:g}, {p[1]:g}, {p[2]:g})"


def _cell(v: Any, unknown: str = "not recorded") -> str:
    return unknown if v is None else str(v)


def _table(counts: dict[str, int]) -> list[str]:
    return ["  | value | lines |", "  |---|---|"] + [f"  | {k} | {v} |" for k, v in counts.items()] if counts else ["  (none in the log)"]


def _branch_blocks(branches: dict[str, int], notes: dict[str, Any]) -> list[str]:
    out = ["- Lead branches (`lead decision` samples):", *_table(branches), f"  {RATE_NOTE}",
           "- Branch notes (rate-limited log lines):", *_table(notes["counts"])]
    if notes["hold_far_reasons"]:
        out += ["- coop_hold_far by reason:", *_table(notes["hold_far_reasons"])]
    out.append(f"  {RATE_NOTE}")
    return out


def format_markdown(runs: Sequence[dict[str, Any]], whole_log: dict[str, Any] | None = None) -> str:
    """One table row per run, a totals row, then per-run detail lines. ``whole_log`` (branch counts of an unscoped log) is
    printed once, labelled as not scoped to a run."""
    head = ("| scenario | run | build rev | start | end | min | final state | bosses | wipes | near-wipes | deaths (no pos) | stalls | nav fail | events | dropped |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    lines = [head]
    for r in runs:
        d = r["deaths"]
        deaths = "not recorded" if d["total"] is None else f"{d['total']} ({d['null_position']})"
        lines.append(f"| {r['scenario']} | {r['run_id']} | {r['build_rev'] or '-'} | {r['start']} | {r['end'] or '-'} | {r['duration_min']:g} "
                     f"| {r['final_state']} | {_cell(r['bosses_killed']['count'])} | {_cell(r['wipes']['count'])} | {_cell(r['near_wipes']['count'])} "
                     f"| {deaths} | {_cell(r['stalls'])} | {_cell(r['nav_failures']['count'])} "
                     f"| {r['integrity']['events']} | {_cell(r['integrity']['dropped_total'], '?')} |")
    t = totals(runs)
    lines.append(f"| **total ({t['runs']} runs)** | | | | | {t['duration_min']:g} | | {t['bosses_killed']} | {t['wipes']} | {t['near_wipes']} "
                 f"| {t['deaths']} ({t['null_position']}) | {t['stalls']} | {t['nav_failures']} | {t['events']} | {t['dropped_total']} |")
    lines += [f"WARNING (run {r['run_id']}): {r['participants']['warning']}" for r in runs if r["participants"]["warning"]]
    lines += [f"WARNING (run {r['run_id']}): {r['participants']['problem']}" for r in runs if r["participants"]["problem"]]
    missing = [str(r["run_id"]) for r in runs if r["capability_mask"] == "missing"]
    if missing:
        lines += ["", f"Capability mask missing (run_start val_b is 0) for run(s) {', '.join(missing)}: counts kept, but a count of 0 may mean 'not recorded'."]
    if whole_log is not None:
        lines += ["", "### Log: whole log, not scoped to a run", "", *_branch_blocks(whole_log["branches"], whole_log["branch_notes"])]
    for r in runs:
        lines += ["", f"### {r['scenario']} #{r['run_id']}", ""]
        lines.append(f"- Final state: {r['final_state']} (from {r['final_state_source']})")
        lines.append("- " + describe_filter(r["participants"]))
        lines += [f"- Note: {n}" for n in r["participants"]["notes"]]
        if r["state_disagree"]:
            lines.append(f"- States DISAGREE: telemetry {r['telemetry_state']}, log {r['log_state']}")
        if r["not_recorded"]:
            lines.append(f"- Not recorded by this build (capability mask bit not set): {', '.join(r['not_recorded'])}")
        lines.append("- Bosses: " + ("not recorded" if r["bosses_killed"]["count"] is None else ", ".join(b["name"] for b in r["bosses_killed"]["list"]) or "none"))
        for w in r["wipes"]["list"]:
            lines.append(f"- Wipe at {w['t']} {_xyz(w['pos'])}")
        for n in r["near_wipes"]["list"]:
            lines.append(f"- Near-wipe at {n['t']}: guids {n['guids']}" + (" (healer died)" if n["healer_died"] else ""))
        if not r["near_wipes"]["healer_rule"]:
            lines.append("- Near-wipe rule: 2+ members dead (healer rule off: no --healer guid given)")
        d = r["deaths"]
        lines.append("- Deaths by member (guid): " + ("not recorded" if d["total"] is None else ", ".join(f"{g}={n}" for g, n in d["by_member"].items()) or "none"))
        for c in d["clusters"]:
            lines.append(f"- Death cluster ({d['cluster_radius_yd']:g} yd): {c['deaths']} deaths near {_xyz(c['center'])}, guids {c['guids']}")
        for n in r["nav_failures"]["list"]:
            dz = "no |dz|" if n["abs_dz"] is None else f"|dz| {n['abs_dz']:g}"
            lines.append(f"- Nav failure {n['t']} target {n['target_entry']} ({n['kind']}): tank {_xyz(n['tank_pos'])}, target {_xyz(n['target_pos'])}, {dz}")
        if r["branches"] is not None:
            if not r["log_scoped"]:
                lines.append("- log not scoped to this run (no --log-utc-offset-minutes)")
            lines += _branch_blocks(r["branches"], r["branch_notes"])
        lines.append("- Spirit releases: not recorded in the dump format")
        i = r["integrity"]
        lines.append(f"- Integrity: events={i['events']} _seq_max={_cell(i['seq_max'], '?')} _dropped_total={_cell(i['dropped_total'], '?')}")
        lines += [f"- WARNING: {w}" for w in i["warnings"]]
    return "\n".join(lines) + "\n"
