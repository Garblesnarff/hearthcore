"""Compiled C++17 unit tests & wiring checks for #308 N5 (shared SkinningReq, spot gate, travel dest reset)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestSkinningAndTravelReset(unittest.TestCase):
    def test_compiled_skinning_req_and_travel_dest_reset(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include "CompanionLeaseLogic.h"
using namespace CompanionLeaseLogic;

int main() {
    // 1. Shared SkinningReq WotLK formula
    assert(SkinningReq(1) == 1);
    assert(SkinningReq(5) == 1);
    assert(SkinningReq(10) == 1);
    assert(SkinningReq(11) == 10);
    assert(SkinningReq(12) == 20);
    assert(SkinningReq(19) == 90);
    assert(SkinningReq(20) == 100);
    assert(SkinningReq(21) == 105);
    assert(SkinningReq(30) == 150);
    assert(SkinningReq(50) == 250);

    // 2. CanSkinSpot gate
    assert(CanSkinSpot(1, 5));
    assert(!CanSkinSpot(15, 12));   // Lv 12 needs 20
    assert(CanSkinSpot(20, 12));
    assert(!CanSkinSpot(100, 21));  // Lv 21 needs 105
    assert(CanSkinSpot(105, 21));
    assert(!CanSkinSpot(125, 30));  // Lv 30 needs 150
    assert(CanSkinSpot(150, 30));

    // 3. ShouldKeepTravelAlive resets bestDestDist and detourHops when destination changes
    TravelProgressState st;
    assert(!ShouldKeepTravelAlive(st, 0, 0.0f, 0.0f, 100.0f, 100.0f, 0.0f));
    assert(st.initialized && st.bestDestDist == 100.0f);
    // Progress closer to dest A (100 -> 35)
    assert(ShouldKeepTravelAlive(st, 0, 65.0f, 0.0f, 35.0f, 100.0f, 0.0f));
    assert(st.bestDestDist == 35.0f);
    // Hop to a new destination B at (400, 0), 335 yd away: state must reset (not stay stuck at bestDestDist=35!)
    assert(!ShouldKeepTravelAlive(st, 0, 65.0f, 0.0f, 335.0f, 400.0f, 0.0f));
    assert(st.bestDestDist == 335.0f && st.detourHops == 0);
    // Now genuine progress toward B (335 -> 310) keeps travel alive!
    assert(ShouldKeepTravelAlive(st, 0, 90.0f, 0.0f, 310.0f, 400.0f, 0.0f));
    assert(st.bestDestDist == 310.0f);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_n5.cpp"
            exe = Path(tmp) / "t_n5"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_wiring_shared_helper_and_dest_reset(self) -> None:
        gather = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionGatherStrategy.cpp").read_text(encoding="utf-8")
        craft_st = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionCraftStrategy.cpp").read_text(encoding="utf-8")
        craft = (MIRROR / "src" / "Bot" / "CompanionCraft.cpp").read_text(encoding="utf-8")
        self.assertIn("CompanionLeaseLogic::SkinningReq(creature->GetLevel())", gather)
        self.assertIn("CompanionLeaseLogic::SkinningReq(cr->GetLevel())", craft_st)
        self.assertNotIn("auto skinReq =", craft_st)
        self.assertIn("CompanionLeaseLogic::CanSkinSpot(curSkin, hs.minMobLvl)", craft)
        self.assertIn("NoteTravelMovement(bot, low, dist, run.gatherSpot.x, run.gatherSpot.y)", craft_st)


if __name__ == "__main__":
    unittest.main()
