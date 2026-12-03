"""Tests for hearthcore.intel catalog tools. Fixtures are synthetic text written for these tests."""
import json
import tempfile
import unittest
from pathlib import Path

from hearthcore.intel import encounter_catalog as ec
from hearthcore.intel import strategy_catalog as sc

STRATEGY_CPP = '''
std::vector<NextAction> FooStrategy::getDefaultActions()
{
    return {
        NextAction("alpha", ACTION_DEFAULT + 0.3f),
        NextAction("melee", ACTION_DEFAULT)
    };
}

void FooStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    triggers.push_back(
        new TriggerNode(
            "low health",
            {
                NextAction("shield wall", ACTION_MEDIUM_HEAL),
                NextAction("last stand", ACTION_EMERGENCY + 3)
            }
        )
    );
    triggers.push_back(new TriggerNode("odd", { NextAction("x", 28.0f) }));
    triggers.push_back(new TriggerNode("weird", { NextAction("y", SOME_UNKNOWN + 1) }));
    triggers.push_back(new TriggerNode("empty", {}));
}
'''

PBAI_CPP = '''
    switch (mapId)
    {
        case 574:
            strategyName = "wotlk-uk";  // Utgarde Keep
            break;
        case 409:
            strategyName = "moltencore";  // Molten Core
            break;
        case 999:
            strategyName = "ghost";  // No Directory
            break;
    }
'''


class StrategyCatalogTests(unittest.TestCase):
    def test_eval_priority(self):
        self.assertEqual(sc.eval_priority("ACTION_HIGH + 7"), 27.0)
        self.assertEqual(sc.eval_priority("28.0f"), 28.0)
        self.assertEqual(sc.eval_priority("ACTION_DEFAULT + 0.3f"), 5.3)
        self.assertIsNone(sc.eval_priority("SOME_UNKNOWN + 1"))
        self.assertIsNone(sc.eval_priority(None))

    def test_extract_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "FooStrategy.cpp"
            p.write_text(STRATEGY_CPP)
            res = sc.extract_file(p)
        self.assertEqual([d["action"] for d in res["default_actions"]], ["alpha", "melee"])
        self.assertEqual(res["default_actions"][0]["priority"], 5.3)
        trig = {t["trigger"]: t for t in res["triggers"]}
        self.assertEqual([a["priority"] for a in trig["low health"]["actions"]], [20.0, 93.0])
        self.assertEqual(trig["odd"]["actions"][0]["priority"], 28.0)
        self.assertIsNone(trig["weird"]["actions"][0]["priority"])
        self.assertEqual(trig["empty"]["actions"], [])
        self.assertEqual(len(res["unparsed_lines"]), 1)

    def test_missing_file_reported(self):
        with tempfile.TemporaryDirectory() as t:
            res = sc.extract_tree(Path(t), ["nope.cpp"])
        self.assertTrue(res["files"]["nope.cpp"]["missing"])


class EncounterCatalogTests(unittest.TestCase):
    def test_tag_primitives(self):
        tags = ec.tag_primitives(["BossMoveAwayFromFireAction", "BossInterruptCastAction", "BossSpreadRangedAction",
                                  "BossTankTauntAction", "PlainAction"])
        self.assertIn("BossMoveAwayFromFireAction", tags["avoid_area"])
        self.assertIn("BossInterruptCastAction", tags["interrupt_cast"])
        self.assertIn("BossSpreadRangedAction", tags["spread"])
        self.assertIn("BossTankTauntAction", tags["threat_transition"])
        self.assertFalse(any("PlainAction" in v for v in tags.values()))

    def test_build_catalog_joins_map_and_directory(self):
        with tempfile.TemporaryDirectory() as t:
            src = Path(t)
            (src / "Bot").mkdir()
            (src / "Bot" / "PlayerbotAI.cpp").write_text(PBAI_CPP)
            d = src / "Ai" / "Dungeon" / "UK"
            (d / "Action").mkdir(parents=True)
            (d / "UKStrategy.h").write_text('class UKStrategy : public Strategy { std::string const getName() override { return "wotlk-uk"; } };')
            (d / "Action" / "UKActions.h").write_text("class UKAvoidFlameAction : public Action {};\nclass UKTrigger : public Trigger {};")

            class Spec:
                def __init__(self, i, n, m, s):
                    self.dungeon_id, self.name, self.map_id, self.difficulty = i, n, m, 0
                    self.supported, self.recommended_min, self.recommended_max, self.raid_stage_min = s, 1, 2, 0

            cat = ec.build_catalog(src, [Spec("uk", "Utgarde Keep", 574, True), Spec("dm", "The Deadmines", 36, True),
                                         Spec("mc", "Molten Core", 409, False)], "testrev")
        rows = {r["map_id"]: r for r in cat["upstream_instance_strategies"]}
        self.assertEqual(rows[574]["actions"], 1)  # recursive scan found Action/UKActions.h
        self.assertEqual(rows[574]["triggers"], 1)
        self.assertIn("avoid_area", rows[574]["primitives_heuristic"])
        self.assertEqual(rows[999]["kind"], "unknown")
        self.assertEqual(cat["hearthcore_supported_with_upstream_strategy"], ["Utgarde Keep"])
        self.assertEqual(cat["hearthcore_supported_without_upstream_strategy"], ["The Deadmines"])
        self.assertEqual(cat["upstream_rev"], "testrev")

    def test_checked_in_catalog_snapshot_is_consistent(self):
        path = Path(__file__).resolve().parents[1] / "docs" / "intel" / "data" / "encounter_catalog.json"
        data = json.loads(path.read_text())
        self.assertEqual(data["intel_catalog_version"], 1)
        self.assertTrue(data["upstream_rev"].startswith("86d1a19"))
        self.assertIn("The Deadmines", data["hearthcore_supported_without_upstream_strategy"])
        self.assertTrue(all(r["map_id"] > 0 for r in data["upstream_instance_strategies"]))


if __name__ == "__main__":
    unittest.main()
