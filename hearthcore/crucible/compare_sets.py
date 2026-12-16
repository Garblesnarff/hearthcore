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
from .logchannel import read_lines

ALPHA = 0.05
Z95 = 1.96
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
)


class CompareSetsError(ValueError):
    """Unusable input. The CLI prints the message and exits 2."""


# ----------------------------------------------------------------------------- statistics (pure)

def wilson(k: int, n: int, z: float = Z95) -> tuple[float, float] | None:
    """Wilson score interval of k of n (``compare.wilson_interval``). ``None`` for n == 0 (no interval exists)."""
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

def decide_inclusion(summary: dict[str, Any] | None, check: dict[str, Any] | None, refusal: str | None = None) -> tuple[bool, list[str]]:
    """(counted, reasons). ``refusal`` is the text of a refused or incomplete dump (summary and check are then None)."""
    if refusal is not None or summary is None or check is None:
        return False, [f"incomplete dump: {refusal}"]
    st = {c["id"]: c for c in check["criteria"]}
    reasons: list[str] = []
    if st[4]["status"] != RC.PASS:
        reasons.append(f"human online or not ruled out ({st[4]['evidence']})")
    for cid in (1, 2, 3):
        if st[cid]["status"] != RC.PASS:
            reasons.append(f"incomplete dump: criterion {cid} {st[cid]['name']} is {st[cid]['status']} ({st[cid]['evidence']})")
    if st[5]["status"] == RC.UNKNOWN:
        reasons.append(f"check-run cannot decide: criterion 5 all bosses is UNKNOWN ({st[5]['evidence']})")
    if check.get("verdict_reason"):
        reasons.append(f"check-run cannot decide: {check['verdict_reason']}")
    if not reasons and check["overall"] == RC.UNKNOWN:
        bad = ", ".join(f"{c['id']} {c['name']}" for c in check["criteria"] if c["status"] == RC.UNKNOWN)
        reasons.append(f"check-run cannot decide: overall UNKNOWN ({bad})")
    return not reasons, reasons


def detect_stall(summary: dict[str, Any], log_applied: bool) -> dict[str, Any]:
    """``{stalled, source, evidence}``. See the module text for the two sources. ``log_applied``: the log was scoped to this run."""
    log_state = summary.get("log_state")
    if log_state:
        m = RS._OPP_REASON.search(log_state)
        reason = m[1] if m else ""
        if reason in STALL_REASONS:
            return {"stalled": True, "source": "log final state", "evidence": log_state}
    if (summary["telemetry_state"] == "stalled" and summary["bosses_killed"]["count"] is not None
            and summary["wipes"]["count"] is not None):
        return {"stalled": True, "source": "telemetry state", "evidence": "run_end, no boss killed, no wipe"}
    if log_applied:
        return {"stalled": False, "source": "log and telemetry", "evidence": f"final state {log_state or 'not in the log window'}"}
    return {"stalled": False, "source": "telemetry only", "evidence": "no log scoped to this run: an abort by run_stalled or coop_tank_stuck_water is not visible"}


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
        "clears": k, "clear_rate": None if n == 0 else round(k / n, 4),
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


def load_run(path: str, *, participants: Any, log_path: str | None, offset: int | None, patterns: dict[str, re.Pattern[str]]) -> dict[str, Any]:
    """Read one dump and return the per-run record. Raises ParticipantsError (bad or unrecorded list). Reads files only."""
    d = Path(path)
    if not d.is_dir() or not (d / "dump.json").is_file():
        raise CompareSetsError(f"{path}: not a dump directory (no dump.json)")
    log_lines = read_lines(Path(log_path)) if log_path else None
    log_applied = log_lines is not None and offset is not None
    rec: dict[str, Any] = {"path": path, "counted": False, "exclusion_reasons": [], "cleared": False, "stall": None, "minutes": None,
                           "wipes": None, "near_wipes": None, "lab_deaths": None, "wipe_labels": NEEDS_LOG if log_path is None else None,
                           "patterns": {}, "scenario": None, "run_id": None}
    try:
        s = RS.summarize_run(d, log_lines=log_lines, log_utc_offset_minutes=offset, apply_log=log_applied, participants=participants)
    except RS.ParticipantsError:
        raise
    except (DumpError, RS.SummaryError) as exc:
        rec["exclusion_reasons"] = decide_inclusion(None, None, str(exc))[1]
        rec["stall"] = {"stalled": False, "source": "none", "evidence": "dump unusable"}
        return rec
    chk = RC.check_summary(s)
    counted, reasons = decide_inclusion(s, chk)
    st5 = next(c for c in chk["criteria"] if c["id"] == 5)
    rec.update(counted=counted, exclusion_reasons=reasons, cleared=st5["status"] == RC.PASS, stall=detect_stall(s, log_applied),
               minutes=s["duration_min"], wipes=s["wipes"]["count"], near_wipes=s["near_wipes"]["count"], lab_deaths=s["deaths"]["total"],
               scenario=s["scenario"], run_id=s["run_id"], final_state=s["final_state"], stuck_events=s["stalls"])
    if log_path is not None:
        from . import wipe_forensics as WF
        try:
            rec["wipe_labels"] = wipe_label_counts(WF.analyse_dump(
                d, log_lines=WF.iter_file_lines(log_path), log_utc_offset_minutes=offset, participants=participants))
        except (WF.TankError, WF.InputError, RS.SummaryError, DumpError) as exc:
            rec["wipe_labels"] = f"unavailable: {exc}"
    if patterns:
        if not log_applied:
            rec["patterns"] = {name: None for name in patterns}
        else:
            t0 = _iso_to_naive(s["start"]) + dt.timedelta(minutes=offset)  # type: ignore[operator]
            t1 = (_iso_to_naive(s["end"]) if s["end"] else _iso_to_naive(s["start"]) + dt.timedelta(minutes=s["duration_min"], seconds=6)) + dt.timedelta(minutes=offset)  # type: ignore[operator]
            rec["patterns"] = {name: count_log_pattern(WF.iter_file_lines(log_path) if log_path else [], rx, (t0, t1)) for name, rx in patterns.items()}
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
            lines.append(f"| {_cell(r['path'])} | {_cell(counted)} | {'-' if not r['counted'] else ('yes' if r['cleared'] else 'no')} | {_cell(stalled)} | "
                         f"{_cell(r['minutes'])} | {_cell(r['wipes'])} | {_cell(r['near_wipes'])} | {_cell(r['lab_deaths'])} | {_cell(_labels_cell(r['wipe_labels']))} |"
                         + "".join(f" {_cell(r['patterns'].get(p))} |" for p in pats))
        lines.append("")
    lines += ["### Per set (counted runs only)", "",
              "| set | counted (excluded) | clears | clear rate (Wilson 95%) | stalls | minutes mean (range) | wipes per run | near-wipes | lab deaths |"
              + "".join(f" {p} total (per run) |" for p in pats),
              "|---|---|---|---|---|---|---|---|---|" + "---|" * len(pats)]
    for name, block in report["sets"].items():
        s = block["summary"]
        rate = "n/a (no counted run)" if s["clear_rate"] is None else f"{_pct(s['clear_rate'])} ({_pct(s['clear_ci95'][0])} to {_pct(s['clear_ci95'][1])})"
        mins = "n/a" if s["minutes_mean"] is None else f"{s['minutes_mean']} ({s['minutes_min']} to {s['minutes_max']})"
        lines.append(f"| {_cell(name)} | {s['counted']} ({s['excluded']}) | {s['clears']} | {rate} | {s['stalls']} | {mins} | {_cell(s['wipes_per_run'])} | "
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
        sets: list[list[dict[str, Any]]] = []
        for paths in (a.a, a.b):
            runs = []
            for p in paths:
                try:
                    runs.append(load_run(p, participants=part, log_path=a.log, offset=a.log_utc_offset_minutes, patterns=patterns))
                except RS.ParticipantsError as exc:
                    return bad(f"{p}: {exc}")
            sets.append(runs)
    except CompareSetsError as exc:
        return bad(str(exc))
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
