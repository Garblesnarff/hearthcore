"""Compiled C++17 tests for #284 bot-only coop_engage distance/LOS/PackOnPath guard and dz_skip logging."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopEngageGuard(unittest.TestCase):
    def test_compiled_coop_engage_and_reversed_tether_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <cstring>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

static CoopEngageInput BaseCoop() {
    CoopEngageInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.attackerDist = 15.0f;
    in.attackerInLos = true;
    in.hasHealer = true;
    in.healerDist = 12.0f;
    in.hasPackOnPath = false;
    return in;
}

int main() {
    // 1. Within 20 yd (even without LOS or healer > 25 yd): allowed if no pack on path
    {
        auto in = BaseCoop();
        in.attackerDist = 20.0f;
        in.attackerInLos = false;
        in.healerDist = 40.0f;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && std::strcmp(d.branch, "coop_engage") == 0);
    }
    // 2. 20..30 yd with LOS and healer <= 25 yd: allowed
    {
        auto in = BaseCoop();
        in.attackerDist = 28.0f;
        in.attackerInLos = true;
        in.healerDist = 25.0f;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && std::strcmp(d.branch, "coop_engage") == 0);
    }
    // 3. 20..30 yd WITHOUT LOS: hold (coop_hold_far)
    {
        auto in = BaseCoop();
        in.attackerDist = 25.0f;
        in.attackerInLos = false;
        in.healerDist = 10.0f;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "no_los") == 0);
    }
    // 4. 20..30 yd with healer > 25 yd: hold (coop_hold_far)
    {
        auto in = BaseCoop();
        in.attackerDist = 25.0f;
        in.attackerInLos = true;
        in.healerDist = 26.0f;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "healer_too_far") == 0);
    }
    // 5. > 30 yd (the 40-49 yd Deadmines pulls): hold (coop_hold_far)
    {
        auto in = BaseCoop();
        in.attackerDist = 35.0f;
        in.attackerInLos = true;
        in.healerDist = 5.0f;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "too_far") == 0);
    }
    // 6. PackOnPath blocks coop_engage even within 20 yd
    {
        auto in = BaseCoop();
        in.attackerDist = 15.0f;
        in.hasPackOnPath = true;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "pack_on_path") == 0);
    }
    // 7. Owner-led group: never uses coop_engage
    {
        auto in = BaseCoop();
        in.isGroupedWithOwner = true;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "none") == 0);
    }
    // 8. Reversed tether: attacked non-tank coop member > 20 yd or no LOS moves to tank
    assert(ShouldAttackedMemberMoveToTank(false, true, false, true, true, 25.0f, true));
    assert(ShouldAttackedMemberMoveToTank(false, true, false, true, true, 12.0f, false));
    assert(!ShouldAttackedMemberMoveToTank(false, true, false, true, true, 15.0f, true));  // already near tank in LOS
    assert(!ShouldAttackedMemberMoveToTank(true, true, false, true, true, 30.0f, false));  // owner-led unaffected
    assert(!ShouldAttackedMemberMoveToTank(false, true, true, true, true, 30.0f, false));  // tank does not self-move
    assert(!ShouldAttackedMemberMoveToTank(false, true, false, false, true, 30.0f, false)); // not attacked
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_coop.cpp"
            exe = Path(tmp) / "t_coop"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_lead_strategy_wiring(self) -> None:
        src = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("CompanionPullReadinessLogic::EvaluateCoopEngage(in)", src)
        self.assertIn("branch=coop_engage dist={:.1f} healerDist={:.1f} los={}", src)
        self.assertIn("branch=coop_hold_far dist={:.1f} healerDist={:.1f} los={} reason={}", src)
        self.assertIn("branch=dz_skip", src)
        self.assertIn("FindCoopTankForAttackedMember", src)
        self.assertIn("PackOnPath(bot, path.GetPath(), nonCombatPullables, best)", src)


if __name__ == "__main__":
    unittest.main()
