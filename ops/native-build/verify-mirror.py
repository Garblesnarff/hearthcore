#!/usr/bin/env python3
"""Fail-explicit completeness check for the mod-playerbots-companions/ mirror. Stdlib only, offline.

A mirror is trustworthy only if three independent facts agree:
  1. the Acer's own list of files that differ from upstream (INVENTORY, produced by acer-recover.sh),
  2. the files actually present in the repository mirror, and
  3. the file list ops/sync-monorepo.sh would copy.
Any disagreement is reported by name and the run exits 1. Without --recovery/--inventory only checks that need no
Acer data run (3 vs 2, gap-fill markers, MIRROR_STATE.json hashes) and the verdict says so: it can NOT prove
completeness. "Complete" is only ever printed when an inventory was checked.

Exit: 0 = no failures, 1 = failures, 2 = usage error.
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MARK = "HEARTHCORE-GAPFILL"
LIST_NAME = "MIRROR_FILES.txt"
DOC_FILES = {"README.md", "NOTICE.md", "LICENSE", "AUTHORS", "AUTHORS.md", "MIRROR_STATE.json"}


def sha256_file(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def mirror_files(mirror: Path, copy_root: str) -> list[str]:
    base = mirror / copy_root
    return sorted(str(p.relative_to(mirror)) for p in base.rglob("*") if p.is_file())


def parse_sync_list(script: Path, copy_root: str = "src") -> tuple[list[str], list[str]]:
    """Return (fixed_paths, glob_patterns) that `sync-monorepo.sh --mirror-cpp` copies when no --inventory is given."""
    text = script.read_text(encoding="utf-8")
    m = re.search(r"CPP_FILES=\((.*?)\n  \)", text, re.S)
    fixed = re.findall(r'"(' + re.escape(copy_root) + r'/[^"$]+)"', m.group(1)) if m else []
    globs = re.findall(r'"\$MPB_SRC"/(' + re.escape(copy_root) + r"/[^\s\";]*\*[^\s\";]*)", text)
    return sorted(set(fixed)), sorted(set(globs))


def covered(rel: str, fixed: list[str], globs: list[str]) -> bool:
    return rel in fixed or any(fnmatch.fnmatchcase(rel, g) for g in globs)


def read_lines(p: Path) -> list[str]:
    return [x.strip() for x in p.read_text(encoding="utf-8", errors="replace").splitlines() if x.strip()]


def load_inventory(recovery: Path | None, inventory: Path | None) -> dict | None:
    if recovery is not None:
        mod = recovery / "module"
        pin = (mod / "pin.txt").read_text().strip() if (mod / "pin.txt").is_file() else "UNRESOLVED"
        hashes = {}
        hf = recovery / "files" / "module.sha256"
        if hf.is_file():
            for line in read_lines(hf):
                h, _, rel = line.partition("  ")
                hashes[rel] = h
        core_inv = read_lines(recovery / "core" / "INVENTORY.txt") if (recovery / "core" / "INVENTORY.txt").is_file() else []
        core_pin = (recovery / "core" / "pin.txt").read_text().strip() if (recovery / "core" / "pin.txt").is_file() else "UNRESOLVED"
        return {"module": read_lines(mod / "INVENTORY.txt") if (mod / "INVENTORY.txt").is_file() else [],
                "module_pin": pin, "core": core_inv, "core_pin": core_pin, "hashes": hashes}
    if inventory is not None:
        return {"module": read_lines(inventory), "module_pin": "n/a", "core": [], "core_pin": "n/a", "hashes": {}}
    return None


def write_list(mirror: Path, copy_root: str, listfile: Path) -> int:
    files = mirror_files(mirror, copy_root)
    listfile.write_text("\n".join(files) + "\n", encoding="utf-8")
    return len(files)


def verify(mirror: Path, sync_script: Path, copy_root: str, inv: dict | None, allow: list[str],
           state: Path | None, listfile: Path | None = None) -> dict:
    fails: list[dict] = []
    warns: list[dict] = []

    def fail(kind, items, why):
        if items:
            fails.append({"kind": kind, "count": len(items), "items": sorted(items), "why": why})

    def warn(kind, items, why):
        if items:
            warns.append({"kind": kind, "count": len(items), "items": sorted(items), "why": why})

    present = mirror_files(mirror, copy_root)
    prefix = copy_root + "/"
    fixed, globs = parse_sync_list(sync_script, copy_root)

    # 3 vs 2: what the sync script would copy vs what the repo mirror holds
    fail("mirror_file_not_in_sync_list", [r for r in present if not covered(r, fixed, globs)],
         "present in the mirror but ops/sync-monorepo.sh would never refresh it (was copied by hand)")
    fail("sync_list_entry_missing_in_mirror", [r for r in fixed if r not in set(present)],
         "sync script lists it but the mirror does not contain it")

    # committed file list: protects glob-covered files from silent deletion and flags files added without review
    if listfile is not None:
        if listfile.is_file():
            listed = set(read_lines(listfile))
            fail("listed_file_missing_in_mirror", [r for r in listed if r not in set(present)],
                 f"listed in {listfile.name} but absent from the mirror (deleted?)")
            fail("mirror_file_not_in_list", [r for r in present if r not in listed],
                 f"present in the mirror but not in {listfile.name}: regenerate with verify-mirror.py --write-list")
        else:
            warn("mirror_list_absent", [listfile.name], "no committed file list: deletion of glob-covered files is not detected")

    # gap-fill markers must never enter the mirror
    marked = [r for r in present if MARK in (mirror / r).read_text(encoding="utf-8", errors="replace")]
    fail("gapfill_marker_in_mirror", marked, f"{MARK} stand-in text found: reconstructed code must never be mirrored")

    # MIRROR_STATE.json hash drift
    if state is not None and state.is_file():
        recorded = json.loads(state.read_text()).get("file_sha256", {})
        drift = [rel for rel, h in recorded.items()
                 if (mirror / rel).is_file() and sha256_file(mirror / rel) != h]
        gone = [rel for rel in recorded if not (mirror / rel).is_file()]
        fail("mirror_state_hash_drift", drift, "file differs from the hash recorded at the last sync")
        fail("mirror_state_file_missing", gone, "recorded at last sync but absent now")
        unrecorded = [r for r in present if r not in recorded and r.startswith(prefix)]
        warn("mirror_file_not_in_state", unrecorded, "added after the last recorded sync")
    else:
        warn("mirror_state_absent", ["MIRROR_STATE.json"], "no sync state: hash drift against the last sync cannot be checked")

    # 1 vs 2: the Acer inventory
    verdict_complete = False
    if inv is not None:
        if inv["module_pin"] == "UNRESOLVED":
            fail("inventory_unreliable", ["module pin UNRESOLVED"], "acer-recover could not resolve an upstream pin; pass --module-pin")
        inv_src = [r for r in inv["module"] if r.startswith(prefix)]
        inv_other = [r for r in inv["module"] if not r.startswith(prefix)
                     and not any(fnmatch.fnmatchcase(r, a) for a in allow)]
        have = set(present)
        fail("inventory_file_missing_in_mirror", [r for r in inv_src if r not in have],
             "modified on the Acer vs upstream pin but absent from the repository mirror")
        fail("inventory_file_outside_mirror_scope", inv_other,
             f"modified on the Acer but outside {copy_root}/: the mirror cannot hold it (allowlist with --allow if intended)")
        fail("core_modified_not_mirrored", [r for r in inv["core"] if not any(fnmatch.fnmatchcase(r, a) for a in allow)],
             "AzerothCore core files differ from upstream on the Acer; the mirror covers only the module")
        if inv["core_pin"] == "UNRESOLVED":
            warn("core_pin_unresolved", ["core pin UNRESOLVED"], "core modifications could not be enumerated")
        fail("mirror_hash_differs_from_acer",
             [r for r in inv_src if r in have and r in inv["hashes"] and sha256_file(mirror / r) != inv["hashes"][r]],
             "mirror copy differs from the Acer working-tree file (drifted or stale)")
        warn("mirror_file_not_in_inventory", [r for r in present if r not in set(inv["module"])],
             "mirrored file is not different from upstream on the Acer (stale, or inventory pin differs)")
        verdict_complete = not fails
    else:
        warn("no_inventory", ["(none)"], "completeness against the installed server was NOT checked; supply --recovery DIR")

    return {"schema": "hearthcore.mirror-verify/1", "mirror_files": len(present), "sync_fixed": len(fixed),
            "sync_globs": globs, "inventory_checked": inv is not None,
            "verdict": ("COMPLETE_VS_INVENTORY" if verdict_complete else
                        "FAIL" if fails else "NO_STATIC_FAILURES_COMPLETENESS_UNPROVEN"),
            "failures": fails, "warnings": warns}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mirror", type=Path, default=ROOT / "mod-playerbots-companions")
    ap.add_argument("--sync-script", type=Path, default=ROOT / "ops" / "sync-monorepo.sh")
    ap.add_argument("--copy-root", default="src")
    ap.add_argument("--recovery", type=Path, help="directory produced by acer-recover.sh")
    ap.add_argument("--inventory", type=Path, help="plain list of module-relative paths (one per line)")
    ap.add_argument("--allow", action="append", default=[], help="fnmatch pattern for inventory files knowingly not mirrored")
    ap.add_argument("--state", type=Path, help="MIRROR_STATE.json (default: <mirror>/MIRROR_STATE.json)")
    ap.add_argument("--list", type=Path, help=f"committed file list (default: <mirror>/{LIST_NAME})")
    ap.add_argument("--write-list", action="store_true", help=f"regenerate {LIST_NAME} from the mirror tree and exit")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    if not a.mirror.is_dir() or not a.sync_script.is_file():
        print("ERROR: mirror dir or sync script not found", file=sys.stderr)
        return 2
    listfile = a.list or a.mirror / LIST_NAME
    if a.write_list:
        print(f"wrote {listfile} ({write_list(a.mirror, a.copy_root, listfile)} files)")
        return 0
    inv = load_inventory(a.recovery, a.inventory)
    rep = verify(a.mirror, a.sync_script, a.copy_root, inv, a.allow, a.state or a.mirror / "MIRROR_STATE.json", listfile)
    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        print(f"mirror files: {rep['mirror_files']}  sync-list entries: {rep['sync_fixed']}  verdict: {rep['verdict']}")
        for f in rep["failures"]:
            print(f"FAIL {f['kind']} ({f['count']}): {f['why']}")
            for i in f["items"][:25]:
                print(f"    {i}")
        for w in rep["warnings"]:
            print(f"warn {w['kind']} ({w['count']}): {w['why']}")
    return 1 if rep["failures"] else 0


if __name__ == "__main__":
    sys.exit(main())
