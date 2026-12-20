"""#360 Phase 2a: compiled and wiring checks for the coop healer cast-start log (logging only).

The rule is pure (CompanionCoopCastLogic.h): a new cast starts when the current generic spell object changes; the
same object is not logged twice; no current spell logs nothing. The call site is coop-gated (bot-only, shaman healer).
Limit: the log runs from the coop heal action, so instant casts that never become the current spell are not seen.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
CALLSITE = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionClassStrategy.cpp"

CPP = r'''
#include "CompanionCoopCastLogic.h"
#include <cstdio>
using namespace CompanionCoopCast;
static int fails = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); ++fails; } } while (0)
int main()
{
    int a = 0, b = 0;
    CHECK(IsNewCastStart(nullptr, &a));       // first cast starts
    CHECK(!IsNewCastStart(&a, &a));           // same cast object: no second line
    CHECK(IsNewCastStart(&a, &b));            // next cast starts: one line
    CHECK(!IsNewCastStart(&b, nullptr));      // no current spell: nothing
    CHECK(IsNewCastStart(nullptr, &b));       // after a gap, a cast is new again
    std::printf(fails ? "FAILED %d\n" : "OK\n", fails);
    return fails ? 1 : 0;
}
'''


class TestCoopHealerCastLog360(unittest.TestCase):
    def test_compiled_cast_start_rule(self) -> None:
        cxx = shutil.which("g++") or shutil.which("clang++")
        if not cxx:
            self.skipTest("no C++ compiler available")
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t.cpp"
            exe = Path(td) / "t"
            src.write_text(CPP, encoding="utf-8")
            subprocess.run([cxx, "-std=c++17", "-Wall", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(exe)],
                           check=True, capture_output=True, text=True)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_callsite_is_coop_gated_and_logs_fields(self) -> None:
        src = CALLSITE.read_text(encoding="utf-8")
        i = src.index("LogCoopHealerCastStart(bot);")
        gate = src.index("IsInAuthorizedCoopGroup(bot))", 0, i)
        self.assertLess(gate, i, "cast log must sit after the bot-only coop gate")
        for field in ("coop_cast spell=", "manaAtStart=", "cost="):
            self.assertIn(field, src)


if __name__ == "__main__":
    unittest.main()
