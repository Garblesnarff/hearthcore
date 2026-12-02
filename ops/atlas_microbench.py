#!/usr/bin/env python3
"""Atlas microbenchmarks for pure-Python Hearthcore planning paths (synthetic inputs, stdlib only).

Measures only the Python out-of-loop planners. It says NOTHING about the native server,
the Acer, or bot capacity. Run twice on the same machine to compare before/after.

    python ops/atlas_microbench.py --repeat 200 --json out.json [--profile compute_supply_report]
"""
from __future__ import annotations

import argparse, cProfile, json, pstats, platform, statistics, subprocess, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hearthcore.guides import compute_supply_report            # noqa: E402
from hearthcore.nexus_demand import Demand, reconcile_demand   # noqa: E402
from hearthcore.quartermaster import _fallback_quartermaster, build_eligible_menus  # noqa: E402
from hearthcore.core import fallback, profile                  # noqa: E402

PROFS = (164, 165, 171, 182, 186, 197, 333, 185)


def roster(n: int) -> list[dict]:
    """Deterministic synthetic roster; sizes follow the documented 38-companion guild."""
    return [{"guid": 1000 + i, "name": f"Synth{i}", "level": 5 + (i * 7) % 75, "online": i % 3 == 0,
             "skills": {PROFS[(i + k) % len(PROFS)]: (10 + (i * 13 + k * 31) % 290, 300) for k in range(2)}}
            for i in range(n)]


def cases(n: int) -> dict:
    chars = roster(n)
    vault = {2840: 20, 2841: 5, 2770: 12}
    sup = compute_supply_report(chars, vault)
    state = {"characters": chars, "vault_counts": vault, "open_orders": [], "supply": sup}
    om, bm = build_eligible_menus(state)
    demands = [Demand(1000 + i, 2840 + (i % 9), 5 + i % 7) for i in range(n * 4)]
    return {
        "compute_supply_report": lambda: compute_supply_report(chars, vault),
        "build_eligible_menus": lambda: build_eligible_menus(state),
        "fallback_quartermaster": lambda: _fallback_quartermaster(om, bm, 6),
        # Lower bound for one run_sql call (it spawns a `mysql` client process). Real cost is higher.
        "subprocess_spawn_floor": lambda: subprocess.run(["true"], check=True),
        "reconcile_demand": lambda: reconcile_demand(demands, [], {2840: 50}, {2841: 10}),
    }


def bench(fn, repeat: int) -> dict:
    fn()
    xs = []
    for _ in range(repeat):
        t = time.perf_counter(); fn(); xs.append((time.perf_counter() - t) * 1000)
    xs.sort()
    return {"n": repeat, "p50_ms": round(statistics.median(xs), 4), "p95_ms": round(xs[int(0.95 * (len(xs) - 1))], 4),
            "max_ms": round(xs[-1], 4)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=200)
    ap.add_argument("--roster", type=int, default=38)
    ap.add_argument("--json")
    ap.add_argument("--profile", help="case name to cProfile")
    a = ap.parse_args()
    cs = cases(a.roster)
    if a.profile:
        pr = cProfile.Profile(); pr.enable()
        for _ in range(a.repeat): cs[a.profile]()
        pr.disable(); pstats.Stats(pr).sort_stats("cumulative").print_stats(12)
        return 0
    rev = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
    out = {"revision": rev, "python": platform.python_version(), "machine": platform.machine(),
           "roster": a.roster, "synthetic": True, "results": {k: bench(f, a.repeat) for k, f in cs.items()}}
    print(json.dumps(out, indent=2))
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
