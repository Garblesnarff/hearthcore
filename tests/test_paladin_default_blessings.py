"""Compiled C++17 unit tests & wiring checks for Paladin default blessing rule (Wisdom for mana, Kings else)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestPaladinDefaultBlessings(unittest.TestCase):
    def test_compiled_blessing_rule(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <cstring>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

int main() {
    // 1. Target has mana -> Blessing of Wisdom
    assert(std::strcmp(SelectDefaultPaladinBlessing(true, true, true, true), "blessing of wisdom") == 0);
    // Low-level Paladin without Wisdom -> fallback Kings -> Might
    assert(std::strcmp(SelectDefaultPaladinBlessing(true, false, true, true), "blessing of kings") == 0);
    assert(std::strcmp(SelectDefaultPaladinBlessing(true, false, false, true), "blessing of might") == 0);
    assert(std::strcmp(SelectDefaultPaladinBlessing(true, false, false, false), "") == 0);

    // 2. Target has NO mana (Warrior, Rogue, DK) -> Blessing of Kings (fallback Might if untalented)
    assert(std::strcmp(SelectDefaultPaladinBlessing(false, true, true, true), "blessing of kings") == 0);
    assert(std::strcmp(SelectDefaultPaladinBlessing(false, true, false, true), "blessing of might") == 0);
    assert(std::strcmp(SelectDefaultPaladinBlessing(false, true, false, false), "") == 0);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_bless.cpp"
            exe = Path(tmp) / "t_bless"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_blessing_wiring(self) -> None:
        cls = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionClassStrategy.cpp").read_text(encoding="utf-8")
        pb = (MIRROR / "src" / "Script" / "Playerbots.cpp").read_text(encoding="utf-8")
        self.assertIn("SelectDefaultPaladinBlessing(", cls)
        self.assertIn("FindDefaultGroupBlessingWork(", cls)
        self.assertIn("SyncRandomPaladinDungeonBlessing(PlayerbotAI* botAI)", cls)
        self.assertIn("CompanionClass::SyncRandomPaladinDungeonBlessing(botAI)", pb)


if __name__ == "__main__":
    unittest.main()
