"""Offline tests for ops/native-build/verify-mirror.py and the sync-monorepo.sh verification hooks."""
import hashlib
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("verify_mirror", ROOT / "ops/native-build/verify-mirror.py")
vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vm)

SYNC = """#!/usr/bin/env bash
  CPP_FILES=(
    "src/Ai/A.cpp"
    "src/Script/S.cpp"
  )
  for f in "$MPB_SRC"/src/Bot/Companion*.h "$MPB_SRC"/src/Bot/Companion*.cpp; do
    true
  done
"""


class Fixture:
    def __init__(self, tmp: Path, files: dict[str, str]):
        self.mirror = tmp / "mirror"
        for rel, text in files.items():
            p = self.mirror / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.sync = tmp / "sync.sh"
        self.sync.write_text(SYNC)
        self.tmp = tmp

    def run(self, inv=None, allow=(), state=None):
        return vm.verify(self.mirror, self.sync, "src", inv, list(allow), state)


def kinds(rep):
    return {f["kind"] for f in rep["failures"]}


GOOD = {"src/Ai/A.cpp": "a", "src/Script/S.cpp": "s", "src/Bot/CompanionX.h": "x", "src/Bot/CompanionX.cpp": "y"}


class StaticChecks(unittest.TestCase):
    def test_list_detects_deleted_and_added_files(self):
        with tempfile.TemporaryDirectory() as t:
            fx = Fixture(Path(t), GOOD)
            lf = Path(t) / "list.txt"
            vm.write_list(fx.mirror, "src", lf)
            self.assertEqual(vm.verify(fx.mirror, fx.sync, "src", None, [], None, lf)["failures"], [])
            (fx.mirror / "src/Bot/CompanionX.cpp").unlink()  # glob-covered: only the list can notice
            k = kinds(vm.verify(fx.mirror, fx.sync, "src", None, [], None, lf))
            self.assertIn("listed_file_missing_in_mirror", k)
            (fx.mirror / "src/Bot/CompanionX.cpp").write_text("y")
            (fx.mirror / "src/Bot/CompanionY.h").write_text("y")
            self.assertIn("mirror_file_not_in_list", kinds(vm.verify(fx.mirror, fx.sync, "src", None, [], None, lf)))


    def test_clean_mirror_without_inventory_is_never_called_complete(self):
        with tempfile.TemporaryDirectory() as t:
            rep = Fixture(Path(t), GOOD).run()
            self.assertFalse(rep["failures"])
            self.assertEqual(rep["verdict"], "NO_STATIC_FAILURES_COMPLETENESS_UNPROVEN")
            self.assertIn("no_inventory", {w["kind"] for w in rep["warnings"]})

    def test_hand_copied_file_not_in_sync_list_fails(self):
        with tempfile.TemporaryDirectory() as t:
            rep = Fixture(Path(t), {**GOOD, "src/Ai/ReleaseSpiritAction.cpp": "r"}).run()
            self.assertIn("mirror_file_not_in_sync_list", kinds(rep))
            item = next(f for f in rep["failures"] if f["kind"] == "mirror_file_not_in_sync_list")
            self.assertEqual(item["items"], ["src/Ai/ReleaseSpiritAction.cpp"])

    def test_sync_entry_missing_from_mirror_fails(self):
        with tempfile.TemporaryDirectory() as t:
            files = dict(GOOD)
            del files["src/Script/S.cpp"]
            self.assertIn("sync_list_entry_missing_in_mirror", kinds(Fixture(Path(t), files).run()))

    def test_gapfill_marker_in_mirror_fails(self):
        with tempfile.TemporaryDirectory() as t:
            rep = Fixture(Path(t), {**GOOD, "src/Bot/CompanionX.h": "// HEARTHCORE-GAPFILL stub"}).run()
            self.assertIn("gapfill_marker_in_mirror", kinds(rep))

    def test_state_hash_drift_and_missing_fail(self):
        with tempfile.TemporaryDirectory() as t:
            fx = Fixture(Path(t), GOOD)
            state = Path(t) / "state.json"
            h = lambda s: hashlib.sha256(s.encode()).hexdigest()
            state.write_text(json.dumps({"file_sha256": {"src/Ai/A.cpp": h("OLD"), "src/Gone.cpp": h("g")}}))
            k = kinds(fx.run(state=state))
            self.assertIn("mirror_state_hash_drift", k)
            self.assertIn("mirror_state_file_missing", k)


class InventoryChecks(unittest.TestCase):
    def inv(self, module, core=(), pin="a" * 40, hashes=None):
        return {"module": list(module), "module_pin": pin, "core": list(core), "core_pin": "b" * 40, "hashes": hashes or {}}

    def test_complete_inventory_passes_and_is_named_complete(self):
        with tempfile.TemporaryDirectory() as t:
            rep = Fixture(Path(t), GOOD).run(self.inv(GOOD.keys()))
            self.assertEqual(rep["verdict"], "COMPLETE_VS_INVENTORY")

    def test_file_modified_on_acer_but_absent_from_mirror_fails(self):
        with tempfile.TemporaryDirectory() as t:
            rep = Fixture(Path(t), GOOD).run(self.inv([*GOOD, "src/Ai/Base/Actions/ReleaseSpiritAction.h"]))
            self.assertIn("inventory_file_missing_in_mirror", kinds(rep))
            self.assertEqual(rep["verdict"], "FAIL")

    def test_file_outside_src_fails_unless_allowed(self):
        with tempfile.TemporaryDirectory() as t:
            fx = Fixture(Path(t), GOOD)
            inv = self.inv([*GOOD, "conf/playerbots.conf.dist"])
            self.assertIn("inventory_file_outside_mirror_scope", kinds(fx.run(inv)))
            self.assertFalse(fx.run(inv, allow=["conf/*.dist"])["failures"])

    def test_modified_core_fails(self):
        with tempfile.TemporaryDirectory() as t:
            rep = Fixture(Path(t), GOOD).run(self.inv(GOOD.keys(), core=["src/server/game/Spells/Spell.cpp"]))
            self.assertIn("core_modified_not_mirrored", kinds(rep))

    def test_unresolved_pin_makes_inventory_unreliable(self):
        with tempfile.TemporaryDirectory() as t:
            rep = Fixture(Path(t), GOOD).run(self.inv(GOOD.keys(), pin="UNRESOLVED"))
            self.assertIn("inventory_unreliable", kinds(rep))
            self.assertNotEqual(rep["verdict"], "COMPLETE_VS_INVENTORY")

    def test_acer_hash_differs_from_mirror_fails(self):
        with tempfile.TemporaryDirectory() as t:
            hashes = {"src/Ai/A.cpp": hashlib.sha256(b"different").hexdigest()}
            rep = Fixture(Path(t), GOOD).run(self.inv(GOOD.keys(), hashes=hashes))
            self.assertIn("mirror_hash_differs_from_acer", kinds(rep))

    def test_extra_mirror_file_is_only_a_warning(self):
        with tempfile.TemporaryDirectory() as t:
            rep = Fixture(Path(t), GOOD).run(self.inv(["src/Ai/A.cpp"]))
            self.assertFalse(rep["failures"])
            self.assertIn("mirror_file_not_in_inventory", {w["kind"] for w in rep["warnings"]})


class RealRepo(unittest.TestCase):
    RECOVERED_BY_229 = [
        "src/Ai/Base/Actions/FollowActions.cpp",
        "src/Ai/Base/Strategy/CompanionClassStrategy.h",
        "src/Ai/Base/Strategy/CompanionCraftStrategy.h",
        "src/Ai/Base/Strategy/CompanionDutyStrategy.cpp",
        "src/Ai/Base/Strategy/CompanionDutyStrategy.h",
        "src/Ai/Base/Strategy/CompanionGatherStrategy.cpp",
        "src/Ai/Base/Strategy/CompanionGatherStrategy.h",
        "src/Ai/World/Rpg/Strategy/CompanionQuestStrategy.h",
    ]

    def test_current_repo_mirror_and_sync_list_agree_in_both_directions(self):
        mirror, script = ROOT / "mod-playerbots-companions", ROOT / "ops/sync-monorepo.sh"
        rep = vm.verify(mirror, script, "src", None, [], None)
        self.assertEqual(rep["failures"], [], rep["failures"])
        # Independent re-derivation (not through verify()): every mirror file is listed or glob-matched,
        # and every listed file exists. Fails when someone adds a mirror file without the sync list, or the reverse.
        present = vm.mirror_files(mirror, "src")
        fixed, globs = vm.parse_sync_list(script)
        self.assertEqual([r for r in present if not vm.covered(r, fixed, globs)], [])
        self.assertEqual([r for r in fixed if r not in set(present)], [])

    def test_committed_mirror_file_list_matches_tree(self):
        mirror = ROOT / "mod-playerbots-companions"
        lf = mirror / vm.LIST_NAME
        self.assertTrue(lf.is_file(), f"{vm.LIST_NAME} missing: run verify-mirror.py --write-list and commit it")
        self.assertEqual(vm.read_lines(lf), vm.mirror_files(mirror, "src"),
                         "mirror tree and MIRROR_FILES.txt differ: a PR that adds/removes a mirror file must "
                         "regenerate the list (verify-mirror.py --write-list)")

    def test_deleting_a_glob_covered_file_in_a_scratch_copy_fails(self):
        import shutil
        with tempfile.TemporaryDirectory() as t:
            scratch = Path(t) / "mod-playerbots-companions"
            shutil.copytree(ROOT / "mod-playerbots-companions", scratch)
            (scratch / "src/Bot/CompanionMail.cpp").unlink()
            rep = vm.verify(scratch, ROOT / "ops/sync-monorepo.sh", "src", None, [], None, scratch / vm.LIST_NAME)
            self.assertIn("listed_file_missing_in_mirror", {f["kind"] for f in rep["failures"]})
            r = subprocess.run(["python3", str(ROOT / "ops/native-build/verify-mirror.py"), "--mirror", str(scratch)],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("src/Bot/CompanionMail.cpp", r.stdout)

    def test_unlisted_new_file_in_a_scratch_copy_fails(self):
        import shutil
        with tempfile.TemporaryDirectory() as t:
            scratch = Path(t) / "m"
            shutil.copytree(ROOT / "mod-playerbots-companions", scratch)
            (scratch / "src/Bot/CompanionNew.cpp").write_text("x")
            rep = vm.verify(scratch, ROOT / "ops/sync-monorepo.sh", "src", None, [], None, scratch / vm.LIST_NAME)
            self.assertIn("mirror_file_not_in_list", {f["kind"] for f in rep["failures"]})

    def test_files_recovered_by_229_are_in_sync_list(self):
        fixed, _ = vm.parse_sync_list(ROOT / "ops/sync-monorepo.sh")
        self.assertEqual([r for r in self.RECOVERED_BY_229 if r not in fixed], [])

    def test_cli_reports_unproven_completeness_with_exit_zero_and_fails_on_bad_inventory(self):
        cli = [str(ROOT / "ops/native-build/verify-mirror.py")]
        ok = subprocess.run(["python3", *cli, "--json"], capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertEqual(json.loads(ok.stdout)["verdict"], "NO_STATIC_FAILURES_COMPLETENESS_UNPROVEN")
        with tempfile.TemporaryDirectory() as t:
            inv = Path(t) / "inv.txt"
            inv.write_text("src/Ai/Base/Actions/ReleaseSpiritAction.h\n")
            bad = subprocess.run(["python3", *cli, "--inventory", str(inv)], capture_output=True, text=True)
            self.assertEqual(bad.returncode, 1)
            self.assertIn("inventory_file_missing_in_mirror", bad.stdout)

    def test_sync_script_exposes_verify_mode_and_inventory_option(self):
        text = (ROOT / "ops/sync-monorepo.sh").read_text()
        for needle in ("--verify-mirror", "--inventory", "verify-mirror.py", "built-in file list"):
            self.assertIn(needle, text)
        r = subprocess.run(["bash", str(ROOT / "ops/sync-monorepo.sh"), "--verify-mirror"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
