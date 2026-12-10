"""python -m hearthcore.autoresearch <command>   (lock | baseline | run-one | loop | verify-ledger | report)"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import guard
from .engine import BudgetExceeded, Engine, EvaluatorDrift, LockError, Paths, render_report
from .ledger import Ledger, LedgerError


def _backend_factory(*a, **k):
    from .blackboard import BlackboardBackend
    return BlackboardBackend(*a, **k)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="hearthcore.autoresearch")
    ap.add_argument("--repo", default=None, help="repository root (default: git top level of the cwd)")
    ap.add_argument("--program", default="blackboard")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("lock"); p.add_argument("--baseline", default="HEAD"); p.add_argument("--evaluator", default="HEAD")
    p = sub.add_parser("baseline"); p.add_argument("--blocks", type=int, default=None)
    p = sub.add_parser("run-one"); p.add_argument("--rev", required=True); p.add_argument("--id", required=True); p.add_argument("--hypothesis", required=True)
    p = sub.add_parser("loop"); p.add_argument("--queue", required=True, help="JSON list of {rev,id,hypothesis}")
    p.add_argument("--max-experiments", type=int); p.add_argument("--wall-clock-s", type=float)
    p = sub.add_parser("verify-ledger"); p.add_argument("--anchor", default=None, help="a ledger hash that must still be in the chain")
    p = sub.add_parser("report"); p.add_argument("--out", default=None)
    a = ap.parse_args(argv)
    repo = Path(a.repo) if a.repo else Path(guard.git(Path.cwd(), "rev-parse", "--show-toplevel").stdout.strip())
    eng = Engine(repo, a.program, _backend_factory)
    try:
        if a.cmd == "lock":
            from .blackboard import make_salt
            commitment = make_salt(a.program)
            e = eng.lock(a.baseline, a.evaluator, commitment=commitment)
            print(json.dumps({"locked": True, "head": e["hash"]}))
        elif a.cmd == "baseline":
            e = eng.baseline(a.blocks)
            print(json.dumps({"noise_floor": e["data"]["noise_floor"], "margin": e["data"]["margin"], "head": e["hash"]}))
        elif a.cmd == "run-one":
            e = eng.run_one(a.rev, a.id, a.hypothesis)
            d = e["data"]
            print(json.dumps({"experiment": d["experiment"], "outcome": d["outcome"], "reason": d["reason"], "head": e["hash"]}))
        elif a.cmd == "loop":
            q = json.loads(Path(a.queue).read_text())
            for e in eng.loop(q, a.max_experiments, a.wall_clock_s):
                print(json.dumps({"experiment": e["data"]["experiment"], "outcome": e["data"]["outcome"]}))
        elif a.cmd == "verify-ledger":
            probs = Ledger(Paths(repo, a.program).ledger).verify(a.anchor)
            print(json.dumps({"ok": not probs, "problems": probs}))
            return 0 if not probs else 1
        elif a.cmd == "report":
            led = Ledger(Paths(repo, a.program).ledger)
            text = render_report(led.entries(), led.verify())
            if a.out:
                Path(a.out).write_text(text)
            else:
                print(text, end="")
    except BudgetExceeded as exc:
        print(f"BUDGET: {exc}", file=sys.stderr); return 3
    except EvaluatorDrift as exc:
        print(f"EVALUATOR DRIFT: {exc}", file=sys.stderr); return 4
    except (LockError, LedgerError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr); return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
