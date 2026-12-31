"""CLI: python -m hearthcore.crucible <command>. Stdlib only. No network, no live services."""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import OUTCOMES, routes as _routes
from .compare import compare_runs
from .evidence import validate_bundle, write_bundle
from .executors import NativeExecutor, SyntheticExecutor
from .ingest import ingest_capture
from .isolation import IsolationError, guarded_sql, verify_target
from .runner import run_scenario
from .spec import SpecError, load_scenario, load_suite
from .telemetry import dump_capture, fetch_telemetry, readiness

EXECUTORS = {"synthetic": SyntheticExecutor, "native": NativeExecutor}


def _executor(name: str, capture_dir: str | None = None):
    return NativeExecutor(capture_dir) if name == "native" else EXECUTORS[name]()


def _profile(path: str | None, label: str) -> dict:
    prof = json.loads(Path(path).read_text()) if path else {}
    prof.setdefault("label", label)
    return prof


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, sort_keys=True))


def _brief(r: dict) -> dict:
    return {"scenario_id": r["scenario_id"], "executor": r["executor"], "classification": r["classification"],
            "banner": r["banner"], "reasons": r["reasons"], "run_id": r["run_id"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="hearthcore.crucible")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="validate a scenario file or a directory of scenarios")
    v.add_argument("path")
    r = sub.add_parser("run", help="run one scenario")
    r.add_argument("scenario")
    r.add_argument("--executor", choices=sorted(EXECUTORS), default="synthetic")
    r.add_argument("--profile")
    r.add_argument("--out", help="write an evidence bundle under this directory")
    r.add_argument("--capture-dir", help="native executor: exported capture (telemetry.jsonl, optional benchmark.json, capture.json)")
    s = sub.add_parser("suite", help="run every scenario in a directory")
    s.add_argument("dir")
    s.add_argument("--executor", choices=sorted(EXECUTORS), default="synthetic")
    s.add_argument("--out")
    s.add_argument("--capture-dir", help="native executor: parent folder with one sub-folder per scenario_id")
    c = sub.add_parser("compare", help="baseline vs candidate over repeated seeds")
    c.add_argument("scenario")
    c.add_argument("--baseline-profile")
    c.add_argument("--candidate-profile", required=True)
    c.add_argument("--n", type=int, default=5)
    c.add_argument("--executor", choices=sorted(EXECUTORS), default="synthetic")
    cc = sub.add_parser("compare-captures", help="baseline vs candidate from exported native captures (one folder per attempt)")
    cc.add_argument("scenario")
    cc.add_argument("--baseline", nargs="+", required=True)
    cc.add_argument("--candidate", nargs="+", required=True)
    ex = sub.add_parser("export-telemetry", help="read one attempt from the companion_telemetry_* tables (read-only SELECTs)")
    ex.add_argument("--scenario-id", required=True)
    ex.add_argument("--attempt", type=int, required=True)
    ex.add_argument("--out", required=True)
    ex.add_argument("--benchmark", help="optional hearthcore.benchmark artifact to store beside the telemetry")
    ex.add_argument("--revision", action="append", default=[], metavar="KEY=SHA", help="core_sha/hearthcore_sha/mod_playerbots_sha provenance")
    st = sub.add_parser("suites", help="list native suites and whether the current hooks can run each (static, no server)")
    st.add_argument("--file", default=str(Path(__file__).resolve().parents[2] / "experiments" / "native" / "suites.json"))
    g = sub.add_parser("ingest", help="classify an ACTUAL capture (benchmark artifact + events.jsonl)")
    g.add_argument("scenario")
    g.add_argument("--benchmark", required=True)
    g.add_argument("--events", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--label", default="capture")
    g.add_argument("--event-map", help="JSON {source_type: crucible_type}; unmapped types pass through unchanged")
    da = sub.add_parser("deadmines-analyze", help="score one Deadmines capture folder (ten stages, evidence source per metric)")
    da.add_argument("capture")
    da.add_argument("--out", help="write analysis.json here")
    dc = sub.add_parser("deadmines-compare", help="baseline vs candidate Deadmines captures with the cost-versus-gameplay guard")
    dc.add_argument("--baseline", nargs="+", required=True)
    dc.add_argument("--candidate", nargs="+", required=True)
    db = sub.add_parser("deadmines-begin", help="record the run start boundary and log offsets (before `.companion telemetry begin`)")
    db.add_argument("--out", required=True)
    db.add_argument("--playerbots-log", required=True)
    db.add_argument("--server-log", required=True)
    df = sub.add_parser("deadmines-finalize", help="write the bounded, filtered channels and the identity block")
    df.add_argument("--out", required=True)
    df.add_argument("--participants", required=True, help="JSON file: [{guid, role, name}] for the five declared characters")
    df.add_argument("--build-revision", required=True)
    df.add_argument("--config-file", action="append", default=[], help="config files whose sha256 forms the configuration hash")
    df.add_argument("--log-utc-offset-minutes", type=int, required=True)
    df.add_argument("--positions", help="sampler output (live_positions.jsonl)")
    df.add_argument("--max-log-bytes", type=int, default=64 * 1024 * 1024)
    dk = sub.add_parser("deadmines-flush-check", help="exit 0 only if the exported telemetry matches the producer's own row count")
    dk.add_argument("capture")
    ev = sub.add_parser("evaluator", help="print the frozen-evaluator status; --write-lock re-freezes it (needs --reason)")
    ev.add_argument("--write-lock", action="store_true")
    ev.add_argument("--reason", default="")
    ce = sub.add_parser("contract-export", help="read an exported capture folder and write a versioned contract document")
    ce.add_argument("capture")
    ce.add_argument("--provenance", choices=("live", "synthetic"), required=True)
    ce.add_argument("--out", required=True)
    ad = sub.add_parser("analyze-dump", help="analyse a run from a file dump (events.tsv, counters.tsv, dump.json): no database, no network")
    ad.add_argument("dump_dir")
    ad.add_argument("--out", required=True, help="capture folder to write (same layout as export-telemetry)")
    ad.add_argument("--identity", help="identity block JSON (from deadmines-finalize): runs the Deadmines analysis too")
    ad.add_argument("--participants", default="", help="comma separated guids, used only when there is no identity block")
    ad.add_argument("--gm-help", choices=("yes", "no"), help="operator declaration, no identity block: did a GM help during the run")
    ad.add_argument("--human-help", choices=("yes", "no"), help="operator declaration, no identity block: did a human player help")
    ds = sub.add_parser("dump-sidecar", help="write dump.json for events.tsv + counters.tsv in a dump folder (reads files only)")
    ds.add_argument("dump_dir")
    ds.add_argument("--scenario-id", required=True)
    ds.add_argument("--attempt", type=int, required=True)
    ds.add_argument("--dumped-at", required=True, help="ISO-8601 UTC time the SELECTs ran, e.g. 2026-12-10T21:00:00Z")
    ds.add_argument("--participants", metavar="GUIDS", help="comma separated party member guids to record in dump.json (enables --participants auto)")
    ds.add_argument("--lifecycle-state", metavar="STATE", help="final opportunity lifecycle state to record in dump.json, e.g. 'completed (boss_killed:e639:b7:l4)'")
    ds.add_argument("--classes", metavar="GUID:CLASS,...", help="comma separated guid:class_id pairs to record in dump.json (used by wipe-forensics)")
    sr = sub.add_parser("summarize-run", help="per-run report table from one or more dump folders (reads files only)")
    sr.add_argument("dump_dirs", nargs="+", metavar="dump_dir")
    sr.add_argument("--log", help="Playerbots.log of the run(s): adds lead branch counts and the finalized state")
    sr.add_argument("--format", choices=("md", "json"), default="md")
    sr.add_argument("--near-wipe-window", type=float, default=60.0, help="seconds between deaths that still belong to one fight (default 60)")
    sr.add_argument("--healer", action="append", type=int, default=[], metavar="GUID", help="healer guid (repeatable): a healer death counts as a near-wipe")
    sr.add_argument("--log-utc-offset-minutes", type=int, help="log clock offset from UTC: keeps only log lines inside each run's window")
    sr.add_argument("--participants", metavar="GUIDS|auto", help="comma separated guids (e.g. 1670,1671,1672,1673,1674): per-actor events count only for them; "
                    "auto = the party the dump records (exit 2 when it records none)")
    sr.add_argument("--map", type=int, choices=tuple(sorted(_routes.ROUTES)), help="dungeon map id when the dump does not show it; the dump's own map_id / boss entries win and a conflict is exit 2")
    wf = sub.add_parser("wipe-forensics", help="the N seconds before each wipe and near-wipe: combat-entry order vs the tank, pulls, holds, first death (reads files only)")
    wf.add_argument("dump_dirs", nargs="+", metavar="dump_dir")
    wf.add_argument("--set", action="store_true", dest="as_set", help="several runs: adds a count of labels over all runs")
    wf.add_argument("--log", help="Playerbots.log of the run: holds, healer distance, attackers (print 'needs --log' without it)")
    wf.add_argument("--log-utc-offset-minutes", type=int, help="log clock offset from UTC (log local time = UTC + N): needed to place log lines on the dump clock")
    wf.add_argument("--participants", metavar="GUIDS|auto", help="same filter as summarize-run: comma separated guids, or auto")
    wf.add_argument("--all-actors", action="store_true", help="accept a dump with more than 5 distinct actor guids without --participants (rows of other companions then count)")
    wf.add_argument("--tank", type=int, metavar="GUID", help="tank low guid; without it the tank is taken only from tank_pull / nav_failure rows (exit 2 if absent or ambiguous)")
    wf.add_argument("--tank-name", help="keep only log lines of this bot name (use when the log holds several tanks)")
    wf.add_argument("--window-seconds", type=float, default=90.0, help="seconds before each wipe to report (default 90)")
    wf.add_argument("--near-wipe-window", type=float, default=60.0, help="near-wipe rule of summarize-run: seconds between deaths of one fight (default 60)")
    wf.add_argument("--healer", action="append", type=int, default=[], metavar="GUID", help="healer guid (repeatable): a healer death counts as a near-wipe, as in summarize-run")
    wf.add_argument("--healer-oom-mana", type=int, default=None, metavar="N", help="rule healer_oom: absolute threshold N, replaces the default max(100, 10%% of the highest mana= seen for that healer in the run)")
    wf.add_argument("--healer-name", help="bot name of the healer whose `healer hold` lines count (default: the single bot that writes them in the window)")
    wf.add_argument("--format", choices=("md", "json"), default="md")
    wf.add_argument("--map", type=int, choices=tuple(sorted(_routes.ROUTES)), help="dungeon map id when the dump does not show it; the dump's own map_id / boss entries win and a conflict is exit 2")
    ck = sub.add_parser("check-run", help="automatic PASS/FAIL/UNKNOWN for one bot-only dungeon run (#17); exit 0/1/2; reads files only")
    ck.add_argument("dump_dirs", nargs="+", metavar="dump_dir")
    ck.add_argument("--route", choices=tuple(sorted(_routes.ROUTE_NAMES)), help="route name (including multi-wing SM names like sm_library; default: found from the dump)")
    ck.add_argument("--map", type=int, choices=tuple(sorted(_routes.ROUTES)), help="dungeon map id when the dump does not show it; the dump's own map_id / boss entries win and a conflict is exit 2")
    ck.add_argument("--max-wipes", type=int, help="wipes allowed (default 2: the dump does not record the run's own limit)")
    ck.add_argument("--max-minutes", type=float, default=120.0, help="duration limit in minutes (default 120)")
    ck.add_argument("--log", help="Playerbots.log (read with the summary; no criterion depends on it)")
    ck.add_argument("--format", choices=("md", "json"), default="md")
    ck.add_argument("--allow-humans-online", action="store_true", help="a human online (_humans_online_max > 0) is UNKNOWN, not FAIL: group membership is not recorded; never PASS")
    ck.add_argument("--participants", metavar="GUIDS|auto", help="comma separated guids (e.g. 1670,1671,1672,1673,1674): per-actor events count only for them; "
                    "auto = the party the dump records (exit 2 when it records none)")
    ck.add_argument("--lifecycle-state", metavar="STATE", help="the run's final lifecycle state, exactly 'completed (boss_killed:e639:b7:l4)' (full form only; one dump): second evidence for "
                    "criterion 5 when boss_killed rows are missing (never for a missing final boss)")
    ck.add_argument("--set", action="store_true", dest="as_set", help="several runs: one row per run, counts, pass rate with 95%% interval; exit 0")
    cs = sub.add_parser("compare-sets", help="two sets of lab runs: clear rate with Wilson interval, Fisher exact p, stalls, run length, wipe labels (reads files only)")
    cs.add_argument("--a", nargs="*", default=[], metavar="DIR", help="dump folders of set A")
    cs.add_argument("--b", nargs="*", default=[], metavar="DIR", help="dump folders of set B")
    cs.add_argument("--a-name", default="A")
    cs.add_argument("--b-name", default="B")
    cs.add_argument("--map", type=int, choices=tuple(sorted(_routes.ROUTES)), help="dungeon map id when a dump does not show it; same rule as check-run")
    cs.add_argument("--participants", metavar="GUIDS|auto", help="same filter as summarize-run: comma separated guids, or auto")
    cs.add_argument("--log", help="Playerbots.log: wipe labels, stall abort reasons and --count-log-pattern (needs --log-utc-offset-minutes)")
    cs.add_argument("--log-utc-offset-minutes", type=int, help="log clock offset from UTC (log local time = UTC + N)")
    cs.add_argument("--count-log-pattern", action="append", default=[], metavar="NAME=REGEX", help="count matching log lines inside each run's window (repeatable)")
    cs.add_argument("--format", choices=("md", "json"), default="md")
    vt = sub.add_parser("verify-target", help="exit 0 only if HEARTHCORE_DB_* positively identifies a lab database (no connection is made)")
    b = sub.add_parser("bundle-validate", help="verify an evidence bundle directory")
    b.add_argument("path")
    a = ap.parse_args(argv)
    try:
        if a.cmd == "validate":
            p = Path(a.path)
            items = load_suite(p) if p.is_dir() else [load_scenario(p)]
            _print({"valid": [x["scenario_id"] for x in items]})
            return 0
        if a.cmd == "run":
            sc = load_scenario(a.scenario)
            res = run_scenario(sc, _executor(a.executor, a.capture_dir), profile=_profile(a.profile, "run"))
            if a.out:
                res["bundle"] = str(write_bundle(res, sc, a.out))
            _print({**_brief(res), "bundle": res.get("bundle")})
            return 0 if res["classification"] == "success" else 2
        if a.cmd == "suite":
            rows, rc = [], 0
            for sc in load_suite(a.dir):
                cdir = str(Path(a.capture_dir) / sc["scenario_id"]) if a.capture_dir else None
                res = run_scenario(sc, _executor(a.executor, cdir), profile=_profile(None, "suite"))
                if a.out:
                    write_bundle(res, sc, a.out)
                rows.append(_brief(res))
                rc |= res["classification"] != "success"
            counts = {k: sum(x["classification"] == k for x in rows) for k in OUTCOMES}
            _print({"results": rows, "counts": counts})
            return 2 if rc else 0
        if a.cmd == "compare":
            sc = load_scenario(a.scenario)
            ex = EXECUTORS[a.executor]()
            bp, cp = _profile(a.baseline_profile, "baseline"), _profile(a.candidate_profile, "candidate")
            base = [run_scenario(sc, ex, profile=bp, seed_offset=i) for i in range(a.n)]
            cand = [run_scenario(sc, ex, profile=cp, seed_offset=i) for i in range(a.n)]
            _print(compare_runs(base, cand))
            return 0
        if a.cmd == "compare-captures":
            sc = load_scenario(a.scenario)
            bp, cp = _profile(None, "baseline"), _profile(None, "candidate")
            base = [run_scenario(sc, NativeExecutor(d), profile=bp, seed_offset=i) for i, d in enumerate(a.baseline)]
            cand = [run_scenario(sc, NativeExecutor(d), profile=cp, seed_offset=i) for i, d in enumerate(a.candidate)]
            out = compare_runs(base, cand)
            out["guard_exit"] = {"ok": 0, "warn": 0, "inconclusive": 3, "block": 4}[out["guard"]["status"]]
            _print(out)
            return out["guard_exit"]
        if a.cmd == "export-telemetry":
            from ..bridge import run_sql  # lazy: only this command talks to a database
            sql = guarded_sql(os.environ, run_sql)  # identity-verified target, single SELECT only
            cap = fetch_telemetry(a.scenario_id, a.attempt, sql)
            cap["meta"].update(dict(kv.split("=", 1) for kv in a.revision if "=" in kv))
            if a.benchmark:
                cap["benchmark"] = json.loads(Path(a.benchmark).read_text())
            if not cap["rows"]:
                print("error: no telemetry rows for that scenario and attempt", file=sys.stderr)
                return 1
            _print({"exported": str(dump_capture(cap, a.out)), "rows": len(cap["rows"]), "counters": len(cap["counters"])})
            return 0
        if a.cmd == "suites":
            doc = json.loads(Path(a.file).read_text())
            sdir = Path(a.file).parent / "scenarios"
            ready = {sc["scenario_id"]: readiness(sc) for sc in load_suite(sdir)}
            rows = [{"suite": s["id"], "scenarios": [ready[x] for x in s["scenarios"]]} for s in doc["suites"]]
            rows += [{"suite": f"regression-#{r['issue']}", "scenarios": [ready[r["scenario"]]]} for r in doc["regressions"]]
            for r in rows:
                r["runnable"] = all(x["runnable"] for x in r["scenarios"])
                r["missing_hooks"] = sorted({m for x in r["scenarios"] for m in x["missing_hooks"]})
            _print({"suites": rows, "runnable": sum(r["runnable"] for r in rows), "blocked": sum(not r["runnable"] for r in rows)})
            return 0
        if a.cmd == "ingest":
            sc = load_scenario(a.scenario)
            emap = json.loads(Path(a.event_map).read_text()) if a.event_map else None
            res = ingest_capture(sc, a.benchmark, a.events, run_label=a.label, event_map=emap)
            res["bundle"] = str(write_bundle(res, sc, a.out))
            _print({**_brief(res), "bundle": res["bundle"]})
            return 0 if res["classification"] == "success" else 2
        if a.cmd == "deadmines-analyze":
            from .deadmines import analyze_capture
            res = analyze_capture(a.capture)
            if a.out:
                Path(a.out).mkdir(parents=True, exist_ok=True)
                (Path(a.out) / "analysis.json").write_text(json.dumps(res, indent=1, sort_keys=True, default=str) + "\n")
            _print({k: res[k] for k in ("evidence_level", "completion_state", "outcome_class", "channels_present")}
                   | {"stages": {x["id"]: x["verdict"] for x in res["stages"]}, "metrics": res["metrics"]})
            return 0 if res["outcome_class"] == "success" else 2
        if a.cmd == "deadmines-compare":
            from .deadmines import analyze_capture, compare_analyses
            out = compare_analyses([analyze_capture(x) for x in a.baseline], [analyze_capture(x) for x in a.candidate])
            _print(out)
            return out["guard_exit"]
        if a.cmd == "evaluator":
            from .verdict import evaluator_status, write_lock
            if a.write_lock:
                write_lock(a.reason)
            st = evaluator_status()
            _print(st)
            return 0 if st["frozen"] else 8
        if a.cmd == "contract-export":
            from .contract import export_capture
            from .telemetry import load_capture
            cap = load_capture(a.capture)
            doc = export_capture(cap["rows"], cap["counters"], provenance=a.provenance, meta=cap["meta"])
            Path(a.out).write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            _print({"exported": a.out, "rows": len(doc["rows"]), "contract": doc["contract"]})
            return 0
        if a.cmd == "dump-sidecar":
            from .dumpfile import DumpError, write_sidecar
            from .runsummary import ParticipantsError, parse_participants
            try:
                part = None if a.participants is None else sorted(parse_participants(a.participants))
                cls_map = None
                if a.classes is not None:
                    cls_map = {}
                    for item in a.classes.split(","):
                        item = item.strip()
                        if ":" not in item:
                            raise DumpError(f"--classes entry {item!r} must be guid:class_id")
                        g_s, c_s = item.split(":", 1)
                        cls_map[g_s.strip()] = int(c_s.strip())
            except (ParticipantsError, DumpError, ValueError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            _print({"written": str(write_sidecar(a.dump_dir, a.scenario_id, a.attempt, a.dumped_at,
                                                 participants=part, lifecycle_state=a.lifecycle_state, classes=cls_map))})
            return 0
        if a.cmd == "analyze-dump":
            from .dumpfile import analyze_dump
            ident = json.loads(Path(a.identity).read_text(encoding="utf-8")) if a.identity else None
            res = analyze_dump(a.dump_dir, a.out, identity=ident,
                               participants=frozenset(int(x) for x in a.participants.split(",") if x.strip()),
                               gm_help=None if a.gm_help is None else a.gm_help == "yes",
                               human_help=None if a.human_help is None else a.human_help == "yes")
            _print(res)
            return 0 if res["valid_and_conclusive"] else 2
        if a.cmd == "summarize-run":
            from .logchannel import read_lines
            from .runsummary import SummaryError, format_json, format_markdown, summarize_log, summarize_run
            if a.log and not Path(a.log).is_file():
                raise SummaryError(f"--log file not found: {a.log}")
            log_lines = read_lines(Path(a.log)) if a.log else None
            # One log shared by several runs can only be split by time: without an offset it is not applied per run.
            per_run = log_lines is not None and (a.log_utc_offset_minutes is not None or len(a.dump_dirs) == 1)
            from .runsummary import ParticipantsError, parse_participants
            try:
                part = None if a.participants is None else ("auto" if a.participants == "auto" else parse_participants(a.participants))
            except ParticipantsError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            runs = []
            for d in a.dump_dirs:
                try:
                    runs.append(summarize_run(d, log_lines=log_lines, window_s=a.near_wipe_window, healer_guids=a.healer,
                                              log_utc_offset_minutes=a.log_utc_offset_minutes, apply_log=per_run, participants=part, map_id=a.map))
                except ParticipantsError as exc:
                    print(f"error: {d}: {exc}", file=sys.stderr)
                    return 2
                except ValueError as exc:
                    raise SummaryError(f"{d}: {exc}") from None
            whole = summarize_log(log_lines) if log_lines is not None and not per_run else None
            print(format_json(runs, whole) if a.format == "json" else format_markdown(runs, whole), end="" if a.format == "md" else "\n")
            return 0
        if a.cmd == "wipe-forensics":
            from .wipe_forensics import run_cli
            return run_cli(a)
        if a.cmd == "compare-sets":
            from .compare_sets import run_cli as compare_sets_cli
            return compare_sets_cli(a)
        if a.cmd == "check-run":
            from . import runcheck as RC
            from .dumpfile import DumpError
            from .logchannel import read_lines
            from .routes import MapError
            if a.log and not Path(a.log).is_file():
                raise ValueError(f"--log file not found: {a.log}")
            if not a.as_set and len(a.dump_dirs) != 1:
                raise ValueError("check-run judges ONE run: pass one dump_dir, or --set for several")
            log_lines = read_lines(Path(a.log)) if a.log else None
            from .runsummary import ParticipantsError, parse_participants
            try:
                part = None if a.participants is None else ("auto" if a.participants == "auto" else parse_participants(a.participants))
                if a.lifecycle_state is not None:
                    RC.parse_lifecycle_state(a.lifecycle_state)
                    if len(a.dump_dirs) > 1:
                        raise RC.LifecycleError("--lifecycle-state describes ONE run: it cannot be used with --set and several dumps")
            except (ParticipantsError, RC.LifecycleError) as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            results = []
            for d in a.dump_dirs:
                try:
                    results.append(RC.check_run(d, route=a.route, max_wipes=a.max_wipes, max_minutes=a.max_minutes,
                                              allow_humans_online=a.allow_humans_online, log_lines=log_lines,
                                              participants=part, lifecycle_state=a.lifecycle_state, map_id=a.map))
                except (ParticipantsError, RC.LifecycleError) as exc:
                    print(f"error: {d}: {exc}", file=sys.stderr)
                    return 2
                except MapError as exc:  # cannot tell the dungeon, or the evidence conflicts: no verdict, also inside --set
                    print(f"error: {d}: {exc}", file=sys.stderr)
                    return 2
                except DumpError as exc:
                    if a.as_set:
                        raise ValueError(f"{d}: {exc}") from None
                    print(f"error: {d}: {exc}", file=sys.stderr)
                    return 2  # cannot decide: the dump is refused
            if not a.as_set:
                print(RC.format_json(results) if a.format == "json" else RC.format_markdown(results[0]), end="" if a.format == "md" else "\n")
                return results[0]["exit_code"]
            summ = RC.set_summary(results)
            print(RC.format_json(results, summ) if a.format == "json" else RC.format_set_markdown(results, a.dump_dirs, summ), end="" if a.format == "md" else "\n")
            return 0
        if a.cmd == "verify-target":
            rep = verify_target(os.environ)
            _print({"ok": rep.ok, "problems": rep.problems, "host": rep.host, "port": rep.port, "database": rep.database})
            return 0 if rep.ok else 6
        if a.cmd == "deadmines-begin":
            verify_target(os.environ).require()
            from .capture import begin
            _print(begin(a.out, playerbots_log=a.playerbots_log, server_log=a.server_log))
            return 0
        if a.cmd == "deadmines-finalize":
            verify_target(os.environ).require()
            import hashlib
            from .capture import CaptureError, env_flag, finalize
            if not a.config_file:
                raise CaptureError("pass at least one --config-file: the configuration hash must cover the config that ran")
            h = hashlib.sha256()
            for f in sorted(a.config_file):
                h.update(hashlib.sha256(Path(f).read_bytes()).hexdigest().encode())
            ident = finalize(a.out, participants=json.loads(Path(a.participants).read_text()), build_revision=a.build_revision,
                             config_hash=h.hexdigest(), gm_intervention=env_flag("HEARTHCORE_GM_INTERVENTION"),
                             human_intervention=env_flag("HEARTHCORE_HUMAN_INTERVENTION"),
                             log_utc_offset_minutes=a.log_utc_offset_minutes, positions_src=a.positions,
                             max_log_bytes=a.max_log_bytes)
            _print({"identity": {k: v for k, v in ident.items() if k != "participants"},
                    "channels": {k: v["status"] for k, v in ident["channels"].items()}})
            return 0
        if a.cmd == "deadmines-flush-check":
            from .capture import flush_complete
            ok, why = flush_complete(a.capture)
            _print({"complete": ok, "reason": why})
            return 0 if ok else 7
        if a.cmd == "bundle-validate":
            errs = validate_bundle(a.path)
            _print({"ok": not errs, "errors": errs})
            return 1 if errs else 0
    except (SpecError, ValueError, OSError, RuntimeError) as exc:  # IsolationError is a RuntimeError
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
