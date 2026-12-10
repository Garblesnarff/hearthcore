"""The integrity layer is wired into the Deadmines analysis, not just a library (Lane C). SYNTHETIC captures."""
import tempfile
import unittest
from pathlib import Path

import crucible_adv_helpers as H

from hearthcore.crucible.deadmines import analyze_capture, load_spec
from hearthcore.crucible.deadmines_fixture import write_capture


class Wired(unittest.TestCase):
    def make(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        d = Path(t.name) / "c"
        write_capture(d, seed=0, variant="completed")
        return d

    def test_control_still_analyses_as_before(self):
        r = analyze_capture(self.make())
        self.assertEqual(r["validity"], "valid")
        self.assertEqual(r["completion_state"], "completed")

    def assertInvalid(self, d, needle):
        r = analyze_capture(d)
        self.assertEqual(r["validity"], "invalid", r["problems"])
        self.assertNotEqual(r["outcome_class"], "success")
        self.assertTrue(any(needle in p for p in r["problems"]), r["problems"])

    def test_bot_rebinding_to_another_group_is_invalid(self):
        d = self.make()

        def fn(ev, ct):
            last = [e for e in ev if e["guid"] == 102 and e["event_type"] == "activity_selected"][-1]
            last["group_id"] = 4242
        H.edit_rows(d, fn)
        self.assertInvalid(d, "rebound to another party")

    def test_server_restart_inside_the_attempt_is_invalid(self):
        d = self.make()

        def fn(ev, ct):
            end = [e for e in ev if e["event_type"] == "run_end"][0]
            end["detail"] = end["detail"].replace("boot=1780000000", "boot=1780000999")
        H.edit_rows(d, fn)
        self.assertInvalid(d, "worldserver restarted")

    def test_a_human_seen_by_the_native_counter_is_an_intervention_even_if_declared_otherwise(self):
        d = self.make()

        def fn(ev, ct):
            for c in ct:
                if c["guid"] == 0 and c["counter_key"] == "_humans_online_max":
                    c["value"] = 1
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotEqual(r["completion_state"] + r["outcome_class"], "completedsuccess")
        self.assertEqual(r["outcome_class"], "aborted", r["problems"])
        self.assertFalse(r["full_autonomous_success"])

    def test_boss_kill_without_any_entry_event_is_invalid(self):
        d = self.make()

        def fn(ev, ct):
            ev[:] = [e for e in ev if e["event_type"] != "dungeon_entered"]
            for i, e in enumerate(sorted(ev, key=lambda r: r["seq"]), 1):
                e["seq"] = i
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotEqual(r["outcome_class"], "success")
        self.assertNotEqual(r["completion_state"], "completed")
        self.assertTrue(any("no earlier dungeon_entered" in p for p in r["problems"]), r["problems"])

    def test_row_count_reaching_the_declared_cap_is_invalid(self):
        d = self.make()
        spec = load_spec()
        self.assertEqual(analyze_capture(d, spec)["validity"], "valid")
        spec["identity_contract"] = {**spec["identity_contract"], "max_rows": 10}
        r = analyze_capture(d, spec)
        self.assertEqual(r["validity"], "invalid")
        self.assertTrue(any("cap of 10" in p for p in r["problems"]), r["problems"])


class ReviewNits(unittest.TestCase):
    ROOT = Path(__file__).resolve().parents[1]

    def test_the_lock_covers_every_file_that_can_change_a_verdict_or_an_integrity_result(self):
        from hearthcore.crucible.verdict import EVALUATOR_FILES
        for f in ("isolation.py", "capture.py", "evidence.py", "dumpfile.py", "compare.py", "integrity.py"):
            self.assertIn(f"hearthcore/crucible/{f}", EVALUATOR_FILES)

    def test_collect_reports_an_export_failure_instead_of_hiding_it(self):
        text = (self.ROOT / "ops" / "crucible" / "run-deadmines.sh").read_text(encoding="utf-8")
        self.assertNotIn("|| true", text)
        self.assertIn("export-telemetry FAILED", text)
        self.assertIn("INCOMPLETE", text)


if __name__ == "__main__":
    unittest.main()
