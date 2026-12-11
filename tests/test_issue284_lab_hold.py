"""Issue #284: opt-in lab hold for companion shift groups (source-text checks on the native mirror).

The hold must be off by default, must sit on the ungrouped path before the autonomy-drift repair (which would
re-add duties every pass) and before the duty / quest evaluation and the unstuck watchdog, and must leave native
LFG queueing (world thread) alone.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

BOT = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src" / "Bot"
CPP = (BOT / "CompanionBotMgr.cpp").read_text(encoding="utf-8")
HDR = (BOT / "CompanionBotMgr.h").read_text(encoding="utf-8")


class LabHoldTest(unittest.TestCase):
    def test_option_defaults_to_off(self):
        self.assertIn(
            'GetOption<std::string>("AiPlayerbot.Companion.LabHold.ShiftGroups", "", false)', CPP)
        self.assertIn("if (_labHoldGroups.empty())\n        return false;", CPP)

    def test_reloaded_with_live_options(self):
        body = CPP[CPP.index("void CompanionBotMgr::RefreshOwnerLevel(bool forceAll)"):]
        self.assertTrue(body.split("\n", 2)[2].lstrip().startswith("LoadLabHoldConfig();"))

    def test_hold_matches_schedule_shift_group(self):
        m = re.search(r"bool CompanionBotMgr::IsLabHeld\(std::string const& name\) const\n\{(.*?)\n\}", CPP, re.S)
        self.assertIsNotNone(m)
        self.assertIn("std::lock_guard<std::mutex> lock(_stateMutex);", m.group(1))
        self.assertIn("_labHoldGroups.count(Lower(it->second.shiftGroup))", m.group(1))
        self.assertIn("bool IsLabHeld(std::string const& name) const;", HDR)

    def test_hold_runs_before_autonomy_repair_duties_and_watchdog(self):
        hold = CPP.index("if (IsLabHeld(bot->GetName()))")
        self.assertLess(hold, CPP.index("bool const needsAutonomyFix ="))
        self.assertLess(hold, CPP.index("// Progress-aware motionless-companion unstuck watchdog"))
        self.assertLess(hold, CPP.index("CompanionDuty::Evaluate(botAI);"))
        self.assertLess(hold, CPP.index("CompanionQuest::Evaluate(botAI);"))
        block = CPP[hold:CPP.index("bool const needsAutonomyFix =")]
        self.assertIn('"-follow,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest,+stay"', block)
        self.assertIn("return;", block)
        self.assertNotIn("Lfg", block)

    def test_coop_path_strips_stay_when_group_forms(self):
        self.assertIn('bool const hasStay = botAI->HasStrategy("stay", BOT_STATE_NON_COMBAT);', CPP)
        self.assertIn("(hasStay != wantStay)", CPP)
        self.assertIn('"-follow,-stay,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest,+loot"', CPP)
        self.assertIn('"+follow,-stay,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest,+loot"', CPP)


if __name__ == "__main__":
    unittest.main()
