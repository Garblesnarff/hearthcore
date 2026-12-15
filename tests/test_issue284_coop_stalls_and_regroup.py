"""Regression tests for Issue #284: bot-only coop combat engage, post-wipe regroup,
ship near_pull stall recovery, and post-revive long-distance waypoint re-anchoring.
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMP_SRC = ROOT / "mod-playerbots-companions" / "src"
BOT_MGR_CPP = COMP_SRC / "Bot" / "CompanionBotMgr.cpp"
LEAD_STRATEGY_CPP = COMP_SRC / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp"


CPP_HARNESS = r"""
#include <cassert>
#include <cmath>
#include <iostream>
#include "Bot/CompanionPullLogic.h"
#include "Bot/CompanionCoopLifecycleLogic.h"

#define CHECK(cond) do { if (!(cond)) { std::cerr << "FAIL line " << __LINE__ << ": " #cond "\n"; return 1; } } while (0)

using namespace CompanionCoopLifecycle;

static MemberControlInput MakeMember(uint32_t guid, bool alive, bool inDungeon, bool inCombat, uint32_t tankLead = 1)
{
    MemberControlInput in;
    in.botGuid = guid;
    in.opportunityId = 67;
    in.groupId = 2;
    in.targetMapId = 36;
    in.isLfgGroup = true;
    in.botInTargetDungeon = inDungeon;
    in.botDead = !alive;
    in.botInCombat = inCombat;
    in.groupInCombat = inCombat;
    in.totalMemberSlots = 5;
    in.nativeLeaderGuid = 1;
    in.electedTankLeadGuid = tankLead;
    in.memberSlotGuids = {1, 2, 3, 4, 5};
    return in;
}

int main()
{
    // 1. Run 1 (#66) regression: 4s-9s AI tick gaps must NOT reset Unreachable::Note() stall detection.
    {
        CompanionPull::Unreachable u;
        uint32_t t = 10000;
        CHECK(!u.Note(1, 999, 15.2f, t));
        t += 4000;
        CHECK(!u.Note(1, 999, 15.2f, t));
        t += 5000;
        CHECK(!u.Note(1, 999, 15.2f, t));
        t += 4000;  // 13s total >= STALL_MS (12s), each gap <= GAP_MS (15s)
        CHECK(u.Note(1, 999, 15.2f, t));
        CHECK(u.Blocked(1, 999, t + 1000));

        // Review fix #2: GAP_MS (10s) < STALL_MS (12s), so a 13s pause (e.g. healer drinking / ready gate)
        // resets the approach timer and MUST NOT falsely block the target on the next Note() call.
        CompanionPull::Unreachable u2;
        CHECK(!u2.Note(1, 888, 15.2f, 10000));
        CHECK(!u2.Note(1, 888, 15.2f, 10000 + 13000));
        CHECK(!u2.Blocked(1, 888, 10000 + 13001));
    }

    // 2. Run 2 (#67) regression: non-wipe tank revive at Deadmines entrance while waypoint is at Greenskin (438 yd)
    //    must re-anchor both PeekProgressionWaypoint and NextProgressionWaypoint to Rhahk'Zor (idx 0) and step back.
    {
        LifecycleController ctrl;
        uint32_t T0 = 1000;
        for (uint32_t g = 1; g <= 5; ++g)
            ctrl.EvaluateMember(MakeMember(g, true, true, false), T0);

        // Kill Rhahk'Zor (644), Sneed (643), Gilnid (1763), Mr. Smite (646), Cookie (645)
        ctrl.RecordCreatureKill(2, 36, 644, true, T0 + 10);
        ctrl.RecordCreatureKill(2, 36, 643, true, T0 + 20);
        ctrl.RecordCreatureKill(2, 36, 1763, true, T0 + 30);
        ctrl.RecordCreatureKill(2, 36, 646, true, T0 + 40);
        ctrl.RecordCreatureKill(2, 36, 645, true, T0 + 50);

        // Advance waypointIndex from Cookie through Ship Ramp Lower (-104.0), Ship Ramp Upper (-113.0), to Greenskin (-59.62)
        float wx = 0, wy = 0, wz = 0;
        CHECK(ctrl.NextProgressionWaypoint(2, 36, -67.6f, -853.7f, 17.1f, T0 + 55, wx, wy, wz));
        CHECK(std::fabs(wx - (-104.0f)) < 1.0f);  // Ship Ramp Lower
        CHECK(ctrl.NextProgressionWaypoint(2, 36, -104.0f, -801.3f, 21.0f, T0 + 56, wx, wy, wz));
        CHECK(std::fabs(wx - (-113.0f)) < 1.0f);  // Ship Ramp Upper
        CHECK(ctrl.NextProgressionWaypoint(2, 36, -113.0f, -812.0f, 30.2f, T0 + 57, wx, wy, wz));
        CHECK(std::fabs(wx - (-59.62f)) < 1.0f);  // Greenskin

        // Tank dies (non-wipe) and revives at mine entrance (-16.4, -383.1, 61.8), 438 yd from Greenskin.
        // PeekProgressionWaypoint must already report Rhahk'Zor (-192.9, -448.2, 54.4) without mutating.
        CHECK(ctrl.PeekProgressionWaypoint(2, 36, -16.4f, -383.1f, 61.8f, wx, wy, wz));
        CHECK(std::fabs(wx - (-192.915f)) < 1.0f);

        // NextProgressionWaypoint re-anchors to Rhahk'Zor and enables walkback through cleared waypoints.
        CHECK(ctrl.NextProgressionWaypoint(2, 36, -16.4f, -383.1f, 61.8f, T0 + 60, wx, wy, wz));
        CHECK(std::fabs(wx - (-192.915f)) < 1.0f);

        // Arriving at Rhahk'Zor advances to Sneed (not skipping back to Greenskin!).
        CHECK(ctrl.NextProgressionWaypoint(2, 36, -192.9f, -448.2f, 54.4f, T0 + 70, wx, wy, wz));
        CHECK(std::fabs(wx - (-289.453f)) < 1.0f);
    }

    // 3. Normal Stockade progression (Dextren -> Kam, 208 yd) must NOT falsely re-anchor backwards.
    {
        LifecycleController ctrl;
        uint32_t T0 = 2000;
        for (uint32_t g = 1; g <= 5; ++g)
        {
            MemberControlInput in = MakeMember(g, true, true, false);
            in.opportunityId = 70;
            in.groupId = 3;
            in.targetMapId = 34;
            ctrl.EvaluateMember(in, T0);
        }
        ctrl.RecordCreatureKill(3, 34, 1696, true, T0 + 10);  // Targorr
        ctrl.RecordCreatureKill(3, 34, 1663, true, T0 + 20);  // Dextren
        float wx = 0, wy = 0, wz = 0;
        // Standing at Dextren (166.8, 134.8, -33.9), next waypoint is Kam (142.6, -71.9, -34.9) at 208 yd.
        CHECK(ctrl.NextProgressionWaypoint(3, 34, 166.8f, 134.8f, -33.9f, T0 + 25, wx, wy, wz));
        CHECK(std::fabs(wx - 142.644f) < 1.0f);
        CHECK(std::fabs(wy - (-71.8536f)) < 1.0f);
    }

    // 3b. Review fix #3: A synthetic 300 yd consecutive waypoint step with the tank standing ON the earlier
    //     waypoint must NOT re-anchor back to the waypoint it is already standing on (prevents infinite loop).
    {
        DungeonRouteSpec synth{
            999,
            2,
            "synth_300yd",
            {
                {0.0f, 0.0f, 0.0f, 1, "Boss A"},
                {300.0f, 0.0f, 0.0f, 2, "Boss B"},
            },
        };
        // Tank is standing on Boss A (0,0,0), idx is 1 (Boss B, 300 yd away > 220 yd):
        // FindReanchorWaypoint must skip idx 0 (dist 0 <= WAYPOINT_ARRIVAL_DIST) and return 1!
        CHECK(LifecycleController::FindReanchorWaypoint(synth, 1, 0.0f, 0.0f, 0.0f) == 1);
        // Same if tank is 5 yd from Boss A (still within WAYPOINT_ARRIVAL_DIST = 14 yd):
        CHECK(LifecycleController::FindReanchorWaypoint(synth, 1, 5.0f, 0.0f, 0.0f) == 1);
    }

    // 4. Issue #284 post-wipe regroup: revived members hold (+stay, -follow) until all 5 are back alive in dungeon,
    //    unless combat starts (which releases stay immediately).
    {
        LifecycleController ctrl;
        uint32_t T0 = 3000;
        for (uint32_t g = 1; g <= 5; ++g)
            ctrl.EvaluateMember(MakeMember(g, true, true, false), T0);

        // Full party wipe -> WipeRecovery
        for (uint32_t g = 1; g <= 5; ++g)
            ctrl.EvaluateMember(MakeMember(g, false, true, false, 0), T0 + 10);

        // Member 2 revives at entrance first while 1, 3, 4, 5 are still dead: must hold (+stay, -follow).
        MemberControlDecision dec = ctrl.EvaluateMember(MakeMember(2, true, true, false, 0), T0 + 20);
        CHECK(dec.phase == RunPhase::WipeRecovery);
        CHECK(dec.wantStayRegroup);
        CHECK(!dec.wantFollowStrategy);
        CHECK(!dec.allowNewPulls);

        // If combat starts during WipeRecovery, stay is immediately released.
        MemberControlDecision decCombat = ctrl.EvaluateMember(MakeMember(2, true, true, true, 0), T0 + 22);
        CHECK(decCombat.phase == RunPhase::WipeRecovery);
        CHECK(!decCombat.wantStayRegroup);

        // Once all 5 are alive in dungeon, transitions back to Traversing with stay off.
        for (uint32_t g = 1; g <= 5; ++g)
            dec = ctrl.EvaluateMember(MakeMember(g, true, true, false, 1), T0 + 30);
        CHECK(dec.phase == RunPhase::Traversing);
        CHECK(!dec.wantStayRegroup);
        CHECK(dec.allowNewPulls);
    }

    return 0;
}
"""


class TestIssue284CoopStallsAndRegroup(unittest.TestCase):
    def test_cpp_pull_and_lifecycle_logic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_path = Path(tmp) / "test_issue284.cpp"
            bin_path = Path(tmp) / "test_issue284"
            src_path.write_text(CPP_HARNESS, encoding="utf-8")
            res = subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", f"-I{COMP_SRC}", str(src_path), "-o", str(bin_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"Compile failed:\n{res.stderr}")
            run = subprocess.run([str(bin_path)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, f"Harness failed:\n{run.stderr}")

    def test_native_source_wiring(self) -> None:
        lead_src = LEAD_STRATEGY_CPP.read_text(encoding="utf-8")
        mgr_src = BOT_MGR_CPP.read_text(encoding="utf-8")

        # Combat + non-combat tank engagement in bot-only coop
        self.assertIn("Unit* CoopGroupAttacker(PlayerbotAI* botAI)", lead_src)
        self.assertIn('NoteLeadBranch(bot, "coop_engage")', lead_src)
        # Out-of-LOS pull keeps 18 yd approach when >18 yd (owner-led warrior Charge) and uses meleeDistance when <=18 yd
        self.assertIn("return ReachCombatTo(target, dist > 18.0f ? 18.0f : sPlayerbotAIConfig.meleeDistance);", lead_src)
        self.assertNotIn("return ReachCombatTo(target, 18.0f);", lead_src)
        # BotMgr applies +stay during WipeRecovery regroup
        self.assertIn("bool const wantStay = useLifecycle && ldec.wantStayRegroup;", mgr_src)
        self.assertIn('"+stay,-follow,-new rpg,-quest,-gather,-grind,-companion duty,-companion quest,+loot"', mgr_src)


if __name__ == "__main__":
    unittest.main()
