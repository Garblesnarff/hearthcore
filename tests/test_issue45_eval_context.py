"""Native C++17 tests and before/after micro-benchmark for Issue #45:
Reuse inventory and bank evaluation context instead of repeated scans and copies.
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Bot"
ACTIONS_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Actions"

CPP_HARNESS = r"""
#include "CompanionEvalContextLogic.h"

#include <cassert>
#include <chrono>
#include <cstdint>
#include <iostream>
#include <random>
#include <vector>

using namespace CompanionEvalContext;
using namespace CompanionReserveLogic;

static void TestInventoryContextAndThresholdTransition()
{
    // 1 backpack free slot + 3 general bags (0, 1, 0 free) + 1 quiver (16 free, MUST be excluded!).
    std::vector<GeneralBagSummary> bags = {
        {true, 16, 0},
        {true, 14, 1},
        {true, 12, 0},
        {false, 18, 16}, // Quiver / Ammo Pouch / Soul Bag
    };
    InventoryEvalContext ctx = InventoryEvalContext::Build(1637, 1, bags, false, true);
    assert(ctx.valid);
    assert(ctx.IsValidForBot(1637));
    assert(!ctx.IsValidForBot(1638)); // Rejects mismatched bot GUID
    assert(ctx.generalFreeSlots == 2);
    assert(ctx.BagsTight());
    assert(!ctx.alreadyHasShieldEquipped);
    assert(ctx.tankKeepsShield);
    assert(ctx.equippedGeneralBagCount == 3);
    assert(ctx.smallestEquippedGeneralBag == 12);
    // Only 3 general bags equipped -> even a 6-slot bag is NOT obsolete.
    assert(!ctx.IsObsoleteGeneralBag(6));

    // Simulate selling 1 item from a general bag -> invalidate & rebuild.
    ctx.Invalidate();
    assert(!ctx.valid);
    assert(!ctx.IsValidForBot(1637));

    bags[0].freeSlots = 1;
    InventoryEvalContext afterSale = InventoryEvalContext::Build(1637, 1, bags, false, true);
    assert(afterSale.valid);
    assert(afterSale.generalFreeSlots == 3);
    assert(!afterSale.BagsTight()); // Threshold flipped cleanly after sale!

    // 4 general bags equipped (16, 14, 12, 10) -> 8-slot bag is obsolete, 10-slot bag is not.
    bags[3] = {true, 10, 2};
    InventoryEvalContext fourBags = InventoryEvalContext::Build(1637, 0, bags, true, false);
    assert(fourBags.equippedGeneralBagCount == 4);
    assert(fourBags.smallestEquippedGeneralBag == 10);
    assert(fourBags.IsObsoleteGeneralBag(8));
    assert(!fourBags.IsObsoleteGeneralBag(10));
    assert(!fourBags.IsObsoleteGeneralBag(16));
    assert(fourBags.alreadyHasShieldEquipped);
    assert(!fourBags.tankKeepsShield);
}

static void TestIndexedBankEquivalenceAndFreshness()
{
    std::vector<TabWithdrawPolicy> policies = {
        {0, true, -1, 0, true},     // Unlimited withdraw
        {1, true, 2, 2, false},     // Finite daily cap: 2 stacks
        {2, true, 0, 0, false},     // View-only (no withdraw)
        {3, false, -1, 0, true},    // Cannot view
        {4, true, 3, 0, false},     // Daily cap exhausted (0 remaining)
    };

    std::vector<BankSlotView> slots = {
        {0, 1001, 20},
        {0, 1001, 15},
        {1, 1001, 5},
        {1, 1001, 18},
        {1, 1001, 12}, // Tab 1 has 3 stacks (5, 18, 12); cap=2 -> top 2 = 18 + 12 = 30
        {2, 1001, 20}, // View-only -> 0 withdrawable
        {3, 1001, 20}, // Unviewable -> 0 withdrawable
        {4, 1001, 20}, // Exhausted -> 0 withdrawable
        {2, 2002, 10}, // View-only item
        {3, 3003, 10}, // Unviewable item
        {1, 4004, 7},
    };

    ReservationLedger ledger;
    // Bot 200 reserves 10 of item 1001 in guild 1 (active until t=500).
    auto res = ledger.TryReserveBundle(1, 200, {{1001, 10, 0}}, true, slots, policies, 300, 200);
    assert(res.ok);

    IndexedBankContext idx = IndexedBankContext::Build(1, 100, 42, true, slots, policies);
    assert(idx.valid);
    assert(idx.IsFresh(1, 42));
    assert(!idx.IsFresh(1, 43)); // Stale version
    assert(!idx.IsFresh(2, 42)); // Different guild
    assert(!idx.IsFresh(1, 0));  // Invalidated live version

    // Expected withdrawable for 1001: tab0 (20+15=35) + tab1 top2 (18+12=30) = 65.
    assert(idx.WithdrawableStock(1001) == 65);
    assert(idx.HasViewableStock(1001));
    assert(idx.HasViewableStock(2002));
    assert(idx.WithdrawableStock(2002) == 0);
    assert(!idx.HasViewableStock(3003));
    assert(idx.WithdrawableStock(3003) == 0);
    assert(idx.WithdrawableStock(4004) == 7);

    // Exact equivalence with ReservationLedger::AvailableFor across active & expired timestamps.
    for (uint32_t nowSec : {250u, 500u})
    {
        auto reservedMap = ledger.SnapshotReservedByOthers(1, 100, nowSec);
        for (uint32_t entry : {1001u, 2002u, 3003u, 4004u, 9999u})
        {
            for (uint32_t promised : {0u, 5u, 60u, 100u})
            {
                uint32_t const expected =
                    ledger.AvailableFor(1, 100, entry, true, slots, policies, promised, nowSec);
                auto rit = reservedMap.find(entry);
                uint32_t const otherRes = rit != reservedMap.end() ? rit->second : 0;
                uint32_t const actual = idx.AvailableFor(entry, promised, otherRes);
                assert(actual == expected);
            }
        }
    }

    // Fail-closed on invalid snapshot or invalidated context.
    IndexedBankContext invalidCtx = IndexedBankContext::Build(1, 100, 42, false, slots, policies);
    assert(!invalidCtx.valid);
    assert(invalidCtx.AvailableFor(1001, 0, 0) == 0);
    assert(!invalidCtx.IsFresh(1, 42));

    idx.Invalidate();
    assert(!idx.valid);
    assert(idx.AvailableFor(1001, 0, 0) == 0);

    // Edge cases: empty policy list and duplicate tab policies (last policy wins, matching ComputeWithdrawableStock).
    std::vector<TabWithdrawPolicy> emptyPolicies;
    IndexedBankContext emptyPolIdx = IndexedBankContext::Build(1, 100, 42, true, slots, emptyPolicies);
    assert(emptyPolIdx.valid);
    assert(emptyPolIdx.WithdrawableStock(1001) == ReservationLedger::ComputeWithdrawableStock(slots, emptyPolicies, 1001));
    assert(emptyPolIdx.WithdrawableStock(1001) == 0);

    std::vector<TabWithdrawPolicy> dupPolicies = {
        {0, true, 0, 0, false},  // first: view-only
        {0, true, -1, 0, true},  // second: unlimited (wins)
        {1, true, 5, 5, false},  // first: 5 slots
        {1, true, 1, 1, false},  // second: 1 slot (wins)
    };
    IndexedBankContext dupIdx = IndexedBankContext::Build(1, 100, 42, true, slots, dupPolicies);
    assert(dupIdx.WithdrawableStock(1001) == ReservationLedger::ComputeWithdrawableStock(slots, dupPolicies, 1001));
}

static void TestRandomizedEquivalence()
{
    std::mt19937 rng(454545);
    std::vector<TabWithdrawPolicy> policies = {
        {0, true, -1, 0, true},
        {1, true, 5, 3, false},
        {2, true, 1, 1, false},
        {3, true, 0, 0, false},
        {4, false, -1, 0, true},
        {5, true, 4, 2, false},
    };

    std::vector<BankSlotView> slots;
    slots.reserve(400);
    for (int i = 0; i < 400; ++i)
    {
        slots.push_back({static_cast<uint8_t>(rng() % 6), static_cast<uint32_t>(1000u + (rng() % 80u)),
                         static_cast<uint32_t>(1u + (rng() % 20u))});
    }

    ReservationLedger ledger;
    auto r1 = ledger.TryReserveBundle(7, 301, {{1005, 5, 0}, {1012, 8, 0}}, true, slots, policies, 600, 1000);
    (void)r1;
    auto r2 = ledger.TryReserveBundle(7, 302, {{1005, 3, 0}, {1044, 4, 0}}, true, slots, policies, 600, 1000);
    (void)r2;

    IndexedBankContext idx = IndexedBankContext::Build(7, 300, 9, true, slots, policies);
    auto reservedMap = ledger.SnapshotReservedByOthers(7, 300, 1100);
    for (uint32_t entry = 1000; entry < 1085; ++entry)
    {
        uint32_t const promised = (entry % 7) * 2;
        uint32_t const expected = ledger.AvailableFor(7, 300, entry, true, slots, policies, promised, 1100);
        auto rit = reservedMap.find(entry);
        uint32_t const otherRes = rit != reservedMap.end() ? rit->second : 0;
        uint32_t const actual = idx.AvailableFor(entry, promised, otherRes);
        assert(actual == expected);
    }
}

static void RunMicroBenchmark()
{
    std::mt19937 rng(20261203);
    std::vector<TabWithdrawPolicy> policies = {
        {0, true, -1, 0, true},
        {1, true, 5, 3, false},
        {2, true, -1, 0, true},
        {3, true, 2, 2, false},
        {4, true, 0, 0, false},
    };
    std::vector<BankSlotView> slots;
    slots.reserve(400);
    for (int i = 0; i < 400; ++i)
        slots.push_back({static_cast<uint8_t>(rng() % 5), static_cast<uint32_t>(1000u + (rng() % 80u)),
                         static_cast<uint32_t>(1u + (rng() % 20u))});

    ReservationLedger ledger;
    constexpr int kPasses = 300;
    uint64_t legacySum = 0;
    uint64_t indexedSum = 0;

    auto t0 = std::chrono::steady_clock::now();
    for (int p = 0; p < kPasses; ++p)
    {
        for (uint32_t e = 1000; e < 1080; ++e)
        {
            // Legacy path: copies snapshot + runs full scan per reagent.
            auto copiedSlots = slots;
            auto copiedPolicies = policies;
            legacySum += ledger.AvailableFor(1, 100, e, true, copiedSlots, copiedPolicies, 0, 100);
        }
    }
    auto t1 = std::chrono::steady_clock::now();

    auto t2 = std::chrono::steady_clock::now();
    for (int p = 0; p < kPasses; ++p)
    {
        IndexedBankContext idx = IndexedBankContext::Build(1, 100, 1, true, slots, policies);
        auto reservedMap = ledger.SnapshotReservedByOthers(1, 100, 100);
        for (uint32_t e = 1000; e < 1080; ++e)
        {
            auto rit = reservedMap.find(e);
            uint32_t const otherRes = rit != reservedMap.end() ? rit->second : 0;
            indexedSum += idx.AvailableFor(e, 0, otherRes);
        }
    }
    auto t3 = std::chrono::steady_clock::now();

    assert(legacySum == indexedSum);
    double const legacyUs = std::chrono::duration<double, std::micro>(t1 - t0).count();
    double const indexedUs = std::chrono::duration<double, std::micro>(t3 - t2).count();
    double const speedup = legacyUs / std::max(1.0, indexedUs);
    std::cout << "BENCH_BANK legacy_us=" << legacyUs << " indexed_us=" << indexedUs
              << " speedup=" << speedup << "x\n";
    assert(speedup > 2.0);
}

static void TestSoulboundProfessionToolCanonicalKeeper()
{
    InventoryEvalContext single = InventoryEvalContext::Build(1644, 10, {}, false, false);
    single.RecordSoulboundTool(6218, 1001);
    assert(!single.IsDuplicateSoulboundTool(6218, 1001));  // single copy is NEVER a duplicate
    assert(!single.IsDuplicateSoulboundTool(6218, 0));     // invalid guid fails closed
    assert(!single.IsDuplicateSoulboundTool(9999, 1001));  // unknown entry fails closed

    // Fizzlespark case: 11 Runed Copper Rods (6218) recorded in unsorted GUID order.
    InventoryEvalContext dup = InventoryEvalContext::Build(1644, 2, {}, false, false);
    for (std::uint64_t g : {5050ULL, 5010ULL, 5099ULL, 5001ULL, 5020ULL, 5030ULL,
                            5040ULL, 5060ULL, 5070ULL, 5080ULL, 5090ULL})
        dup.RecordSoulboundTool(6218, g);
    assert(!dup.IsDuplicateSoulboundTool(6218, 5001ULL));  // lowest GUID is canonical keeper
    for (std::uint64_t g : {5010ULL, 5020ULL, 5030ULL, 5040ULL, 5050ULL,
                            5060ULL, 5070ULL, 5080ULL, 5090ULL, 5099ULL})
        assert(dup.IsDuplicateSoulboundTool(6218, g));     // all 10 extras are duplicates
}

int main()
{
    TestInventoryContextAndThresholdTransition();
    TestIndexedBankEquivalenceAndFreshness();
    TestRandomizedEquivalence();
    TestSoulboundProfessionToolCanonicalKeeper();
    RunMicroBenchmark();
    std::cout << "ISSUE45_TESTS_PASS\n";
    return 0;
}
"""


def test_native_eval_context_and_benchmark() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "test_issue45.cpp"
        exe = Path(tmp) / "test_issue45"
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
        assert compile_res.returncode == 0, f"Compile failed:\n{compile_res.stderr}"
        run_res = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
        assert run_res.returncode == 0, f"Test failed:\n{run_res.stdout}\n{run_res.stderr}"
        assert "ISSUE45_TESTS_PASS" in run_res.stdout
        assert "BENCH_BANK" in run_res.stdout
        print(run_res.stdout.strip())


def test_cpp_wiring_and_mutation_invalidation() -> None:
    brain_cpp = (BOT_DIR / "CompanionBrain.cpp").read_text(encoding="utf-8")
    duty_cpp = (BOT_DIR / "CompanionDuty.cpp").read_text(encoding="utf-8")
    bank_action_cpp = (ACTIONS_DIR / "GuildBankAction.cpp").read_text(encoding="utf-8")
    craft_cpp = (BOT_DIR / "CompanionCraft.cpp").read_text(encoding="utf-8")

    # ClassifyItem reuses valid InventoryEvalContext
    assert "BuildInventoryEvalContext(Player* bot)" in brain_cpp
    assert "CompanionEvalContext::InventoryEvalContext const* invCtx" in brain_cpp
    assert "evalCtx.RecordSoulboundTool(" in brain_cpp
    assert "ctx->IsDuplicateSoulboundTool(" in brain_cpp
    assert "destroyed duplicate soulbound tool" in duty_cpp

    # Duty loops reuse context and invalidate after mutations
    assert "auto const evalInvCtx = CompanionBrain::BuildInventoryEvalContext(bot);" in duty_cpp
    assert "invCtx.Invalidate();" in duty_cpp
    assert "uint64 CompanionDuty::BankSnapshotVersion(uint32 guildId)" in duty_cpp

    # GuildBankAction invalidates context after verified deposit
    assert "invCtx.Invalidate();" in bank_action_cpp

    # ChooseRecipe builds IndexedBankContext once and checks freshness; TryReserveRecipe still uses live snapshot
    assert "BuildIndexedBankContext(bot)" in craft_cpp
    assert "CompanionDuty::BankSnapshotVersion(guildId)" in craft_cpp
    assert "SnapshotReservedByOthers" in craft_cpp
    assert "BuildBankPolicySnapshot(bot, guild, slots, policies)" in craft_cpp


class TestIssue45EvalContext(unittest.TestCase):
    def test_native_eval_context_and_benchmark(self) -> None:
        test_native_eval_context_and_benchmark()

    def test_cpp_wiring_and_mutation_invalidation(self) -> None:
        test_cpp_wiring_and_mutation_invalidation()


if __name__ == "__main__":
    unittest.main()
