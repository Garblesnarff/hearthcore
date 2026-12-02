"""python -m hearthcore.atlas <command>

  perf-report  --perf FILE.jsonl            merge CompanionPerf lines, print a markdown report
  steps        --steps steps.json [--json]  cost per bot-hour and marginal cost per additional bot
  ticks        --log worldserver.log        print parsed world update-time summaries as JSON
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from .perf_parse import parse_file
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
    a = ap.parse_args(argv)
    try:
        if a.cmd == "perf-report":
            print(perf_report(parse_file(a.perf)))
        elif a.cmd == "steps":
            steps = load_step_file(a.steps)
            print(to_json(steps) if a.json else steps_report(steps))
        else:
            with open(a.log, "r", encoding="utf-8", errors="replace") as fh:
                print(json.dumps([asdict(x) for x in parse_ticklog(fh)], indent=2))
    except (OSError, ValueError, KeyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
