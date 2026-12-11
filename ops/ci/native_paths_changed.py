#!/usr/bin/env python3
"""Decide whether a change touches native sources, for the always-run wrapper in .github/workflows/native-syntax.yml.

    native_paths_changed.py --base REF     compare REF...HEAD (merge-base diff)
    native_paths_changed.py --all          always "true" (manual runs)

Prints `native=true|false` (also appended to $GITHUB_OUTPUT when set). An unknown or unreachable base counts as
"true": when in doubt the gate runs. Keep PATTERNS in step with docs/native-build/NATIVE_SYNTAX_GATE.md.
"""
from __future__ import annotations

import argparse
import fnmatch
import os
import subprocess
import sys

PATTERNS = ["mod-playerbots-companions/*", "native-patches/*", "ops/ci/native_syntax_gate.py",
            "ops/ci/native_paths_changed.py", "ops/ci/native-syntax-pins.json", "ops/ci/apt_install.sh",
            ".github/workflows/native-syntax.yml"]


def is_native(path: str) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in PATTERNS)


def changed_files(base: str) -> list[str] | None:
    if not base or set(base) == {"0"}:
        return None
    r = subprocess.run(["git", "diff", "--name-only", f"{base}...HEAD"], capture_output=True, text=True)
    return r.stdout.split("\n") if r.returncode == 0 else None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--base")
    g.add_argument("--all", action="store_true")
    a = ap.parse_args(argv)
    files = None if a.all else changed_files(a.base)
    native = True if files is None else any(is_native(f) for f in files if f)
    line = f"native={'true' if native else 'false'}"
    print(line)
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as fh:
            fh.write(line + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
