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
            for i, e in enumerate(sorted(ev, key=lambda r: r["seq"])):
                e["boot_id"] = "boot-1" if i < len(ev) // 2 else "boot-2"
        H.edit_rows(d, fn)
        self.assertInvalid(d, "worldserver restarted")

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


if __name__ == "__main__":
    unittest.main()
