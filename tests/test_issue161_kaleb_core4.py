#!/usr/bin/env python3
"""Tests for Issue #161: Kaleb's dedicated Hunter Core 4 leveling group."""

from __future__ import annotations

import importlib.util
import json
import sys
import unittest
from pathlib import Path

from hearthcore import character_ctl, core, identity

REPO_ROOT = Path(__file__).resolve().parent.parent
PROVISIONER_PY = REPO_ROOT / "ops" / "provision_kaleb_core4.py"
MANIFEST_JSON = REPO_ROOT / "ops" / "kaleb_core4_manifest.json"
DATA_MAPS_PY = REPO_ROOT / "azeroth-watch" / "data_maps.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


class TestKalebCore4Issue161(unittest.TestCase):
    EXPECTED_SLUGS = ("stoneward", "willowbloom", "stormhoof", "snowwhistle")

    def test_four_profiles_exist_with_requested_specs_and_professions(self) -> None:
        all_profs = {s: core.profile(s) for s in core.profiles()}
        expected = {
            "stoneward": ("draenei", "female", "paladin", "Protection", "tank", ["Mining", "Blacksmithing"]),
            "willowbloom": ("night elf", "female", "druid", "Restoration", "healer", ["Herbalism", "Alchemy"]),
            "stormhoof": ("draenei", "male", "shaman", "Elemental", "ranged_dps", ["Jewelcrafting", "Engineering"]),
            "snowwhistle": ("gnome", "male", "mage", "Frost", "ranged_dps", ["Tailoring", "Enchanting"]),
        }
        for slug, (race, gender, cls, spec, role, profs) in expected.items():
            self.assertIn(slug, all_profs, f"Missing profile for {slug}")
            p = all_profs[slug]
            self.assertEqual(p["shift_group"], "core-kaleb")
            self.assertEqual(p["race"], race)
            self.assertEqual(p["gender"], gender)
            self.assertEqual(p["class"], cls)
            self.assertEqual(p["primary_spec"], spec)
            self.assertEqual(p["primary_role"], role)
            self.assertEqual(p["professions"], profs)

    def test_existing_core_groups_unchanged_and_isolated(self) -> None:
        all_profs = {s: core.profile(s) for s in core.profiles()}
        for slug in ("brannoc", "kelda", "aldric", "wren"):
            self.assertEqual(all_profs[slug]["shift_group"], "core-wonky")
        for slug in ("bramblepaw", "tidecaller", "ashwick", "flintlock"):
            self.assertEqual(all_profs[slug]["shift_group"], "core-logan")
        self.assertIn("core-kaleb", identity.PROTECTED_OWNER_GROUPS)
        self.assertTrue(identity.is_protected_owner_group("core-kaleb"))
        self.assertIn("core-kaleb", character_ctl.VALID_SHIFT_GROUPS)

    def test_dashboard_shift_schedule_includes_core_kaleb(self) -> None:
        dm = _load_module("aw_data_maps_test", DATA_MAPS_PY)
        ids = [s["id"] for s in dm.SHIFT_SCHEDULE]
        self.assertIn("core-wonky", ids)
        self.assertIn("core-logan", ids)
        self.assertIn("core-kaleb", ids)

    def test_manifest_validation_and_idempotent_provisioner(self) -> None:
        prov = _load_module("provision_kaleb_core4_test", PROVISIONER_PY)
        manifest = prov.load_manifest(MANIFEST_JSON)
        self.assertEqual(prov.validate_manifest(manifest), [])

        # First dry-run produces schedule + bags + equipment + tools + supplies for all 4
        plan1 = prov.build_idempotent_plan(manifest)
        self.assertGreater(plan1["action_count"], 30)
        self.assertEqual(plan1["shift_group"], "core-kaleb")
        self.assertTrue(plan1["rollback"])

        # Second run with all items & schedule already present is strictly a no-op (idempotent!)
        owned = {}
        for ch in manifest["characters"]:
            entries = {manifest["bags_standard"]["item_entry"]}
            entries.update(eq["item_entry"] for eq in ch["equipment"])
            entries.update(t["item_entry"] for t in ch["tools"])
            entries.update(s["item_entry"] for s in ch["supplies"])
            owned[ch["name"]] = entries
        sched_names = {ch["name"] for ch in manifest["characters"]}
        plan2 = prov.build_idempotent_plan(
            manifest,
            existing_items_by_char=owned,
            existing_schedule_names=sched_names,
        )
        self.assertEqual(plan2["action_count"], 0)

        # CLI refuses --apply without explicit --confirm-live-provision
        self.assertEqual(prov.main(["--apply"]), 3)


if __name__ == "__main__":
    unittest.main()
