"""Compiled C++17 tests for #284 bot-only dungeon gather/chest party-proximity guard."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopDungeonGatherGuard(unittest.TestCase):
    def test_compiled_allow_dungeon_gather_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <vector>
#include "CompanionCoopGatherLogic.h"
using namespace CompanionCoopGatherLogic;

static std::vector<CoopDungeonGatherMember> TightParty() {
    return {
        {true, true, false, 0.0f},
        {true, true, false, 8.0f},
        {true, true, false, 12.0f},
        {true, true, false, 14.5f},
        {true, true, false, 15.0f},
    };
}

int main() {
    // 1. All 5 alive, same instance, out of combat, <= 15 yd: allowed
    assert(AllowDungeonGather(false, true, false, TightParty()));

    // 2. One member > 15 yd away (e.g. hunter 67 yd behind tank): refused
    {
        auto p = TightParty();
        p[2].distToGatherer = 15.1f;
        assert(!AllowDungeonGather(false, true, false, p));
    }

    // 3. One member dead: refused
    {
        auto p = TightParty();
        p[1].alive = false;
        assert(!AllowDungeonGather(false, true, false, p));
    }

    // 4. One member in another instance / offline: refused
    {
        auto p = TightParty();
        p[3].inSameInstance = false;
        assert(!AllowDungeonGather(false, true, false, p));
    }

    // 5. Any member in combat: refused
    {
        auto p = TightParty();
        p[4].inCombat = true;
        assert(!AllowDungeonGather(false, true, false, p));
        assert(!AllowDungeonGather(false, true, true, TightParty()));
    }

    // 6. Owner-led group: completely unaffected (returns true even when spread out)
    {
        auto p = TightParty();
        p[2].distToGatherer = 80.0f;
        assert(AllowDungeonGather(true, false, false, p));
    }

    // 7. Not authorized coop and not owner-led: refused
    assert(!AllowDungeonGather(false, false, false, TightParty()));
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_gather.cpp"
            exe = Path(tmp) / "t_gather"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_gather_strategy_wiring(self) -> None:
        src = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionGatherStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn('#include "CompanionCoopGatherLogic.h"', src)
        self.assertIn("CompanionCoopGatherLogic::AllowDungeonGather(false, true, false, members)", src)
        self.assertIn("coop dungeon gather blocked", src)
        self.assertIn("it->second.workingSinceMs = 0;", src)


if __name__ == "__main__":
    unittest.main()
