"""check-run: an automatic PASS / FAIL / UNKNOWN for ONE complete bot-only dungeon run (issue #17), read from a file dump.

It reuses ``runsummary.summarize_run`` for all parsing (it does not parse a dump itself) and judges the summary against an
explicit contract, ``CONTRACT`` below. Nothing is read from a database, nothing is written.

Rules that never bend:
  * UNKNOWN is never turned into PASS. Overall PASS needs every criterion PASS; any FAIL gives FAIL; otherwise UNKNOWN.
  * A criterion that relies on an event type is UNKNOWN when the run's capability mask (``run_start.val_b``) is 0 or has
    that bit cleared, unless the dump itself proves the answer (an event that is present is present).
  * When events were dropped, a count can only be a lower bound: "no wipes / no stalls / all bosses" PASS becomes UNKNOWN.
    A FAIL stays FAIL (a lower bound that is already too high is too high).

Native writers (mod-playerbots-companions/src/Bot): ``_dropped_total`` CompanionTelemetry.cpp:673, ``_seq_max`` :676,
``_humans_online_max`` :677 (counted at :238-243 and :309), capability mask = ``run_start.val_b`` :631 (built by
``ImplementedMask`` CompanionTelemetryLogic.h:102). The native wipe limit is NOT written to the dump
(CompanionCoopLifecycleLogic.h:45 default 3, abort when wipeCount >= limit at :543-546; config
``AiPlayerbot.Companion.Coop.MaxWipes``, CompanionBrain.cpp:2430).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Sequence

from .compare import wilson_interval
from . import routes
from .dumpfile import read_sidecar
from .runsummary import SummaryError, boss_names, describe_filter, summarize_run, summarize_run_map  # noqa: F401
from .telemetry import decode_mask

PASS, FAIL, UNKNOWN = "PASS", "FAIL", "UNKNOWN"
DEFAULT_MAX_WIPES = 2          # the dump does not record the run's own limit; same default as continuation.DEFAULT_MAX_WIPE_RETRIES
DEFAULT_MAX_MINUTES = 120.0
ROUTES = tuple(routes.ROUTE_NAMES)  # "stockade", "deadmines": the maps of routes.py
MIN_SET_RUNS = 10
Z95 = 1.96
SET_WARNING = "n runs: this interval is wide; do not compare sets on fewer than 10 runs each"
EXIT = {PASS: 0, FAIL: 1, UNKNOWN: 2}
IDENT_KEYS = ("rev", "core", "realm", "boot")

# id, name, rule, event types relied on. Rule 5's text is kept word for word (outputs must not change); the boss list is the run's
# map in routes.py, which for Deadmines equals experiments/deadmines/stages.json.
CONTRACT = (
    (1, "run_start", "run_start present, detail parses as schema1|rev=|core=|realm=|boot= (rev is reported)", ("run_start",)),
    (2, "run_end", "run_end present and no event row follows the last run_end", ("run_end",)),
    (3, "integrity", "_dropped_total == 0 and _seq_max == number of events; both counters must exist", ()),
    (4, "no human", "_humans_online_max == 0 (max real players online in one poll); counter must exist", ()),
    (5, "all bosses", "every boss of the route (experiments/deadmines/stages.json) has a boss_killed event", ("boss_killed",)),
    (6, "wipes", "party_wipe count <= --max-wipes", ("party_wipe",)),
    (7, "no stall", "zero stuck_detected events and telemetry state is not 'stalled'", ("stuck_detected",)),
    (8, "duration", "run_start to run_end <= --max-minutes", ("run_start", "run_end")),
    (9, "capability mask", "every event type the criteria above rely on is in the mask (run_start.val_b); a mask of 0 is 'missing'",
     ("run_start", "run_end", "boss_killed", "party_wipe", "stuck_detected")),
)
LIFECYCLE_RE = re.compile(r"completed \(boss_killed:e([0-9]{1,9}):b([0-9]{1,9}):l([0-9]{1,9})\)", re.ASCII)
PET_DEFECT = "credited by lifecycle state, telemetry row missing (known defect: kill by pet)"


class LifecycleError(ValueError):
    """``--lifecycle-state`` is not exactly ``completed (boss_killed:e<entry>:b<count>:l<n>)``."""


def parse_lifecycle_state(text: str) -> dict[str, int]:
    """Strict parse of the native completion token (CompanionCoopLifecycleLogic.h:447, ``FormatCompletionOutcomeReason``): ``e`` = final
    boss entry killed, ``b`` = number of boss entries the run recorded as killed, ``l`` = looted item count. Anything else raises."""
    m = LIFECYCLE_RE.fullmatch(text) if isinstance(text, str) else None
    if not m:
        raise LifecycleError(f"--lifecycle-state {text!r} is not 'completed (boss_killed:e<entry>:b<count>:l<n>)' "
                             "(full form only; digits only)")
    g = [int(x) for x in m.groups()]
    return {"entry": g[0], "bosses": g[1], "loot": g[2]}


HUMAN_NOTE = ("A human ONLINE is not the same as a human IN THE GROUP. The counter is the most real (non-bot) players online "
              "on the whole server in one periodic poll; the dump has no per-player or group-membership record.")


def _row(cid: int, name: str, status: str, evidence: Any, threshold: str, note: str = "") -> dict[str, Any]:
    return {"id": cid, "name": name, "status": status, "evidence": evidence, "threshold": threshold, "note": note}


def overall(statuses: Sequence[str]) -> str:
    """PASS only if all PASS; FAIL if any FAIL; else UNKNOWN. Empty is UNKNOWN."""
    if not statuses:
        return UNKNOWN
    if FAIL in statuses:
        return FAIL
    return PASS if all(s == PASS for s in statuses) else UNKNOWN


def _missing_events(mask: Any, needed: Sequence[str]) -> list[str]:
    """Event types in ``needed`` that the mask does not vouch for. A missing mask vouches for nothing."""
    if mask == "missing" or not isinstance(mask, int):
        return list(needed)
    can = decode_mask(mask)
    return [e for e in needed if e not in can]


def check_summary(s: dict[str, Any], *, max_wipes: int | None = None, max_minutes: float = DEFAULT_MAX_MINUTES,
                  allow_humans_online: bool = False, lifecycle: dict[str, int] | None = None, map_id: int | None = None,
                  route_name: str | None = None,
                  lifecycle_source: str = "operator (--lifecycle-state); not in the dump",
                  malformed_dump_lifecycle: str | None = None) -> dict[str, Any]:
    """Judge one ``summarize_run`` result. Pure. ``lifecycle`` is a parsed ``--lifecycle-state`` (second evidence for criterion 5).
    ``map_id`` / ``route_name``: the dungeon (or wing on multi-wing maps) the run was in (``routes.py``); it picks the boss list and
    the final boss. None: inferred from the boss entries in the summary (``routes.resolve_route``); when that tells nothing, or two
    dungeons/wings, criterion 5 is UNKNOWN and no exception is raised."""
    map_note = ""
    route_spec: dict[str, Any] | None = None
    inferred_route_name = route_name or s["integrity"].get("route_name")
    ents = [{"event_type": "boss_killed", "val_a": e, "map_id": 0} for e in
            list(s["integrity"].get("boss_entries_before_end") or ()) + [b["entry"] for b in s["bosses_killed"]["list"]]]
    if route_name is not None:
        try:
            rmap, route_spec = routes.route_by_name(route_name)
            if map_id is not None and map_id != rmap:
                map_note = f"--route {route_name} (map {rmap}) and --map {map_id} disagree"
                map_id, route_spec = None, None
            else:
                map_id = rmap
        except routes.MapError as exc:
            map_note = str(exc)
            map_id, route_spec = None, None
    elif map_id is not None and map_id not in routes.MULTI_WING_MAPS:
        try:
            route_spec = routes.route(map_id)
        except routes.MapError as exc:
            map_note = str(exc)
            map_id, route_spec = None, None
    else:
        try:
            # Resolve via boss entries (handles single-wing and multi-wing maps like 189 SM)
            res_map, res_spec, _ = routes.resolve_route(
                ents,
                explicit_map=map_id,
                explicit_route=inferred_route_name if map_id in routes.MULTI_WING_MAPS else None,
            )
            map_id, route_spec = res_map, res_spec
        except routes.MapError as exc:
            map_note = str(exc)
            map_id, route_spec = None, None
        if map_id is None and not map_note:
            map_note = "cannot tell the dungeon; give --map " + "|".join(str(k) for k in sorted(routes.ROUTES))
    final_boss = None if route_spec is None else route_spec["final"]
    mask, integ = s["capability_mask"], s["integrity"]
    dropped, seq_max, events = integ["dropped_total"], integ["seq_max"], integ["events"]
    lost = bool(dropped)  # None (unknown) is handled by criterion 3, not here
    wipe_limit = DEFAULT_MAX_WIPES if max_wipes is None else max_wipes
    limit_note = ("default used: the dump does not record the run's own wipe limit" if max_wipes is None
                  else "limit given with --max-wipes")
    rows: list[dict[str, Any]] = []
    credited = False

    def unproven(*events_needed: str) -> str:
        miss = _missing_events(mask, events_needed)
        if not miss:
            return ""
        return ("capability mask missing" if mask == "missing" else "not in capability mask: " + ", ".join(miss))

    # 1
    ident = integ.get("identity")
    if ident and all(ident.get(k) for k in IDENT_KEYS):
        rows.append(_row(1, "run_start", PASS, f"rev={ident['rev']} core={ident['core']} realm={ident['realm']} boot={ident['boot']}",
                         CONTRACT[0][2]))
    else:
        rows.append(_row(1, "run_start", UNKNOWN, f"run_start detail not a full identity: {ident}", CONTRACT[0][2],
                         "run_start exists but its detail is not schema1|rev=|core=|realm=|boot= (producer before #283?)"))
    # 2
    late = integ.get("rows_after_run_end", 0)
    if s["end"] is not None and late:
        rows.append(_row(2, "run_end", FAIL, f"run_end at {s['end']}, {late} event row(s) after it", CONTRACT[1][2],
                         "rows after run_end: the run is not closed or the dump mixes runs; they are not counted for criterion 5"))
    elif s["end"] is not None:
        rows.append(_row(2, "run_end", PASS, f"run_end at {s['end']}, no rows after it", CONTRACT[1][2]))
    elif unproven("run_end"):
        rows.append(_row(2, "run_end", UNKNOWN, "no run_end row", CONTRACT[1][2], unproven("run_end")))
    else:
        rows.append(_row(2, "run_end", FAIL, "no run_end row", CONTRACT[1][2], "the run is cut off or still going"))
    # 3
    ev = f"events={events} _seq_max={seq_max} _dropped_total={dropped}"
    seq_warn = [w for w in integ["warnings"] if "_seq_max" in w]
    if dropped is None or seq_max is None:
        rows.append(_row(3, "integrity", UNKNOWN, ev, CONTRACT[2][2], "counter missing: " + ", ".join(
            n for n, v in (("_dropped_total", dropped), ("_seq_max", seq_max)) if v is None)))
    elif dropped > 0 or seq_max != events or seq_warn:
        why = ([f"{dropped} events dropped"] if dropped > 0 else []) + ([f"_seq_max {seq_max} != {events} events"] if seq_max != events else []) + seq_warn
        rows.append(_row(3, "integrity", FAIL, ev, CONTRACT[2][2], "; ".join(why)))
    else:
        rows.append(_row(3, "integrity", PASS, ev, CONTRACT[2][2]))
    # 4
    h = integ.get("humans_online_max")
    if h is None:
        rows.append(_row(4, "no human", UNKNOWN, "_humans_online_max not recorded", CONTRACT[3][2],
                         "counter absent (producer before #283). " + HUMAN_NOTE))
    elif h > 0 and allow_humans_online:
        rows.append(_row(4, "no human", UNKNOWN, f"_humans_online_max={h}", CONTRACT[3][2],
                         "human online on the server; group membership is not recorded (--allow-humans-online). " + HUMAN_NOTE))
    elif h > 0:
        rows.append(_row(4, "no human", FAIL, f"_humans_online_max={h}", CONTRACT[3][2], HUMAN_NOTE))
    else:
        rows.append(_row(4, "no human", PASS, "_humans_online_max=0", CONTRACT[3][2],
                         "no real player was seen in any poll; a login between two polls would not be seen. " + HUMAN_NOTE))
    # 5
    need = dict(route_spec["required"]) if route_spec is not None else {}
    killed = set(integ["boss_entries_before_end"]) if s["bosses_killed"]["count"] is not None else None  # kills after run_end do not count
    thr5 = CONTRACT[4][2] if map_id in (None, 36) else f"every boss of the route (routes.py, map {map_id} {route_spec['name']}) has a boss_killed event"
    if map_id is None:
        rows.append(_row(5, "all bosses", UNKNOWN, map_note, thr5, map_note))
    elif not need:
        rows.append(_row(5, "all bosses", UNKNOWN, "route spec unreadable", thr5))
    elif killed is None:
        rows.append(_row(5, "all bosses", UNKNOWN, "boss_killed not recorded", thr5, unproven("boss_killed")))
    else:
        miss = [f"{n} ({e})" for e, n in need.items() if e not in killed]
        ev5 = f"killed {len(need) - len(miss)} of {len(need)}" + (f"; missing: {', '.join(miss)}" if miss else "")
        credit = None  # lifecycle state as second evidence: never for a missing FINAL boss, never when rows may have been lost
        if miss and lifecycle is not None:
            if final_boss not in killed:
                credit = f"not credited: the final boss ({final_boss}) has no boss_killed row"
            elif lifecycle["entry"] != final_boss:
                credit = f"not credited: lifecycle final boss is e{lifecycle['entry']}, the route's final boss is {final_boss}"
            elif lifecycle["bosses"] < len(need):
                credit = f"not credited: lifecycle reports b{lifecycle['bosses']}, the route needs {len(need)} bosses"
            elif lost or unproven("boss_killed"):
                credit = "not credited: boss_killed rows are not reliable here (events dropped or mask bit cleared)"
            else:
                credit = ""
        if not miss:  # the kill rows are present, so they prove themselves
            rows.append(_row(5, "all bosses", PASS, ev5, thr5))
        elif malformed_dump_lifecycle is not None:
            rows.append(_row(5, "all bosses", UNKNOWN, ev5, thr5,
                             f"malformed dump.json lifecycle_state {malformed_dump_lifecycle!r}; expected 'completed (boss_killed:e<entry>:b<count>:l<n>)'"))
        elif credit == "":
            ev5c = (f"killed {len(need) - len(miss)} of {len(need)} in telemetry; missing: {', '.join(miss)}; {PET_DEFECT}; "
                    f"lifecycle e{lifecycle['entry']} b{lifecycle['bosses']} l{lifecycle['loot']}")
            credited = True
            cred_note = ("second evidence is from dump.json (driver, SQL outcome)"
                         if "dump.json" in lifecycle_source
                         else "second evidence is the operator-supplied --lifecycle-state; the dump does not contain it")
            rows.append(_row(5, "all bosses", PASS, ev5c, thr5, cred_note))
        elif lost or unproven("boss_killed"):
            rows.append(_row(5, "all bosses", UNKNOWN, ev5, thr5, ("events were dropped: a missing kill may be a lost row" if lost else unproven("boss_killed")) + (f"; {credit}" if credit else "")))
        else:
            rows.append(_row(5, "all bosses", FAIL, ev5, thr5, credit or ""))
    # 6
    wc = s["wipes"]["count"]
    thr6 = f"party_wipe count <= {wipe_limit} ({limit_note})"
    if wc is None:
        rows.append(_row(6, "wipes", UNKNOWN, "party_wipe not recorded", thr6, unproven("party_wipe")))
    elif wc > wipe_limit:
        rows.append(_row(6, "wipes", FAIL, f"wipes={wc}", thr6))
    elif lost or unproven("party_wipe"):
        rows.append(_row(6, "wipes", UNKNOWN, f"wipes={wc} (lower bound)", thr6,
                         "events were dropped: more wipes may have happened" if lost else unproven("party_wipe") + ": a 0 may mean not recorded"))
    else:
        rows.append(_row(6, "wipes", PASS, f"wipes={wc}", thr6, limit_note))
    # 7
    st = s["stalls"]
    thr7 = CONTRACT[6][2]
    if st is None:
        rows.append(_row(7, "no stall", UNKNOWN, "stuck_detected not recorded", thr7, unproven("stuck_detected")))
    elif st > 0:
        rows.append(_row(7, "no stall", FAIL, f"stuck_detected={st} telemetry_state={s['telemetry_state']}", thr7))
    elif s["telemetry_state"] == "stalled" and _missing_events(mask, ("boss_killed", "party_wipe")):
        rows.append(_row(7, "no stall", UNKNOWN, f"stuck_detected=0 telemetry_state=stalled", thr7,
                         "the derived 'stalled' state needs boss_killed and party_wipe rows; " + unproven("boss_killed", "party_wipe")))
    elif s["telemetry_state"] == "stalled":
        rows.append(_row(7, "no stall", FAIL, f"stuck_detected=0 telemetry_state=stalled", thr7))
    elif lost or unproven("stuck_detected"):
        rows.append(_row(7, "no stall", UNKNOWN, f"stuck_detected={st} (lower bound)", thr7,
                         "events were dropped" if lost else unproven("stuck_detected") + ": a 0 may mean not recorded"))
    else:
        rows.append(_row(7, "no stall", PASS, f"stuck_detected=0 telemetry_state={s['telemetry_state']}", thr7,
                         f"nav_failure events ({s['nav_failures']['count']}) are reported in summarize-run, not judged here"))
    # 8
    thr8 = f"duration <= {max_minutes:g} min"
    if s["end"] is None:
        rows.append(_row(8, "duration", UNKNOWN, f"{s['duration_min']:g} min so far (no run_end)", thr8, "no run_end: the duration is not final"))
    elif s["duration_min"] > max_minutes:
        rows.append(_row(8, "duration", FAIL, f"{s['duration_min']:g} min", thr8))
    else:
        rows.append(_row(8, "duration", PASS, f"{s['duration_min']:g} min", thr8))
    # 9
    relied = CONTRACT[8][3]
    miss = _missing_events(mask, relied)
    if mask == "missing":
        rows.append(_row(9, "capability mask", UNKNOWN, "mask missing (run_start val_b is 0)", CONTRACT[8][2],
                         "criteria 5, 6, 7 cannot be proven from a missing mask"))
    elif miss:
        rows.append(_row(9, "capability mask", UNKNOWN, "not in mask: " + ", ".join(miss), CONTRACT[8][2]))
    else:
        rows.append(_row(9, "capability mask", PASS, f"mask {mask:#x} covers {', '.join(relied)}", CONTRACT[8][2]))
    for r5 in rows:
        if r5["id"] == 5:
            r5["basis"] = "lifecycle_state" if credited else "telemetry"
    status = overall([r["status"] for r in rows])
    part = s.get("participants")
    reason = None
    if part and part.get("none_listed_present"):
        reason = part["problem"]
        status = UNKNOWN  # a wrong list leaves nothing to judge: never PASS, never FAIL
    return {"verdict_reason": reason, "lifecycle_credited": credited, "scenario": s["scenario"], "run_id": s["run_id"], "build_rev": s["build_rev"], "route": "unknown" if route_spec is None else route_spec["name"], "overall": status,
            "exit_code": EXIT[status], "criteria": rows, "max_wipes": wipe_limit, "max_wipes_source": "given" if max_wipes is not None else "default",
            "max_minutes": max_minutes, "participants": s.get("participants"),
            "lifecycle_state": None if lifecycle is None else {"entry": lifecycle["entry"], "bosses": lifecycle["bosses"], "loot": lifecycle["loot"],
                                                               "source": lifecycle_source}}


def check_run(dump_dir: str | Path, *, route: str | None = None, max_wipes: int | None = None, max_minutes: float = DEFAULT_MAX_MINUTES,
              allow_humans_online: bool = False, log_lines: Sequence[str] | None = None,
              participants: Any = None, lifecycle_state: str | None = None, map_id: int | None = None) -> dict[str, Any]:
    """Read one dump (through ``summarize_run``) and judge it. Raises ``DumpError`` when the dump is refused, ``ParticipantsError`` for a
    bad or unrecorded ``participants``, ``LifecycleError`` for a malformed ``lifecycle_state`` and ``routes.MapError`` when the dungeon
    cannot be told (``map_id`` / ``route`` not given and the dump shows none) or the evidence conflicts. The dungeon comes from the dump
    itself (the ``map_id`` column of its boss / pull / wipe rows, or the boss entries); ``map_id`` (``--map``) or ``route`` fills in."""
    if route is not None and route not in ROUTES:
        raise ValueError(f"unknown route {route!r}: known routes are {', '.join(ROUTES)}")
    if route is not None:
        rmap = routes.ROUTE_NAMES[route]
        if map_id is not None and map_id != rmap:
            raise routes.MapError(f"--route {route} (map {rmap}) and --map {map_id} disagree")
        map_id = rmap
    lifecycle_source = "operator (--lifecycle-state); not in the dump"
    malformed_dump_lifecycle: str | None = None
    side = read_sidecar(dump_dir)
    side_lc = side.get("lifecycle_state")
    if lifecycle_state is not None:
        lifecycle = parse_lifecycle_state(lifecycle_state)
        if isinstance(side_lc, str) and side_lc.strip() and side_lc.strip() != lifecycle_state.strip():
            raise LifecycleError(f"--lifecycle-state ({lifecycle_state!r}) conflicts with dump.json lifecycle_state ({side_lc!r})")
    else:
        lifecycle = None
        if isinstance(side_lc, str) and side_lc.strip():
            s_lc = side_lc.strip()
            if LIFECYCLE_RE.fullmatch(s_lc):
                lifecycle = parse_lifecycle_state(s_lc)
                lifecycle_source = "from dump.json (driver, SQL outcome)"
            elif s_lc.startswith("completed"):
                malformed_dump_lifecycle = s_lc
    found = None
    try:
        s, found = summarize_run_map(dump_dir, log_lines=log_lines, participants=participants, map_id=map_id, route_name=route)
    except routes.MapError:
        raise  # conflicting evidence: no verdict
    except SummaryError as exc:
        no_start = "no run_start" in str(exc)
        rows = [_row(c[0], c[1], FAIL if (c[0] == 1 and no_start) else UNKNOWN, str(exc), c[2]) for c in CONTRACT]
        st = overall([r["status"] for r in rows])
        fallback_route = route if route is not None else ("unknown" if map_id is None else routes.route(map_id)["name"])
        return {"scenario": None, "run_id": None, "build_rev": None, "route": fallback_route, "overall": st, "exit_code": EXIT[st], "criteria": rows,
                "max_wipes": max_wipes, "max_wipes_source": "n/a", "max_minutes": max_minutes, "participants": None, "lifecycle_state": None, "verdict_reason": None, "lifecycle_credited": False}
    if found is None:
        raise routes.MapError("cannot tell the dungeon; give --map " + "|".join(str(k) for k in sorted(routes.ROUTES)))
    resolved_route_name = route or s["integrity"].get("route_name")
    return check_summary(s, max_wipes=max_wipes, max_minutes=max_minutes, allow_humans_online=allow_humans_online,
                         lifecycle=lifecycle, map_id=found, route_name=resolved_route_name,
                         lifecycle_source=lifecycle_source,
                         malformed_dump_lifecycle=malformed_dump_lifecycle)


def set_summary(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Counts and the PASS rate with a 95% Wilson interval (``compare.wilson_interval``). UNKNOWN counts as not-PASS in the
    rate, so the rate is a floor, never a flattering number."""
    n = len(results)
    c = {k: sum(r["overall"] == k for r in results) for k in (PASS, FAIL, UNKNOWN)}
    out: dict[str, Any] = {"runs": n, **{k.lower(): v for k, v in c.items()}, "pass_rate": None, "ci95": None, "warning": None}
    if n:
        lo, hi = wilson_interval(c[PASS], n, Z95)
        out["pass_rate"], out["ci95"] = round(c[PASS] / n, 3), [round(lo, 3), round(hi, 3)]
    if n < MIN_SET_RUNS:
        out["warning"] = SET_WARNING
    return out


def format_json(results: Sequence[dict[str, Any]], summary: dict[str, Any] | None = None) -> str:
    """One result (no ``summary``): the result dict plus the human note. A set: ``{runs, set, human_note}``."""
    if summary is None:
        return json.dumps({**results[0], "human_note": HUMAN_NOTE}, indent=2, sort_keys=True)
    return json.dumps({"runs": list(results), "set": summary, "human_note": HUMAN_NOTE}, indent=2, sort_keys=True)


def format_markdown(r: dict[str, Any]) -> str:
    cred = ""
    if r.get("lifecycle_credited"):
        lc_src = (r.get("lifecycle_state") or {}).get("source", "")
        cred = (" (boss row credited by lifecycle state from dump.json)"
                if "dump.json" in lc_src
                else " (boss row credited by operator-supplied lifecycle state)")
    lines = [f"## check-run: {r['overall']}{cred} (exit {r['exit_code']})", "",
             f"Run: {r['scenario']} #{r['run_id']} rev {r['build_rev'] or '-'}; route {r['route']}"]
    p = r.get("participants")
    if r.get("verdict_reason"):
        lines.append(f"REASON: {r['verdict_reason']}")
    if p:
        if p["warning"]:
            lines.append(f"WARNING: {p['warning']}")
        lines.append(describe_filter(p))
        lines += [f"Note: {n}" for n in p["notes"]]
    lines += ["", "| # | criterion | result | evidence | threshold |", "|---|---|---|---|---|"]
    for c in r["criteria"]:
        cell = lambda v: str(v).replace("|", "\\|")  # noqa: E731
        lines.append(f"| {c['id']} | {c['name']} | {c['status']} | {cell(c['evidence'])} | {cell(c['threshold'])} |")
    notes = [f"- {c['id']} {c['name']}: {c['note']}" for c in r["criteria"] if c["note"]]
    if notes:
        lines += ["", "Notes:", *notes]
    lines += ["", "This check reads a dump after the fact. It does not prove the bots returned to normal play afterwards."]
    return "\n".join(lines) + "\n"


def format_set_markdown(results: Sequence[dict[str, Any]], paths: Sequence[str], summary: dict[str, Any]) -> str:
    lines = ["| dump | run | result | failed or unknown criteria |", "|---|---|---|---|"]
    for p, r in zip(paths, results):
        bad = ", ".join(f"{c['id']} {c['name']} {c['status']}" for c in r["criteria"] if c["status"] != PASS) or "-"
        lines.append(f"| {p} | {r['scenario']} #{r['run_id']} | {r['overall']}{' (lifecycle-credited)' if r.get('lifecycle_credited') else ''} | {bad} |")
    lines += [f"WARNING ({p}): {r['participants']['warning']}" for p, r in zip(paths, results) if r.get("participants") and r["participants"]["warning"]]
    lines += ["", f"PASS {summary['pass']} / FAIL {summary['fail']} / UNKNOWN {summary['unknown']} of {summary['runs']} runs"]
    if summary["pass_rate"] is not None:
        lo, hi = summary["ci95"]
        lines.append(f"Pass rate {summary['pass_rate']:.1%} (95% Wilson interval {lo:.1%} to {hi:.1%}; UNKNOWN counts as not PASS)")
    if summary["warning"]:
        lines.append(summary["warning"])
    return "\n".join(lines) + "\n"
