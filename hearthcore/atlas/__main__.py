"""python -m hearthcore.atlas <command>

  perf-report  --perf FILE.jsonl            merge CompanionPerf lines, print a markdown report
  steps        --steps steps.json [--json]  cost per bot-hour and marginal cost per additional bot
  ticks        --log worldserver.log        print parsed world update-time summaries as JSON
  pmon         --log worldserver.log [--top N]  rank upstream PerfMonitor rows (Trigger/Value/Action/Mult)
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from .perf_parse import parse_file
from .pmon import parse_pmon
from .report import perf_report, steps_report
from .steps import load_step_file, to_json
from .ticklog import parse_ticklog


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m hearthcore.atlas", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("perf-report")
    p.add_argument("--perf", required=True)
    s = sub.add_parser("steps")
    s.add_argument("--steps", required=True)
    s.add_argument("--json", action="store_true")
    t = sub.add_parser("ticks")
    t.add_argument("--log", required=True)
    pm = sub.add_parser("pmon")
    pm.add_argument("--log", required=True)
    pm.add_argument("--top", type=int, default=15)
    a = ap.parse_args(argv)
    try:
        if a.cmd == "perf-report":
            print(perf_report(parse_file(a.perf)))
        elif a.cmd == "steps":
            steps = load_step_file(a.steps)
            print(to_json(steps) if a.json else steps_report(steps))
        elif a.cmd == "pmon":
            with open(a.log, "r", encoding="utf-8", errors="replace") as fh:
                rows = parse_pmon(fh)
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
        else:
            with open(a.log, "r", encoding="utf-8", errors="replace") as fh:
                print(json.dumps([asdict(x) for x in parse_ticklog(fh)], indent=2))
    except (OSError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
