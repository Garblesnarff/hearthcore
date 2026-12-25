"""Compiled C++17 unit tests & wiring checks for #336 N2 (D9b — no coop_engage attack through floor/wall)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopEngageD9b(unittest.TestCase):
    def test_compiled_d9b_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <cstring>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

static CoopEngageInput Base() {
    CoopEngageInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.attackerDist = 6.3f;
    in.attackerInLos = false;
    in.hasCompletePath = false;
    in.attackerBlocked = false;
    in.hasHealer = true;
    in.healerDist = 0.0f;
    in.heldForMs = 0;
    return in;
}

int main() {
    // 1. Deadmines Run 3 exact bug: 6.3 yd through deck (los=0, no complete path) at 0 s -> DO NOT ENGAGE, wait before retreating!
    {
        auto d = EvaluateCoopEngage(Base());
        assert(!d.allowEngage && !d.shouldMoveToWaypoint && !d.markUnreachable);
        assert(std::strcmp(d.reason, "no_los_no_path") == 0);
    }
    // 2. Even if victim is healer or low HP or held 19.9 s: still never attack through a floor, and do not retreat before 20.0 s!
    {
        auto in = Base(); in.victimIsHealer = true; in.victimHealthPct = 20.0f; in.heldForMs = 19900;
        auto d1 = EvaluateCoopEngage(in);
        assert(!d1.allowEngage && !d1.shouldMoveToWaypoint && !d1.markUnreachable);
        in.heldForMs = 19999;
        auto d2 = EvaluateCoopEngage(in);
        assert(!d2.allowEngage && !d2.shouldMoveToWaypoint && !d2.markUnreachable);
    }
    // 3. At 20.0 s unreachable: markUnreachable=true (120 s block) + start safe-waypoint retreat
    {
        auto in = Base(); in.heldForMs = 20000;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && d.shouldMoveToWaypoint && d.markUnreachable);
        assert(std::strcmp(d.reason, "no_los_no_path_timeout") == 0);
    }
    // 3b. Member being hit (melee <= 8 yd, LOS+path to any member, or active member target) -> NEVER unreachable / no retreat
    {
        assert(IsAttackerReachableForAnyMember(true, false, false));
        assert(IsAttackerReachableForAnyMember(false, true, false));
        assert(IsAttackerReachableForAnyMember(false, false, true));
        assert(!IsAttackerReachableForAnyMember(false, false, false));
    }
    // 4. Blocked attacker during 120 s window -> never engage
    {
        auto in = Base(); in.attackerInLos = true; in.hasCompletePath = true; in.attackerBlocked = true;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && !d.shouldMoveToWaypoint && !d.markUnreachable);
        assert(std::strcmp(d.reason, "attacker_unreachable_blocked") == 0);
    }
    // 5. Out of LOS but HAS a complete walkable path at 6.3 yd -> allow engage (around a corner)
    {
        auto in = Base(); in.attackerInLos = false; in.hasCompletePath = true;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && !d.shouldMoveToWaypoint && !d.markUnreachable);
    }
    // 6. In LOS at 6.3 yd -> allow engage
    {
        auto in = Base(); in.attackerInLos = true; in.hasCompletePath = false;
        auto d = EvaluateCoopEngage(in);
        assert(d.allowEngage && !d.shouldMoveToWaypoint && !d.markUnreachable);
    }
    // 7. Owner-led group -> ZERO effect
    {
        auto in = Base(); in.isGroupedWithOwner = true;
        auto d = EvaluateCoopEngage(in);
        assert(!d.allowEngage && !d.shouldMoveToWaypoint && !d.markUnreachable);
        assert(std::strcmp(d.reason, "not_coop") == 0);
    }
    // 8. 120 s block window boundaries: 119.9 s still blocked, 120.0 s expired
    {
        uint32_t const start = 1000000u;
        uint32_t const until = start + COOP_ENGAGE_UNREACHABLE_BLOCK_MS;
        assert(IsCoopEngageBlockActive(start + 119900u, until));
        assert(IsCoopEngageBlockActive(start + 119999u, until));
        assert(!IsCoopEngageBlockActive(start + 120000u, until));
        assert(!IsCoopEngageBlockActive(start + 120001u, until));
    }
    // 9. "Only unreachable attackers in combat": retreat to previous safe waypoint for <45 s, abort at >=45 s
    {
        auto r0 = EvaluateCoopUnreachableCombat(false, true, true, true, 0u);
        assert(r0.retreatToSafeWaypoint && !r0.abortRun);
        auto r44 = EvaluateCoopUnreachableCombat(false, true, true, true, 44999u);
        assert(r44.retreatToSafeWaypoint && !r44.abortRun);
        auto r45 = EvaluateCoopUnreachableCombat(false, true, true, true, 45000u);
        assert(!r45.retreatToSafeWaypoint && r45.abortRun);
        // Owner-led, non-coop, non-dungeon, or not-only-unreachable -> neutral {false, false}
        auto own = EvaluateCoopUnreachableCombat(true, true, true, true, 60000u);
        assert(!own.retreatToSafeWaypoint && !own.abortRun);
        auto out = EvaluateCoopUnreachableCombat(false, true, false, true, 60000u);
        assert(!out.retreatToSafeWaypoint && !out.abortRun);
        auto ok = EvaluateCoopUnreachableCombat(false, true, true, false, 60000u);
        assert(!ok.retreatToSafeWaypoint && !ok.abortRun);
    }
    // 10. Endless-cycle defense through the REAL UnreachableCycleState + ClearHold path:
    //     block 20 s -> engage (erase hold map, PauseTick on cycle map) -> block 20 s -> engage -> block 5 s -> abort at 45 s;
    //     and 3rd block of the same attacker GUID across engages -> abort immediately even when total < 45 s.
    {
        std::unordered_map<uint32_t, int> holdMap;
        std::unordered_map<uint32_t, UnreachableCycleState> cycleMap;
        uint32_t const tankLow = 1670u;
        uint32_t const instId = 42u;
        uint64_t const mobGuid = 0xF130000F6B000001ULL;
        auto clearHoldOnEngage = [&]() {
            holdMap.erase(tankLow);
            auto cit = cycleMap.find(tankLow);
            if (cit != cycleMap.end())
                cit->second.PauseTick();
        };

        uint32_t now = 10000u;
        // Phase 1: 20 s unreachable + block 1, then engage (clears holdMap)
        cycleMap[tankLow].ResetIfInstanceChanged(instId);
        holdMap[tankLow] = 1;
        for (int s = 0; s <= 20; ++s) {
            cycleMap[tankLow].AccumulateTick(now);
            now += 1000u;
        }
        cycleMap[tankLow].RecordBlock(mobGuid);
        assert(cycleMap[tankLow].totalUnreachableCombatMs == 20000u);
        assert(cycleMap[tankLow].BlockCount(mobGuid) == 1u);
        assert(!EvaluateCoopUnreachableCombat(false, true, true, true,
            cycleMap[tankLow].totalUnreachableCombatMs, COOP_UNREACHABLE_COMBAT_ABORT_MS,
            cycleMap[tankLow].BlockCount(mobGuid)).abortRun);

        // Engage clears holdMap; 10 s later mob goes unreachable again
        clearHoldOnEngage();
        assert(holdMap.find(tankLow) == holdMap.end());
        now += 10000u;

        // Phase 2: 20 s unreachable + block 2, then engage (clears holdMap)
        cycleMap[tankLow].ResetIfInstanceChanged(instId);
        holdMap[tankLow] = 1;
        for (int s = 0; s <= 20; ++s) {
            cycleMap[tankLow].AccumulateTick(now);
            now += 1000u;
        }
        cycleMap[tankLow].RecordBlock(mobGuid);
        assert(cycleMap[tankLow].totalUnreachableCombatMs == 40000u);
        assert(cycleMap[tankLow].BlockCount(mobGuid) == 2u);
        assert(!EvaluateCoopUnreachableCombat(false, true, true, true,
            cycleMap[tankLow].totalUnreachableCombatMs, COOP_UNREACHABLE_COMBAT_ABORT_MS,
            cycleMap[tankLow].BlockCount(mobGuid)).abortRun);

        clearHoldOnEngage();
        now += 10000u;

        // Phase 3: 5 s unreachable -> cumulative total hits 45 s -> MUST abort
        cycleMap[tankLow].ResetIfInstanceChanged(instId);
        holdMap[tankLow] = 1;
        for (int s = 0; s <= 5; ++s) {
            cycleMap[tankLow].AccumulateTick(now);
            now += 1000u;
        }
        assert(cycleMap[tankLow].totalUnreachableCombatMs == 45000u);
        auto d45 = EvaluateCoopUnreachableCombat(false, true, true, true,
            cycleMap[tankLow].totalUnreachableCombatMs, COOP_UNREACHABLE_COMBAT_ABORT_MS,
            cycleMap[tankLow].BlockCount(mobGuid));
        assert(!d45.retreatToSafeWaypoint && d45.abortRun);

        // Instance change resets cumulative time, block count, and abortLogged
        cycleMap[tankLow].abortLogged = true;
        cycleMap[tankLow].ResetIfInstanceChanged(instId + 1u);
        assert(cycleMap[tankLow].totalUnreachableCombatMs == 0u);
        assert(cycleMap[tankLow].BlockCount(mobGuid) == 0u);
        assert(!cycleMap[tankLow].abortLogged);

        // 3rd block cap across engages even with < 45 s cumulative time
        for (int b = 1; b <= 3; ++b) {
            cycleMap[tankLow].RecordBlock(mobGuid);
            clearHoldOnEngage();
        }
        assert(cycleMap[tankLow].BlockCount(mobGuid) == 3u);
        auto b3 = EvaluateCoopUnreachableCombat(false, true, true, true, 5000u,
            COOP_UNREACHABLE_COMBAT_ABORT_MS, cycleMap[tankLow].BlockCount(mobGuid));
        assert(!b3.retreatToSafeWaypoint && b3.abortRun);
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_d9b.cpp"
            exe = Path(tmp) / "t_d9b"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_d9b_wiring(self) -> None:
        lead = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("in.hasCompletePath = pathComplete;", lead)
        self.assertIn("in.attackerBlocked = inDungeon && isEngageBlocked(best);", lead)
        self.assertIn("coop_engage_unreachable_drop", lead)
        self.assertIn("coop_engage_no_los_path", lead)
        self.assertIn("coop_unreachable_retreat", lead)
        self.assertIn('CompanionBrain::AbortCoopRun(bot, "coop_unreachable_combat")', lead)
        self.assertIn("CompanionBrain::SelectCoopPreviousSafeWaypoint(bot, wpX, wpY, wpZ)", lead)
        self.assertIn("CoopHasOnlyUnreachableCombat(botAI)", lead)
        self.assertIn("st.noLosStartMs", lead)
        self.assertIn("gCoopEngageBlockedUntil.erase(lowGuid)", lead)
        self.assertIn("gCoopEngageNoLosLogAt.erase(lowGuid)", lead)
        self.assertIn("gCoopUnreachableCycleStates", lead)
        # ClearCoopHoldState must NOT erase gCoopUnreachableCycleStates (must survive engages)
        clr_idx = lead.index("void ClearCoopHoldState(")
        clr_body = lead[clr_idx : clr_idx + 260]
        self.assertIn("gCoopHoldStates.erase(tankLow)", clr_body)
        self.assertNotIn("gCoopUnreachableCycleStates.erase", clr_body)
        # OnLogout must erase gCoopUnreachableCycleStates
        logout_idx = lead.index("void OnLogout(")
        logout_body = lead[logout_idx : logout_idx + 1400]
        self.assertIn("gCoopUnreachableCycleStates.erase(lowGuid)", logout_body)
        # Ensure gUnreachable.Note is NOT called in the D9b drop block
        drop_idx = lead.index("coop_engage_unreachable_drop")
        self.assertNotIn("gUnreachable.Note(", lead[drop_idx - 400 : drop_idx + 200])


if __name__ == "__main__":
    unittest.main()
