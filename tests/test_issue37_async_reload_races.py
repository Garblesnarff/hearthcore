"""Issue #37: Prevent stale DB reloads and async writes from overwriting native guild state.

Compiles and runs pure C++17 tests against CompanionStateMergeLogic.h with -Wall -Wextra -Werror,
and verifies native wiring in CompanionLife.cpp and CompanionBrain.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
HEADER = BOT_DIR / "CompanionStateMergeLogic.h"
LIFE_CPP = BOT_DIR / "CompanionLife.cpp"
BRAIN_CPP = BOT_DIR / "CompanionBrain.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionStateMergeLogic.h"

#include <cassert>
#include <iostream>
#include <string>
#include <unordered_map>
#include <vector>

using namespace CompanionStateMergeLogic;
using namespace CompanionWorkOrderLogic;

static void TestRelationStaleReloadAndConcurrentBumps()
{
    RelationStore store;

    // Initial startup load from DB (simulates restart).
    std::unordered_map<std::uint64_t, RelationRecord> initialDb;
    initialDb[1001] = RelationRecord{20, 3, 1, 2, 0, 10, "Old boss", 1000};
    store.MergeReload(initialDb, store.BeginReload(), 1005);
    auto const* r0 = store.Find(1001);
    assert(r0 && r0->runsTogether == 3 && r0->affinity == 10);

    // Reload begins at t=1010 (captures reloadSeq before DB SELECT).
    std::uint64_t const reloadSeq = store.BeginReload();

    // Two concurrent local bumps occur while ReloadAll is querying DB (simulates delayed/out-of-order async writes).
    store.ApplyLocalBump(1001, 20, RelationDelta{1, 0, 0, 0, 2, "Quest together"}, 1011);
    store.ApplyLocalBump(1001, 20, RelationDelta{0, 0, 1, 0, 5, "Delivered order"}, 1012);
    // Brand-new pair created locally whose async INSERT has not landed yet.
    store.ApplyLocalBump(2002, 30, RelationDelta{1, 0, 0, 0, 4, "First dungeon"}, 1012);

    // Stale DB snapshot from t=1010 arrives (affinity=10, runs=3, missing pair 2002).
    store.MergeReload(initialDb, reloadSeq, 1013);

    auto const* r1 = store.Find(1001);
    assert(r1 != nullptr);
    assert(r1->runsTogether == 4);
    assert(r1->helpGiven == 3);
    assert(r1->affinity == 17);
    assert(r1->lastEvent == "Delivered order");
    assert(r1->updatedAt == 1012);

    auto const* r2 = store.Find(2002);
    assert(r2 != nullptr);
    assert(r2->runsTogether == 1);
    assert(r2->affinity == 4);

    // Negative affinity delta during reload must also NOT be reversed by stale higher DB value.
    std::uint64_t const reloadSeq2 = store.BeginReload();
    store.ApplyLocalBump(1001, 20, RelationDelta{0, 0, 0, 1, -3, "Loot contest"}, 1020);
    std::unordered_map<std::uint64_t, RelationRecord> staleHighDb;
    staleHighDb[1001] = RelationRecord{20, 4, 1, 3, 0, 17, "Delivered order", 1012};
    store.MergeReload(staleHighDb, reloadSeq2, 1021);
    auto const* r3 = store.Find(1001);
    assert(r3 != nullptr);
    assert(r3->lootContests == 1);
    assert(r3->affinity == 14);
    assert(r3->lastEvent == "Loot contest");

    // Once grace expires and DB has caught up (or moved ahead), reload converges cleanly to DB.
    std::unordered_map<std::uint64_t, RelationRecord> caughtUpDb;
    caughtUpDb[1001] = RelationRecord{20, 5, 1, 3, 1, 20, "External sync", 1200};
    store.MergeReload(caughtUpDb, store.BeginReload(), 1200);
    auto const* r4 = store.Find(1001);
    assert(r4 != nullptr);
    assert(r4->runsTogether == 5);
    assert(r4->affinity == 20);
    assert(r4->lastEvent == "External sync");
    // Unpersisted pair 2002 dropped once grace window elapsed and absent from DB.
    assert(store.Find(2002) == nullptr);

    // Startup race: local bump arrives BEFORE first DB row for pair 3003 is loaded.
    RelationStore startupStore;
    std::uint64_t const firstReload = startupStore.BeginReload();
    startupStore.ApplyLocalBump(3003, 40, RelationDelta{1, 0, 0, 0, 5, "Early quest"}, 2005);
    std::unordered_map<std::uint64_t, RelationRecord> firstDb;
    firstDb[3003] = RelationRecord{40, 10, 2, 4, 1, 50, "Pre-restart boss", 1900};
    startupStore.MergeReload(firstDb, firstReload, 2006);
    auto const* r5 = startupStore.Find(3003);
    assert(r5 != nullptr);
    assert(r5->runsTogether == 11);
    assert(r5->affinity == 55);
    assert(r5->lastEvent == "Early quest");
}

static void TestEventQueueMerge()
{
    std::unordered_map<std::uint32_t, std::deque<EventEntry>> local;
    std::unordered_map<std::uint32_t, std::deque<EventEntry>> db;
    std::unordered_map<std::uint32_t, std::uint64_t> seqByGuid;

    EventEntry dbOld{"level_up", "Reached level 10", 0, 12, 900};
    EventEntry dbDup{"quest_done", "Finished Hogger", 0, 12, 1000};
    EventEntry prunedOld{"craft_done", "Pruned ancient craft", 0, 12, 500};
    EventEntry localPending{"work_order", "Delivered Linen Bag x1", 7, 1519, 1005};

    db[10] = {dbDup, dbOld};
    local[10] = {localPending, dbDup, prunedOld};
    seqByGuid[10] = 5;

    auto merged = MergeEventQueues(local, db, seqByGuid, /*reloadStartSeq=*/4, /*nowSec=*/1006, /*maxPerBot=*/10);
    assert(merged.count(10) == 1);
    auto const& q = merged[10];
    assert(q.size() == 3);
    assert(q[0] == localPending);
    assert(q[1] == dbDup);
    assert(q[2] == dbOld);
}

static void TestWorkOrderReloadMergePendingInsertAndExpiry()
{
    OrderState order1;
    order1.id = 101;
    order1.requesterGuid = 1;
    order1.crafterGuid = 2;
    order1.itemEntry = 4238;
    order1.quantity = 1;
    order1.producedQty = 1;
    order1.transferredQty = 1;
    order1.receivedQty = 1;
    order1.status = "delivered";
    order1.story = "Wants [Gear] Linen Bag";
    order1.revision = 3;
    order1.createdAt = 900;
    order1.updatedAt = 1010;

    // Newly inserted local order #102 during reload (not in dbOrders yet).
    OrderState order2;
    order2.id = 102;
    order2.requesterGuid = 3;
    order2.itemEntry = 2840;
    order2.quantity = 10;
    order2.status = "open";
    order2.revision = 1;
    order2.createdAt = 1012;
    order2.updatedAt = 1012;

    // Order #103 claimed locally at rev 2, but expired in DB at rev 3.
    OrderState order3Local;
    order3Local.id = 103;
    order3Local.requesterGuid = 4;
    order3Local.crafterGuid = 5;
    order3Local.itemEntry = 118;
    order3Local.quantity = 5;
    order3Local.status = "claimed";
    order3Local.revision = 2;
    order3Local.createdAt = 100;
    order3Local.updatedAt = 1005;

    std::vector<OrderState> current = {order1, order2, order3Local};
    std::unordered_map<std::uint64_t, std::uint64_t> localSeq = {{101, 10}, {102, 11}, {103, 8}};

    // Stale DB snapshot: order1 still 'claimed' rev 2, order2 missing, order3 'expired' rev 3.
    OrderState order1Stale = order1;
    order1Stale.status = "claimed";
    order1Stale.receivedQty = 0;
    order1Stale.revision = 2;

    OrderState order3Expired = order3Local;
    order3Expired.status = "expired";
    order3Expired.revision = 3;
    order3Expired.updatedAt = 1015;

    std::vector<OrderState> dbOrders = {order1Stale, order3Expired};
    auto merged = MergeWorkOrders(current, dbOrders, localSeq, /*reloadStartSeq=*/9, /*nowSec=*/1015);

    std::unordered_map<std::uint64_t, OrderState> byId;
    for (auto const& o : merged)
    {
        assert(byId.count(o.id) == 0);  // no duplicates
        byId[o.id] = o;
    }

    // 1. Confirmed delivered order #101 must NOT regress to stale claimed.
    assert(byId.count(101) == 1);
    assert(byId[101].status == "delivered");
    assert(byId[101].revision == 3);

    // 2. Pending newly-inserted order #102 must be preserved across reload.
    assert(byId.count(102) == 1);
    assert(byId[102].status == "open");

    // 3. Authoritative DB expiration on #103 (rev 3 > rev 2) must win.
    assert(byId.count(103) == 1);
    assert(byId[103].status == "expired");
    assert(byId[103].revision == 3);

    // 4. UpsertOrderDedup must never create duplicate IDs if ReloadAll already loaded #102.
    UpsertOrderDedup(merged, order2);
    int count102 = 0;
    for (auto const& o : merged)
        if (o.id == 102)
            ++count102;
    assert(count102 == 1);
}

static void TestDuplicateCallbackIdempotency()
{
    Tracker tracker;
    OrderState wo;
    wo.id = 500;
    wo.requesterGuid = 10;
    wo.requesterName = "Req";
    wo.itemEntry = 4238;
    wo.itemName = "Linen Bag";
    wo.quantity = 1;
    wo.status = "open";
    wo.revision = 1;
    tracker.LoadOrders({wo});

    auto sameGuild = [](std::uint32_t) { return true; };
    auto canAccess = [](std::uint32_t, std::uint8_t) { return true; };

    auto prod1 = tracker.RecordProduction(20, "Crafter", 4238, 1, 500, true, sameGuild, /*cb=*/9001, 1000);
    assert(prod1.ok && prod1.stateChanged && prod1.order.producedQty == 1);
    auto prodDup = tracker.RecordProduction(20, "Crafter", 4238, 1, 500, true, sameGuild, /*cb=*/9001, 1001);
    assert(prodDup.duplicate && !prodDup.stateChanged);

    auto del1 = tracker.RecordBankDelivery(20, 4238, 1, 1, 0, true, sameGuild, canAccess, /*cb=*/9002, 1002);
    assert(del1.ok && del1.completedNow && del1.order.status == "delivered");
    auto delDup = tracker.RecordBankDelivery(20, 4238, 1, 1, 0, true, sameGuild, canAccess, /*cb=*/9002, 1003);
    assert(delDup.duplicate && !delDup.stateChanged && !delDup.completedNow);
}

static void TestProposalLifecycleAndTombstones()
{
    assert(CanTransitionProposal("proposed", "accepted"));
    assert(CanTransitionProposal("proposed", "executing"));
    assert(CanTransitionProposal("executing", "completed"));
    assert(CanTransitionProposal("executing", "interrupted"));
    assert(CanTransitionProposal("accepted", "expired"));

    // Regressions and terminal revivals must be rejected.
    assert(!CanTransitionProposal("executing", "proposed"));
    assert(!CanTransitionProposal("executing", "accepted"));
    assert(!CanTransitionProposal("completed", "executing"));
    assert(!CanTransitionProposal("expired", "executing"));
    assert(!CanTransitionProposal("interrupted", "completed"));
    assert(!CanTransitionProposal("rejected", "proposed"));

    BoundedIdSet terminalIds;
    terminalIds.Insert(77);
    assert(ShouldIgnoreLoadedProposal(77, "executing", 2000, 1000, terminalIds));
    assert(ShouldIgnoreLoadedProposal(78, "completed", 2000, 1000, terminalIds));
    assert(ShouldIgnoreLoadedProposal(79, "executing", 999, 1000, terminalIds));   // expired
    assert(!ShouldIgnoreLoadedProposal(80, "executing", 2000, 1000, terminalIds)); // valid active
}

int main()
{
    TestRelationStaleReloadAndConcurrentBumps();
    TestEventQueueMerge();
    TestWorkOrderReloadMergePendingInsertAndExpiry();
    TestDuplicateCallbackIdempotency();
    TestProposalLifecycleAndTombstones();
    std::cout << "ALL_ISSUE37_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue37AsyncReloadRaces(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_state_merge_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue37.cpp"
            exe = pathlib.Path(td) / "test_issue37"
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
            self.assertIn("ALL_ISSUE37_TESTS_PASSED", run.stdout)

    def test_companion_life_uses_atomic_relation_sql_and_epoch_merge(self) -> None:
        text = LIFE_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "CompanionStateMergeLogic.h"', text)
        self.assertIn("`runs_together` = `runs_together` + {}", text)
        self.assertIn("`affinity` = `affinity` + {}", text)
        self.assertIn("GREATEST(`updated_at`, {})", text)
        self.assertIn("gRelationStore.BeginReload()", text)
        self.assertIn("gRelationStore.MergeReload(rels, reloadRelSeq, now)", text)
        self.assertIn("CompanionStateMergeLogic::MergeEventQueues(", text)
        self.assertIn("CompanionStateMergeLogic::MergeWorkOrders(", text)
        self.assertIn("CompanionStateMergeLogic::UpsertOrderDedup(", text)

    def test_companion_brain_tombstones_terminal_proposals_and_sync_completes(self) -> None:
        text = BRAIN_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "CompanionStateMergeLogic.h"', text)
        self.assertIn("gTerminalPropIds.Insert(propId)", text)
        self.assertIn("gTerminalPropIds.Insert(proposalId)", text)
        self.assertIn("CompanionStateMergeLogic::ShouldIgnoreLoadedProposal(", text)
        self.assertIn("CompanionStateMergeLogic::CanTransitionProposal(", text)
        # MarkProposalCompleted must persist synchronously via DirectExecute, allow 'proposed' in WHERE,
        # and confirm DB status == 'completed' before returning true.
        idx = text.find("bool CompanionBrain::MarkProposalCompleted(")
        self.assertNotEqual(idx, -1)
        fn_body = text[idx : idx + 2600]
        self.assertIn("CharacterDatabase.DirectExecute(", fn_body)
        self.assertIn("status IN ('proposed', 'accepted', 'executing')", fn_body)
        self.assertIn("SELECT `status` FROM `companion_proposals` WHERE `id` = {}", fn_body)
        self.assertIn('dbStatus == "completed"', fn_body)


if __name__ == "__main__":
    unittest.main()
