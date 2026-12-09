#!/usr/bin/env python3
"""Classify, apply and revert the mod-playerbots-companions overlay.

Stdlib only. The overlay is a mirror of files copied over the pinned upstream
module checkout (see ops/sync-monorepo.sh --mirror-cpp). Commands:

  analyze  classify every overlay file as NEW / CHANGED / SAME against the
           pinned module commit (read from git objects, not the working tree)
  apply    copy overlay files into the module checkout and verify hashes
  revert   restore the module checkout to the pinned commit (overlay removed)
  drift    list upstream files the overlay REPLACES that changed upstream
           between the pin and another ref (default origin/master)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def load_pins(path: Path | None = None) -> dict:
    return json.loads((path or Path(__file__).with_name("pins.json")).read_text())


def overlay_files(overlay_dir: Path, copy_root: str) -> list[str]:
    base = overlay_dir / copy_root
    return sorted(str(p.relative_to(overlay_dir)) for p in base.rglob("*") if p.is_file())


def git_show(module: Path, sha: str, rel: str) -> bytes | None:
    r = subprocess.run(["git", "-C", str(module), "show", f"{sha}:{rel}"], capture_output=True)
    return r.stdout if r.returncode == 0 else None


def classify(module: Path, sha: str, overlay_dir: Path, rels: list[str], show=git_show) -> list[dict]:
    rows = []
    for rel in rels:
        mine = (overlay_dir / rel).read_bytes()
        base = show(module, sha, rel)
        if base is None:
            kind = "NEW"
        elif base == mine:
            kind = "SAME"
        else:
            kind = "CHANGED"
        rows.append({"path": rel, "kind": kind, "overlay_sha256": sha256_bytes(mine),
                     "upstream_sha256": sha256_bytes(base) if base is not None else None,
                     "bytes": len(mine)})
    return rows


def summarize(rows: list[dict]) -> dict:
    out = {"NEW": 0, "CHANGED": 0, "SAME": 0}
    for r in rows:
        out[r["kind"]] += 1
    out["total"] = len(rows)
    return out


def module_dirty(module: Path) -> list[str]:
    r = subprocess.run(["git", "-C", str(module), "status", "--porcelain"], capture_output=True, text=True, check=True)
    return [line[3:] for line in r.stdout.splitlines()]


def looks_live(module: Path) -> bool:
    """True when --module looks like the production checkout (the Acer's AzerothCore tree or AC_SRC/MPB_SRC)."""
    here = str(module.resolve()).replace("\\", "/").rstrip("/").lower()
    if "/azerothcore/azerothcore-wotlk" in here or here.startswith("/azerothcore"):
        return True
    live = [os.environ.get(k) for k in ("AC_SRC", "MPB_SRC")]
    live.append(str(Path.home() / "AzerothCore"))
    for p in live:
        if p:
            lp = str(Path(p).resolve()).replace("\\", "/").rstrip("/").lower()
            if here == lp or here.startswith(lp + "/"):
                return True
    return False


def guard(module: Path, rels: list[str], allow_live: bool) -> None:
    """Refuse a live-looking module (unless allowed) and any edit outside the overlay files. Used by apply AND revert."""
    if looks_live(module) and not allow_live:
        raise SystemExit(f"ERROR: --module {module} looks like the live install; refusing. "
                         "Use a scratch checkout, or pass --i-know-this-is-not-production if it really is one.")
    unexpected = [d for d in module_dirty(module) if d not in rels]
    if unexpected:
        raise SystemExit(f"ERROR: module checkout has non-overlay edits: {unexpected[:5]}")


def apply(module: Path, overlay_dir: Path, rels: list[str], allow_live: bool = False) -> list[str]:
    guard(module, rels, allow_live)
    for rel in rels:
        dst = module / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes((overlay_dir / rel).read_bytes())
    bad = [r for r in rels if sha256_bytes((module / r).read_bytes()) != sha256_bytes((overlay_dir / r).read_bytes())]
    if bad:
        raise SystemExit(f"ERROR: hash mismatch after apply: {bad[:5]}")
    return rels


def revert(module: Path, sha: str, rels: list[str], allow_live: bool = False) -> None:
    guard(module, rels, allow_live)
    tracked = [r for r in rels if git_show(module, sha, r) is not None]
    if tracked:
        subprocess.run(["git", "-C", str(module), "checkout", sha, "--", *tracked], check=True)
    for r in rels:
        if r not in tracked and (module / r).exists():
            (module / r).unlink()


def drift(module: Path, sha: str, other: str, changed_paths: list[str]) -> list[str]:
    drifted = []
    for rel in changed_paths:
        a, b = git_show(module, sha, rel), git_show(module, other, rel)
        if a != b:
            drifted.append(rel)
    return drifted


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=["analyze", "apply", "revert", "drift"])
    ap.add_argument("--module", required=True, type=Path, help="module checkout (pinned commit)")
    ap.add_argument("--pins", type=Path)
    ap.add_argument("--overlay", type=Path, default=ROOT / "mod-playerbots-companions")
    ap.add_argument("--other", default="origin/master", help="drift: ref to compare against")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--i-know-this-is-not-production", dest="allow_live", action="store_true",
                    help="apply/revert: allow a --module path that looks like the live install")
    args = ap.parse_args(argv)
    pins = load_pins(args.pins)
    sha = pins["module"]["sha"]
    rels = overlay_files(args.overlay, pins["overlay"]["copy_root"])
    rows = classify(args.module, sha, args.overlay, rels)
    if args.command == "analyze":
        res = {"module_sha": sha, "summary": summarize(rows), "files": rows}
        print(json.dumps(res, indent=2) if args.json else
              "\n".join(f"{r['kind']:8} {r['path']}" for r in rows) + f"\n{summarize(rows)}")
    elif args.command == "apply":
        apply(args.module, args.overlay, rels, args.allow_live)
        print(f"applied {len(rels)} overlay files (hash verified)")
    elif args.command == "revert":
        revert(args.module, sha, rels, args.allow_live)
        print(f"reverted {len(rels)} overlay files to {sha[:8]}")
    elif args.command == "drift":
        changed = [r["path"] for r in rows if r["kind"] == "CHANGED"]
        d = drift(args.module, sha, args.other, changed)
        print(json.dumps({"other": args.other, "replaced_files_changed_upstream": d}, indent=2))
        return 1 if d else 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
