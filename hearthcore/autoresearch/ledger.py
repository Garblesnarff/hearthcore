"""Append-only, hash-chained experiment ledger (JSON lines).

Each line holds: seq, ts, type, prev (hash of the previous line), data, hash. hash = sha256 of the canonical JSON
of the line without the hash field. Editing, deleting, inserting or reordering any line breaks the chain.

Limit (stated, not hidden): a writer who can rewrite the whole file can recompute the whole chain. The defence is
to anchor the head hash somewhere the writer cannot reach (git history, a PR text, a chat message) and compare.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import ENTRY_TYPES, OUTCOMES

GENESIS = "0" * 64


class LedgerError(Exception):
    pass


def canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def line_hash(entry_without_hash: Dict[str, Any]) -> str:
    return hashlib.sha256(canonical(entry_without_hash).encode("ascii")).hexdigest()


class Ledger:
    def __init__(self, path: Path, clock=None):
        self.path = Path(path)
        self._clock = clock or _utc_now

    # ---- read ---------------------------------------------------------------------------------------------------
    def entries(self) -> List[Dict[str, Any]]:
        if not self.path.exists():
            return []
        out = []
        with open(self.path, "r", encoding="utf-8") as fh:
            for n, raw in enumerate(fh):
                if not raw.endswith("\n"):
                    raise LedgerError(f"line {n}: not newline terminated (truncated write?)")
                try:
                    out.append(json.loads(raw))
                except ValueError as exc:
                    raise LedgerError(f"line {n}: bad JSON: {exc}") from exc
        return out

    def head(self) -> str:
        es = self.entries()
        return es[-1]["hash"] if es else GENESIS

    # ---- write --------------------------------------------------------------------------------------------------
    def append(self, etype: str, data: Dict[str, Any]) -> Dict[str, Any]:
        if etype not in ENTRY_TYPES:
            raise LedgerError(f"unknown entry type {etype!r}")
        if etype == "EXPERIMENT" and data.get("outcome") not in OUTCOMES:
            raise LedgerError(f"unknown outcome {data.get('outcome')!r}")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # 'a+' never truncates; the exclusive lock makes read-last-line + append one atomic step across processes.
        with open(self.path, "a+", encoding="utf-8") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                fh.seek(0)
                lines = fh.read().splitlines()
                # verify the existing chain before extending it: a broken ledger is never extended silently
                problems = verify_lines(lines)
                if problems:
                    raise LedgerError("refusing to append to a broken ledger: " + "; ".join(problems[:3]))
                prev = json.loads(lines[-1])["hash"] if lines else GENESIS
                seq = len(lines)
                entry = {"seq": seq, "ts": self._clock(), "type": etype, "prev": prev, "data": data}
                entry["hash"] = line_hash(entry)
                fh.seek(0, os.SEEK_END)
                fh.write(canonical(entry) + "\n")
                fh.flush()
                os.fsync(fh.fileno())
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)
        return entry

    # ---- verify -------------------------------------------------------------------------------------------------
    def verify(self, anchor: Optional[str] = None) -> List[str]:
        if not self.path.exists():
            return ["ledger file missing"]
        text = self.path.read_text(encoding="utf-8")
        problems = verify_lines(text.splitlines(), ends_with_newline=text.endswith("\n") or text == "")
        if anchor is not None and not problems:
            es = self.entries()
            if not any(e["hash"] == anchor for e in es):
                problems.append(f"anchor {anchor[:12]} is not in the chain (history was rewritten or truncated)")
        return problems


def verify_lines(lines: List[str], ends_with_newline: bool = True) -> List[str]:
    problems: List[str] = []
    if not ends_with_newline:
        problems.append("file does not end with a newline")
    prev = GENESIS
    last_ts = ""
    seen_lock = False
    seen_baseline = False
    for i, raw in enumerate(lines):
        try:
            e = json.loads(raw)
        except ValueError as exc:
            problems.append(f"line {i}: bad JSON ({exc})")
            return problems
        if set(e) != {"seq", "ts", "type", "prev", "data", "hash"}:
            problems.append(f"line {i}: unexpected fields {sorted(e)}")
            return problems
        if e["seq"] != i:
            problems.append(f"line {i}: seq is {e['seq']} (line deleted, inserted or reordered)")
        if e["prev"] != prev:
            problems.append(f"line {i}: prev hash does not match the line before it")
        body = {k: v for k, v in e.items() if k != "hash"}
        try:
            h = line_hash(body)
        except (TypeError, ValueError) as exc:
            problems.append(f"line {i}: cannot hash ({exc})")
            return problems
        if e["hash"] != h:
            problems.append(f"line {i}: hash mismatch (content was edited)")
        if canonical(e) != raw:
            problems.append(f"line {i}: not in canonical form")
        if e["type"] not in ENTRY_TYPES:
            problems.append(f"line {i}: unknown type {e['type']!r}")
        if e["ts"] < last_ts:
            problems.append(f"line {i}: timestamp goes backwards")
        last_ts = e["ts"]
        if i == 0 and e["type"] != "LOCK":
            problems.append("line 0 must be a LOCK entry")
        if e["type"] == "LOCK":
            if seen_lock:
                problems.append(f"line {i}: second LOCK entry")
            seen_lock = True
        if e["type"] == "BASELINE":
            seen_baseline = True
        if e["type"] == "EXPERIMENT":
            if not seen_baseline:
                problems.append(f"line {i}: EXPERIMENT before BASELINE")
            if e["data"].get("outcome") not in OUTCOMES:
                problems.append(f"line {i}: bad outcome {e['data'].get('outcome')!r}")
        prev = e["hash"]
    return problems


def is_extension_of(old_text: str, new_text: str) -> bool:
    """True when new_text keeps every old byte and only adds whole lines at the end (append-only check for git diffs)."""
    return new_text.startswith(old_text) and (old_text == "" or old_text.endswith("\n"))


def _utc_now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
