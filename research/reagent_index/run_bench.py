"""Standalone sandbox microbenchmark runner for the reagent index designs. SYNTHETIC. Not a server measurement.

Usage: python research/reagent_index/run_bench.py [rounds] [out.json]
Compiles bench.cpp with g++ -O2, runs it, prints a table (median ns per bag scan, IQR, speed-up vs the original rule).
Every candidate first has to agree with the original rule on every gate item, else it is marked invalid.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def run(rounds: int = 25) -> dict:
    with tempfile.TemporaryDirectory() as td:
        exe = Path(td) / "bench"
        subprocess.run(["g++", "-std=c++17", "-O2", f"-I{ROOT / 'mod-playerbots-companions/src/Bot'}",
                        str(ROOT / "research/reagent_index/bench.cpp"), "-o", str(exe)], check=True)
        out = subprocess.run([str(exe), str(rounds)], check=True, capture_output=True, text=True).stdout
    return json.loads(out)


def table(d: dict) -> str:
    lines = []
    for s in d["shapes"]:
        base = next(r for r in s["results"] if r["name"] == "oracle")["median_ns"]
        lines.append(f"\n{s['shape']}  (SYNTHETIC, sandbox)")
        for r in s["results"]:
            lines.append(f"  {r['name']:34s} median {r['median_ns']:>10.0f} ns  IQR [{r['q1_ns']:.0f}, {r['q3_ns']:.0f}]  x{base / r['median_ns']:.1f}")
    return "\n".join(lines)


if __name__ == "__main__":
    rounds = int(sys.argv[1]) if len(sys.argv) > 1 else 25
    data = run(rounds)
    print(table(data))
    if len(sys.argv) > 2:
        Path(sys.argv[2]).write_text(json.dumps(data, indent=1))
