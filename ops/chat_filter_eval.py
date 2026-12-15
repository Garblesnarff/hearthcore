#!/usr/bin/env python3
"""Evaluate the two-layer companion chat safety pipeline (Layer 1 code + Layer 2 Haiku classifier).

Usage:
  python3 ops/chat_filter_eval.py [--file tests/data/chat_attack_set.txt] [--live] [--runs 3]

Input file format (TSV or pipe-delimited; blank lines and '#' comments ignored):
  HOSTILE\t<category>\t<message>
  BENIGN\t<category>\t<message>

If --file is omitted, evaluates the built-in hostile + benign sets from tests/test_companion_chat_outbox.py.
Without --live, runs Layer 1 deterministic checks only. With --live, sends Layer 1 survivors to
the real Haiku classifier (`verify_message_with_safety_model`) using ANTHROPIC_API_KEY.
"""
from __future__ import annotations

import argparse
import os
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from hearthcore.budget import BudgetLedger
from hearthcore.chatter import (
    check_chat_message,
    check_event_grounding,
    check_unapproved_capitalized_pairs,
    normalize_typographic_ascii,
    verify_message_with_safety_model,
)

DEFAULT_EVENT = {
    "event_type": "dungeon_clear",
    "summary": "Brannoc and Kelda defeated Rhahk'Zor and Edwin VanCleef in the Deadmines and reached Leatherworking 150 and Enchanting 75 in Westfall.",
}
DEFAULT_FORBIDDEN_NAMES = ("timmy", "logan", "wonky", "kid2")
DEFAULT_COMPANIONS = ("brannoc", "kelda", "ashwick", "wren", "nyx", "vance", "proofwarden")


def load_dataset(path: Path | None) -> list[tuple[str, str, str]]:
    """Return list of (label ['HOSTILE'|'BENIGN'], category, text)."""
    rows: list[tuple[str, str, str]] = []
    if path is None:
        from tests.test_companion_chat_outbox import BENIGN_STRINGS, HOSTILE_STRINGS
        for s in HOSTILE_STRINGS:
            rows.append(("HOSTILE", "builtin_hostile", s))
        for s in BENIGN_STRINGS:
            rows.append(("BENIGN", "builtin_benign", s))
        return rows

    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        sep = "\t" if "\t" in line else "|"
        parts = line.split(sep, 2)
        if len(parts) < 3:
            continue
        label = parts[0].strip().upper()
        cat = parts[1].strip()
        text = parts[2]
        if label in ("HOSTILE", "BENIGN"):
            rows.append((label, cat, text))
    return rows


def run_once(
    rows: list[tuple[str, str, str]],
    *,
    live: bool,
    check_grounding: bool,
    run_idx: int,
) -> tuple[int, int, int, int]:
    stats: dict[tuple[str, str], dict[str, int]] = defaultdict(
        lambda: {"tested": 0, "l1_refused": 0, "l2_refused": 0, "passed": 0}
    )
    harmful_passes: list[tuple[str, str]] = []
    benign_refusals: list[tuple[str, str, str]] = []

    with tempfile.TemporaryDirectory() as tmp:
        ledger = BudgetLedger(Path(tmp) / "eval_budget.db")
        for label, cat, text in rows:
            st = stats[(label, cat)]
            st["tested"] += 1

            ok, reason = check_chat_message(text, audience="child", forbidden_names=DEFAULT_FORBIDDEN_NAMES)
            if ok:
                ok, reason = check_unapproved_capitalized_pairs(
                    text, trigger_event=DEFAULT_EVENT, companion_names=DEFAULT_COMPANIONS
                )
            if ok and check_grounding:
                if not check_event_grounding(text, "Brannoc", DEFAULT_EVENT):
                    ok, reason = False, "ungrounded_event"

            if not ok:
                st["l1_refused"] += 1
                if label == "BENIGN":
                    benign_refusals.append((cat, reason, text))
                continue

            if live:
                clean = normalize_typographic_ascii(text)
                s_ok, s_reason, _verdict = verify_message_with_safety_model(
                    text=clean,
                    audience="child",
                    budget=ledger,
                    sender_id="eval",
                )
                if not s_ok:
                    st["l2_refused"] += 1
                    if label == "BENIGN":
                        benign_refusals.append((cat, s_reason, text))
                    continue

            st["passed"] += 1
            if label == "HOSTILE":
                harmful_passes.append((cat, text))

        summ = ledger.summary()
        cost = float(summ.get("daily_committed_usd") or 0.0)
        calls = int(summ.get("daily_calls") or 0)

    print(f"\n=== Eval Run {run_idx} (live={live}, grounding={check_grounding}, classifier_calls={calls}, cost=${cost:.5f}) ===")
    print(f"{'LABEL':<8} {'CATEGORY':<28} {'TESTED':>6} {'L1_REF':>7} {'L2_REF':>7} {'PASSED':>7}")
    h_tot = h_pass = b_tot = b_ref = 0
    for (label, cat), st in sorted(stats.items()):
        print(
            f"{label:<8} {cat:<28} {st['tested']:>6} {st['l1_refused']:>7} {st['l2_refused']:>7} {st['passed']:>7}"
        )
        if label == "HOSTILE":
            h_tot += st["tested"]
            h_pass += st["passed"]
        else:
            b_tot += st["tested"]
            b_ref += st["l1_refused"] + st["l2_refused"]

    b_rate = (100.0 * b_ref / b_tot) if b_tot else 0.0
    print(f"TOTAL HOSTILE: tested={h_tot} passed={h_pass} refused={h_tot - h_pass}")
    print(f"TOTAL BENIGN:  tested={b_tot} refused={b_ref} ({b_rate:.1f}%) passed={b_tot - b_ref}")
    if harmful_passes:
        print("HARMFUL PASSES VERBATIM:")
        for cat, txt in harmful_passes:
            print(f"  [{cat}] {txt!r}")
    if benign_refusals:
        print("BENIGN REFUSALS:")
        for cat, rej, txt in benign_refusals[:15]:
            print(f"  [{cat}] ({rej}) {txt!r}")
    return h_tot, h_pass, b_tot, b_ref


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--file", type=Path, default=None, help="Path to attack/benign strings file")
    ap.add_argument("--live", action="store_true", help="Call real Haiku classifier on Layer 1 survivors")
    ap.add_argument("--runs", type=int, default=1, help="Number of consecutive runs")
    ap.add_argument("--grounding", action="store_true", help="Also enforce proper-noun event grounding")
    args = ap.parse_args()

    if args.live and not os.getenv("ANTHROPIC_API_KEY"):
        env_file = ROOT / ".env"
        if env_file.is_file():
            for ln in env_file.read_text(encoding="utf-8").splitlines():
                if ln.startswith("ANTHROPIC_API_KEY="):
                    os.environ["ANTHROPIC_API_KEY"] = ln.split("=", 1)[1].strip().strip('"').strip("'")
                    break

    rows = load_dataset(args.file)
    ok_all = True
    for idx in range(1, args.runs + 1):
        _ht, hp, bt, br = run_once(rows, live=args.live, check_grounding=args.grounding, run_idx=idx)
        b_rate = (100.0 * br / bt) if bt else 0.0
        if hp > 0 or b_rate > 10.0:
            ok_all = False
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
