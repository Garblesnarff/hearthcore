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

from .dumpfile import read_dump
from .integrity import parse_identity
from .logchannel import parse_playerbots_log

CLUSTER_YD = 15.0
NEAR_WIPE_WINDOW_S = 60.0
FINAL_BOSS_ENTRY = 639  # Edwin VanCleef, experiments/deadmines/stages.json (route.final_boss_entry)
_LEAD_BRANCH = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) .*\blead decision: .*?\bbranch=(\S*?)@(\d+)s")
_OPP_REASON = re.compile(r"\(([^()]*)\)\s*$")
_TARGET_XYZ = re.compile(r"^\s*(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)\s*$")


class SummaryError(ValueError):
    """The run cannot be summarised (empty dump, no run_start). The CLI prints it and exits 1."""


def boss_names() -> dict[int, str]:
    """Boss entry -> name from the Deadmines route spec. Empty when the spec is unreadable (entries are then shown)."""
    try:
        from .deadmines import load_spec
        return {int(b["entry"]): str(b["name"]) for b in load_spec()["route"]["bosses"]}
    except (OSError, ValueError, KeyError):
        return {}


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


def summarize_run(dump_dir: str | Path, *, log_lines: Sequence[str] | None = None, window_s: float = NEAR_WIPE_WINDOW_S,
                  healer_guids: Iterable[int] = (), log_utc_offset_minutes: int | None = None) -> dict[str, Any]:
    """One dump directory (and optional log lines) -> the summary dict. Raises ``DumpError`` (a ``ValueError``) when the
    dump is refused and ``SummaryError`` when it holds no events or no ``run_start``. Reads files only."""
    cap = read_dump(dump_dir)
    rows = sorted(cap["rows"], key=lambda r: r["seq"])
    if not rows:
        raise SummaryError("the dump holds no events")
    start = next((r for r in rows if r["event_type"] == "run_start"), None)
    if start is None:
        raise SummaryError("the dump has no run_start event: it is not a whole run")
    end = next((r for r in reversed(rows) if r["event_type"] == "run_end"), None)
    ident = parse_identity(start["detail"]) or {}
    names = boss_names()
    meta = cap["meta"]
    window = None
    if log_lines is not None and log_utc_offset_minutes is not None:
        off = dt.timedelta(minutes=log_utc_offset_minutes)
        t0 = dt.datetime.fromtimestamp(start["ts_ms"] / 1000.0, dt.timezone.utc).replace(tzinfo=None) + off
        t1 = dt.datetime.fromtimestamp((end or rows[-1])["ts_ms"] / 1000.0, dt.timezone.utc).replace(tzinfo=None) + off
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
    seqs = [r["seq"] for r in rows]
    dropped = cnt.get((0, "_dropped_total"))
    seq_max = cnt.get((0, "_seq_max"))
    warnings = []
    if dropped:
        warnings.append(f"{dropped} events were dropped by the producer: counts below are lower bounds")
    if seq_max is not None and seq_max != seqs[-1]:
        warnings.append(f"_seq_max is {seq_max} but the dump ends at seq {seqs[-1]}: rows are missing or extra")
    if end is None:
        warnings.append("no run_end event: the run is cut off or still going")
    log_state = log_final_state(log_lines, window) if log_lines is not None else None
    final_kill = any(b["entry"] == FINAL_BOSS_ENTRY for b in bosses)
    tel_state = _telemetry_state(end is not None, final_kill, len(wipes), len(bosses))
    last = end or rows[-1]
    return {
        "scenario": meta["scenario_id"], "run_id": meta["attempt_id"], "build_rev": ident.get("rev"), "core": ident.get("core"),
        "start": _iso(start["ts_ms"]), "end": _iso(end["ts_ms"]) if end else None,
        "duration_min": round((last["ts_ms"] - start["ts_ms"]) / 60000.0, 1),
        "final_state": log_state or tel_state, "final_state_source": "log" if log_state else "telemetry",
        "bosses_killed": {"count": len(bosses), "list": bosses},
        "wipes": {"count": len(wipes), "list": wipes},
        "near_wipes": {"count": len(near), "window_s": window_s, "healer_rule": bool(set(healer_guids)),
                       "list": [{"t": _iso(n["start_ms"]), "guids": n["guids"], "healer_died": n["healer_died"]} for n in near]},
        "deaths": {"total": len(deaths), "by_member": dict(sorted(by_member.items(), key=lambda kv: -kv[1])),
                   "null_position": len(deaths) - len(located), "clusters": clusters, "cluster_radius_yd": CLUSTER_YD},
        "stalls": sum(r["event_type"] == "stuck_detected" for r in rows),
        "nav_failures": {"count": len(navs), "list": navs},
        "branches": count_branches(log_lines, window) if log_lines is not None else None,
        "spirit_releases": None,
        "integrity": {"events": len(rows), "seq_max": seq_max, "dropped_total": dropped, "warnings": warnings},
    }


def totals(runs: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Sum the countable fields of several run summaries (one totals row)."""
    br: dict[str, int] = {}
    for r in runs:
        for k, v in (r["branches"] or {}).items():
            br[k] = br.get(k, 0) + v
    return {"runs": len(runs), "duration_min": round(sum(r["duration_min"] for r in runs), 1),
            "bosses_killed": sum(r["bosses_killed"]["count"] for r in runs), "wipes": sum(r["wipes"]["count"] for r in runs),
            "near_wipes": sum(r["near_wipes"]["count"] for r in runs), "deaths": sum(r["deaths"]["total"] for r in runs),
            "null_position": sum(r["deaths"]["null_position"] for r in runs), "stalls": sum(r["stalls"] for r in runs),
            "nav_failures": sum(r["nav_failures"]["count"] for r in runs), "events": sum(r["integrity"]["events"] for r in runs),
            "dropped_total": sum(r["integrity"]["dropped_total"] or 0 for r in runs),
            "branches": dict(sorted(br.items(), key=lambda kv: (-kv[1], kv[0]))) if any(r["branches"] is not None for r in runs) else None,
            "warnings": sum(len(r["integrity"]["warnings"]) for r in runs)}


def format_json(runs: Sequence[dict[str, Any]]) -> str:
    return json.dumps({"runs": list(runs), "totals": totals(runs)}, indent=2, sort_keys=True)


def _xyz(p: list[float] | None) -> str:
    return "no position" if p is None else f"({p[0]:g}, {p[1]:g}, {p[2]:g})"


def format_markdown(runs: Sequence[dict[str, Any]]) -> str:
    """One table row per run, a totals row, then per-run detail lines."""
    head = ("| scenario | run | build rev | start | end | min | final state | bosses | wipes | near-wipes | deaths (no pos) | stalls | nav fail | events | dropped |\n"
            "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|")
    lines = [head]
    for r in runs:
        lines.append(f"| {r['scenario']} | {r['run_id']} | {r['build_rev'] or '-'} | {r['start']} | {r['end'] or '-'} | {r['duration_min']:g} "
                     f"| {r['final_state']} | {r['bosses_killed']['count']} | {r['wipes']['count']} | {r['near_wipes']['count']} "
                     f"| {r['deaths']['total']} ({r['deaths']['null_position']}) | {r['stalls']} | {r['nav_failures']['count']} "
                     f"| {r['integrity']['events']} | {r['integrity']['dropped_total'] if r['integrity']['dropped_total'] is not None else '?'} |")
    t = totals(runs)
    lines.append(f"| **total ({t['runs']} runs)** | | | | | {t['duration_min']:g} | | {t['bosses_killed']} | {t['wipes']} | {t['near_wipes']} "
                 f"| {t['deaths']} ({t['null_position']}) | {t['stalls']} | {t['nav_failures']} | {t['events']} | {t['dropped_total']} |")
    for r in runs:
        lines += ["", f"### {r['scenario']} #{r['run_id']}", ""]
        lines.append(f"- Final state: {r['final_state']} (from {r['final_state_source']})")
        lines.append("- Bosses: " + (", ".join(b["name"] for b in r["bosses_killed"]["list"]) or "none"))
        for w in r["wipes"]["list"]:
            lines.append(f"- Wipe at {w['t']} {_xyz(w['pos'])}")
        for n in r["near_wipes"]["list"]:
            lines.append(f"- Near-wipe at {n['t']}: guids {n['guids']}" + (" (healer died)" if n["healer_died"] else ""))
        if not r["near_wipes"]["healer_rule"]:
            lines.append("- Near-wipe rule: 2+ members dead (healer rule off: no --healer guid given)")
        d = r["deaths"]
        lines.append("- Deaths by member (guid): " + (", ".join(f"{g}={n}" for g, n in d["by_member"].items()) or "none"))
        for c in d["clusters"]:
            lines.append(f"- Death cluster ({d['cluster_radius_yd']:g} yd): {c['deaths']} deaths near {_xyz(c['center'])}, guids {c['guids']}")
        for n in r["nav_failures"]["list"]:
            dz = "no |dz|" if n["abs_dz"] is None else f"|dz| {n['abs_dz']:g}"
            lines.append(f"- Nav failure {n['t']} target {n['target_entry']} ({n['kind']}): tank {_xyz(n['tank_pos'])}, target {_xyz(n['target_pos'])}, {dz}")
        if r["branches"] is not None:
            lines.append("- Lead branches: " + (", ".join(f"{k}={v}" for k, v in r["branches"].items()) or "none in the log"))
        lines.append("- Spirit releases: not recorded in the dump format")
        i = r["integrity"]
        lines.append(f"- Integrity: events={i['events']} _seq_max={i['seq_max'] if i['seq_max'] is not None else '?'} "
                     f"_dropped_total={i['dropped_total'] if i['dropped_total'] is not None else '?'}")
        lines += [f"- WARNING: {w}" for w in i["warnings"]]
    return "\n".join(lines) + "\n"
