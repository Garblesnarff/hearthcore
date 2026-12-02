import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cassert>
#include "CompanionPullLogic.h"
using namespace CompanionPull;
int main()
{
    // across a gap: no progress -> blocked once, expires later
    Unreachable u;
    for (std::uint32_t t = 1000; t < 1000 + STALL_MS; t += 1000)
        assert(!u.Note(1, 7, 30.0f, t));
    assert(u.Note(1, 7, 30.0f, 1000 + STALL_MS));
    assert(u.Blocked(1, 7, 20000) && !u.Blocked(2, 7, 20000) && !u.Blocked(1, 8, 20000));
    assert(!u.Blocked(1, 7, 1000 + STALL_MS + BLOCK_MS));
    // progress keeps it open
    Unreachable v;
    float d = 100.0f;
    for (std::uint32_t t = 1000; t < 60000; t += 1000, d -= 4.0f)
        assert(!v.Note(1, 7, d > 5 ? d : 5, t) || d <= 5);
    // a pause (waiting for the group) restarts the window
    Unreachable w;
    assert(!w.Note(1, 7, 30.0f, 1000));
    assert(!w.Note(1, 7, 30.0f, 1000 + STALL_MS + GAP_MS + 1));
    // Block announces once
    assert(w.Block(1, 9, 100) && !w.Block(1, 9, 200));
    return 0;
}
"""


class UnreachablePullTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src),
                                   "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            self.assertEqual(subprocess.run([str(exe)]).returncode, 0)

    def test_lead_strategy_wiring(self):
        lead = (SRC / "Ai/Base/Strategy/CompanionLeadStrategy.cpp").read_text()
        self.assertIn("SkullHasPath(bot, skull)", lead)
        self.assertIn("SkullNeedsReplacing(botAI, group)", lead)
        self.assertEqual(lead.count("PullBlocked(bot, "), 5)   # skull, node guard, nearby, far, stale skull


if __name__ == "__main__":
    unittest.main()
