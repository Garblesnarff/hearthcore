#!/usr/bin/env python3
"""Syntax-check (or compile) one translation unit with the real build flags.

Usage: compile-tu.py [--build DIR] [--object] FILE
  FILE may be a .cpp/.cc (must be in compile_commands.json) or a header; a
  header is checked through a temporary TU that includes it, using the flags
  of a sibling module TU. Default is -fsyntax-only (no object, no link).
"""
from __future__ import annotations
import argparse, json, os, shlex, subprocess, sys, tempfile, time
from pathlib import Path


def load_db(build: Path) -> list[dict]:
    return json.loads((build / "compile_commands.json").read_text())


def find_entry(db: list[dict], file: Path) -> dict | None:
    target = str(file.resolve())
    for e in db:
        if str((Path(e["directory"]) / e["file"]).resolve()) == target:
            return e
    return None


def strip_output(argv: list[str]) -> list[str]:
    out, skip = [], False
    for i, a in enumerate(argv):
        if skip:
            skip = False
            continue
        if a in ("-o", "-MF", "-MT", "-MQ"):
            skip = True
            continue
        if a in ("-MD", "-MMD"):
            continue
        out.append(a)
    return out


def build_command(entry: dict, source: str | None, object_out: str | None) -> list[str]:
    argv = shlex.split(entry["command"])
    if argv and os.path.basename(argv[0]) == "ccache" and len(argv) > 1:
        argv = argv[1:]
    argv = strip_output(argv)
    if source is not None:
        argv = [source if a == entry["file"] or a.endswith(entry["file"]) and not a.startswith("-") else a for a in argv]
    if object_out:
        return argv + ["-o", object_out]
    return [a for a in argv if a != "-c"] + ["-fsyntax-only"]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("file", type=Path)
    ap.add_argument("--build", type=Path, default=Path(os.environ.get("HC_NATIVE_DIR", "/home/user/native")) / "build")
    ap.add_argument("--object", action="store_true", help="emit an object to a temp file instead of -fsyntax-only")
    ap.add_argument("--extra", default="", help="extra compiler flags, e.g. '-Wall -Wextra' (space separated)")
    ap.add_argument("--compiler", default="", help="replace the compiler executable (e.g. clang++)")
    args = ap.parse_args(argv)
    db = load_db(args.build)
    f = args.file.resolve()
    tmp = None
    if f.suffix in (".h", ".hpp"):
        sibling = next((e for e in db if "/modules/mod-playerbots/" in e["file"] and e["file"].endswith("CompanionBrain.cpp")), None) \
            or next(e for e in db if "/modules/mod-playerbots/" in e["file"])
        tmp = tempfile.NamedTemporaryFile("w", suffix=".cpp", delete=False)
        tmp.write(f'#include "{f}"\n'); tmp.close()
        entry, source = sibling, tmp.name
    else:
        entry, source = find_entry(db, f), None
        if entry is None:
            print(f"ERROR: {f} is not in {args.build}/compile_commands.json", file=sys.stderr)
            return 2
    obj = tempfile.mktemp(suffix=".o") if args.object else None
    cmd = build_command(entry, source, obj)
    if args.compiler:
        cmd[0] = args.compiler
    if args.extra:
        cmd = [c for c in cmd if c != "-w"]  # AzerothCore adds -w unless WITH_WARNINGS=ON
        cmd = cmd[:1] + shlex.split(args.extra) + cmd[1:]
    t0 = time.time()
    r = subprocess.run(cmd, cwd=entry["directory"])
    print(f"compile-tu: {f.name} rc={r.returncode} {time.time()-t0:.1f}s", file=sys.stderr)
    for p in (tmp and tmp.name, obj):
        if p and os.path.exists(p):
            os.unlink(p)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main())
