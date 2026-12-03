"""python -m hearthcore.atlas <command>

  slowlog  --log Server.log          summarise master's [SlowTickBot]/[SlowDuty] lines (censored at >= 200 ms)
  ticks    --log Server.log          parse world update-time summaries as JSON
  pmon     --log Server.log [--top]  rank upstream PerfMonitor rows (Trigger/Value/Action/Mult)
  runs     --experiment exp.json [--json]   per-run metrics and marginal cost per additional bot
  compare  --experiment exp.json [--margin 0.10] [--json]   baseline vs candidate with the quality guard
  quality  --events events.tsv --log Server.log --bots N --wall-s S   gameplay counters per bot-hour
  abort-check --host host.csv --log Server.log [--log-offset N --log-inode I]   exit 3 when an Acer abort threshold is crossed (read-only)
  events-tsv --since EPOCH --until EPOCH   read-only SELECT of companion_events counts (uses HEARTHCORE_DB_* like bridge)
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from . import quality as Q
from .abort import check_abort, read_log_window
from .compare import Plan, compare_all, markdown
from .pmon import parse_pmon
from .slowlog import parse_slowlog, summarize
from .steps import load_experiment_full, to_json
from .ticklog import parse_ticklog


def _read(path: str):
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        return fh.readlines()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m hearthcore.atlas", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("slowlog", "ticks", "pmon"):
        p = sub.add_parser(name)
        p.add_argument("--log", required=True)
        if name == "pmon":
            p.add_argument("--top", type=int, default=15)
    for name in ("runs", "compare"):
        p = sub.add_parser(name)
        p.add_argument("--experiment", required=True)
        p.add_argument("--json", action="store_true")
        if name == "compare":
            p.add_argument("--margin", type=float, default=0.10)
    q = sub.add_parser("quality")
    q.add_argument("--events", required=True)
    q.add_argument("--log", required=True)
    q.add_argument("--bots", type=int, required=True)
    q.add_argument("--wall-s", type=float, required=True)
    ab = sub.add_parser("abort-check")
    ab.add_argument("--host", required=True)
    ab.add_argument("--log", required=True)
    ab.add_argument("--log-offset", type=int, default=0, help="read only log bytes written after this offset")
    ab.add_argument("--log-inode", type=int, default=None, help="fail closed if the log inode changed")
    ps = sub.add_parser("presence-sample")
    ps.add_argument("--json", required=True)
    ps.add_argument("--out", required=True)
    ps.add_argument("--interval", type=float, default=3.0)
    ps.add_argument("--duration", type=float, required=True)
    ev = sub.add_parser("events-tsv")
    ev.add_argument("--since", type=int, required=True)
    ev.add_argument("--until", type=int, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "slowlog":
            print(json.dumps(summarize(parse_slowlog(_read(a.log))), indent=2))
        elif a.cmd == "ticks":
            print(json.dumps([asdict(x) for x in parse_ticklog(_read(a.log))], indent=2))
        elif a.cmd == "pmon":
            rows = parse_pmon(_read(a.log))
            for kind in ("Trigger", "Value", "Action", "Mult"):
                if kind not in rows:
                    continue
                print(f"## {kind} (top {a.top} by total seconds)")
                print("| name | total s | count | avg ms | max ms |")
                print("|---|---:|---:|---:|---:|")
                for r in rows[kind][:a.top]:
                    print(f"| {r.name} | {r.total_s:.3f} | {r.count} | {r.avg_ms:.4f} | {r.max_ms:.1f} |")
                print()
            if not rows:
                print("No PerfMonitor rows found. Enable AiPlayerbot.PerfMonEnabled = 1 and run `.playerbots pmon`.")
        elif a.cmd == "runs":
            runs, _plan, _sha = load_experiment_full(a.experiment)
            print(to_json(runs))
        elif a.cmd == "compare":
            runs, plan_d, declared = load_experiment_full(a.experiment)
            plan = Plan.from_dict(plan_d) if plan_d is not None else None
            res = compare_all(runs, a.margin, plan, declared)
            print(json.dumps(res, indent=2, sort_keys=True) if a.json else markdown(res))
        elif a.cmd == "quality":
            ev = Q.parse_events_tsv(_read(a.events), strict=True)
            print(json.dumps(Q.quality_metrics(ev, Q.count_stuck(_read(a.log)), a.bots, a.wall_s), indent=2))
        elif a.cmd == "events-tsv":
            from .events_sql import events_tsv
            print(events_tsv(a.since, a.until), end="")
        elif a.cmd == "presence-sample":
            from .presence import sample_to_file
            sample_to_file(a.json, a.out, a.interval, a.duration)
        else:
            reasons = check_abort(_read(a.host), read_log_window(a.log, a.log_offset, a.log_inode))
            if reasons:
                print("ABORT: " + "; ".join(reasons))
                return 3
            print("OK: no abort threshold crossed (this is not proof of health)")
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
