#!/usr/bin/env python3
"""Re-hash MIRROR_STATE.json for the mirror files that changed, and report them.

Only entries that already exist in file_sha256 are updated. New files are rejected (add them to MIRROR_FILES.txt
with verify-mirror.py --write-list first, and record them deliberately). Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MIRROR = ROOT / "mod-playerbots-companions"


def main() -> int:
    state_path = MIRROR / "MIRROR_STATE.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    changed = []
    for rel, old in state["file_sha256"].items():
        p = MIRROR / rel
        if not p.is_file():
            print(f"ERROR: {rel} is in MIRROR_STATE.json but missing from the mirror", file=sys.stderr)
            return 1
        new = hashlib.sha256(p.read_bytes()).hexdigest()
        if new != old:
            state["file_sha256"][rel] = new
            changed.append(rel)
    if changed:
        state_path.write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")
    print("re-hashed: " + (", ".join(changed) if changed else "nothing changed"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
