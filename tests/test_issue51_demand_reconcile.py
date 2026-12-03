"""Native C++17 and wiring tests for Issue #51:
Reconcile actual guild demand with synthetic work orders and gathering in-flight supply.
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Bot"
QM_PY = REPO_ROOT / "hearthcore" / "quartermaster.py"

CPP_HARNESS = r"""
#include "CompanionDemandReconcileLogic.h"

#include <cassert>
#include <iostream>
#include <limits>

using namespace CompanionDemandReconcile;

static void TestWorkOrderCandidateReconciliation()
{
    // Base valid synthetic social need: requester holds 0, bank holds 2 (<5), capable crafter online.
    WorkOrderCandidate base;
    base.requesterGuid = 1637;
    base.itemEntry = 118;
    base.templateQty = 5;
    base.requesterHeldQty = 0;
    base.guildBankStock = 2;
    base.openOrClaimedForItem = 0;
    base.requesterHasOpenOrder = false;
    base.otherCrafterKnowsRecipe = true;
    base.origin = DemandOrigin::SYNTHETIC_SOCIAL;

    auto d = EvaluateWorkOrderCandidate(base);
    assert(d.allow);
    // Bank already holds 2, requester holds 0 -> adjusted deficit is 5 - 2 = 3.
    assert(d.adjustedQty == 3);
    assert(d.origin == DemandOrigin::SYNTHETIC_SOCIAL);
    assert(d.reason == "synthetic_social_need");

    // Partial requester stock + partial bank stock -> combined 3 + 2 = 5 -> reject (combined_stock_sufficient).
    WorkOrderCandidate combined = base;
    combined.requesterHeldQty = 3;
    d = EvaluateWorkOrderCandidate(combined);
    assert(!d.allow);
    assert(d.reason == "combined_stock_sufficient");

    // Partial requester stock (2) with empty bank (0) -> order only actual deficit (5 - 2 = 3).
    WorkOrderCandidate partial = base;
    partial.requesterHeldQty = 2;
    partial.guildBankStock = 0;
    d = EvaluateWorkOrderCandidate(partial);
    assert(d.allow);
    assert(d.adjustedQty == 3);

    // Requester already stocked -> reject.
    WorkOrderCandidate stocked = base;
    stocked.requesterHeldQty = 5;
    d = EvaluateWorkOrderCandidate(stocked);
    assert(!d.allow);
    assert(d.reason == "requester_already_stocked");

    // Guild bank already stocked -> reject.
    WorkOrderCandidate bankFull = base;
    bankFull.guildBankStock = 5;
    d = EvaluateWorkOrderCandidate(bankFull);
    assert(!d.allow);
    assert(d.reason == "bank_already_stocked");

    // Overlapping/duplicate open or claimed order -> reject.
    WorkOrderCandidate dup = base;
    dup.openOrClaimedForItem = 5;
    d = EvaluateWorkOrderCandidate(dup);
    assert(!d.allow);
    assert(d.reason == "duplicate_open_order");

    // Unavailable crafter (nobody knows the recipe) -> reject.
    WorkOrderCandidate noCrafter = base;
    noCrafter.otherCrafterKnowsRecipe = false;
    d = EvaluateWorkOrderCandidate(noCrafter);
    assert(!d.allow);
    assert(d.reason == "no_capable_crafter");

    // Requester already has an open order -> reject.
    WorkOrderCandidate busyReq = base;
    busyReq.requesterHasOpenOrder = true;
    d = EvaluateWorkOrderCandidate(busyReq);
    assert(!d.allow);
    assert(d.reason == "requester_already_has_order");

    // Synthetic social story tagging is distinct and idempotent.
    assert(TagSyntheticSocialStory("Bramblepaw needs potions.") == "[Social] Bramblepaw needs potions.");
    assert(TagSyntheticSocialStory("[Social] Bramblepaw needs potions.") == "[Social] Bramblepaw needs potions.");
}

static void TestMultiGathererInFlightReconciliation()
{
    // Guild requests minCount=40 Copper Bars (2840 -> raw Copper Ore 2770).
    // Bank holds 10 Copper Bars + 5 Copper Ore = 15 total.
    // Gatherer A enters first: deficit = 40 - 15 = 25, maxBatch = 20 -> Gatherer A targets 20.
    GatherDemandInput gA;
    gA.itemEntry = 2840;
    gA.gatherItem = 2770;
    gA.minCount = 40;
    gA.bankStockTarget = 10;
    gA.bankStockRaw = 5;
    gA.inFlightGatherQty = 0;
    gA.openOrderDemandQty = 0;
    gA.botHeldQty = 0;
    gA.maxBatchSize = 20;

    auto decA = ReconcileGatherDemand(gA);
    assert(decA.shouldGather);
    assert(decA.deficit == 25);
    assert(decA.targetCount == 20);

    // Gatherer B enters while Gatherer A has 20 in flight: remaining deficit = 40 - (15 + 20) = 5 -> B targets 5!
    GatherDemandInput gB = gA;
    gB.inFlightGatherQty = 20;
    auto decB = ReconcileGatherDemand(gB);
    assert(decB.shouldGather);
    assert(decB.deficit == 5);
    assert(decB.targetCount == 5);

    // Gatherer C enters while A (20) + B (5) = 25 are in flight: 15 + 25 = 40 >= 40 -> C skips (no oversupply!).
    GatherDemandInput gC = gA;
    gC.inFlightGatherQty = 25;
    auto decC = ReconcileGatherDemand(gC);
    assert(!decC.shouldGather);
    assert(decC.reason == "supply_sufficient");

    // Same-item request (Peacebloom 2447): must NOT double-count bankStockTarget and bankStockRaw.
    GatherDemandInput herb;
    herb.itemEntry = 2447;
    herb.gatherItem = 2447;
    herb.minCount = 20;
    herb.bankStockTarget = 12;
    herb.bankStockRaw = 12;
    herb.maxBatchSize = 20;
    auto decHerb = ReconcileGatherDemand(herb);
    assert(decHerb.shouldGather);
    assert(decHerb.deficit == 8);
    assert(decHerb.targetCount == 8);

    // Open work order is DEMAND (mailed to requester), NOT supply: it INCREASES guild gathering deficit!
    herb.openOrderDemandQty = 8;
    auto decHerbDemand = ReconcileGatherDemand(herb);
    assert(decHerbDemand.shouldGather);
    assert(decHerbDemand.deficit == 16);
    assert(decHerbDemand.targetCount == 16);

    // Overflow safety: huge stock values saturate cleanly without wrap-around.
    GatherDemandInput huge = gA;
    huge.bankStockTarget = std::numeric_limits<uint32_t>::max();
    huge.bankStockRaw = 100;
    auto decHuge = ReconcileGatherDemand(huge);
    assert(!decHuge.shouldGather);
}

int main()
{
    TestWorkOrderCandidateReconciliation();
    TestMultiGathererInFlightReconciliation();
    std::cout << "ISSUE51_TESTS_PASS\n";
    return 0;
}
"""


class TestIssue51DemandReconcile(unittest.TestCase):
    def test_native_cpp17_demand_reconcile(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test_issue51.cpp"
            exe = Path(tmp) / "test_issue51"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            compile_res = subprocess.run(
                [
                    "g++",
                    "-std=c++17",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    f"-I{BOT_DIR}",
                    str(src),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(compile_res.returncode, 0, f"Compile failed:\n{compile_res.stderr}")
            run_res = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(run_res.returncode, 0, f"Test failed:\n{run_res.stdout}\n{run_res.stderr}")
            self.assertIn("ISSUE51_TESTS_PASS", run_res.stdout)

    def test_wiring_in_life_craft_and_quartermaster(self) -> None:
        life_cpp = (BOT_DIR / "CompanionLife.cpp").read_text(encoding="utf-8")
        craft_cpp = (BOT_DIR / "CompanionCraft.cpp").read_text(encoding="utf-8")
        qm_py = QM_PY.read_text(encoding="utf-8")

        self.assertIn("CompanionCraft::KnowsRecipeForItem", life_cpp)
        self.assertIn("EvaluateWorkOrderCandidate", life_cpp)
        self.assertIn("TagSyntheticSocialStory", life_cpp)
        self.assertIn("OpenOrderRemainingQty", life_cpp)

        self.assertIn("InFlightGatherQty", craft_cpp)
        self.assertIn("ReconcileGatherDemand", craft_cpp)
        self.assertIn("CompanionLife::OpenOrderRemainingQty", craft_cpp)

        self.assertIn("AND story NOT LIKE '[Social]%'", qm_py)


if __name__ == "__main__":
    unittest.main()
