"""Compiled C++17 tests for #284 bot-only coop_engage distance/LOS/PackOnPath/hold-timeout guard and dz_skip logging."""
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
    in.heldForMs = 0;
    in.victimIsHealer = false;
    in.victimHealthPct = 100.0f;
    return in;
}

static CoopMemberMoveInput BaseMemberMove() {
    CoopMemberMoveInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.isTank = false;
    in.isHealer = false;
    in.isRanged = false;
    in.tankHoldingForThisMember = true;
    in.tankHasThreatOnAttacker = false;
    in.memberCcBlocked = false;
    in.memberCasting = false;
    in.tankAliveSameInstance = true;
    in.distToTank = 28.0f;
    in.tankInLos = true;
    return in;
}

int main() {
    // --- Tank EvaluateCoopEngage ---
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
    // 3. 20..30 yd with NO healer slot (hasHealer=false) and LOS: allowed
    {
        auto in = BaseCoop();
        in.attackerDist = 28.0f;
        in.attackerInLos = true;
        in.hasHealer = false;
        in.healerDist = 0.0f;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && std::strcmp(d.branch, "coop_engage") == 0);
    }
    // 4. 20..30 yd WITHOUT LOS: hold (coop_hold_far)
    {
        auto in = BaseCoop();
        in.attackerDist = 25.0f;
        in.attackerInLos = false;
        in.healerDist = 10.0f;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "no_los") == 0);
    }
    // 5. 20..30 yd with healer > 25 yd: hold (coop_hold_far)
    {
        auto in = BaseCoop();
        in.attackerDist = 25.0f;
        in.attackerInLos = true;
        in.healerDist = 26.0f;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "healer_too_far") == 0);
    }
    // 6. > 30 yd before timeout: hold (coop_hold_far)
    {
        auto in = BaseCoop();
        in.attackerDist = 35.0f;
        in.heldForMs = 3000;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "too_far") == 0);
    }
    // 7. Hold timeout (>= 6000 ms) with NO pack on path: tank engages
    {
        auto in = BaseCoop();
        in.attackerDist = 38.0f;
        in.heldForMs = COOP_HOLD_TIMEOUT_MS;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && std::strcmp(d.reason, "hold_timeout") == 0);
    }
    // 8. Healer attacked (victimIsHealer) with NO pack on path: tank engages immediately
    {
        auto in = BaseCoop();
        in.attackerDist = 35.0f;
        in.victimIsHealer = true;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && std::strcmp(d.reason, "victim_healer") == 0);
    }
    // 9. Victim below 40% HP with NO pack on path: tank engages immediately
    {
        auto in = BaseCoop();
        in.attackerDist = 35.0f;
        in.victimHealthPct = 39.0f;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && std::strcmp(d.reason, "victim_low_hp") == 0);
    }
    // 10. PackOnPath blocks coop_engage EVEN after 6s timeout or healer attacked
    {
        auto in = BaseCoop();
        in.attackerDist = 15.0f;
        in.hasPackOnPath = true;
        in.heldForMs = 9000;
        in.victimIsHealer = true;
        in.victimHealthPct = 20.0f;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "pack_on_path") == 0);
    }
    // 11. Owner-led group: never uses coop_engage
    {
        auto in = BaseCoop();
        in.isGroupedWithOwner = true;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "none") == 0);
    }
    // 11b. Override distance cap at 60 yd: allowed at 60.0 yd, blocked > 60 yd even for healer / low-HP / hold timeout
    {
        auto in = BaseCoop();
        in.attackerDist = COOP_ENGAGE_OVERRIDE_MAX_YARDS;
        in.victimIsHealer = true;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && std::strcmp(d.reason, "victim_healer") == 0);

        in.attackerDist = COOP_ENGAGE_OVERRIDE_MAX_YARDS + 0.1f;
        in.heldForMs = COOP_HOLD_TIMEOUT_MS + 5000;
        in.victimIsHealer = true;
        in.victimHealthPct = 15.0f;
        d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && std::strcmp(d.branch, "coop_hold_far") == 0);
        assert(std::strcmp(d.reason, "too_far") == 0);
    }

    // --- Member ShouldAttackedMemberMoveToTank ---
    // 12. Melee DPS at 28 yd while tank holds for them: moves to tank
    assert(ShouldAttackedMemberMoveToTank(BaseMemberMove()));
    // 13. Ranged DPS at 25 yd with LOS to tank: MUST NOT move into melee
    {
        auto m = BaseMemberMove();
        m.isRanged = true;
        m.distToTank = 25.0f;
        m.tankInLos = true;
        assert(!ShouldAttackedMemberMoveToTank(m));
    }
    // 14. Ranged DPS at 35 yd (> 30 yd) while tank holds: moves to tank (stops at 12 yd)
    {
        auto m = BaseMemberMove();
        m.isRanged = true;
        m.distToTank = 35.0f;
        assert(ShouldAttackedMemberMoveToTank(m));
    }
    // 15. Member at 50 yd (> 45 yd cap): MUST NOT run
    {
        auto m = BaseMemberMove();
        m.distToTank = 50.0f;
        assert(!ShouldAttackedMemberMoveToTank(m));
    }
    // 16. Healer attacked: MUST NOT stop healing to run
    {
        auto m = BaseMemberMove();
        m.isHealer = true;
        assert(!ShouldAttackedMemberMoveToTank(m));
    }
    // 17. Rooted / feared / stunned or casting member: MUST NOT move
    {
        auto m = BaseMemberMove();
        m.memberCcBlocked = true;
        assert(!ShouldAttackedMemberMoveToTank(m));
        m.memberCcBlocked = false;
        m.memberCasting = true;
        assert(!ShouldAttackedMemberMoveToTank(m));
    }
    // 18. Tank not holding for this member, or tank already has threat, or owner-led: MUST NOT move
    {
        auto m = BaseMemberMove();
        m.tankHoldingForThisMember = false;
        assert(!ShouldAttackedMemberMoveToTank(m));
        m.tankHoldingForThisMember = true;
        m.tankHasThreatOnAttacker = true;
        assert(!ShouldAttackedMemberMoveToTank(m));
        m.tankHasThreatOnAttacker = false;
        m.isGroupedWithOwner = true;
        assert(!ShouldAttackedMemberMoveToTank(m));
    }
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
        self.assertIn("branch=coop_engage dist={:.1f} healerDist={:.1f} los={} reason={}", src)
        self.assertIn("branch=coop_hold_far dist={:.1f} healerDist={:.1f} los={} reason={}", src)
        self.assertIn("branch=dz_skip", src)
        self.assertIn("gCoopHoldStates", src)
        self.assertIn("ClearCoopHoldState(tankLow)", src)
        self.assertIn("COOP_HOLD_FRESH_MS", src)
        self.assertIn("att->GetVictim() != bot", src)
        self.assertIn("CompanionPullReadinessLogic::COOP_MEMBER_STOP_YARDS", src)
        self.assertIn("PackOnPath(bot, path.GetPath(), nonCombatPullables, best)", src)
        # Item 3 of #304 follow-up: owner-led gate must precede gCoopStateMutex in FindCoopTankForAttackedMember.
        fn_start = src.index("Player* FindCoopTankForAttackedMember(Player* bot)")
        fn_body = src[fn_start : fn_start + 1500]
        self.assertLess(
            fn_body.index("IsGroupedWithOwner(bot)"),
            fn_body.index("gCoopStateMutex"),
            "IsGroupedWithOwner must be checked before taking gCoopStateMutex",
        )


if __name__ == "__main__":
    unittest.main()
