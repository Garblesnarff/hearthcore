"""Issue #46: the daily crafting vendor budget survives a restart because it is read from the ledger."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

BOT = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src" / "Bot"

HARNESS = r"""
#include <cstdio>
#include "CompanionSpendLogic.h"
#define CHECK(e) if (!(e)) { std::printf("FAIL line %d: %s\n", __LINE__, #e); return 1; }
using namespace CompanionSpend;
int main()
{
    // allowance: 5 gold at level 20+, scaled below, never negative
    CHECK(CapCopper(5.0f, 60) == 50000 && CapCopper(5.0f, 20) == 50000);
    CHECK(CapCopper(5.0f, 10) == 25000 && CapCopper(5.0f, 1) == 2500 && CapCopper(5.0f, 0) == 0);
    CHECK(CapCopper(-3.0f, 60) == 0 && CapCopper(0.0f, 60) == 0);
    // day is the UTC epoch day; boundaries
    CHECK(DayOf(86399) == 0 && DayOf(86400) == 1 && DayStartSec(DayOf(1700000000)) <= 1700000000);
    CHECK(DayStartSec(DayOf(1700000000)) + SECONDS_PER_DAY > 1700000000);

    // unknown budget is unavailable, not "nothing spent": nothing may be spent and nothing is added
    Budget b;
    CHECK(NeedsLoad(b, 19000) && Left(b, 19000, 50000) == 0 && !Add(b, 19000, 100));
    // a restart after spending: the ledger said 30000 copper were spent today
    CHECK(Load(b, 19000, 30000) && b.known && b.spent == 30000);
    CHECK(Left(b, 19000, 50000) == 20000);
    // a partial or failed purchase is only what the purse lost; zero adds nothing
    CHECK(Add(b, 19000, 0) && Left(b, 19000, 50000) == 20000);
    CHECK(Add(b, 19000, 5000) && Left(b, 19000, 50000) == 15000);
    // a second loader (race) cannot overwrite spending added since the first load
    CHECK(!Load(b, 19000, 30000) && b.spent == 35000);
    // overspend never wraps: left is zero
    CHECK(Add(b, 19000, 40000) && Left(b, 19000, 50000) == 0);
    // rollover: the next day needs a new load and starts from that day's ledger sum
    CHECK(NeedsLoad(b, 19001) && Left(b, 19001, 50000) == 0 && !Add(b, 19001, 5));
    CHECK(Load(b, 19001, 0) && Left(b, 19001, 50000) == 50000);
    // saturating add and load
    Budget big; Load(big, 1, 0xFFFFFFFFull * 4);
    CHECK(big.spent == 0xFFFFFFFFu && Left(big, 1, 50000) == 0);
    Budget near; Load(near, 1, 0xFFFFFFF0ull); CHECK(Add(near, 1, 100) && near.spent == 0xFFFFFFFFu);
    return 0;
}
"""


class CraftSpendTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(
                ["g++", "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(exe)],
                capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout)

    def test_craft_wiring(self):
        craft = (BOT / "CompanionCraft.cpp").read_text()
        self.assertIn('#include "CompanionSpendLogic.h"', craft)
        body = craft[craft.index("void EnsureSpendLoaded"):craft.index("CompanionCraft::Place CompanionCraft::NearestBank")]
        # one ledger read per bot per day, never while gMutex is held
        self.assertEqual(body.count("CharacterDatabase.Query("), 1)
        self.assertIn("action = 'spend'", body)
        self.assertIn("UNIX_TIMESTAMP(`time`) >=", body)
        load = body[:body.index("uint32 CompanionCraft::SpendLeft")]
        query_at = load.index("CharacterDatabase.Query(")
        self.assertEqual(load[:query_at].count("lock_guard"), 1)
        self.assertIn("}\n    uint64 fromLedger", load)  # the first lock scope is closed before the query
        # every counted purchase writes one ledger row, and the old in-memory-only counter is gone
        self.assertIn('RecordLedger(lowGuid, "spend", 0, copper, -1, "craft vendor")', body)
        self.assertNotIn("st.spent", craft)
        # low-level scaling and the cap are the shared rule
        self.assertIn("CompanionSpend::CapCopper(Option(\"AiPlayerbot.Companion.Craft.MaxVendorSpend\", 5.0f)", body)
        # the strategy still reports purchase cost to NoteSpend
        strat = (BOT.parent / "Ai/Base/Strategy/CompanionCraftStrategy.cpp").read_text()
        self.assertIn("CompanionCraft::NoteSpend(low, cost);", strat)

    def test_ledger_action_fits_the_schema(self):
        sql = (BOT.parents[2] / "ops/sql/companion_schema.sql").read_text()
        ledger = sql[sql.index("CREATE TABLE IF NOT EXISTS `companion_ledger`"):]
        ledger = ledger[:ledger.index("ENGINE=")]
        self.assertIn("`action` varchar(16)", ledger)
        self.assertIn("KEY `idx_companion_ledger_guid_time` (`guid`,`time`)", ledger)
        self.assertLessEqual(len("spend"), 16)


if __name__ == "__main__":
    unittest.main()
