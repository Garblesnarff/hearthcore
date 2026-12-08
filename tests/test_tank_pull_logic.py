"""Standalone C++17 unit tests for CompanionTankPullLogic.h (#256)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HEADER_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"

CPP_HARNESS = r"""
#include "CompanionTankPullLogic.h"

#include <cassert>
#include <iostream>
#include <string>

using namespace CompanionTankPullLogic;

static bool HasBuff(std::vector<SelfBuffSlot> const& buffs, std::string const& spell)
{
    for (auto const& b : buffs)
        if (std::string(b.castSpell) == spell)
            return true;
    return false;
}

int main()
{
    // 1. All four tank classes have pre-pull self-buffs
    auto druidBuffs = TankPrePullSelfBuffs(CLASS_ID_DRUID);
    assert(HasBuff(druidBuffs, "mark of the wild"));
    assert(HasBuff(druidBuffs, "thorns"));

    auto paladinBuffs = TankPrePullSelfBuffs(CLASS_ID_PALADIN);
    assert(HasBuff(paladinBuffs, "righteous fury"));
    assert(HasBuff(paladinBuffs, "devotion aura"));
    assert(HasBuff(paladinBuffs, "seal of righteousness"));
    assert(HasBuff(paladinBuffs, "blessing of kings"));

    auto warriorBuffs = TankPrePullSelfBuffs(CLASS_ID_WARRIOR);
    assert(HasBuff(warriorBuffs, "commanding shout"));
    assert(HasBuff(warriorBuffs, "battle shout"));

    auto dkBuffs = TankPrePullSelfBuffs(CLASS_ID_DEATH_KNIGHT);
    assert(HasBuff(dkBuffs, "frost presence"));
    assert(HasBuff(dkBuffs, "horn of winter"));
    assert(HasBuff(dkBuffs, "bone shield"));

    // Non-tank class gets empty list
    assert(TankPrePullSelfBuffs(8).empty());

    // 2. Druid ranged pull: in Bear Form prefers FFF -> Moonfire -> FF
    auto druidBear = TankPullOpeners(CLASS_ID_DRUID, 25.0f, 3, true);
    assert(druidBear.size() == 3);
    assert(std::string(druidBear[0].spellName) == "faerie fire (feral)");
    assert(std::string(druidBear[1].spellName) == "moonfire");
    assert(std::string(druidBear[2].spellName) == "faerie fire");

    // Out of Bear Form skips FFF
    auto druidCaster = TankPullOpeners(CLASS_ID_DRUID, 25.0f, 0, false);
    assert(druidCaster.size() == 2);
    assert(std::string(druidCaster[0].spellName) == "moonfire");

    // 3. Warrior: open room prefers Charge; crowded room prefers Throw/Shoot over Charge
    auto warOpen = TankPullOpeners(CLASS_ID_WARRIOR, 20.0f, 0, false);
    assert(!warOpen.empty());
    assert(std::string(warOpen[0].spellName) == "charge");
    assert(warOpen[0].requiresBattleStance);

    auto warCrowded = TankPullOpeners(CLASS_ID_WARRIOR, 20.0f, 3, false);
    assert(warCrowded.size() == 3);
    assert(std::string(warCrowded[0].spellName) == "throw");
    assert(std::string(warCrowded[1].spellName) == "shoot");
    assert(std::string(warCrowded[2].spellName) == "charge");

    // At 28 yd Charge (max 25) is filtered out, leaving Throw/Shoot
    auto war28 = TankPullOpeners(CLASS_ID_WARRIOR, 28.0f, 0, false);
    assert(war28.size() == 2);
    assert(std::string(war28[0].spellName) == "throw");

    // 4. Paladin & DK ranged pull openers
    auto pal25 = TankPullOpeners(CLASS_ID_PALADIN, 25.0f, 2, false);
    assert(pal25.size() == 3);
    assert(std::string(pal25[0].spellName) == "avenger's shield");
    assert(std::string(pal25[1].spellName) == "hand of reckoning");
    assert(std::string(pal25[2].spellName) == "exorcism");

    auto dk18 = TankPullOpeners(CLASS_ID_DEATH_KNIGHT, 18.0f, 2, false);
    assert(dk18.size() == 3);
    assert(std::string(dk18[0].spellName) == "icy touch");
    assert(std::string(dk18[1].spellName) == "death grip");

    auto dk28 = TankPullOpeners(CLASS_ID_DEATH_KNIGHT, 28.0f, 2, false);
    assert(dk28.size() == 2);
    assert(std::string(dk28[0].spellName) == "death grip");

    // 5. Approach-to-ranged-pull check
    assert(ShouldApproachToRangedPull(CLASS_ID_DRUID, 38.0f));
    assert(!ShouldApproachToRangedPull(CLASS_ID_DRUID, 28.0f));
    assert(!ShouldApproachToRangedPull(8, 38.0f));

    // 6. Forward-waypoint bias: nearby threats (<35 yd) unpenalized; backtracking/underwater penalized
    assert(WaypointProgressPenalty(20.0f, 120.0f, 140.0f, -15.0f, 20.0f) == 0.0f);
    float const dockForward = WaypointProgressPenalty(50.0f, 120.0f, 75.0f, 12.0f, 20.0f);
    float const coveSwimBack = WaypointProgressPenalty(45.0f, 120.0f, 145.0f, -16.0f, 20.0f);
    assert(dockForward == 0.0f);
    assert(coveSwimBack > 100.0f);

    // 7. Ranged-pull retry cap: max 2 attempts per target within 15s, then melee fallback; resets on new target or cooldown
    RangedPullAttemptState rstate{};
    assert(CanAttemptRangedPull(rstate, 1001, 1000));
    assert(RecordRangedPullAttempt(rstate, 1001, 1000) == 1);
    assert(CanAttemptRangedPull(rstate, 1001, 3000));
    assert(RecordRangedPullAttempt(rstate, 1001, 3000) == 2);
    assert(!CanAttemptRangedPull(rstate, 1001, 5000));   // capped -> melee fallback
    assert(CanAttemptRangedPull(rstate, 1002, 5000));    // different target allowed
    assert(CanAttemptRangedPull(rstate, 1001, 18000));   // cooldown expired (15s after 3000)
    assert(RecordRangedPullAttempt(rstate, 1001, 18000) == 1);

    // 8. Pre-pull self-buff attempt cooldown (10s)
    assert(CanAttemptPrePullBuff(0, false, 1000));
    assert(!CanAttemptPrePullBuff(1000, true, 5000));
    assert(CanAttemptPrePullBuff(1000, true, 11000));

    std::cout << "ALL TANK PULL LOGIC TESTS PASSED\n";
    return 0;
}
"""


class TankPullLogicTests(unittest.TestCase):
    def test_cpp17_tank_pull_logic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test.cpp"
            exe = Path(tmp) / "test_bin"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            res = subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{HEADER_DIR}", str(src), "-o", str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("ALL TANK PULL LOGIC TESTS PASSED", run.stdout)

    def test_warrior_default_keeps_charge_and_far_pull_skips_los(self) -> None:
        lead = (ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn('AiPlayerbot.Companion.TankPull.WarriorEnhanced", false, false', lead)
        self.assertIn('if (!enhanced)', lead)
        self.assertIn('botAI->CastSpell("battle stance", bot)', lead)
        self.assertIn('botAI->CastSpell("charge", target)', lead)
        self.assertIn("PackOnPath(nullptr, points, pullables, candidate)", lead)


if __name__ == "__main__":
    unittest.main()
