"""#350: compiled C++17 tests for random-bot LFG queue blocking & eviction during bot-only coop assembly."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
LFG_ACTIONS = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Actions" / "LfgActions.cpp"
BRAIN_CPP = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionBrain.cpp"

CPP = r'''
#include "CompanionLfgBridgeLogic.h"
#include <cstdio>
using namespace CompanionLfgBridge;
using CompanionCoopAuth::AuthorizedRun;

static int fails = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); ++fails; } } while (0)

int main()
{
    AuthorizedRun assembling;
    assembling.opportunityId = 113;
    assembling.lfgDungeonId = 12;
    assembling.runState = "assembling";
    assembling.isShadow = false;
    assembling.boundToNativeGroup = false;

    AuthorizedRun active = assembling;
    active.opportunityId = 114;
    active.lfgDungeonId = 6;
    active.runState = "active";

    AuthorizedRun bound = assembling;
    bound.opportunityId = 115;
    bound.lfgDungeonId = 8;
    bound.boundToNativeGroup = true;

    AuthorizedRun shadow = assembling;
    shadow.opportunityId = 116;
    shadow.lfgDungeonId = 10;
    shadow.isShadow = true;

    std::vector<AuthorizedRun> runs{assembling, active, bound, shadow};

    // Only non-shadow, unbound, assembling runs are collected when coop is enabled
    CHECK(CollectAssemblingCoopDungeons(false, runs).empty());
    auto d = CollectAssemblingCoopDungeons(true, runs);
    CHECK(d.size() == 1 && d.count(12) == 1);

    // Join blocking: solo random bot blocked on 12, allowed on 6; human-grouped never blocked
    CHECK(ShouldBlockRandomBotLfgDungeon(true, false, 12, d));
    CHECK(ShouldBlockRandomBotLfgDungeon(true, false, 12u | 0x01000000u, d));
    CHECK(!ShouldBlockRandomBotLfgDungeon(true, false, 6, d));
    CHECK(!ShouldBlockRandomBotLfgDungeon(true, true, 12, d));
    CHECK(!ShouldBlockRandomBotLfgDungeon(false, false, 12, d));

    // Eviction: solo queued random bot in 12 evicted; not evicted if human-grouped, not queued, or other dungeon
    CHECK(ShouldEvictRandomBotFromLfgQueue(true, false, true, {12}, d));
    CHECK(ShouldEvictRandomBotFromLfgQueue(true, false, true, {6, 12}, d));
    CHECK(!ShouldEvictRandomBotFromLfgQueue(true, false, true, {6, 8}, d));
    CHECK(!ShouldEvictRandomBotFromLfgQueue(true, false, false, {12}, d));
    CHECK(!ShouldEvictRandomBotFromLfgQueue(true, true, true, {12}, d));
    CHECK(!ShouldEvictRandomBotFromLfgQueue(false, false, true, {12}, d));

    std::printf(fails ? "FAILED %d\n" : "OK\n", fails);
    return fails ? 1 : 0;
}
'''


class TestCoopLfgQueue350(unittest.TestCase):
    def test_compiled_queue_rules(self) -> None:
        cxx = shutil.which("g++") or shutil.which("clang++")
        if not cxx:
            self.skipTest("no C++ compiler available")
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t350.cpp"
            exe = Path(td) / "t350"
            src.write_text(CPP, encoding="utf-8")
            subprocess.run([cxx, "-std=c++17", "-Wall", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(exe)],
                           check=True, capture_output=True, text=True)
            res = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("OK", res.stdout)

    def test_wiring_in_lfg_actions_and_brain(self) -> None:
        lfg = LFG_ACTIONS.read_text(encoding="utf-8")
        self.assertIn("GetAssemblingCoopLfgDungeons()", lfg)
        self.assertIn("ShouldBlockRandomBotLfgDungeon(", lfg)
        brain = BRAIN_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "RandomPlayerbotMgr.h"', brain)
        self.assertIn("CollectAssemblingCoopDungeons(", brain)
        self.assertIn("ShouldEvictRandomBotFromLfgQueue(", brain)
        self.assertIn("sLFGMgr->LeaveLfg(rBot->GetGUID())", brain)

    def test_companions_in_the_bot_list_are_never_evicted(self) -> None:
        """Companions log in through sRandomPlayerbotMgr.AddPlayerBot(guid, 0), so GetAllBots() returns them too.
        Passing a constant `true` as isRandomBot would remove our own 5 members from the queue on every tick."""
        mgr = (BRAIN_CPP.parent / "CompanionBotMgr.cpp").read_text(encoding="utf-8")
        self.assertIn("sRandomPlayerbotMgr.AddPlayerBot(guid, 0)", mgr)
        brain = BRAIN_CPP.read_text(encoding="utf-8")
        start = brain.index("sRandomPlayerbotMgr.GetAllBots()")
        loop = brain[start:brain.index("LeaveLfg(rBot->GetGUID())", start)]
        self.assertIn("!sCompanionBotMgr.IsCompanion(rBot) && sRandomPlayerbotMgr.IsRandomBot(rBot)", loop)
        self.assertRegex(loop, r"ShouldEvictRandomBotFromLfgQueue\(\s*isRandomBot,")


if __name__ == "__main__":
    unittest.main()
