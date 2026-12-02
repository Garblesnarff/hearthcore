#!/usr/bin/env python3
"""Idempotent, dry-run-by-default starter-kit & schedule provisioner for Kaleb's Core 4 (Issue #161).

By default this script runs in DRY-RUN mode and makes zero live database changes.
Live provisioning requires explicit owner approval (`--apply --confirm-live-provision`).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

MANIFEST_PATH = Path(__file__).resolve().parent / "kaleb_core4_manifest.json"

# Stock WotLK 3.3.5a legal Alliance race/class combinations
LEGAL_ALLIANCE_COMBOS: set[tuple[str, str]] = {
    ("human", "warrior"), ("human", "paladin"), ("human", "rogue"),
    ("human", "priest"), ("human", "mage"), ("human", "warlock"), ("human", "death knight"),
    ("dwarf", "warrior"), ("dwarf", "paladin"), ("dwarf", "hunter"),
    ("dwarf", "rogue"), ("dwarf", "priest"), ("dwarf", "death knight"),
    ("night elf", "warrior"), ("night elf", "hunter"), ("night elf", "rogue"),
    ("night elf", "priest"), ("night elf", "druid"), ("night elf", "death knight"),
    ("gnome", "warrior"), ("gnome", "rogue"), ("gnome", "mage"),
    ("gnome", "warlock"), ("gnome", "death knight"),
    ("draenei", "warrior"), ("draenei", "paladin"), ("draenei", "hunter"),
    ("draenei", "priest"), ("draenei", "shaman"), ("draenei", "mage"), ("draenei", "death knight"),
}


def load_manifest(path: Path = MANIFEST_PATH) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def validate_manifest(manifest: dict[str, Any]) -> list[str]:
    errors: list[str] = []
    if manifest.get("shift_group") != "core-kaleb":
        errors.append("shift_group must be 'core-kaleb'")
    chars = manifest.get("characters") or []
    if len(chars) != 4:
        errors.append(f"Expected 4 characters, found {len(chars)}")
    seen_names: set[str] = set()
    bags = manifest.get("bags_standard") or {}
    if int(bags.get("count") or 0) != 4 or int(bags.get("item_entry") or 0) != 51809:
        errors.append("bags_standard must specify 4x Portable Hole (51809)")
    for ch in chars:
        name = str(ch.get("name") or "")
        if not name or name in seen_names:
            errors.append(f"Duplicate or empty character name: {name!r}")
        seen_names.add(name)
        combo = (str(ch.get("race") or "").lower(), str(ch.get("class") or "").lower())
        if combo not in LEGAL_ALLIANCE_COMBOS:
            errors.append(f"Illegal stock WotLK 3.3.5a combo for {name}: {combo}")
        slots = [int(eq["slot"]) for eq in ch.get("equipment") or []]
        if len(slots) != len(set(slots)):
            errors.append(f"Duplicate equipment slots for {name}: {slots}")
        for eq in ch.get("equipment") or []:
            if int(eq.get("item_entry") or 0) <= 0:
                errors.append(f"Invalid item_entry on {name} slot {eq.get('slot')}")
    return errors


def build_idempotent_plan(
    manifest: dict[str, Any],
    *,
    existing_items_by_char: dict[str, set[int]] | None = None,
    existing_schedule_names: set[str] | None = None,
) -> dict[str, Any]:
    """Compute the exact idempotent actions needed without duplicating already-provisioned gear."""
    existing_items = existing_items_by_char or {}
    existing_sched = existing_schedule_names or set()
    bags_cfg = manifest["bags_standard"]
    sched_cfg = manifest["schedule_policy"]

    actions: list[dict[str, Any]] = []
    for ch in manifest["characters"]:
        name = ch["name"]
        owned = existing_items.get(name, set())

        if name not in existing_sched:
            actions.append({
                "kind": "schedule_upsert",
                "character": name,
                "sql": (
                    "INSERT INTO companion_schedule (name, shift_group, start_hour, end_hour, days_mask, always_online, note) "
                    f"VALUES ('{name}', '{sched_cfg['shift_group']}', {int(sched_cfg['start_hour'])}, "
                    f"{int(sched_cfg['end_hour'])}, {int(sched_cfg['days_mask'])}, {int(sched_cfg['always_online'])}, "
                    f"'{ch['schedule_note']}') "
                    "ON DUPLICATE KEY UPDATE shift_group=VALUES(shift_group), always_online=VALUES(always_online);"
                ),
            })

        if int(bags_cfg["item_entry"]) not in owned:
            actions.append({
                "kind": "grant_bags",
                "character": name,
                "item_entry": int(bags_cfg["item_entry"]),
                "item_name": bags_cfg["item_name"],
                "qty": int(bags_cfg["count"]),
            })

        for eq in ch["equipment"]:
            entry = int(eq["item_entry"])
            if entry not in owned:
                actions.append({
                    "kind": "grant_equipment",
                    "character": name,
                    "slot": int(eq["slot"]),
                    "slot_name": eq["slot_name"],
                    "item_entry": entry,
                    "item_name": eq["item_name"],
                    "enchant_id": int(eq.get("enchant_id") or 0),
                })

        for tool in ch.get("tools") or []:
            entry = int(tool["item_entry"])
            if entry not in owned:
                actions.append({
                    "kind": "grant_tool",
                    "character": name,
                    "item_entry": entry,
                    "item_name": tool["item_name"],
                    "qty": int(tool.get("qty") or 1),
                })

        for sup in ch.get("supplies") or []:
            entry = int(sup["item_entry"])
            if entry not in owned:
                actions.append({
                    "kind": "grant_supply",
                    "character": name,
                    "item_entry": entry,
                    "item_name": sup["item_name"],
                    "qty": int(sup.get("qty") or 1),
                })

    return {
        "shift_group": manifest["shift_group"],
        "action_count": len(actions),
        "actions": actions,
        "rollback": [
            "DELETE FROM companion_schedule WHERE shift_group = 'core-kaleb';",
            "Remove newly created characters (Stoneward, Willowbloom, Stormhoof, Snowwhistle) via GM .character delete if created during provisioning.",
            "No existing core-wonky, core-logan, or Kaleb rows are modified.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Provision Kaleb's Core 4 (dry-run by default)")
    ap.add_argument("--manifest", type=Path, default=MANIFEST_PATH)
    ap.add_argument("--apply", action="store_true", help="Apply live (requires --confirm-live-provision)")
    ap.add_argument("--confirm-live-provision", action="store_true", help="Explicit owner approval gate")
    ap.add_argument("--rollback-plan", action="store_true", help="Print rollback steps and exit")
    args = ap.parse_args(argv)

    manifest = load_manifest(args.manifest)
    errs = validate_manifest(manifest)
    if errs:
        for e in errs:
            print(f"ERROR: {e}", file=sys.stderr)
        return 2

    plan = build_idempotent_plan(manifest)
    if args.rollback_plan:
        print(json.dumps({"rollback": plan["rollback"]}, indent=2))
        return 0

    if args.apply and not args.confirm_live_provision:
        print("Refusing live provisioning without --confirm-live-provision (owner approval required).", file=sys.stderr)
        return 3

    if not args.apply:
        print(json.dumps({"mode": "dry_run", **plan}, indent=2))
        return 0

    print("Live apply mode requires characters to be created in-game / via GM console on the companion account first.")
    print(json.dumps({"mode": "apply_plan", **plan}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
