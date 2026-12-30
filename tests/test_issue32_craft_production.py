"""Issue #32: Separate profession leveling from production for capped and grey recipes.

Compiles and runs pure C++17 tests against CompanionCraftDemandLogic.h and
CompanionWorkOrderLogic.h with -Wall -Wextra -Werror, and verifies native wiring.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
STRAT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy"
LIFE_CPP = BOT_DIR / "CompanionLife.cpp"
CRAFT_CPP = BOT_DIR / "CompanionCraft.cpp"
CRAFT_STRAT_CPP = STRAT_DIR / "CompanionCraftStrategy.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionCraftDemandLogic.h"
#include "CompanionWorkOrderLogic.h"

#include <cassert>
#include <iostream>

using namespace CompanionCraftDemandLogic;
using namespace CompanionWorkOrderLogic;

static void TestMaxSkilledAlchemistGreyPotionOrder()
{
    Tracker tracker;
    OrderState potionOrder;
    potionOrder.id = 401;
    potionOrder.requesterGuid = 10;
    potionOrder.requesterName = "Wonky";
    potionOrder.itemEntry = 929;  // Healing Potion
    potionOrder.quantity = 5;
    potionOrder.producedQty = 2;  // 3 still remaining
    potionOrder.crafterGuid = 20;
    potionOrder.status = "claimed";
    potionOrder.story = "[P1 Supply] Raid Healing Potions";
    tracker.LoadOrders({potionOrder});

    auto sameGuild = [](std::uint32_t) { return true; };
    auto dem = tracker.WorkOrderCraftRemaining(20, 929, 401, sameGuild);
    assert(dem.orderId == 401);
    assert(dem.remainingQty == 3);
    assert(!dem.isGearOrder);
    assert(dem.isProposalBound);

    // Max-skilled Alchemist (skillGap == 0) + grey recipe -> MUST be eligible and strictly bounded to 3 casts!
    RecipeDemandInput in;
    in.skillGap = 0;
    in.isGrey = true;
    in.workOrderRemaining = dem.remainingQty;
    in.boundOrderId = dem.orderId;
    in.isProposalBound = dem.isProposalBound;
    in.batchLimit = 10;
    in.outputPerCast = 1;

    auto dec = EvaluateRecipeDemand(in);
    assert(dec.eligible);
    assert(dec.purpose == CraftPurpose::WorkOrderProduction);
    assert(dec.keepWhenGrey);
    assert(dec.maxCrafts == 3);
    assert(dec.boundOrderId == 401);
    assert(dec.effectiveGap >= WORK_ORDER_DEMAND_GAP);

    // Multi-output recipe (2 items per cast) for 5 remaining -> CeilDiv(5, 2) == 3 casts, never 5 or infinite.
    in.workOrderRemaining = 5;
    in.outputPerCast = 2;
    auto decMulti = EvaluateRecipeDemand(in);
    assert(decMulti.eligible && decMulti.maxCrafts == 3);

    // Work order (1) + intermediate demand (4 x 2 = 8) takes the larger bounded count (8), not 1.
    RecipeDemandInput both;
    both.skillGap = 0;
    both.isGrey = true;
    both.workOrderRemaining = 1;
    both.intermediateNeed = 4;
    both.intermediateRuns = 2;
    both.batchLimit = 10;
    both.outputPerCast = 1;
    auto decBoth = EvaluateRecipeDemand(both);
    assert(decBoth.eligible && decBoth.maxCrafts == 8);
}

static void TestCappedBlacksmithGearCommission()
{
    Tracker tracker;
    OrderState gearOrder;
    gearOrder.id = 502;
    gearOrder.requesterGuid = 11;
    gearOrder.requesterName = "Kaleb";
    gearOrder.itemEntry = 3470;  // Rough Grinding Stone / Gear commission
    gearOrder.quantity = 1;
    gearOrder.status = "open";
    gearOrder.story = "[Gear] Chestplate for Kaleb";
    tracker.LoadOrders({gearOrder});

    auto sameGuild = [](std::uint32_t) { return true; };
    auto dem = tracker.WorkOrderCraftRemaining(21, 3470, 0, sameGuild);
    assert(dem.orderId == 502 && dem.remainingQty == 1 && dem.isGearOrder && !dem.isProposalBound);

    RecipeDemandInput in;
    in.skillGap = 0;
    in.isGrey = true;
    in.gearOrderRemaining = dem.remainingQty;
    in.boundOrderId = dem.orderId;
    in.batchLimit = 10;

    auto dec = EvaluateRecipeDemand(in);
    assert(dec.eligible);
    assert(dec.purpose == CraftPurpose::GearCommission);
    assert(dec.keepWhenGrey);
    assert(dec.maxCrafts == 1);
    assert(dec.boundOrderId == 502);
    assert(dec.effectiveGap >= GEAR_COMMISSION_DEMAND_GAP);
}

static void TestNoDemandExpiredAndOtherCrafterRejected()
{
    // 1. Capped + no demand -> rejected (no infinite production).
    RecipeDemandInput noDemCap;
    noDemCap.skillGap = 0;
    noDemCap.isGrey = false;
    auto r1 = EvaluateRecipeDemand(noDemCap);
    assert(!r1.eligible && r1.rejectReason == "gapless_no_demand" && r1.maxCrafts == 0);

    // 2. Grey + skillGap > 0 + no demand -> rejected.
    RecipeDemandInput noDemGrey;
    noDemGrey.skillGap = 25;
    noDemGrey.isGrey = true;
    auto r2 = EvaluateRecipeDemand(noDemGrey);
    assert(!r2.eligible && r2.rejectReason == "grey_no_demand" && r2.maxCrafts == 0);

    // 3. Expired, delivered, [Mats], or another crafter's claimed order -> 0 remaining demand.
    Tracker tracker;
    OrderState expired;
    expired.id = 601;
    expired.requesterGuid = 10;
    expired.itemEntry = 118;
    expired.quantity = 5;
    expired.status = "expired";

    OrderState otherClaimed;
    otherClaimed.id = 602;
    otherClaimed.requesterGuid = 10;
    otherClaimed.crafterGuid = 99;
    otherClaimed.itemEntry = 118;
    otherClaimed.quantity = 5;
    otherClaimed.status = "claimed";

    OrderState matsOrder;
    matsOrder.id = 603;
    matsOrder.requesterGuid = 10;
    matsOrder.itemEntry = 118;
    matsOrder.quantity = 5;
    matsOrder.status = "open";
    matsOrder.story = "[Mats] Herbs for Alchemist";

    tracker.LoadOrders({expired, otherClaimed, matsOrder});
    auto sameGuild = [](std::uint32_t) { return true; };
    auto dem = tracker.WorkOrderCraftRemaining(20, 118, 601, sameGuild);
    assert(dem.orderId == 0 && dem.remainingQty == 0);
}

static void TestSkillLevelingUnaffected()
{
    RecipeDemandInput lvl;
    lvl.skillGap = 35;
    lvl.isGrey = false;
    lvl.batchLimit = 8;

    auto dec = EvaluateRecipeDemand(lvl);
    assert(dec.eligible);
    assert(dec.purpose == CraftPurpose::SkillLeveling);
    assert(!dec.keepWhenGrey);
    assert(dec.maxCrafts == 8);
    assert(dec.effectiveGap == 35);
    assert(dec.boundOrderId == 0);
}

static void TestProfessionToolNoDuplicatesAndSingleCraft()
{
    // First-time Runed Copper Rod: eligible for skill-up, capped strictly to 1 (never a batch of 5-10).
    RecipeDemandInput firstRod;
    firstRod.skillGap = 40;
    firstRod.isGrey = false;
    firstRod.batchLimit = 8;
    firstRod.isProfessionTool = true;
    firstRod.alreadyOwnsProduct = false;
    auto d1 = EvaluateRecipeDemand(firstRod);
    assert(d1.eligible);
    assert(d1.purpose == CraftPurpose::SkillLeveling);
    assert(d1.maxCrafts == 1);

    // Already owns Runed Copper Rod: rejected for pure skill-up (prevents permanent bag-clogging soulbound rods).
    RecipeDemandInput dupRod = firstRod;
    dupRod.alreadyOwnsProduct = true;
    auto d2 = EvaluateRecipeDemand(dupRod);
    assert(!d2.eligible);
    assert(d2.rejectReason == "already_owns_tool");

    // Explicit guild work order for a profession tool (e.g. Arclight Spanner) still proceeds even if crafter owns one.
    RecipeDemandInput orderTool = dupRod;
    orderTool.workOrderRemaining = 1;
    orderTool.boundOrderId = 701;
    auto d3 = EvaluateRecipeDemand(orderTool);
    assert(d3.eligible);
    assert(d3.purpose == CraftPurpose::WorkOrderProduction);
    assert(d3.boundOrderId == 701);
}

int main()
{
    TestMaxSkilledAlchemistGreyPotionOrder();
    TestCappedBlacksmithGearCommission();
    TestNoDemandExpiredAndOtherCrafterRejected();
    TestSkillLevelingUnaffected();
    TestProfessionToolNoDuplicatesAndSingleCraft();
    std::cout << "ALL_ISSUE32_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue32CraftProduction(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_craft_demand_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue32.cpp"
            exe = pathlib.Path(td) / "test_issue32"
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
            self.assertIn("ALL_ISSUE32_TESTS_PASSED", run.stdout)

    def test_native_wiring_in_life_craft_and_strategy(self) -> None:
        life = LIFE_CPP.read_text(encoding="utf-8")
        craft = CRAFT_CPP.read_text(encoding="utf-8")
        strat = CRAFT_STRAT_CPP.read_text(encoding="utf-8")

        self.assertIn("CompanionLife::WorkOrderCraftDemand(", life)
        self.assertIn('#include "CompanionCraftDemandLogic.h"', craft)
        self.assertIn("CompanionCraftDemandLogic::EvaluateRecipeDemand(", craft)
        self.assertIn("din.isProfessionTool = prodProto && CompanionBrain::IsProfessionTool(", craft)
        self.assertIn("din.alreadyOwnsProduct = din.isProfessionTool && bot->HasItemCount(", craft)
        self.assertIn("CompanionLife::WorkOrderCraftDemand(", craft)
        self.assertIn("r.boundOrderId", craft)
        self.assertIn("r.boundOrderId > 0 && r.keepWhenGrey", strat)
        self.assertIn("dem.orderId != r.boundOrderId || dem.remainingQty == 0", strat)
        self.assertIn("CompanionLife::ClaimWorkOrder(r.boundOrderId, bot, attemptId)", strat)


if __name__ == "__main__":
    unittest.main()
