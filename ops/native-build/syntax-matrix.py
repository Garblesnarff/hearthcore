#!/usr/bin/env python3
"""-fsyntax-only matrix over every overlay .cpp, optionally against a DIFFERENT module root.

Why: the build proves "compiles WITH stand-ins". To learn what the mirror is missing, rerun the same compile
commands against a module checkout that has the overlay but NO gap-fill and list the failures per file.
The compile commands come from a configured build dir's compile_commands.json; every path under --build-module is
rewritten to --module-root. Stdlib only. Writes a TSV and a JSON summary; never modifies the module tree.

  syntax-matrix.py --build /home/user/native-a/build --build-module /home/user/native-a/acore/modules/mod-playerbots \
                   --module-root /home/user/native-nogf/mod-playerbots --out docs/native-build/evidence/syntax-no-gapfill
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ERR = re.compile(r"error: (.*)")


def overlay_cpps(overlay: Path) -> list[str]:
    return sorted(str(p.relative_to(overlay)) for p in (overlay / "src").rglob("*.cpp"))


def command_for(entry: dict, build_module: str, module_root: str) -> list[str]:
    argv = shlex.split(entry["command"].replace(build_module, module_root))
    if argv and Path(argv[0]).name == "ccache":
        argv = argv[1:]
    out, skip = [], False
    for a in argv:
        if skip:
            skip = False
            continue
        if a in ("-o", "-MF", "-MT", "-MQ"):
            skip = True
            continue
        if a in ("-MD", "-MMD", "-c", "-w"):
            continue
        out.append(a)
    return out + ["-fsyntax-only"]


def check(entry: dict, build_module: str, module_root: str, rel: str) -> dict:
    cmd = command_for(entry, build_module, module_root)
    t0 = time.time()
    r = subprocess.run(cmd, cwd=entry["directory"], capture_output=True, text=True)
    errs = ERR.findall(r.stderr)
    return {"file": rel, "rc": r.returncode, "seconds": round(time.time() - t0, 1), "error_count": len(errs),
            "first_errors": errs[:4]}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--build", type=Path, required=True)
    ap.add_argument("--build-module", required=True, help="module path used inside compile_commands.json")
    ap.add_argument("--module-root", required=True, help="module checkout to compile against")
    ap.add_argument("--overlay", type=Path, default=ROOT / "mod-playerbots-companions")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--out", type=Path, required=True, help="prefix for .tsv and .json")
    a = ap.parse_args(argv)
    db = {e["file"]: e for e in json.loads((a.build / "compile_commands.json").read_text())}
    rows = []
    jobs = []
    for rel in overlay_cpps(a.overlay):
        key = f"{a.build_module}/{rel}"
        entry = db.get(key)
        if entry is None:
            rows.append({"file": rel, "rc": None, "seconds": 0, "error_count": 0,
                         "first_errors": ["not in compile_commands.json (not part of this build)"]})
        else:
            jobs.append((entry, rel))
    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        rows += list(ex.map(lambda j: check(j[0], a.build_module, a.module_root, j[1]), jobs))
    rows.sort(key=lambda r: r["file"])
    ok = sum(1 for r in rows if r["rc"] == 0)
    bad = sum(1 for r in rows if r["rc"] not in (0, None))
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.with_suffix(".tsv").write_text(
        "# rc\terrors\tfile\n" + "\n".join(f"{r['rc']}\t{r['error_count']}\t{r['file']}" for r in rows) + "\n")
    a.out.with_suffix(".json").write_text(json.dumps(
        {"module_root": a.module_root, "compiled_ok": ok, "failed": bad, "total": len(rows), "files": rows}, indent=2))
    print(json.dumps({"ok": ok, "failed": bad, "total": len(rows)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
