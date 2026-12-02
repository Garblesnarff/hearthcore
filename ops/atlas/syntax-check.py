#!/usr/bin/env python3
"""-fsyntax-only check of companion .cpp files from THIS checkout against the pinned worldserver build flags.

Why not ops/native-build/compile-tu.py: that helper only accepts files listed in the build's
compile_commands.json, i.e. the copies under the build tree. This script checks the files in this checkout
(which may differ), using the flags of a sibling module translation unit. Quote includes resolve to this
checkout's mod-playerbots-companions/src/Bot first, mirroring how the overlay replaces module files.

Usage: HC_NATIVE_DIR=/home/user/native ops/atlas/syntax-check.py FILE.cpp [FILE.cpp ...]
No object is produced and nothing is linked. Evidence level: native SYNTAX/TYPE CHECK, not a full build.
"""
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path


def main(files):
    native = Path(os.environ.get("HC_NATIVE_DIR", "/home/user/native"))
    db = json.loads((native / "build" / "compile_commands.json").read_text())
    sibling = next((e for e in db if e["file"].endswith("modules/mod-playerbots/src/Bot/CompanionBrain.cpp")), None)
    if sibling is None:
        print("ERROR: no CompanionBrain.cpp entry in compile_commands.json (overlay not applied?)", file=sys.stderr)
        return 2
    rc_all = 0
    for f in files:
        src = str(Path(f).resolve())
        argv = shlex.split(sibling["command"])
        if argv and os.path.basename(argv[0]) == "ccache":
            argv = argv[1:]
        out, skip = [], False
        for a in argv:
            if skip:
                skip = False
                continue
            if a in ("-o", "-MF", "-MT", "-MQ"):
                skip = True
                continue
            if a in ("-MD", "-MMD", "-c"):
                continue
            out.append(a)
        # replace the original source argument
        out = [src if a == sibling["file"] or a.endswith("CompanionBrain.cpp") else a for a in out]
        # prepend this checkout's Bot dir so mirrored headers win, as the overlay would
        t0 = time.time()
        r = subprocess.run(out + ["-fsyntax-only", f"-I{Path(src).parent}"], cwd=sibling["directory"],
                           capture_output=True, text=True)
        print(f"syntax-check {Path(f).name}: rc={r.returncode} {time.time() - t0:.1f}s")
        if r.returncode:
            sys.stdout.write(r.stderr[-4000:])
            rc_all = 1
    return rc_all


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
