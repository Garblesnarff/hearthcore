"""Issue #34 (including consolidated #58): Preserve active work orders and reconcile exact order IDs
across native C++ and Python state.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

from hearthcore import bridge
from hearthcore.memory import MemoryEngine

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
LIFE_CPP = BOT_DIR / "CompanionLife.cpp"
BRIDGE_PY = ROOT / "hearthcore" / "bridge.py"
QM_PY = ROOT / "hearthcore" / "quartermaster.py"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionWorkOrderLogic.h"

#include <cassert>
#include <iostream>
#include <string>
#include <vector>

using namespace CompanionWorkOrderLogic;

static void TestOldActivePlusOver40HistoryAndRestart()
{
    std::vector<OrderState> loaded;
    // Old active order #1
    OrderState oldActive;
    oldActive.id = 1;
    oldActive.requesterGuid = 10;
    oldActive.requesterName = "Req10";
    oldActive.itemEntry = 2840;
    oldActive.itemName = "Copper Bar";
    oldActive.quantity = 10;
    oldActive.status = "open";
    oldActive.revision = 1;
    oldActive.createdAt = 1000;
    oldActive.updatedAt = 1000;
    loaded.push_back(oldActive);

    // 50 newer historical delivered/expired rows
    for (std::uint64_t i = 2; i <= 51; ++i)
    {
        OrderState hist;
        hist.id = i;
        hist.requesterGuid = 11;
        hist.itemEntry = 118;
        hist.quantity = 5;
        hist.status = (i % 2 == 0) ? "delivered" : "expired";
        hist.revision = 2;
        hist.createdAt = 2000 + static_cast<std::uint32_t>(i);
        hist.updatedAt = 2000 + static_cast<std::uint32_t>(i);
        loaded.push_back(hist);
    }

    Tracker tracker;
    tracker.LoadOrders(loaded, /*maxPersistedAttemptId=*/77);

    // Old active order #1 MUST remain visible despite >40 newer history rows.
    std::uint32_t outEntry = 0;
    assert(tracker.HasOpenOrderById(1, 20, outEntry));
    assert(outEntry == 2840);
    assert(tracker.HasOpenOrderFor(2840, 20));

    // Duplicate admission reports exact existingOrderId and blocked reason.
    std::string reason;
    std::uint64_t existingId = 0;
    assert(!tracker.CanAdmitNewOrder(10, 2840, MAX_ACTIVE_WORK_ORDERS, reason, existingId));
    assert(reason == "duplicate_active_order");
    assert(existingId == 1);

    // Explicit admission cap blocks overflow cleanly.
    assert(!tracker.CanAdmitNewOrder(99, 9999, /*maxActive=*/1, reason, existingId));
    assert(reason == "active_order_cap_reached");
    assert(existingId == 0);
}

static void TestProgressAwareTimeoutAndSafeRelease()
{
    std::uint32_t const now = 500000;

    // 1. Unclaimed open order > 48h -> Expire.
    OrderState oldOpen;
    oldOpen.id = 10;
    oldOpen.status = "open";
    oldOpen.createdAt = now - OPEN_ORDER_EXPIRY_SEC - 10;
    oldOpen.updatedAt = oldOpen.createdAt;
    assert(EvaluateOrderTimeout(oldOpen, now) == TimeoutAction::Expire);

    // 2. Claimed zero-progress order idle > 6h within 48h -> ReleaseStaleClaim back to open.
    OrderState staleClaim;
    staleClaim.id = 11;
    staleClaim.crafterGuid = 55;
    staleClaim.crafterName = "Brannoc";
    staleClaim.attemptId = 9;
    staleClaim.status = "claimed";
    staleClaim.producedQty = 0;
    staleClaim.createdAt = now - 30000;
    staleClaim.updatedAt = now - CLAIM_STALE_RELEASE_SEC - 60;
    assert(EvaluateOrderTimeout(staleClaim, now) == TimeoutAction::ReleaseStaleClaim);

    // 2b. Claimed [Mats] order pinned to a holder must NOT have its holder wiped by ReleaseStaleClaim.
    OrderState matsClaim = staleClaim;
    matsClaim.id = 14;
    matsClaim.story = "[Mats] Copper Ore for Brannoc";
    assert(EvaluateOrderTimeout(matsClaim, now) == TimeoutAction::None);

    // 3. Legitimate in-progress claimed order past 48h createdAt, but updated recently (< 24h) -> MUST NOT expire!
    OrderState activeProgress;
    activeProgress.id = 12;
    activeProgress.crafterGuid = 55;
    activeProgress.status = "claimed";
    activeProgress.producedQty = 3;
    activeProgress.quantity = 5;
    activeProgress.createdAt = now - OPEN_ORDER_EXPIRY_SEC - 3600;
    activeProgress.updatedAt = now - 3600;  // active 1h ago
    assert(EvaluateOrderTimeout(activeProgress, now) == TimeoutAction::None);

    // 4. Stalled claimed order past 48h createdAt AND > 24h idle -> Expire.
    OrderState stalledClaim = activeProgress;
    stalledClaim.id = 13;
    stalledClaim.updatedAt = now - CLAIMED_STALL_EXPIRY_SEC - 60;
    assert(EvaluateOrderTimeout(stalledClaim, now) == TimeoutAction::Expire);

    // ApplyTimeoutRevalidation is idempotent.
    Tracker t;
    t.LoadOrders({oldOpen, staleClaim, activeProgress, stalledClaim});
    auto changed1 = t.ApplyTimeoutRevalidation(now);
    assert(changed1.size() == 3);
    auto changed2 = t.ApplyTimeoutRevalidation(now);
    assert(changed2.empty());

    // Verify staleClaim #11 was cleanly released back to open with cleared crafter & bumped revision.
    bool found11 = false;
    bool found12 = false;
    for (auto const& wo : t.Orders())
    {
        if (wo.id == 11)
        {
            found11 = true;
            assert(wo.status == "open");
            assert(wo.crafterGuid == 0);
            assert(wo.attemptId == 0);
            assert(wo.revision == 2);
        }
        if (wo.id == 12)
        {
            found12 = true;
            assert(wo.status == "claimed");
            assert(wo.producedQty == 3);
        }
    }
    assert(found11 && found12);
}

int main()
{
    TestOldActivePlusOver40HistoryAndRestart();
    TestProgressAwareTimeoutAndSafeRelease();
    std::cout << "ALL_ISSUE34_CPP_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue34WorkOrderReconcile(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_active_order_preservation_and_timeout_revalidation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue34.cpp"
            exe = pathlib.Path(td) / "test_issue34"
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
            self.assertIn("ALL_ISSUE34_CPP_TESTS_PASSED", run.stdout)

    def test_20_open_orders_intention_on_oldest_stays_open_until_observed_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryEngine(pathlib.Path(td) / "memory.db")
            now_ts = 1_700_000_000
            comp = {"slug": "brannoc", "skills": {164: (100, 150)}}

            # Record a work_order intention on the oldest order (#1) out of 20 open orders (#1..#20).
            mem.record_plan_intention(
                "brannoc",
                {"primary_goal_id": "guild_order:1"},
                "Craft Copper Bar x10 for Order #1",
                now_ts,
            )
            self.assertEqual(mem.list_open_work_order_intention_ids("brannoc"), {1})

            # Simulate a bounded view containing ONLY the 16 newest orders (#5..#20), missing #1!
            bounded_open_ids = set(range(5, 21))

            # 1. Absence from bounded view (order_statuses=None or missing #1) MUST NOT close intention #1.
            open_items = mem.reconcile_intentions(comp, bounded_open_ids, now_ts + 60, order_statuses=None)
            self.assertTrue(any(it["target_key"] == "order:1" for it in open_items))
            self.assertEqual(mem.list_open_work_order_intention_ids("brannoc"), {1})

            open_items2 = mem.reconcile_intentions(comp, bounded_open_ids, now_ts + 120, order_statuses={5: "open"})
            self.assertTrue(any(it["target_key"] == "order:1" for it in open_items2))

            # 2. Observed 'open' or 'claimed' status keeps intention #1 open.
            open_items3 = mem.reconcile_intentions(comp, bounded_open_ids, now_ts + 180, order_statuses={1: "claimed"})
            self.assertTrue(any(it["target_key"] == "order:1" for it in open_items3))

            # 3. Observed terminal 'delivered' closes intention #1 as completed.
            open_items4 = mem.reconcile_intentions(comp, bounded_open_ids, now_ts + 240, order_statuses={1: "delivered"})
            self.assertFalse(any(it["target_key"] == "order:1" for it in open_items4))
            self.assertEqual(mem.list_open_work_order_intention_ids("brannoc"), set())
            done = mem.recent_completed_intentions(5)
            self.assertTrue(any("Order #1 delivered" in d["evidence"] for d in done))

    def test_expired_order_closes_intention_as_expired_not_completed(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            mem = MemoryEngine(pathlib.Path(td) / "memory.db")
            now_ts = 1_700_000_000
            comp = {"slug": "brannoc", "skills": {164: (100, 150)}}
            mem.record_plan_intention(
                "brannoc",
                {"primary_goal_id": "guild_order:42"},
                "Craft Order #42",
                now_ts,
            )
            mem.reconcile_intentions(comp, set(), now_ts + 60, order_statuses={42: "expired"})
            self.assertEqual(mem.list_open_work_order_intention_ids("brannoc"), set())
            # Must NOT be reported as completed/delivered!
            done = mem.recent_completed_intentions(5)
            self.assertFalse(any("Order #42" in d["evidence"] for d in done))

    def test_fetch_work_order_statuses_has_no_row_limit(self) -> None:
        seen_sql: list[str] = []

        def fake_sql(sql: str):
            seen_sql.append(sql)
            return [["1", "open"], ["2", "delivered"], ["20", "expired"]]

        statuses = bridge.fetch_work_order_statuses({1, 2, 20, 999}, sql_exec=fake_sql)
        self.assertEqual(statuses, {1: "open", 2: "delivered", 20: "expired", 999: "missing"})
        self.assertEqual(len(seen_sql), 1)
        self.assertNotIn("LIMIT", seen_sql[0].upper())
        self.assertIn("WHERE id IN (1, 2, 20, 999)", seen_sql[0])

    def test_no_truncated_active_work_order_queries_in_python_or_cpp(self) -> None:
        bridge_text = BRIDGE_PY.read_text(encoding="utf-8")
        qm_text = QM_PY.read_text(encoding="utf-8")
        life_text = LIFE_CPP.read_text(encoding="utf-8")

        self.assertNotIn("WHERE status IN ('open','claimed') ORDER BY id DESC LIMIT 16", bridge_text)
        self.assertNotIn("ORDER BY id DESC LIMIT 30", qm_text)
        self.assertIn("gOrderTracker.CanAdmitNewOrder(", life_text)
        self.assertIn("CLAIM_STALE_RELEASE_SEC", life_text)
        self.assertIn("CLAIMED_STALL_EXPIRY_SEC", life_text)
        self.assertIn("story NOT LIKE '%[Mats]%'", life_text)


if __name__ == "__main__":
    unittest.main()
