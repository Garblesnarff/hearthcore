#!/usr/bin/env python3
"""Run the repository's native-compilation unit tests and write a JSON summary.

"Native tests" here are the unittest modules that compile the header-only Companion*Logic.h files with g++/clang++
and execute the result (they are part of the normal suite; this script isolates them so the evidence manifest can
count them). They do NOT start a worldserver. Stdlib only.
"""
from __future__ import annotations
import argparse, io, json, re, shutil, subprocess, sys, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# Any test that invokes a C++ compiler: shutil.which("g++"), CXX = shutil.which(...), a literal "g++" argv, or -std=c++NN.
MARKERS = re.compile(r'shutil\.which\("(g\+\+|clang\+\+)"\)|CXX\s*=\s*shutil\.which|["\'](g\+\+|clang\+\+)["\']|-std=c\+\+1[47]')


def native_modules(tests_dir: Path) -> list[str]:
    return sorted(p.stem for p in tests_dir.glob("test_*.py") if MARKERS.search(p.read_text(errors="replace")))


def run(modules: list[str], tests_dir: Path) -> dict:
    sys.path.insert(0, str(tests_dir))
    sys.path.insert(0, str(tests_dir.parent))
    suite = unittest.TestSuite()
    loader = unittest.TestLoader()
    for m in modules:
        suite.addTests(loader.loadTestsFromName(m))
    stream = io.StringIO()
    res = unittest.TextTestRunner(stream=stream, verbosity=2).run(suite)
    return {"modules": modules, "tests_run": res.testsRun, "failures": len(res.failures), "errors": len(res.errors),
            "skipped": len(res.skipped), "skipped_reasons": sorted({r for _, r in res.skipped}),
            "passed": res.testsRun - len(res.failures) - len(res.errors) - len(res.skipped),
            "failed_ids": [str(t) for t, _ in res.failures + res.errors]}


def toolchain() -> dict:
    out = {}
    for tool in ("g++", "clang++"):
        exe = shutil.which(tool)
        out[tool] = subprocess.run([exe, "--version"], capture_output=True, text=True).stdout.splitlines()[0] if exe else None
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--tests-dir", type=Path, default=ROOT / "tests")
    a = ap.parse_args(argv)
    mods = native_modules(a.tests_dir)
    result = run(mods, a.tests_dir)
    result["toolchain"] = toolchain()
    result["evidence_level"] = "header-only logic compiled and executed; no worldserver started"
    a.out.write_text(json.dumps(result, indent=2))
    print(json.dumps({k: result[k] for k in ("tests_run", "passed", "failures", "errors", "skipped")}))
    return 1 if (result["failures"] or result["errors"]) else 0


if __name__ == "__main__":
    sys.exit(main())
