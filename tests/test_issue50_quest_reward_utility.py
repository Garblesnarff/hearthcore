"""Issue #50: Make quest reward scoring reflect actual gear utility instead of vendor price alone.

Compiles and runs pure C++17 tests against CompanionQuestRewardLogic.h with -Wall -Wextra -Werror,
and verifies wiring in CompanionQuest.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
QUEST_CPP = BOT_DIR / "CompanionQuest.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionQuestRewardLogic.h"

#include <cassert>
#include <cmath>
#include <iostream>

using namespace CompanionQuestRewardLogic;

static void TestLowVendorGearUpgradeBeatsHighVendorTrash()
{
    // Quest A: Low vendor-price (50c) blue ring upgrade into a weak slot (iLvl 25 Rare vs iLvl 10 Common).
    QuestRewardScoreInput qUpgrade;
    RewardItemEval ring;
    ring.itemId = 1001;
    ring.sellPriceCopper = 50;
    ring.itemLevel = 25;
    ring.quality = 3;
    ring.botLevel = 20;
    ring.targetEquipSlot = 10;
    ring.isEquippableGear = true;
    ring.usableNow = true;
    ring.currentSlotItemLevel = 10;
    ring.currentSlotQuality = 1;
    qUpgrade.fixedRewards.push_back(ring);

    // Quest B: High vendor-price (500c = 10.0 vendor score) non-usable vendor trash.
    QuestRewardScoreInput qVendor;
    RewardItemEval trash;
    trash.itemId = 1002;
    trash.sellPriceCopper = 500;
    trash.itemLevel = 25;
    trash.quality = 2;
    trash.isEquippableGear = false;
    qVendor.fixedRewards.push_back(trash);

    auto rUp = EvaluateQuestRewardUtility(qUpgrade);
    auto rVen = EvaluateQuestRewardUtility(qVendor);
    assert(rUp.gearUtilityScore > 15.0f && rUp.gearUtilityScore <= MAX_GEAR_UTILITY_SCORE);
    assert(rUp.vendorScore == 0.0f); // No double-counting gear utility + vendor price!
    assert(rVen.gearUtilityScore == 0.0f);
    assert(std::fabs(rVen.vendorScore - 10.0f) < 0.01f);
    assert(rUp.totalScore > rVen.totalScore);
}

static void TestHeirloomScalesWithBotLevelAndProtectedSlotGetsZeroBonus()
{
    // Even if slotProtected were false, an equipped Heirloom (quality=7, placeholder iLvl=1) at level 30
    // has EffectiveItemPower = (30 + 10) + 16 = 56, so a level-25 green (25 + 8 = 33) is NOT an upgrade!
    assert(EffectiveItemPower(1, 7, 30) == 56u);
    assert(EffectiveItemPower(25, 2, 30) == 33u);

    QuestRewardScoreInput in;
    RewardItemEval greenOverHeirloom;
    greenOverHeirloom.itemId = 2001;
    greenOverHeirloom.sellPriceCopper = 200;
    greenOverHeirloom.itemLevel = 25;
    greenOverHeirloom.quality = 2;
    greenOverHeirloom.botLevel = 30;
    greenOverHeirloom.targetEquipSlot = 4;
    greenOverHeirloom.isEquippableGear = true;
    greenOverHeirloom.usableNow = true;
    greenOverHeirloom.currentSlotItemLevel = 1;
    greenOverHeirloom.currentSlotQuality = 7;
    in.fixedRewards.push_back(greenOverHeirloom);

    RewardItemEval ownedItem;
    ownedItem.itemId = 2002;
    ownedItem.sellPriceCopper = 200;
    ownedItem.itemLevel = 40;
    ownedItem.quality = 3;
    ownedItem.botLevel = 30;
    ownedItem.targetEquipSlot = 5;
    ownedItem.isEquippableGear = true;
    ownedItem.usableNow = true;
    ownedItem.alreadyOwned = true;
    in.fixedRewards.push_back(ownedItem);

    auto res = EvaluateQuestRewardUtility(in);
    assert(res.gearUtilityScore == 0.0f);
    assert(std::fabs(res.vendorScore - 8.0f) < 0.01f);
}

static void TestSameSlotDeduplicationAndCappedChoiceComparison()
{
    // Fixed chest upgrade (score ~15) + choice chest upgrade of same power -> no double-counting!
    // Choice 0 = high vendor (2000c, capped to 15.0 BEFORE comparison), Choice 1 = different-slot upgrade (score 18.0) -> Choice 1 wins!
    QuestRewardScoreInput in;
    RewardItemEval fixedChest;
    fixedChest.itemId = 3001;
    fixedChest.itemLevel = 30;
    fixedChest.quality = 2;
    fixedChest.botLevel = 25;
    fixedChest.targetEquipSlot = 4;
    fixedChest.isEquippableGear = true;
    fixedChest.usableNow = true;
    fixedChest.currentSlotItemLevel = 15;
    fixedChest.currentSlotQuality = 1;
    in.fixedRewards.push_back(fixedChest);

    RewardItemEval cVendor;
    cVendor.itemId = 3002;
    cVendor.sellPriceCopper = 2000; // uncapped=40, capped=15.0
    cVendor.isEquippableGear = false;

    RewardItemEval cSameChest = fixedChest;
    cSameChest.itemId = 3003; // same slot 4, same power -> incremental gear gain = 0!

    RewardItemEval cRing;
    cRing.itemId = 3004;
    cRing.sellPriceCopper = 50;
    cRing.itemLevel = 32;
    cRing.quality = 3;
    cRing.botLevel = 25;
    cRing.targetEquipSlot = 10;
    cRing.isEquippableGear = true;
    cRing.usableNow = true;
    cRing.currentSlotItemLevel = 0;
    cRing.currentSlotQuality = 0;

    in.choiceRewards = {cVendor, cSameChest, cRing};
    in.unlocksFollowupQuest = true;
    in.followupUtilityHint = 1.0f;

    auto res = EvaluateQuestRewardUtility(in);
    assert(res.bestChoiceIndex == 2); // cRing (18.0) beats cVendor (capped 15.0) and cSameChest (0 incremental)!
    assert(res.gearUtilityScore <= MAX_GEAR_UTILITY_SCORE);
    assert(std::fabs(res.chainUnlockScore - MAX_CHAIN_UNLOCK_SCORE) < 0.01f);
    assert(res.totalScore <= MAX_TOTAL_REWARD_SCORE);

    // Already-completed quest gets ZERO gear utility and ZERO chain unlock bonus.
    in.alreadyCompleted = true;
    auto resDone = EvaluateQuestRewardUtility(in);
    assert(resDone.gearUtilityScore == 0.0f);
    assert(resDone.chainUnlockScore == 0.0f);
    assert(resDone.bestChoiceIndex == 0);
}

static void TestNextBracketAndBagUtility()
{
    QuestRewardScoreInput in;
    RewardItemEval nextBr;
    nextBr.itemId = 4001;
    nextBr.sellPriceCopper = 100;
    nextBr.itemLevel = 35;
    nextBr.quality = 3;
    nextBr.botLevel = 25;
    nextBr.targetEquipSlot = 6;
    nextBr.isEquippableGear = true;
    nextBr.usableNow = false;
    nextBr.usableNextBracket = true;
    nextBr.currentSlotItemLevel = 15;
    nextBr.currentSlotQuality = 2;
    in.fixedRewards.push_back(nextBr);

    RewardItemEval bag;
    bag.itemId = 4002;
    bag.sellPriceCopper = 25;
    bag.isBag = true;
    bag.bagSlots = 12;
    bag.smallestEquippedBagSlots = 6;
    in.fixedRewards.push_back(bag);

    auto res = EvaluateQuestRewardUtility(in);
    assert(res.gearUtilityScore > 12.0f && res.gearUtilityScore <= MAX_GEAR_UTILITY_SCORE);
    assert(res.vendorScore == 0.0f);
}

int main()
{
    TestLowVendorGearUpgradeBeatsHighVendorTrash();
    TestHeirloomScalesWithBotLevelAndProtectedSlotGetsZeroBonus();
    TestSameSlotDeduplicationAndCappedChoiceComparison();
    TestNextBracketAndBagUtility();
    std::cout << "ALL_ISSUE50_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue50QuestRewardUtility(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_quest_reward_utility_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue50.cpp"
            exe = pathlib.Path(td) / "test_issue50"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            compile_cmd = [
                CXX,
                "-std=c++17",
                "-Wall",
                "-Wextra",
                "-Werror",
                f"-I{BOT_DIR}",
                str(src),
                "-o",
                str(exe),
            ]
            res = subprocess.run(compile_cmd, capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, msg=f"Compile failed:\n{res.stderr}")
            run = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, msg=f"Test binary failed:\n{run.stderr}\n{run.stdout}")
            self.assertIn("ALL_ISSUE50_TESTS_PASSED", run.stdout)

    def test_wiring_in_companion_quest(self) -> None:
        quest_cpp = QUEST_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "CompanionQuestRewardLogic.h"', quest_cpp)
        self.assertIn("CompanionQuestRewardLogic::EvaluateQuestRewardUtility(", quest_cpp)
        self.assertIn("CompanionQuestRewardLogic::EffectiveItemPower(", quest_cpp)
        self.assertIn("candidateSlotsFor", quest_cpp)
        self.assertIn("bot->CanUseItem(proto)", quest_cpp)
        self.assertIn("sCompanionBotMgr.ArmorTypeAllowed(", quest_cpp)
        self.assertIn("sCompanionBotMgr.SlotHoldsHeirloom(", quest_cpp)
        self.assertNotIn("CanEquipNewItem(NULL_SLOT", quest_cpp)


if __name__ == "__main__":
    unittest.main()
