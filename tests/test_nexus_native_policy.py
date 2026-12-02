"""Nexus native policy tests (Issues #32, #34, #51): C++17 harness over CompanionWorkOrderLogic.h.

Evidence level: native-header logic compiled with g++ -Wall -Wextra -Werror. This does NOT compile
CompanionLife.cpp / CompanionCraft.cpp (they need AzerothCore); it proves the pure policy those files call.
"""
from __future__ import annotations

import shutil
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"

NOW = 10_000_000
DAY = 86400

# (name, status, crafter, produced, transferred, received, created_at, updated_at, expected_expire)
ROWS = [
    ("open_fresh", "open", 0, 0, 0, 0, NOW - 1 * DAY, NOW - 1 * DAY, 0),
    ("open_old", "open", 0, 0, 0, 0, NOW - 3 * DAY, NOW - 3 * DAY, 1),
    ("claimed_recent_old_created", "claimed", 20, 0, 0, 0, NOW - 5 * DAY, NOW - 1 * DAY, 0),
    ("claimed_idle_8d", "claimed", 20, 0, 0, 0, NOW - 9 * DAY, NOW - 8 * DAY, 1),
    ("claimed_held_product_8d", "claimed", 20, 5, 0, 0, NOW - 9 * DAY, NOW - 8 * DAY, 0),
    ("claimed_held_product_15d", "claimed", 20, 5, 0, 0, NOW - 20 * DAY, NOW - 15 * DAY, 1),
    ("claimed_partial_received", "claimed", 20, 5, 5, 3, NOW - 30 * DAY, NOW - 30 * DAY, 0),
    ("delivered_old", "delivered", 20, 5, 5, 5, NOW - 30 * DAY, NOW - 30 * DAY, 0),
    ("admin_closed_old", "admin_closed", 20, 0, 0, 0, NOW - 30 * DAY, NOW - 30 * DAY, 0),
]

HARNESS = r'''
#include "CompanionWorkOrderLogic.h"
#include <cassert>
#include <iostream>
using namespace CompanionWorkOrderLogic;

static OrderState Mk(std::uint64_t id, std::uint32_t req, std::uint32_t item, std::uint32_t qty,
                     std::string story = "", std::string status = "open", std::uint32_t crafter = 0)
{
    OrderState wo; wo.id = id; wo.requesterGuid = req; wo.itemEntry = item; wo.quantity = qty;
    wo.story = story; wo.status = status; wo.crafterGuid = crafter; wo.createdAt = 100; wo.updatedAt = 100;
    return wo;
}

int main(int argc, char** argv)
{
    if (argc > 1)  // matrix mode: read rows, print decisions and the SQL predicate
    {
        std::uint32_t now = std::stoul(argv[1]);
        std::cout << "WHERE " << ExpirySqlWhere(now) << "\n";
        std::string name, status;
        std::uint32_t crafter, produced, transferred, received, created, updated;
        while (std::cin >> name >> status >> crafter >> produced >> transferred >> received >> created >> updated)
        {
            OrderState wo; wo.id = 1; wo.status = status; wo.crafterGuid = crafter; wo.producedQty = produced;
            wo.transferredQty = transferred; wo.receivedQty = received; wo.createdAt = created; wo.updatedAt = updated;
            std::cout << name << " " << (ShouldExpire(wo, now) ? 1 : 0) << "\n";
        }
        return 0;
    }

    // Synthetic provenance and slot policy (#51)
    assert(IsSyntheticOrder("[Auto] Wonky needs Copper Bars."));
    assert(!IsSyntheticOrder("[Gear] Wonky needs boots"));
    assert(SyntheticSlots(0, 0, 4) == 2);   // capped at SYNTHETIC_MAX_OPEN
    assert(SyntheticSlots(3, 0, 4) == 1);   // real demand fills first
    assert(SyntheticSlots(4, 0, 4) == 0);   // real demand meets target
    assert(SyntheticSlots(6, 0, 4) == 0);
    assert(SyntheticSlots(1, 2, 4) == 0);   // already at synthetic cap
    assert(SyntheticSlots(2, 1, 4) == 1);   // room 1 (4-2-1) and cap room 1
    assert(SyntheticSlots(0, 1, 4) == 1);

    // Genuine remaining quantity (#32)
    Tracker tr;
    OrderState gear = Mk(1, 10, 118, 5, "Wonky [Gear] boots");
    OrderState plain = Mk(2, 11, 118, 3, "Kelda wants potions");
    OrderState synth = Mk(3, 12, 118, 5, "[Auto] Aldric needs potions");
    OrderState mats = Mk(4, 13, 118, 7, "[Mats] herbs");
    OrderState claimedOther = Mk(5, 14, 118, 9, "Bram wants potions", "claimed", 99);
    OrderState claimedMine = Mk(6, 15, 118, 4, "Bram wants potions", "claimed", 20);
    claimedMine.producedQty = 1;
    OrderState selfOrder = Mk(7, 20, 118, 8, "Kelda wants potions");
    OrderState closed = Mk(8, 16, 118, 6, "ghost", STATUS_ADMIN_CLOSED, 20);
    OrderState other = Mk(9, 17, 999, 6, "other item");
    tr.LoadOrders({gear, plain, synth, mats, claimedOther, claimedMine, selfOrder, closed, other});
    // gear 5 + plain 3 + claimedMine (4-1)=3 = 11; excludes synth, mats, other crafter's claim, self order, admin_closed
    assert(tr.GenuineCraftRemaining(20, 118) == 11);
    assert(tr.GenuineCraftRemaining(20, 999) == 6);
    assert(tr.GenuineCraftRemaining(20, 555) == 0);
    assert(tr.GenuineCraftRemaining(20, 118, [](std::uint32_t r) { return r != 10; }) == 6);
    std::uint32_t real = 0, syn = 0;
    tr.CountActive(real, syn);
    assert(syn == 1);
    assert(real == 7);  // gear, plain, mats, claimedOther, claimedMine, selfOrder, other; admin_closed is inactive
    return 0;
}
'''


@unittest.skipUnless(shutil.which("g++"), "g++ not available")
class TestNexusNativePolicy(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        src = Path(cls.tmp.name) / "t.cpp"
        src.write_text(HARNESS)
        cls.exe = Path(cls.tmp.name) / "t"
        comp = subprocess.run(
            ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(cls.exe)],
            capture_output=True, text=True,
        )
        assert comp.returncode == 0, comp.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_pure_policy_assertions(self) -> None:
        run = subprocess.run([str(self.exe)], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)

    def test_expiry_policy_and_sql_predicate_agree(self) -> None:
        stdin = "".join(
            f"{n} {st} {cr} {p} {t} {r} {c} {u}\n" for n, st, cr, p, t, r, c, u, _ in ROWS
        )
        run = subprocess.run([str(self.exe), str(NOW)], input=stdin, capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stderr)
        lines = run.stdout.strip().splitlines()
        where = lines[0].removeprefix("WHERE ")
        native = {ln.split()[0]: int(ln.split()[1]) for ln in lines[1:]}

        con = sqlite3.connect(":memory:")
        con.execute(
            "CREATE TABLE w (name TEXT, status TEXT, crafter_guid INT, produced_qty INT, transferred_qty INT, "
            "received_qty INT, created_at INT, updated_at INT)"
        )
        con.executemany(
            "INSERT INTO w VALUES (?,?,?,?,?,?,?,?)", [r[:8] for r in ROWS]
        )
        # the production UPDATE is limited to open/claimed rows; the predicate itself already is
        sql_expired = {r[0] for r in con.execute(f"SELECT name FROM w WHERE {where}")}
        for name, *_rest, expected in ROWS:
            self.assertEqual(native[name], expected, f"native policy for {name}")
            self.assertEqual(name in sql_expired, bool(expected), f"SQL predicate for {name}")

    def test_native_sources_use_the_policy(self) -> None:
        life = (BOT / "CompanionLife.cpp").read_text()
        craft = (BOT / "CompanionCraft.cpp").read_text()
        self.assertIn("ExpirySqlWhere(now)", life)
        self.assertIn("SyntheticSlots(", life)
        self.assertIn("SYNTHETIC_TAG", life)
        self.assertIn("GenuineCraftRemaining(low, product)", craft)
        self.assertIn("if (gearOrdered)\n            r.rank += 400.0f;", craft)


if __name__ == "__main__":
    unittest.main()
