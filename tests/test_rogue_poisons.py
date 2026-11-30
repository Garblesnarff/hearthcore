import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cassert>
#include "CompanionPoisonLogic.h"
using namespace CompanionPoison;
int main()
{
    assert(IsRank("Instant Poison", INSTANT) && IsRank("Instant Poison III", INSTANT));
    assert(IsRank("Deadly Poison II", DEADLY));
    assert(!IsRank("Handbook of Deadly Poison V", DEADLY) && !IsRank("Instant Poisoner", INSTANT));
    assert(Needs(INSTANT, 20, 0) && Needs(INSTANT, 20, 4) && !Needs(INSTANT, 20, 5) && !Needs(INSTANT, 19, 0));
    assert(!Needs(DEADLY, 29, 0) && Needs(DEADLY, 30, 0));
    return 0;
}
"""


class RoguePoisonTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src),
                                   "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            self.assertEqual(subprocess.run([str(exe)]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
