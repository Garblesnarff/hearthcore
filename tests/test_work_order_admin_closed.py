"""Operator-closed work orders (status 'admin_closed') are terminal in the native reload merge.

Compiles and runs pure C++17 against CompanionStateMergeLogic.h with -Wall -Wextra -Werror.
Evidence level: native logic unit test only. Not linked into a worldserver, not run in game.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
CXX = shutil.which("g++") or shutil.which("clang++")

HARNESS = r"""
#include "CompanionStateMergeLogic.h"
#include <cassert>
#include <iostream>
#include <unordered_map>
#include <vector>

using namespace CompanionStateMergeLogic;
using namespace CompanionWorkOrderLogic;

static OrderState Order(std::uint64_t id, char const* status, std::uint32_t revision, std::uint32_t updatedAt)
{
    OrderState o;
    o.id = id;
    o.status = status;
    o.revision = revision;
    o.createdAt = 1000;
    o.updatedAt = updatedAt;
    return o;
}

int main()
{
    // admin_closed ranks as a terminal status, like expired and cancelled.
    assert(WorkOrderStatusRank("admin_closed") == 3);
    assert(WorkOrderStatusRank("expired") == 3);
    assert(WorkOrderStatusRank("claimed") == 2);

    // A stale in-memory 'claimed' copy at the same revision, inside the async grace window, must NOT
    // revive an order an operator closed in the database.
    std::vector<OrderState> current{Order(7, "claimed", 5, 2000)};
    std::vector<OrderState> db{Order(7, "admin_closed", 5, 2001)};
    std::unordered_map<std::uint64_t, std::uint64_t> localSeq{{7, 99}};
    auto merged = MergeWorkOrders(current, db, localSeq, /*reloadStartSeq=*/1, /*nowSec=*/2002);
    assert(merged.size() == 1);
    assert(merged[0].status == "admin_closed");

    // Control: an open DB row at the same revision does not beat a newer local claim in the grace window.
    std::vector<OrderState> dbOpen{Order(8, "open", 5, 2001)};
    std::vector<OrderState> curClaimed{Order(8, "claimed", 5, 2000)};
    auto merged2 = MergeWorkOrders(curClaimed, dbOpen, {{8, 99}}, 1, 2002);
    assert(merged2.size() == 1 && merged2[0].status == "claimed");

    std::cout << "ok" << std::endl;
    return 0;
}
"""


@unittest.skipUnless(CXX, "no C++ compiler")
class AdminClosedIsTerminal(unittest.TestCase):
    def test_native_merge_treats_admin_closed_as_terminal(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = pathlib.Path(tmp) / "t.cpp", pathlib.Path(tmp) / "t"
            src.write_text(HARNESS)
            build = subprocess.run(
                [CXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
            self.assertIn("ok", run.stdout)


if __name__ == "__main__":
    unittest.main()
