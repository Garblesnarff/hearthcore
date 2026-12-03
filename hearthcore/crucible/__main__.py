"""CLI: python -m hearthcore.crucible <command>. Stdlib only. No network, no live services."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import OUTCOMES
from .compare import compare_runs
from .evidence import validate_bundle, write_bundle
from .executors import NativeExecutor, SyntheticExecutor
from .ingest import ingest_capture
from .runner import run_scenario
from .spec import SpecError, load_scenario, load_suite

EXECUTORS = {"synthetic": SyntheticExecutor, "native": NativeExecutor}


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
    s = sub.add_parser("suite", help="run every scenario in a directory")
    s.add_argument("dir")
    s.add_argument("--executor", choices=sorted(EXECUTORS), default="synthetic")
    s.add_argument("--out")
    c = sub.add_parser("compare", help="baseline vs candidate over repeated seeds")
    c.add_argument("scenario")
    c.add_argument("--baseline-profile")
    c.add_argument("--candidate-profile", required=True)
    c.add_argument("--n", type=int, default=5)
    c.add_argument("--executor", choices=sorted(EXECUTORS), default="synthetic")
    g = sub.add_parser("ingest", help="classify an ACTUAL capture (benchmark artifact + events.jsonl)")
    g.add_argument("scenario")
    g.add_argument("--benchmark", required=True)
    g.add_argument("--events", required=True)
    g.add_argument("--out", required=True)
    g.add_argument("--label", default="capture")
    g.add_argument("--event-map", help="JSON {source_type: crucible_type}; unmapped types pass through unchanged")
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
            res = run_scenario(sc, EXECUTORS[a.executor](), profile=_profile(a.profile, "run"))
            if a.out:
                res["bundle"] = str(write_bundle(res, sc, a.out))
            _print({**_brief(res), "bundle": res.get("bundle")})
            return 0 if res["classification"] == "success" else 2
        if a.cmd == "suite":
            rows, rc = [], 0
            for sc in load_suite(a.dir):
                res = run_scenario(sc, EXECUTORS[a.executor](), profile=_profile(None, "suite"))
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
        if a.cmd == "ingest":
            sc = load_scenario(a.scenario)
            emap = json.loads(Path(a.event_map).read_text()) if a.event_map else None
            res = ingest_capture(sc, a.benchmark, a.events, run_label=a.label, event_map=emap)
            res["bundle"] = str(write_bundle(res, sc, a.out))
            _print({**_brief(res), "bundle": res["bundle"]})
            return 0 if res["classification"] == "success" else 2
        if a.cmd == "bundle-validate":
            errs = validate_bundle(a.path)
            _print({"ok": not errs, "errors": errs})
            return 1 if errs else 0
    except (SpecError, ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
