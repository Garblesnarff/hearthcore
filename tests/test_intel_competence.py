import json, os, sys, unittest
from pathlib import Path

from hearthcore.intel import competence

ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "experiments" / "competence"


class CompetenceTests(unittest.TestCase):
    def test_ten_unique_native_only(self):
        sc = competence.build_all()
        self.assertEqual(len(sc), 10)
        self.assertEqual(len({s["scenario_id"] for s in sc}), 10)
        for s in sc:
            self.assertEqual(s["requires"]["environments"], ["native"])
            self.assertNotIn("synthetic", s)
            self.assertFalse(s["safety"]["live_characters"])
            self.assertEqual(s["safety"]["network"], "none")

    def test_checked_in_files_match_generator(self):
        for s in competence.build_all():
            p = DIR / f"{s['scenario_id']}.json"
            self.assertTrue(p.exists(), p)
            self.assertEqual(json.loads(p.read_text()), s)

    def test_crucible_validation_if_available(self):
        cand = [os.environ.get("CRUCIBLE_PATH", ""), str(ROOT)]
        try:
            from hearthcore.crucible.spec import validate_scenario
        except ImportError:
            self.skipTest("hearthcore.crucible not on this branch")
        for s in competence.build_all():
            self.assertEqual(validate_scenario(s), [], s["scenario_id"])


if __name__ == "__main__":
    unittest.main()
