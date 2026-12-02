"""Issue #33: Make guild material reservations atomic and permission-aware.

Compiles and runs pure C++17 tests against CompanionReserveLogic.h with -Wall -Wextra -Werror
(including real std::thread concurrency testing), and verifies wiring in CompanionLife,
CompanionCraft, and CompanionCraftStrategy.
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
#include "CompanionReserveLogic.h"

#include <atomic>
#include <cassert>
#include <iostream>
#include <mutex>
#include <thread>
#include <vector>

using namespace CompanionReserveLogic;

static void TestConcurrent30Plus25AgainstStock40()
{
    ReservationLedger ledger;
    std::mutex mtx;
    std::vector<BankSlotView> slots = {
        {0, 2840, 20},
        {0, 2840, 20},
    };
    std::vector<TabWithdrawPolicy> policies = {
        {0, true, -1, 0, true},
    };

    std::atomic<int> successes{0};
    std::atomic<bool> start{false};

    auto worker = [&](std::uint32_t botGuid, std::uint32_t want) {
        while (!start.load(std::memory_order_acquire))
            std::this_thread::yield();
        std::lock_guard<std::mutex> lock(mtx);
        auto res = ledger.TryReserveBundle(6, botGuid, {ReagentRequest{2840, want, 0}}, true, slots, policies, 1800,
                                           1000);
        if (res.ok)
            successes.fetch_add(1, std::memory_order_relaxed);
    };

    std::thread t1(worker, 101, 30);
    std::thread t2(worker, 102, 25);
    start.store(true, std::memory_order_release);
    t1.join();
    t2.join();

    // Exactly ONE of (30, 25) can succeed against stock 40; total reserved must NEVER reach 55!
    assert(successes.load() == 1);
    std::uint32_t const total = ledger.TotalReserved(6, 2840, 1000);
    assert(total == 30 || total == 25);
    assert(total <= 40);
}

static void TestAllOrNothingRollbackAndMissingSnapshot()
{
    ReservationLedger ledger;
    std::vector<BankSlotView> slots = {
        {0, 1001, 20},
        {0, 1002, 10},
    };
    std::vector<TabWithdrawPolicy> policies = {
        {0, true, -1, 0, true},
    };

    // Missing snapshot must fail closed.
    assert(ledger.AvailableFor(6, 101, 1001, false, slots, policies, 0, 1000) == 0);
    auto miss = ledger.TryReserveBundle(6, 101, {ReagentRequest{1001, 5, 0}}, false, slots, policies, 1800, 1000);
    assert(!miss.ok && miss.reason == "missing_snapshot");
    assert(ledger.TotalReserved(6, 1001, 1000) == 0);

    // Multi-reagent bundle: 1001 has enough (10 <= 20), 1002 does not (15 > 10) -> all-or-nothing rollback!
    auto partialFail = ledger.TryReserveBundle(
        6, 101, {ReagentRequest{1001, 10, 0}, ReagentRequest{1002, 15, 0}}, true, slots, policies, 1800, 1000);
    assert(!partialFail.ok && partialFail.reason == "insufficient_stock");
    assert(ledger.TotalReserved(6, 1001, 1000) == 0);
    assert(ledger.TotalReserved(6, 1002, 1000) == 0);

    // Duplicate entries in same bundle aggregate properly (12 + 12 = 24 > 20 -> rejected).
    auto dupFail = ledger.TryReserveBundle(
        6, 101, {ReagentRequest{1001, 12, 0}, ReagentRequest{1001, 12, 0}}, true, slots, policies, 1800, 1000);
    assert(!dupFail.ok && dupFail.reason == "insufficient_stock");
}

static void TestWithdrawRightsAndDailySlotLimits()
{
    ReservationLedger ledger;
    std::vector<BankSlotView> slots = {
        {0, 2840, 20},
        {0, 2840, 20},
        {0, 2841, 10},
    };

    // View-only tab (slotsPerDay = 0): visible stock is NOT withdrawable!
    std::vector<TabWithdrawPolicy> viewOnly = {
        {0, true, 0, 0, false},
    };
    assert(ledger.AvailableFor(6, 101, 2840, true, slots, viewOnly, 0, 1000) == 0);
    auto denied = ledger.TryReserveBundle(6, 101, {ReagentRequest{2840, 5, 0}}, true, slots, viewOnly, 1800, 1000);
    assert(!denied.ok && denied.reason == "no_withdraw_rights");

    // Finite daily limit: 1 slot/day on tab 0 -> can withdraw at most 1 stack (20) of 2840, not 40.
    std::vector<TabWithdrawPolicy> oneSlot = {
        {0, true, 1, 1, false},
    };
    assert(ledger.AvailableFor(6, 101, 2840, true, slots, oneSlot, 0, 1000) == 20);
    auto overCap = ledger.TryReserveBundle(6, 101, {ReagentRequest{2840, 25, 0}}, true, slots, oneSlot, 1800, 1000);
    assert(!overCap.ok && overCap.reason == "insufficient_stock");

    // Two distinct reagents on a 1-slot/day tab require 2 withdraw slots -> daily_slot_limit!
    auto twoItemsOneSlot = ledger.TryReserveBundle(
        6, 101, {ReagentRequest{2840, 10, 0}, ReagentRequest{2841, 5, 0}}, true, slots, oneSlot, 1800, 1000);
    assert(!twoItemsOneSlot.ok && twoItemsOneSlot.reason == "daily_slot_limit");
    assert(ledger.TotalReserved(6, 2840, 1000) == 0);

    // Single reagent within 1 slot/day succeeds.
    auto okOne = ledger.TryReserveBundle(6, 101, {ReagentRequest{2840, 15, 0}}, true, slots, oneSlot, 1800, 1000);
    assert(okOne.ok && okOne.planRevision == 1);

    // Stale plan revision check fails closed.
    auto staleRev = ledger.TryReserveBundle(6, 101, {ReagentRequest{2840, 10, 0}}, true, slots, oneSlot, 1800, 1001,
                                            /*expectedPlanRevision=*/99);
    assert(!staleRev.ok && staleRev.reason == "stale_plan_revision");
}

static void TestReconciliationPartialManualAndExpiry()
{
    ReservationLedger ledger;
    std::vector<BankSlotView> slots = {{0, 2840, 40}};
    std::vector<TabWithdrawPolicy> policies = {{0, true, -1, 0, true}};

    // Bot 101 reserves 20 out of 40.
    auto r1 = ledger.TryReserveBundle(6, 101, {ReagentRequest{2840, 20, 0}}, true, slots, policies, 600, 1000);
    assert(r1.ok);
    assert(ledger.AvailableFor(6, 102, 2840, true, slots, policies, 0, 1005) == 20);

    // Partial withdrawal: bot 101 only got 12 (e.g. bags full or concurrent manual removal).
    auto rec = ledger.ReconcileWithdrawal(101, 2840, 12, 1010);
    assert(rec.matchedQty == 20);
    assert(rec.withdrawnQty == 12);
    assert(rec.releasedRemainderQty == 8);
    assert(rec.reason == "withdrawn_partial_released");
    assert(ledger.TotalReserved(6, 2840, 1010) == 0);

    // Zero withdrawal (manual removal by player before bot reached bank).
    auto r2 = ledger.TryReserveBundle(6, 101, {ReagentRequest{2840, 15, 0}}, true, slots, policies, 600, 1020);
    assert(r2.ok);
    auto rec0 = ledger.ReconcileWithdrawal(101, 2840, 0, 1025);
    assert(rec0.matchedQty == 15 && rec0.releasedRemainderQty == 15);
    assert(rec0.reason == "manual_removed_or_blocked");

    // TTL expiry releases hold automatically and reports expired record.
    auto r3 = ledger.TryReserveBundle(6, 101, {ReagentRequest{2840, 30, 0}}, true, slots, policies, 600, 1100);
    assert(r3.ok);
    assert(ledger.HeldByBot(101, 2840, 1500) == 30);
    assert(ledger.HeldByBot(101, 2840, 1700) == 0);   // expired -> 0 held
    assert(ledger.AvailableFor(6, 102, 2840, true, slots, policies, 0, 1500) == 10);
    auto r4 = ledger.TryReserveBundle(6, 102, {ReagentRequest{2840, 35, 0}}, true, slots, policies, 600, 1700);
    assert(r4.ok);
    assert(r4.expired.size() == 1 && r4.expired[0].botGuid == 101 && r4.expired[0].count == 30);
    assert(ledger.TotalReserved(6, 2840, 1700) == 35);

    // Replacing a bot's active hold returns the replaced records so ledger can close them cleanly.
    auto r5 = ledger.TryReserveBundle(6, 102, {ReagentRequest{2840, 10, 0}}, true, slots, policies, 600, 1710);
    assert(r5.ok);
    assert(r5.replaced.size() == 1 && r5.replaced[0].entry == 2840 && r5.replaced[0].count == 35);
    assert(ledger.TotalReserved(6, 2840, 1710) == 10);
}

int main()
{
    TestConcurrent30Plus25AgainstStock40();
    TestAllOrNothingRollbackAndMissingSnapshot();
    TestWithdrawRightsAndDailySlotLimits();
    TestReconciliationPartialManualAndExpiry();
    std::cout << "ALL_ISSUE33_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue33AtomicReservations(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_atomic_reservation_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue33.cpp"
            exe = pathlib.Path(td) / "test_issue33"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            compile_cmd = [
                CXX,
                "-std=c++17",
                "-pthread",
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
            self.assertIn("ALL_ISSUE33_TESTS_PASSED", run.stdout)

    def test_wiring_in_life_craft_and_strategy(self) -> None:
        life = LIFE_CPP.read_text(encoding="utf-8")
        craft = CRAFT_CPP.read_text(encoding="utf-8")
        strat = CRAFT_STRAT_CPP.read_text(encoding="utf-8")

        self.assertIn("CompanionLife::MemberBankTabWithdrawRights(", life)
        self.assertIn("member->GetBankWithdrawValue(bankTab)", life)
        self.assertIn('#include "CompanionReserveLogic.h"', craft)
        self.assertIn("gReserveLedger.TryReserveBundle(", craft)
        self.assertIn("gReserveLedger.ReconcileWithdrawal(", craft)
        self.assertIn("CompanionLife::MemberBankTabWithdrawRights(", craft)
        self.assertIn("CompanionCraft::TryReserveRecipe(bot, r.materials)", strat)
        self.assertIn("CompanionCraft::HeldQty(low, m.entry)", strat)
        self.assertIn("CompanionCraft::ReconcileWithdraw(low, entry, got)", strat)
        # InvalidateBank must happen BEFORE ReconcileWithdraw in STEP_BANK to prevent stale-snapshot over-subscription.
        inv_idx = strat.find("CompanionDuty::InvalidateBank(bot->GetGuildId());", strat.find("case CompanionCraft::STEP_BANK:"))
        rec_idx = strat.find("CompanionCraft::ReconcileWithdraw(low, entry, got);", strat.find("case CompanionCraft::STEP_BANK:"))
        self.assertNotEqual(inv_idx, -1)
        self.assertNotEqual(rec_idx, -1)
        self.assertLess(inv_idx, rec_idx)


if __name__ == "__main__":
    unittest.main()
