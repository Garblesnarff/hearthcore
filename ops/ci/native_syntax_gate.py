#!/usr/bin/env python3
"""Native syntax gate: compile the companion overlay translation units with -fsyntax-only against GENUINE upstream headers.

What it does (see docs/native-build/NATIVE_SYNTAX_GATE.md):
  1. read the pins from ops/ci/native-syntax-pins.json (refuses to run without valid pins);
  2. fetch AzerothCore and mod-playerbots at the pinned commits (shallow, cached in <work>/cache);
  3. export them to <work>/tree, apply native-patches/core/net-*.diff to the core, and the committed-net and
     working-tree-noncompanion diffs to the module (the installed state, see ACER_SOURCE_INVENTORY.md);
  4. copy <overlay>/src over <module>/src (reverse of ops/sync-monorepo.sh --mirror-cpp);
  5. cmake configure only (no build), then run the compiler with -fsyntax-only on every overlay .cpp.
It does NOT link, run or prove equality with the Acer. Exit: 0 pass, 1 compile errors, 2 usage/pin/setup error.

Never touches the repository checkout and never runs git clean/checkout: <work>/tree is deleted and recreated
(only if it carries this script's marker file).
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PINS = ROOT / "ops" / "ci" / "native-syntax-pins.json"
MARKER = ".native-syntax-gate-tree"
HEX40 = re.compile(r"^[0-9a-f]{40}$")
URL = re.compile(r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
PATCHES = {
    "core": ["native-patches/core/net-7f12e89ee..94c6c2265.diff"],
    "module": ["native-patches/mod-playerbots/committed-net-7bae1b5c..13634514.diff",
               "native-patches/mod-playerbots/working-tree-noncompanion.diff"],
}
CMAKE_FLAGS = ["-DCMAKE_BUILD_TYPE=Release", "-DTOOLS_BUILD=none", "-DSCRIPTS=static", "-DAPPS_BUILD=world-only",
               "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON"]


class GateError(Exception):
    """Setup problem (exit 2)."""


def load_pins(path: Path = PINS) -> dict:
    """Return {'core': {url, sha}, 'module': {url, sha}}; raise GateError when a pin is missing or malformed."""
    if not path.is_file():
        raise GateError(f"pins file not found: {path}")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as e:
        raise GateError(f"pins file is not valid JSON: {e}")
    out = {}
    for name in ("core", "module"):
        p = data.get(name) or {}
        if not HEX40.match(str(p.get("sha", ""))):
            raise GateError(f"pins.{name}.sha is missing or not a 40-hex commit: refusing to run")
        if not URL.match(str(p.get("url", ""))):
            raise GateError(f"pins.{name}.url is missing or not a github.com https URL: refusing to run")
        out[name] = {"url": p["url"], "sha": p["sha"]}
    return out


def overlay_translation_units(overlay: Path) -> list[str]:
    """Module-relative paths of every .cpp in <overlay>/src (reverse of the sync-monorepo.sh mapping)."""
    base = overlay / "src"
    if not base.is_dir():
        raise GateError(f"overlay has no src/ directory: {overlay}")
    tus = sorted(str(p.relative_to(overlay)) for p in base.rglob("*.cpp") if p.is_file())
    if not tus:
        raise GateError(f"no .cpp files under {base}")
    return tus


def syntax_only_command(entry: dict, extra: list[str] | None = None) -> list[str]:
    """Turn a compile_commands.json entry into a -fsyntax-only argv (drops -o/-c/-M*, ccache launcher)."""
    argv = shlex.split(entry["command"])
    out, i = [], 0
    while i < len(argv):
        t = argv[i]
        if t in ("-o", "-MF", "-MT", "-MQ"):
            i += 2
            continue
        if t in ("-c", "-MD", "-MMD", "-MP") or (t.startswith("-o") and len(t) > 2 and not t.startswith("-obj")):
            i += 1
            continue
        out.append(t)
        i += 1
    if out and os.path.basename(out[0]) in ("ccache", "sccache"):
        out = out[1:]
    out.insert(1, "-fsyntax-only")
    return out + (extra or [])


def find_entry(db: list[dict], module_tree: Path, rel: str) -> dict | None:
    want = str((module_tree / rel).resolve())
    for e in db:
        f = Path(e["file"])
        f = f if f.is_absolute() else Path(e["directory"]) / f
        if str(f.resolve()) == want:
            return e
    return None


def run(cmd, cwd=None, check=True, **kw):
    r = subprocess.run(cmd, cwd=cwd, text=True, capture_output=True, **kw)
    if check and r.returncode != 0:
        raise GateError(f"command failed ({r.returncode}): {' '.join(map(str, cmd))}\n{(r.stdout + r.stderr)[-2000:]}")
    return r


def fetch_pin(cache: Path, name: str, pin: dict) -> None:
    repo = cache / name
    if not (repo / ".git").exists():
        repo.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "-q"], cwd=repo)
    have = run(["git", "cat-file", "-e", pin["sha"] + "^{commit}"], cwd=repo, check=False).returncode == 0
    if not have:
        run(["git", "fetch", "-q", "--depth=1", pin["url"] + ".git", pin["sha"]], cwd=repo)
    head = run(["git", "rev-parse", pin["sha"] + "^{commit}"], cwd=repo).stdout.strip()
    if head != pin["sha"]:
        raise GateError(f"{name}: fetched commit {head} != pin {pin['sha']}")


def export_tree(cache: Path, name: str, pin: dict, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    tar = subprocess.Popen(["git", "archive", "--format=tar", pin["sha"]], cwd=cache / name, stdout=subprocess.PIPE)
    with tarfile.open(fileobj=tar.stdout, mode="r|") as tf:
        tf.extractall(dest, filter="data") if sys.version_info >= (3, 12) else tf.extractall(dest)
    if tar.wait() != 0:
        raise GateError(f"git archive failed for {name}")


def prepare(work: Path, overlay: Path, pins: dict, log) -> Path:
    tree = work / "tree"
    if tree.exists():
        if not (tree / MARKER).exists():
            raise GateError(f"{tree} exists but was not created by this script; refusing to delete it")
        shutil.rmtree(tree)
    cache = work / "cache"
    for name in ("core", "module"):
        t = time.time()
        fetch_pin(cache, name, pins[name])
        log(f"fetched {name} {pins[name]['sha'][:9]} ({time.time() - t:.0f}s)")
    tree.mkdir(parents=True)
    (tree / MARKER).write_text("created by ops/ci/native_syntax_gate.py\n")
    core, module = tree / "core", tree / "core" / "modules" / "mod-playerbots"
    export_tree(cache, "core", pins["core"], core)
    export_tree(cache, "module", pins["module"], module)
    for target, key in ((core, "core"), (module, "module")):
        for rel in PATCHES[key]:
            patch = ROOT / rel
            if not patch.is_file():
                raise GateError(f"patch not found: {rel}")
            # The tree may live inside another git checkout (CI puts --work under the repo). Inside a repo,
            # `git apply` can silently skip files, so hide every enclosing repo and then prove the patch is in.
            env = {**os.environ, "GIT_CEILING_DIRECTORIES": str(target.parent.resolve())}
            run(["git", "apply", "--whitespace=nowarn", str(patch)], cwd=target, env=env)
            chk = run(["git", "apply", "--reverse", "--check", str(patch)], cwd=target, env=env, check=False)
            if chk.returncode != 0:
                raise GateError(f"{rel} did not apply completely to {key}:\n{chk.stderr[-1500:]}")
            log(f"applied {rel}")
    shutil.copytree(overlay / "src", module / "src", dirs_exist_ok=True)
    log(f"overlaid {overlay / 'src'} onto module src/")
    return core


def configure(core: Path, build: Path, log) -> list[dict]:
    build.mkdir(parents=True, exist_ok=True)
    t = time.time()
    run(["cmake", "-S", str(core), "-B", str(build), "-G", "Ninja", *CMAKE_FLAGS])
    log(f"cmake configure ({time.time() - t:.0f}s)")
    return json.loads((build / "compile_commands.json").read_text())


def compile_one(entry: dict, build: Path, rel: str) -> tuple[str, int, str, float]:
    t = time.time()
    r = subprocess.run(syntax_only_command(entry), cwd=build, text=True, capture_output=True)
    return rel, r.returncode, r.stderr + r.stdout, time.time() - t


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", type=Path, required=True, help="scratch directory (cache + tree + build); ~1.5 GB")
    ap.add_argument("--overlay", type=Path, default=ROOT / "mod-playerbots-companions")
    ap.add_argument("--pins", type=Path, default=PINS)
    ap.add_argument("--jobs", type=int, default=2, help="parallel compiler processes (default 2)")
    ap.add_argument("--only", action="append", default=[], help="compile only this module-relative .cpp (repeatable)")
    ap.add_argument("--list", action="store_true", help="print the translation units and exit")
    a = ap.parse_args(argv)
    log = lambda m: print(f"[native-syntax] {m}", flush=True)
    try:
        pins = load_pins(a.pins)
        tus = overlay_translation_units(a.overlay)
        if a.only:
            unknown = [o for o in a.only if o not in tus]
            if unknown:
                raise GateError(f"--only names no overlay TU: {unknown}")
            tus = a.only
        if a.list:
            print("\n".join(tus))
            return 0
        if a.jobs < 1 or a.jobs > 16:
            raise GateError("--jobs must be 1..16")
        for tool in ("git", "cmake", "ninja", "g++"):
            if not shutil.which(tool):
                raise GateError(f"required tool not found: {tool}")
        t0 = time.time()
        a.work.mkdir(parents=True, exist_ok=True)
        core = prepare(a.work.resolve(), a.overlay.resolve(), pins, log)
        build = a.work.resolve() / "build"
        db = configure(core, build, log)
        module = core / "modules" / "mod-playerbots"
        jobs, missing = [], []
        for rel in tus:
            e = find_entry(db, module, rel)
            (jobs if e else missing).append((e, rel) if e else rel)
        if missing:
            raise GateError("overlay TU has no compile_commands entry (CMake did not pick it up): " + ", ".join(missing))
        log(f"compiling {len(jobs)} translation units with -fsyntax-only, {a.jobs} at a time")
        failed = []
        with cf.ThreadPoolExecutor(max_workers=a.jobs) as ex:
            for rel, rc, out, secs in ex.map(lambda j: compile_one(j[0], build, j[1]), jobs):
                log(f"{'ok  ' if rc == 0 else 'FAIL'} {rel} ({secs:.0f}s)")
                if rc != 0:
                    failed.append((rel, out))
        for rel, out in failed:
            print(f"\n===== {rel} =====\n{out}")
        log(f"{len(jobs) - len(failed)}/{len(jobs)} passed, total {time.time() - t0:.0f}s")
        return 1 if failed else 0
    except GateError as e:
        print(f"[native-syntax] ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
