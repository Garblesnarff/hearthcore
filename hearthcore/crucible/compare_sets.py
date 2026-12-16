"""compare-sets: compare two SETS of bot-only dungeon lab runs (issue #336, C2) with honest small-sample statistics.

Per run it reuses the existing readers and does not parse a dump itself:
  * ``runsummary.summarize_run`` (counts, run minutes, final state from the log) and ``runcheck.check_summary`` (the 9 criteria),
  * ``runsummary.resolve_participants`` / ``filter_participant_rows`` through ``summarize_run`` (the ``--participants`` filter),
  * ``wipe_forensics.analyse_dump`` (wipe labels, only when ``--log`` is given).

How the three per-run decisions are made (nothing is guessed):
  * COUNTED or EXCLUDED. Excluded when a human was online (criterion 4 is not PASS: ``_humans_online_max`` > 0 or missing), when the dump is
    incomplete (the dump is refused, has no run_start, or criterion 1 run_start, 2 run_end or 3 integrity is not PASS), or when
    ``check-run`` cannot decide (criterion 5 all bosses is UNKNOWN, or the overall verdict is UNKNOWN). The reason is printed.
  * CLEARED. ``runcheck`` criterion 5 "all bosses" is PASS: every boss of the route has a ``boss_killed`` row before ``run_end``.
  * STALLED. Two sources, both existing evidence:
      - the log line ``Opportunity #N finalized as '<state>' (<reason>)`` (CompanionBrain.cpp:3107) whose reason is ``run_stalled``
        (CompanionCoopLifecycleLogic.h:761) or ``coop_tank_stuck_water`` (CompanionLeadStrategy.cpp:3264 -> RequestAbort
        CompanionCoopLifecycleLogic.h:1160); read through ``runsummary.log_final_state``; needs ``--log`` AND ``--log-utc-offset-minutes``;
      - the telemetry state ``stalled`` of ``summarize_run`` (run_end present, no boss killed, no wipe), only when the capability mask
        records ``boss_killed`` and ``party_wipe``.
    Neither abort reason is a telemetry event: without a log only the second source exists and the output says so.

Pure functions (``wilson``, ``fisher_exact_two_sided``, ``summarize_set``, ``compare_sets``, ``verdict``, formatters) take plain data. File
reading lives in ``load_run`` and ``run_cli``.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Sequence

from . import runcheck as RC
from . import runsummary as RS
from .compare import wilson_interval
from .dumpfile import DumpError
from .logchannel import parse_playerbots_log
from .wipe_forensics import InputError as WF_InputError

ALPHA = 0.05
Z95 = 1.959964
LOG_AFTER_END_S = 60          # a finalize line may land after run_end (not used for pattern counts)
LOG_BEFORE_START_S = 100      # wipe-forensics looks 90 s (+1 s) before a wipe
NO_END_SLACK_S = 6            # duration_min is rounded to 0.1 min when there is no run_end
MIN_RUNS_PER_SET = 10
STALL_REASONS = ("run_stalled", "coop_tank_stuck_water")
NEEDS_LOG = "needs --log"
NEEDS_OFFSET = "needs --log-utc-offset-minutes"
LABEL_ORDER = ("pre_tank_engage", "chained_fight", "healer_far_pull", "boss_fight", "unknown")
_LOG_TS = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) (.*)$")
_PATTERN_NAME = re.compile(r"[A-Za-z0-9_.-]+")

VERDICT_RULES = (
    "R1. A set with no counted run: no comparison is made.",
    f"R2. Fisher exact two-sided p < {ALPHA}: the line says the clear rate is higher in the set that has the higher rate (p given). "
    "It does not say why: the sets may differ in more than the build.",
    f"R3. p >= {ALPHA}: the line says the samples cannot tell the sets apart on clear rate (p, n of both sets). "
    "'better' and 'worse' are never used for clear rate unless R2 holds.",
    f"R4. A set with fewer than {MIN_RUNS_PER_SET} counted runs adds a warning line.",
    "R5. Stalls, wipes, run minutes and label counts are printed as counts and means only. They get no verdict.",
    "R6. A run is excluded when a human was online, the dump is incomplete, or check-run cannot decide. It is listed with the reason and is not in any count.",
    "R7. With --log, the run's own finalize line 'Opportunity #N finalized as 'completed' (boss_killed:e<entry>:b<count>:l<n>)' (from run_start to 60 s after run_end; "
    "the first one after run_end, else the last one inside the run) is passed to check-run as the lifecycle state: criterion 5 passes when the final boss row is present and b is at least the route's boss count. "
    "Such a run is 'cleared (lifecycle credit)' and counted on its own line. Without it, a run with criterion 5 FAIL and missing boss rows is counted as not cleared, with a note and a warning (possible pet-kill telemetry gap).",
    "R8. A run with no run_end whose finalize line has the reason run_stalled or coop_tank_stuck_water is counted as a stall and a non-clear. Without that line it stays excluded.",
)


class CompareSetsError(ValueError):
    """Unusable input. The CLI prints the message and exits 2."""


# ----------------------------------------------------------------------------- statistics (pure)

def wilson(k: int, n: int, z: float | None = None) -> tuple[float, float] | None:
    """Wilson score interval of k of n (``compare.wilson_interval``). ``None`` for n == 0 (no interval exists)."""
    z = Z95 if z is None else z
    if n <= 0:
        return None
    if not 0 <= k <= n:
        raise ValueError(f"k={k} is outside 0..{n}")
    return wilson_interval(k, n, z)


def fisher_exact_two_sided(a: int, b: int, c: int, d: int) -> float | None:
    """Two-sided Fisher exact p for the table [[a, b], [c, d]] (a, c = successes of set 1 and 2; b, d = failures).
    Exact hypergeometric sum: the p-value is the total probability of every table with the same margins whose probability is not
    larger than the observed one (relative tolerance 1e-9 against float noise). ``None`` when a row or the table is empty."""
    if min(a, b, c, d) < 0:
        raise ValueError("counts must not be negative")
    n1, n2, k = a + b, c + d, a + c
    n = n1 + n2
    if n1 == 0 or n2 == 0:
        return None
    denom = math.comb(n, k)

    def prob(x: int) -> float:
        return math.comb(n1, x) * math.comb(n2, k - x) / denom

    p_obs = prob(a)
    lo, hi = max(0, k - n2), min(k, n1)
    total = sum(p for p in (prob(x) for x in range(lo, hi + 1)) if p <= p_obs * (1 + 1e-9))
    return min(1.0, total)


def _fmt_p(p: float | None) -> str:
    if p is None:
        return "n/a"
    return f"{p:.3g}" if p >= 0.001 else "<0.001"


def _pct(x: float) -> str:
    return f"{x * 100:.0f}%"


# ----------------------------------------------------------------------------- per run (pure parts)

def decide_inclusion(summary: dict[str, Any] | None, check: dict[str, Any] | None, refusal: str | None = None, *,
                     stall_without_end: bool = False, log_given: bool = False) -> tuple[bool, list[str]]:
    """(counted, reasons). ``refusal`` is the text of a refused or incomplete dump (summary and check are then None).
    ``stall_without_end``: the log proves a stall abort, so the missing run_end (criteria 2 and 8) does not exclude the run."""
    if refusal is not None or summary is None or check is None:
        return False, [f"incomplete dump: {refusal}"]
    st = {c["id"]: c for c in check["criteria"]}
    reasons: list[str] = []
    if st[4]["status"] != RC.PASS:
        reasons.append(f"human online or not ruled out ({st[4]['evidence']})")
    for cid in (1, 2, 3):
        if cid == 2 and stall_without_end:
            continue
        if st[cid]["status"] != RC.PASS:
            hint = ""
            if cid == 2 and summary["end"] is None and not log_given:
                hint = "; possible stall without run_end; give --log"
            reasons.append(f"incomplete dump: criterion {cid} {st[cid]['name']} is {st[cid]['status']} ({st[cid]['evidence']}){hint}")
    if st[5]["status"] == RC.UNKNOWN:
        reasons.append(f"check-run cannot decide: criterion 5 all bosses is UNKNOWN ({st[5]['evidence']})")
    if check.get("verdict_reason"):
        reasons.append(f"check-run cannot decide: {check['verdict_reason']}")
    if not reasons and check["overall"] == RC.UNKNOWN and not stall_without_end:
        bad = ", ".join(f"{c['id']} {c['name']}" for c in check["criteria"] if c["status"] == RC.UNKNOWN)
        reasons.append(f"check-run cannot decide: overall UNKNOWN ({bad})")
    return not reasons, reasons


def detect_stall(summary: dict[str, Any], final: dict[str, Any] | None, log_applied: bool) -> dict[str, Any]:
    """``{stalled, source, evidence}``. See the module text for the two sources. ``final`` is this run's finalize line (``find_finalize``)."""
    if final and final["reason"] in STALL_REASONS:
        return {"stalled": True, "source": "log final state", "evidence": f"{final['state']} ({final['reason']})"}
    if (summary["telemetry_state"] == "stalled" and summary["bosses_killed"]["count"] is not None
            and summary["wipes"]["count"] is not None):
        return {"stalled": True, "source": "telemetry state", "evidence": "run_end, no boss killed, no wipe"}
    if log_applied:
        return {"stalled": False, "source": "log and telemetry",
                "evidence": f"final state {final['state'] + ' (' + final['reason'] + ')' if final else 'not in the log window'}"}
    return {"stalled": False, "source": "telemetry only", "evidence": "no log scoped to this run: an abort by run_stalled or coop_tank_stuck_water is not visible"}


def find_finalize(entries: Sequence[dict[str, Any]], t0: dt.datetime, t_end: dt.datetime) -> dict[str, Any] | None:
    """This run's finalize line from parsed log entries (``logchannel.parse_playerbots_log``): among ``opp_final`` lines in
    ``[t0, t_end + 60 s]`` the FIRST one at or after ``t_end`` (it lands just after run_end), else the LAST one inside the run.
    The dump carries no opportunity id, so the id cannot be matched; a finalize line of the next run is not taken because
    the first line after run_end wins and nothing later than 60 s is looked at. Returns ``{state, reason, opportunity, time}`` or None."""
    cands = [e for e in entries if e["kind"] == "opp_final" and t0 <= e["time"] <= t_end + dt.timedelta(seconds=LOG_AFTER_END_S)]
    cands.sort(key=lambda e: e["time"])
    after = [e for e in cands if e["time"] >= t_end]
    pick = after[0] if after else (cands[-1] if cands else None)
    if pick is None:
        return None
    m = RS._OPP_REASON.search(pick["text"])
    return {"state": pick["fields"].get("state", "?"), "reason": m[1] if m else "", "opportunity": pick["fields"].get("opportunity"),
            "time": pick["time"].isoformat(sep=" ")}


def lifecycle_from_finalize(final: dict[str, Any] | None) -> str | None:
    """``completed (boss_killed:e639:b6:l4)`` when the finalize line has exactly that form (``runcheck.parse_lifecycle_state`` is strict), else None."""
    if not final or final["state"] != "completed":
        return None
    text = f"completed ({final['reason']})"
    try:
        RC.parse_lifecycle_state(text)
    except RC.LifecycleError:
        return None
    return text


def wipe_label_counts(forensics: dict[str, Any]) -> dict[str, int]:
    """Labels of the WIPE events of one ``wipe_forensics.analyse_dump`` result (near-wipes are not counted)."""
    out = {k: 0 for k in LABEL_ORDER}
    for e in forensics["events"]:
        if e["kind"] == "wipe":
            for lab in e["labels"]:
                out[lab] = out.get(lab, 0) + 1
    return out


def count_log_pattern(lines: Iterable[str], rx: re.Pattern[str], window: tuple[dt.datetime, dt.datetime]) -> int:
    """Lines whose text (after the timestamp) matches ``rx`` and whose log time is inside ``window`` (naive log-clock times)."""
    n = 0
    for line in lines:
        m = _LOG_TS.match(line.rstrip("\n"))
        if not m:
            continue
        t = dt.datetime.fromisoformat(m[1])
        if window[0] <= t <= window[1] and rx.search(m[2]):
            n += 1
    return n


def parse_count_patterns(items: Sequence[str]) -> dict[str, re.Pattern[str]]:
    out: dict[str, re.Pattern[str]] = {}
    for it in items:
        name, eq, rx = it.partition("=")
        if not eq or not _PATTERN_NAME.fullmatch(name) or not rx:
            raise CompareSetsError(f"--count-log-pattern {it!r} is not NAME=REGEX (NAME: letters, digits, _ . -)")
        if name in out:
            raise CompareSetsError(f"--count-log-pattern: name {name!r} is used twice")
        try:
            out[name] = re.compile(rx)
        except re.error as exc:
            raise CompareSetsError(f"--count-log-pattern {name}: bad regular expression: {exc}") from None
    return out


# ----------------------------------------------------------------------------- per set (pure)

def summarize_set(name: str, runs: Sequence[dict[str, Any]], pattern_names: Sequence[str] = ()) -> dict[str, Any]:
    counted = [r for r in runs if r["counted"]]
    n = len(counted)
    k = sum(r["cleared"] for r in counted)
    ci = wilson(k, n)
    minutes = [r["minutes"] for r in counted]
    wipes = [r["wipes"] for r in counted if r["wipes"] is not None]
    labelled = [r for r in counted if isinstance(r["wipe_labels"], dict)]
    labels: dict[str, Any] = {"status": NEEDS_LOG if any(r["wipe_labels"] == NEEDS_LOG for r in counted) else "ok",
                              "runs_with_labels": len(labelled), "counts": {}}
    if labels["status"] == "ok":
        labels["counts"] = {lab: sum(r["wipe_labels"].get(lab, 0) for r in labelled) for lab in LABEL_ORDER}
        labels["runs_without_labels"] = [r["path"] for r in counted if not isinstance(r["wipe_labels"], dict)]
    no_log = [r["path"] for r in counted if r["stall"]["source"] == "telemetry only"]
    return {
        "name": name, "runs_total": len(runs), "counted": n, "excluded": len(runs) - n,
        "clears": k, "lifecycle_clears": sum(r["cleared_via_lifecycle"] for r in counted),
        "possible_pet_kill_gaps": sum(any("pet-kill" in n for n in r["notes"]) for r in counted), "clear_rate": None if n == 0 else round(k / n, 4),
        "clear_ci95": None if ci is None else [round(ci[0], 4), round(ci[1], 4)],
        "stalls": sum(r["stall"]["stalled"] for r in counted), "stall_runs_without_log_evidence": no_log,
        "minutes_mean": None if not minutes else round(sum(minutes) / len(minutes), 1),
        "minutes_min": None if not minutes else min(minutes), "minutes_max": None if not minutes else max(minutes),
        "wipes_total": sum(wipes), "wipes_runs_recorded": len(wipes), "wipes_per_run": None if not wipes else round(sum(wipes) / len(wipes), 2),
        "near_wipes_total": sum(r["near_wipes"] or 0 for r in counted), "lab_deaths_total": sum(r["lab_deaths"] or 0 for r in counted),
        "labels": labels,
        "patterns": {p: {"total": sum(r["patterns"].get(p) or 0 for r in counted),
                         "per_run": None if n == 0 else round(sum(r["patterns"].get(p) or 0 for r in counted) / n, 2)} for p in pattern_names},
    }


def verdict(a: dict[str, Any], b: dict[str, Any], p: float | None) -> list[str]:
    """The plain-language lines. Rules R1 to R5 (``VERDICT_RULES``). Pure."""
    na, nb = a["counted"], b["counted"]
    if na == 0 or nb == 0:
        empty = " and ".join(s["name"] for s in (a, b) if s["counted"] == 0)
        return [f"no comparison: {empty} has no counted run (n={na} vs {nb})"]
    ra, rb = a["clears"] / na, b["clears"] / nb
    if p is not None and p < ALPHA and ra != rb:
        hi, lo = (a, b) if ra > rb else (b, a)
        line = (f"the clear rate is higher in {hi['name']} ({hi['clears']}/{hi['counted']}) than in {lo['name']} "
                f"({lo['clears']}/{lo['counted']}) (p={_fmt_p(p)}); this does not say why")
    else:
        line = f"the samples cannot tell the sets apart on clear rate (p={_fmt_p(p)}, n={na} vs {nb})"
    out = [line]
    small = [s["name"] for s in (a, b) if s["counted"] < MIN_RUNS_PER_SET]
    if small:
        out.append(f"warning: {' and '.join(small)} {'has' if len(small) == 1 else 'have'} fewer than {MIN_RUNS_PER_SET} counted runs; a small sample can hide a real difference and can show a false one")
    gaps = [f"{s['name']} {s['possible_pet_kill_gaps']}" for s in (a, b) if s.get("possible_pet_kill_gaps")]
    if gaps:
        out.append("warning: counted runs with criterion 5 FAIL and missing boss rows are NOT clears here, but may be real clears with a pet-kill telemetry gap "
                   f"({', '.join(gaps)}); give --log so the finalize line can credit them")
    out.append(f"stalls (counts, no conclusion): {a['name']} {a['stalls']} of {na}, {b['name']} {b['stalls']} of {nb}")
    return out


def compare_sets(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    na, nb = a["counted"], b["counted"]
    p = fisher_exact_two_sided(a["clears"], na - a["clears"], b["clears"], nb - b["clears"]) if na and nb else None
    cmp: dict[str, Any] = {
        "clear_rate_difference_b_minus_a": None if not (na and nb) else round(b["clears"] / nb - a["clears"] / na, 4),
        "fisher_exact_p_two_sided": None if p is None else round(p, 6),
        "stalls_difference_b_minus_a": b["stalls"] - a["stalls"],
        "minutes_mean_difference_b_minus_a": None if a["minutes_mean"] is None or b["minutes_mean"] is None else round(b["minutes_mean"] - a["minutes_mean"], 1),
        "wipes_per_run_difference_b_minus_a": None if a["wipes_per_run"] is None or b["wipes_per_run"] is None else round(b["wipes_per_run"] - a["wipes_per_run"], 2),
        "label_counts": {lab: {a["name"]: a["labels"]["counts"].get(lab), b["name"]: b["labels"]["counts"].get(lab)} for lab in LABEL_ORDER}
        if a["labels"]["status"] == "ok" and b["labels"]["status"] == "ok" else NEEDS_LOG,
        "pattern_totals": {p_: {a["name"]: a["patterns"][p_]["total"], b["name"]: b["patterns"][p_]["total"]} for p_ in a["patterns"]},
    }
    cmp["verdict"] = verdict(a, b, p)
    return cmp


# ----------------------------------------------------------------------------- one run (reads files)

def _iso_to_naive(text: str) -> dt.datetime:
    return dt.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ")


def read_summary(path: str, participants: Any, map_id: int | None = None) -> tuple[dict[str, Any] | None, str | None, int | None]:
    """``(summary, None, dungeon)`` or ``(None, refusal text, None)``. ``dungeon`` is the map of the run found as check-run finds it (rows'
    ``map_id`` + boss entries, honouring ``participants``; ``map_id`` = ``--map``) or None; conflicting evidence is a refusal. Raises CompareSetsError for a path that is no dump directory and ParticipantsError."""
    d = Path(path)
    if not d.is_dir() or not (d / "dump.json").is_file():
        raise CompareSetsError(f"{path}: not a dump directory (no dump.json)")
    try:
        sm, dungeon = RS.summarize_run_map(d, participants=participants, map_id=map_id)
        return sm, None, dungeon
    except RS.ParticipantsError:
        raise
    except (DumpError, RS.SummaryError) as exc:
        return None, str(exc), None


def run_window(s: dict[str, Any], offset: int) -> tuple[dt.datetime, dt.datetime]:
    """The run on the LOG clock (naive): run_start to run_end, or to the last row (+ rounding slack) when there is no run_end."""
    t0 = _iso_to_naive(s["start"]) + dt.timedelta(minutes=offset)
    t1 = (_iso_to_naive(s["end"]) if s["end"] else _iso_to_naive(s["start"]) + dt.timedelta(minutes=s["duration_min"], seconds=NO_END_SLACK_S)) \
        + dt.timedelta(minutes=offset)
    return t0, t1


def collect_log(log_path: str, windows: Sequence[tuple[dt.datetime, dt.datetime]]) -> list[tuple[dt.datetime, str]]:
    """Read the log ONCE, line by line (``wipe_forensics.iter_file_lines``: UTF-8 strict, a NUL byte or invalid UTF-8 raises its InputError),
    keeping only the lines whose time is inside the union of the windows widened by LOG_BEFORE_START_S before and LOG_AFTER_END_S after.
    Memory is bounded by the windows, not by the log."""
    from . import wipe_forensics as WF
    wide = [(lo - dt.timedelta(seconds=LOG_BEFORE_START_S), hi + dt.timedelta(seconds=LOG_AFTER_END_S)) for lo, hi in windows]
    kept: list[tuple[dt.datetime, str]] = []
    for line in WF.iter_file_lines(log_path):
        m = _LOG_TS.match(line.rstrip("\n"))
        if not m:
            continue
        try:
            t = dt.datetime.fromisoformat(m[1])
        except ValueError:
            continue
        if any(lo <= t <= hi for lo, hi in wide):
            kept.append((t, line))
    return kept


def load_run(path: str, summary: dict[str, Any] | None, refusal: str | None, dungeon: int | None = None, *, participants: Any, log_path: str | None,
             log_lines: Sequence[tuple[dt.datetime, str]] | None, offset: int | None, patterns: dict[str, re.Pattern[str]]) -> dict[str, Any]:
    """Build the per-run record from one summary (``read_summary``) and the in-memory log slice (``collect_log``). Reads no log file itself."""
    rec: dict[str, Any] = {"path": path, "counted": False, "exclusion_reasons": [], "cleared": False, "cleared_via_lifecycle": False, "notes": [],
                           "stall": None, "minutes": None, "wipes": None, "near_wipes": None, "lab_deaths": None,
                           "wipe_labels": NEEDS_LOG if log_path is None else None, "patterns": {}, "scenario": None, "run_id": None, "finalize_line": None}
    if summary is None:
        rec["exclusion_reasons"] = decide_inclusion(None, None, refusal)[1]
        rec["stall"] = {"stalled": False, "source": "none", "evidence": "dump unusable"}
        return rec
    s = summary
    log_applied = log_lines is not None and offset is not None
    own: list[str] = []
    final = None
    if log_applied:
        t0, t1 = run_window(s, offset)  # type: ignore[arg-type]
        own = [line for t, line in log_lines if t0 <= t <= t1]  # type: ignore[union-attr]
        extended = [line for t, line in log_lines if t0 <= t <= t1 + dt.timedelta(seconds=LOG_AFTER_END_S)]  # type: ignore[union-attr]
        final = find_finalize(parse_playerbots_log(extended), t0, t1)
    rec["finalize_line"] = final
    lifecycle_text = lifecycle_from_finalize(final)
    lifecycle = RC.parse_lifecycle_state(lifecycle_text) if lifecycle_text else None
    chk = RC.check_summary(s, lifecycle=lifecycle, map_id=dungeon)
    stall_no_end = bool(final and final["reason"] in STALL_REASONS and s["end"] is None)
    counted, reasons = decide_inclusion(s, chk, stall_without_end=stall_no_end, log_given=log_applied)
    st5 = next(c for c in chk["criteria"] if c["id"] == 5)
    stall = detect_stall(s, final, log_applied)
    if stall_no_end and counted:
        stall["evidence"] += "; no run_end row"
    rec.update(counted=counted, exclusion_reasons=reasons, cleared=st5["status"] == RC.PASS, cleared_via_lifecycle=bool(chk["lifecycle_credited"]),
               stall=stall, minutes=s["duration_min"], wipes=s["wipes"]["count"], near_wipes=s["near_wipes"]["count"],
               lab_deaths=s["deaths"]["total"], scenario=s["scenario"], run_id=s["run_id"], final_state=s["final_state"], stuck_events=s["stalls"])
    if counted and st5["status"] == RC.FAIL and s["bosses_killed"]["count"] is not None:
        seen = set(s["integrity"]["boss_entries_before_end"])
        missing = sorted(e for e in RS.boss_names() if e not in seen)
        if missing and not rec["stall"]["stalled"]:
            why = ("no usable 'completed' finalize line for this run in the log" if log_applied else "give --log")
            rec["notes"].append(f"criterion 5 FAIL with missing boss rows: {', '.join(map(str, missing))}; may be a pet-kill telemetry gap; {why}")
    if log_path is not None:
        from . import wipe_forensics as WF
        try:
            rec["wipe_labels"] = wipe_label_counts(WF.analyse_dump(Path(path), log_lines=iter(own), log_utc_offset_minutes=offset, participants=participants, map_id=dungeon))
        except (WF.TankError, WF.InputError, RS.SummaryError, DumpError) as exc:
            rec["wipe_labels"] = f"unavailable: {exc}"
    if patterns:
        rec["patterns"] = {name: (count_log_pattern(own, rx, run_window(s, offset)) if log_applied else None)  # type: ignore[arg-type]
                           for name, rx in patterns.items()}
    return rec


# ----------------------------------------------------------------------------- formats

def build_report(a: dict[str, Any], b: dict[str, Any], runs_a: Sequence[dict[str, Any]], runs_b: Sequence[dict[str, Any]],
                 cmp: dict[str, Any], options: dict[str, Any]) -> dict[str, Any]:
    return {"command": "compare-sets", "options": options, "rules": list(VERDICT_RULES),
            "sets": {a["name"]: {"summary": a, "runs": list(runs_a)}, b["name"]: {"summary": b, "runs": list(runs_b)}},
            "comparison": cmp, "verdict": cmp["verdict"]}


def format_json(report: dict[str, Any]) -> str:
    return json.dumps(report, indent=2, sort_keys=True)


def _cell(v: Any) -> str:
    return "-" if v is None else str(v).replace("|", "\\|")


def _labels_cell(v: Any) -> str:
    if isinstance(v, dict):
        return ", ".join(f"{k} {n}" for k, n in v.items() if n) or "none"
    return _cell(v)


def format_markdown(report: dict[str, Any]) -> str:
    opts = report["options"]
    pats = list(opts["count_log_patterns"])
    lines = ["## compare-sets", ""]
    for name, block in report["sets"].items():
        runs = block["runs"]
        lines += [f"### Set {name}", "",
                  "| dump | counted | cleared | stalled | minutes | wipes | near-wipes | lab deaths | wipe labels |" + "".join(f" {p} |" for p in pats),
                  "|---|---|---|---|---|---|---|---|---|" + "---|" * len(pats)]
        for r in runs:
            counted = "yes" if r["counted"] else "EXCLUDED: " + "; ".join(r["exclusion_reasons"])
            stalled = "-" if not r["counted"] else ("yes" if r["stall"]["stalled"] else "no") + f" ({r['stall']['source']})"
            lines.append(f"| {_cell(r['path'])} | {_cell(counted)} | {'-' if not r['counted'] else (('cleared (lifecycle credit)' if r['cleared_via_lifecycle'] else 'yes') if r['cleared'] else 'no')} | {_cell(stalled)} | "
                         f"{_cell(r['minutes'])} | {_cell(r['wipes'])} | {_cell(r['near_wipes'])} | {_cell(r['lab_deaths'])} | {_cell(_labels_cell(r['wipe_labels']))} |"
                         + "".join(f" {_cell(r['patterns'].get(p))} |" for p in pats))
        lines += [f"Note ({r['path']}): {n}" for r in runs for n in r["notes"]]
        lines.append("")
    lines += ["### Per set (counted runs only)", "",
              "| set | counted (excluded) | clears (lifecycle credit) | clear rate (Wilson 95%) | stalls | minutes mean (range) | wipes per run | near-wipes | lab deaths |"
              + "".join(f" {p} total (per run) |" for p in pats),
              "|---|---|---|---|---|---|---|---|---|" + "---|" * len(pats)]
    for name, block in report["sets"].items():
        s = block["summary"]
        rate = "n/a (no counted run)" if s["clear_rate"] is None else f"{_pct(s['clear_rate'])} ({_pct(s['clear_ci95'][0])} to {_pct(s['clear_ci95'][1])})"
        mins = "n/a" if s["minutes_mean"] is None else f"{s['minutes_mean']} ({s['minutes_min']} to {s['minutes_max']})"
        lines.append(f"| {_cell(name)} | {s['counted']} ({s['excluded']}) | {s['clears']} ({s['lifecycle_clears']}) | {rate} | {s['stalls']} | {mins} | {_cell(s['wipes_per_run'])} | "
                     f"{s['near_wipes_total']} | {s['lab_deaths_total']} |" + "".join(f" {s['patterns'][p]['total']} ({_cell(s['patterns'][p]['per_run'])}) |" for p in pats))
    lines.append("")
    for name, block in report["sets"].items():
        s = block["summary"]
        lab = s["labels"]
        lines.append(f"Wipe labels, set {name}: " + (NEEDS_LOG if lab["status"] != "ok" else _labels_cell(lab["counts"]) + f" (runs with labels: {lab['runs_with_labels']} of {s['counted']})"))
        if s["stall_runs_without_log_evidence"]:
            lines.append(f"Stalls, set {name}: {len(s['stall_runs_without_log_evidence'])} counted run(s) have telemetry evidence only (no log scoped to the run): an abort by run_stalled or coop_tank_stuck_water is not visible there.")
    c = report["comparison"]
    lines += ["", "### Comparison (B minus A)", "",
              f"- clear rate difference: {_cell(c['clear_rate_difference_b_minus_a'])}; Fisher exact two-sided p = {_cell(c['fisher_exact_p_two_sided'])}",
              f"- stalls difference: {c['stalls_difference_b_minus_a']} (a count, not a conclusion)",
              f"- mean run minutes difference: {_cell(c['minutes_mean_difference_b_minus_a'])}; wipes per run difference: {_cell(c['wipes_per_run_difference_b_minus_a'])}"]
    if isinstance(c["label_counts"], dict):
        for lab, v in c["label_counts"].items():
            lines.append(f"- label {lab}: " + ", ".join(f"{k} {n}" for k, n in v.items()))
    else:
        lines.append(f"- label counts: {c['label_counts']}")
    lines += ["", "### Verdict", ""] + [f"- {v}" for v in report["verdict"]]
    lines += ["", "### Rules behind the verdict", ""] + [f"- {r}" for r in report["rules"]]
    lines += ["", "Run counts are small. A rate from a few runs has a wide interval, and a p-value from a few runs is weak evidence either way."]
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------- CLI

def run_cli(a: Any, out=None, err=None) -> int:
    """Exit 0: a report was printed. Exit 2: unusable input (message on stderr, no traceback)."""
    out, err = out or sys.stdout, err or sys.stderr

    def bad(msg: str) -> int:
        print(f"error: {msg}", file=err)
        return 2
    try:
        if not a.a or not a.b:
            return bad("compare-sets needs at least one dump directory after --a and after --b")
        resolved = [str(Path(p).resolve()) for p in [*a.a, *a.b]]
        if len(set(resolved)) != len(resolved):
            return bad("a dump directory is listed twice (within a set or in both sets): a run would be counted twice")
        if a.a_name == a.b_name:
            return bad("--a-name and --b-name must differ")
        if a.log and not Path(a.log).is_file():
            return bad(f"--log file not found: {a.log}")
        if a.log and a.log_utc_offset_minutes is None:
            return bad("--log needs --log-utc-offset-minutes: without it the log cannot be placed on each run's clock")
        if a.log_utc_offset_minutes is not None and not a.log:
            return bad("--log-utc-offset-minutes needs --log")
        patterns = parse_count_patterns(a.count_log_pattern)
        if patterns and not a.log:
            return bad("--count-log-pattern needs --log and --log-utc-offset-minutes")
        try:
            part = None if a.participants is None else ("auto" if a.participants == "auto" else RS.parse_participants(a.participants))
        except RS.ParticipantsError as exc:
            return bad(str(exc))
        summaries = {p: read_summary(p, part, getattr(a, "map", None)) for p in [*a.a, *a.b]}   # participants errors are raised here
        log_slice = None
        if a.log:
            wins = [run_window(sm, a.log_utc_offset_minutes) for sm, _, _ in summaries.values() if sm is not None]
            log_slice = collect_log(a.log, wins)
        sets = [[load_run(p, *summaries[p], participants=part, log_path=a.log, log_lines=log_slice, offset=a.log_utc_offset_minutes,
                          patterns=patterns) for p in paths] for paths in (a.a, a.b)]
    except RS.ParticipantsError as exc:
        return bad(str(exc))
    except CompareSetsError as exc:
        return bad(str(exc))
    except WF_InputError as exc:
        return bad(f"--log: {exc}")
    except UnicodeDecodeError as exc:
        return bad(f"--log is not UTF-8 text: {exc.reason}")
    except OSError as exc:
        return bad(str(exc))
    sa = summarize_set(a.a_name, sets[0], list(patterns))
    sb = summarize_set(a.b_name, sets[1], list(patterns))
    cmp = compare_sets(sa, sb)
    opts = {"participants": a.participants, "log": bool(a.log), "log_utc_offset_minutes": a.log_utc_offset_minutes, "count_log_patterns": list(patterns)}
    rep = build_report(sa, sb, sets[0], sets[1], cmp, opts)
    print(format_json(rep) if a.format == "json" else format_markdown(rep), end="\n" if a.format == "json" else "", file=out)
    return 0
