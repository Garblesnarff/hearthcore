"""Compiled C++17 unit tests & wiring checks for #308 N2 companion_mem diagnostic log line."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCompanionMemStats(unittest.TestCase):
    def test_compiled_format_and_pull_sizes(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <string>
#include "CompanionMemStatsLogic.h"
#include "CompanionPullLogic.h"

int main() {
    assert(CompanionMemStatsLogic::MEM_STATS_INTERVAL_MS == 600000u);

    CompanionMemStatsLogic::WorldMemCounts w;
    w.bots = 74;
    w.humans = 0;
    w.maps = 3;
    w.gridsLoaded = 42;
    w.creatures = 1234;
    w.gameobjects = 567;
    CompanionMemStatsLogic::StatList s = {
        {"lease_bots", 25},
        {"lead_unreach_blk", 4},
        {"telem_queue", 0},
    };
    std::string const line = CompanionMemStatsLogic::FormatMemStatsLine(w, s);
    assert(line == "companion_mem: bots=74 humans=0 maps=3 grids_loaded=42 creatures=1234 gameobjects=567 lease_bots=25 lead_unreach_blk=4 telem_queue=0");

    // Verify Wipes::Size() and Unreachable::BlockedSize()/ApproachSize()
    CompanionPull::Wipes wipes;
    assert(wipes.Size() == 0);
    wipes.Note(10, 1000);
    assert(wipes.Size() == 1);
    wipes.Reset(10);
    assert(wipes.Size() == 0);

    CompanionPull::Unreachable unreach;
    assert(unreach.BlockedSize() == 0 && unreach.ApproachSize() == 0);
    unreach.Block(1670, 9999, 5000);
    assert(unreach.BlockedSize() == 1);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_mem.cpp"
            exe = Path(tmp) / "t_mem"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_wiring_in_bot_mgr(self) -> None:
        src = (MIRROR / "src" / "Bot" / "CompanionBotMgr.cpp").read_text(encoding="utf-8")
        self.assertIn("CompanionMemStatsLogic::MEM_STATS_INTERVAL_MS", src)
        self.assertIn("LogMemoryStats();", src)
        self.assertIn("CompanionMemStatsLogic::FormatMemStatsLine(w, stats)", src)
        for call in [
            "CompanionLease::AppendMemStats(stats)",
            "CompanionLead::AppendMemStats(stats)",
            "CompanionTelemetry::AppendMemStats(stats)",
            "CompanionBrain::AppendMemStats(stats)",
            "CompanionCraft::AppendMemStats(stats)",
            "CompanionDuty::AppendMemStats(stats)",
            "CompanionLife::AppendMemStats(stats)",
            "CompanionQuest::AppendMemStats(stats)",
            "CompanionRoute::AppendMemStats(stats)",
            "CompanionTransport::AppendMemStats(stats)",
            "CompanionTrip::AppendMemStats(stats)",
            "CompanionGather::AppendMemStats(stats)",
            "CompanionClass::AppendMemStats(stats)",
            "CompanionMail::AppendMemStats(stats)",
        ]:
            self.assertIn(call, src)


if __name__ == "__main__":
    unittest.main()
