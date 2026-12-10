#!/usr/bin/env python3
"""Read-only source inventory of ONE git checkout for acer-recover.sh. Stdlib only.

Why Python: git path lists must be NUL-delimited (`-z`) so spaces, non-ASCII and odd names survive; every git
failure must be recorded and fail the run instead of being written into the inventory as text; and symlinks must be
recorded, never followed.

    acer_inventory.py --label module --dir DIR --pin SHA|UNRESOLVED --out DIR --files DIR [--max-copy-kib N]

Writes into --out:  INVENTORY.txt (files to mirror: changed vs pin, untracked, hidden-by-flags, ignored sources),
INVENTORY-DELETED.txt (deleted or renamed-away vs pin), hidden-flags.txt, ignored.txt, symlinks.tsv, SKIPPED.tsv,
inventory.json (counts, errors, warnings). Copies source files into --files/<label>/ with a sha256 list.
Exit 0 always when it could run; callers must read inventory.json["errors"] (non-empty = capture incomplete).
Never modifies the inspected checkout (GIT_OPTIONAL_LOCKS=0, only read-only git subcommands).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import acer_redact  # noqa: E402

SRC_EXT = {".cpp", ".h", ".hpp", ".cc", ".c", ".cxx", ".hh", ".inc", ".ipp", ".tpp", ".in", ".cmake", ".sql",
           ".dist", ".conf", ".md", ".sh", ".py", ".json", ".yml", ".yaml", ".txt", ".patch", ".diff", ".lua", ".toml", ".ini"}
SRC_NAMES = {"CMakeLists.txt", "Dockerfile", "Makefile"}
CONFIG_EXT = {".dist", ".conf", ".yml", ".yaml", ".json", ".ini", ".toml"}
SECRET_NAME_PARTS = ("secret", "credential", "password", ".pem", ".key", "id_rsa", "id_ed25519")
ENV = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "LC_ALL": "C"}


class Git:
    def __init__(self, d: str):
        self.d, self.errors = d, []

    def run(self, *args: str, ok=(0,)) -> bytes | None:
        p = subprocess.run(["git", "-c", "core.quotePath=false", "-C", self.d, *args], capture_output=True, env=ENV)
        if p.returncode not in ok:
            self.errors.append(f"git {' '.join(args)} -> rc={p.returncode}: {p.stderr.decode('utf-8', 'replace').strip()[:300]}")
            return None
        return p.stdout


def nul_list(b: bytes | None) -> list[str]:
    return [x.decode("utf-8", "surrogateescape") for x in (b or b"").split(b"\0") if x]


def safe_rel(rel: str) -> bool:
    parts = rel.split("/")
    return bool(rel) and not rel.startswith("/") and ".." not in parts and "\n" not in rel and "\0" not in rel and "" not in parts


def copy_eligible(rel: str) -> bool:
    p = Path(rel)
    return rel.startswith("src/") or p.suffix.lower() in SRC_EXT or p.name in SRC_NAMES or p.name.startswith("Dockerfile")


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True)
    ap.add_argument("--dir", required=True)
    ap.add_argument("--pin", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--files", required=True)
    ap.add_argument("--max-copy-kib", type=int, default=2048)
    ap.add_argument("--max-ignored", type=int, default=2000)
    a = ap.parse_args()
    root, out, files = Path(a.dir), Path(a.out), Path(a.files)
    out.mkdir(parents=True, exist_ok=True)
    (files / a.label).mkdir(parents=True, exist_ok=True)
    g = Git(a.dir)
    warns: list[str] = []
    pin_ok = a.pin != "UNRESOLVED"

    changed: set[str] = set()
    deleted: set[str] = set()
    if pin_ok:
        # --no-renames: a rename becomes D(old)+A(new), so the old name is never silently lost
        raw = g.run("diff", "--name-status", "-z", "--no-renames", a.pin)
        toks = nul_list(raw)
        i = 0
        while i + 1 < len(toks):
            status, path = toks[i], toks[i + 1]
            i += 2
            (deleted if status.startswith("D") else changed).add(path)
    untracked = set(nul_list(g.run("ls-files", "-o", "--exclude-standard", "-z")))
    ignored = nul_list(g.run("ls-files", "-o", "-i", "--exclude-standard", "-z"))
    # files hidden from git's own change detection: assume-unchanged (lowercase tag) and skip-worktree (S)
    hidden: list[str] = []
    for ent in (g.run("ls-files", "-v", "-z") or b"").split(b"\0"):
        if len(ent) > 2:
            tag, path = chr(ent[0]), ent[2:].decode("utf-8", "surrogateescape")
            if tag.islower() or tag == "S":
                hidden.append(f"{tag}\t{path}")
                p = root / path
                if p.is_symlink() or not p.exists():
                    deleted.add(path) if not p.is_symlink() else changed.add(path)
                    continue
                blob = g.run("rev-parse", "-q", "--verify", f"{a.pin}:{path}", ok=(0, 1)) if pin_ok else None
                have = subprocess.run(["git", "-C", a.dir, "hash-object", "--", path], capture_output=True, env=ENV).stdout.decode().strip()
                if not blob or blob.decode().strip() != have:
                    changed.add(path)
    ignored_src = [r for r in ignored if r.startswith("src/") and Path(r).suffix.lower() in SRC_EXT]
    inventory = (changed | untracked | set(ignored_src)) - deleted
    # deletions in the worktree that are not yet committed also count
    for r in nul_list(g.run("ls-files", "-d", "-z")):
        deleted.add(r)
        inventory.discard(r)

    bad = sorted(r for r in inventory if not safe_rel(r))
    inventory -= set(bad)
    deleted_clean = sorted(r for r in deleted if safe_rel(r))
    skipped: list[tuple[str, str]] = [(r, "unsafe-path") for r in bad]
    symlinks: list[str] = []
    copied: list[tuple[str, str]] = []
    for rel in sorted(inventory):
        src = root / rel
        if src.is_symlink():
            tgt = os.readlink(src)
            outside = not Path(os.path.realpath(src)).is_relative_to(os.path.realpath(root))
            symlinks.append(f"{rel}\t{tgt}\t{'OUTSIDE-TREE' if outside else 'inside'}")
            skipped.append((rel, "symlink-not-followed"))
            continue
        if not src.exists():
            skipped.append((rel, "missing-on-disk"))
            continue
        if not src.is_file():
            skipped.append((rel, "not-a-regular-file(dir/nested-repo)"))
            continue
        low = rel.lower()
        if any(s in low for s in SECRET_NAME_PARTS) or Path(rel).name.startswith(".env") or low.endswith(".env"):
            skipped.append((rel, "secret-looking-name"))
            continue
        if not copy_eligible(rel):
            skipped.append((rel, "extension-not-copied"))
            continue
        try:
            size = src.stat().st_size
            head = src.read_bytes()[:8192] if size <= a.max_copy_kib * 1024 else b""
        except OSError as e:
            skipped.append((rel, f"unreadable:{e.strerror}"))
            continue
        if size > a.max_copy_kib * 1024:
            skipped.append((rel, f"too-large>{a.max_copy_kib}KiB"))
            continue
        if b"\0" in head:
            skipped.append((rel, "binary"))
            continue
        dst = files / a.label / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if Path(rel).suffix.lower() in CONFIG_EXT:
            dst.write_text(acer_redact.redact_text(src.read_text(encoding="utf-8", errors="replace")), encoding="utf-8")
        else:
            shutil.copyfile(src, dst)
        copied.append((sha256_file(src), rel))

    # repository state that makes any git-based inventory unreliable: say so instead of staying silent
    if (g.run("rev-parse", "--is-shallow-repository") or b"").strip() == b"true":
        warns.append("shallow-clone: merge-base and diff vs pin may be wrong")
    if (g.run("config", "--get", "core.sparseCheckout", ok=(0, 1)) or b"").strip() == b"true":
        warns.append("sparse-checkout enabled: files outside the sparse set are not inspected")
    sub = (g.run("submodule", "status", ok=(0, 128)) or b"").decode("utf-8", "replace").splitlines()
    if any(s[:1] in "+-U" for s in sub if s):
        warns.append("submodule not at the recorded commit or uninitialised: its files are NOT inventoried")
    if hidden:
        warns.append(f"{len(hidden)} file(s) carry assume-unchanged/skip-worktree flags (see hidden-flags.txt)")
    if not pin_ok:
        g.errors.append("pin UNRESOLVED: modified-vs-upstream inventory cannot be computed")

    def w(name: str, lines: list[str]):
        (out / name).write_text("".join(f"{x}\n" for x in lines), encoding="utf-8", errors="surrogateescape")

    w("INVENTORY.txt", sorted(inventory))
    w("INVENTORY-DELETED.txt", deleted_clean)
    w("hidden-flags.txt", hidden)
    w("ignored.txt", ignored[: a.max_ignored] + ([f"... {len(ignored) - a.max_ignored} more"] if len(ignored) > a.max_ignored else []))
    w("symlinks.tsv", symlinks)
    w("SKIPPED.tsv", [f"{r}\t{why}" for r, why in skipped])
    w("sha256.txt", [f"{h}  {r}" for h, r in copied])
    (files / f"{a.label}.sha256").write_text("".join(f"{h}  {r}\n" for h, r in copied), encoding="utf-8")
    (out / "inventory.json").write_text(json.dumps({
        "label": a.label, "pin": a.pin, "inventory": len(inventory), "deleted": len(deleted_clean), "copied": len(copied),
        "skipped": len(skipped), "symlinks": len(symlinks), "hidden_flags": len(hidden), "ignored": len(ignored),
        "errors": g.errors, "warnings": warns}, indent=2, sort_keys=True), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
