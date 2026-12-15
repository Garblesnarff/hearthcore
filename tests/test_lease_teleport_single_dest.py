"""Compiled C++17 tests for N4 (#298 review): ClearStallCooldownsOnTeleport clears only the single triggering destination."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestLeaseTeleportSingleDest(unittest.TestCase):
    def test_compiled_clear_stall_cooldown_single_dest(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <string>
#include <unordered_map>
#include "CompanionLeaseLogic.h"
using namespace CompanionLeaseLogic;

int main() {
    // 1. Active destination key: clears ONLY that destination; other non-danger and danger dests stay.
    {
        std::unordered_map<std::string, DestRecord> dests;
        dests["hunt:westfall"].lastReason = "stall";
        dests["hunt:westfall"].lastAttemptSec = 1000;
        dests["hunt:redridge"].lastReason = "stall";
        dests["hunt:redridge"].lastAttemptSec = 900;
        dests["quest:duskwood"].lastReason = "danger";
        dests["quest:duskwood"].lastAttemptSec = 1100;

        assert(ClearStallCooldownOnTeleport(dests, "hunt:westfall"));
        assert(dests.count("hunt:westfall") == 0);
        assert(dests.count("hunt:redridge") == 1);  // unrelated stall preserved!
        assert(dests.count("quest:duskwood") == 1); // danger preserved!
    }

    // 2. Active destination is danger: NOT cleared.
    {
        std::unordered_map<std::string, DestRecord> dests;
        dests["quest:duskwood"].lastReason = "danger";
        dests["quest:duskwood"].lastAttemptSec = 1100;
        assert(!ClearStallCooldownOnTeleport(dests, "quest:duskwood"));
        assert(dests.count("quest:duskwood") == 1);
    }

    // 3. No active key: clears ONLY the single most-recently-attempted destination (if non-danger).
    {
        std::unordered_map<std::string, DestRecord> dests;
        dests["hunt:elwynn"].lastReason = "stall";
        dests["hunt:elwynn"].lastAttemptSec = 800;
        dests["hunt:westfall"].lastReason = "stall";
        dests["hunt:westfall"].lastAttemptSec = 1200;

        assert(ClearStallCooldownOnTeleport(dests, ""));
        assert(dests.count("hunt:westfall") == 0);
        assert(dests.count("hunt:elwynn") == 1);
    }

    // 4. Most recent destination is unsafe-route/corpse-camp-escape: NOT cleared.
    {
        std::unordered_map<std::string, DestRecord> dests;
        dests["hunt:elwynn"].lastReason = "stall";
        dests["hunt:elwynn"].lastAttemptSec = 800;
        dests["hunt:stv"].lastReason = "unsafe-route";
        dests["hunt:stv"].lastAttemptSec = 1500;

        assert(!ClearStallCooldownOnTeleport(dests, ""));
        assert(dests.count("hunt:stv") == 1);
        assert(dests.count("hunt:elwynn") == 1);
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_lease_tp.cpp"
            exe = Path(tmp) / "t_lease_tp"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_lease_cpp_wiring(self) -> None:
        src = (MIRROR / "src" / "Bot" / "CompanionLease.cpp").read_text(encoding="utf-8")
        self.assertIn("CompanionLeaseLogic::ClearStallCooldownOnTeleport(it->second.dests, activeKey);", src)


if __name__ == "__main__":
    unittest.main()
