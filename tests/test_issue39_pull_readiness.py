"""Issue #39: Validate complete party roster and exact instance for native pull readiness.

Compiles and runs pure C++17 tests against CompanionPullReadinessLogic.h with -Wall -Wextra -Werror,
and verifies exact-instance & complete-roster wiring in CompanionLeadStrategy.cpp.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
LEAD_CPP = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionPullReadinessLogic.h"

#include <cassert>
#include <iostream>
#include <vector>

using namespace CompanionPullReadinessLogic;

static RosterMember MakeMember(std::uint32_t guid, bool healer, bool owner, bool self = false)
{
    RosterMember m;
    m.lowGuid = guid;
    m.name = "M" + std::to_string(guid);
    m.isHealer = healer;
    m.isOwner = owner;
    m.isSelf = self;
    m.connected = true;
    m.inSameInstance = true;
    m.alive = true;
    m.healthPct = 100.0f;
    m.maxMana = healer ? 1000 : 0;
    m.manaPct = 100;
    m.distance = self ? 0.0f : 15.0f;
    m.inLos = true;
    return m;
}

static void TestExactInstanceAndDisconnectReconnect()
{
    assert(IsSameInstance(36, 1001, 36, 1001));
    assert(!IsSameInstance(36, 1001, 36, 1002));  // same map, different instance!
    assert(!IsSameInstance(36, 1001, 34, 1001));

    std::vector<RosterMember> party = {
        MakeMember(1, false, false, true),  // tank (self)
        MakeMember(2, true, false),         // bot healer
        MakeMember(3, false, true),         // human owner (warrior)
        MakeMember(4, false, false),        // dps
        MakeMember(5, false, false),        // dps
    };

    RosterReadinessPolicy pol;
    pol.requireInRange = true;

    // 1. All 5 present in exact instance -> ready.
    auto rOk = EvaluateRosterReadiness(party, pol);
    assert(rOk.ready && rOk.presentInInstance == 5 && rOk.totalSlots == 5);

    // 2. Member 5 disconnects -> NOT ready (even for owner-led party!).
    party[4].connected = false;
    party[4].inSameInstance = false;
    auto rDisc = EvaluateRosterReadiness(party, pol);
    assert(!rDisc.ready && rDisc.reason == "member_disconnected" && rDisc.absentGuid == 5);

    // 3. Member 5 reconnects in DIFFERENT instance of same dungeon -> NOT ready!
    party[4].connected = true;
    party[4].inSameInstance = false;
    auto rWrong = EvaluateRosterReadiness(party, pol);
    assert(!rWrong.ready && rWrong.reason == "member_wrong_instance" && rWrong.absentGuid == 5);

    // 4. Member 5 zones in but is mid-teleport (transferring) -> NOT ready!
    party[4].inSameInstance = true;
    party[4].transferring = true;
    auto rXfer = EvaluateRosterReadiness(party, pol);
    assert(!rXfer.ready && rXfer.reason == "member_transferring");

    // 5. Transfer finishes -> ready again!
    party[4].transferring = false;
    assert(EvaluateRosterReadiness(party, pol).ready);
}

static void TestDeadHealerShortPartyAndChainPullConsistency()
{
    // Deliberate 2-player short run (tank + owner warrior, no healer slot): all 2 slots present -> ready!
    std::vector<RosterMember> shortParty = {
        MakeMember(1, false, false, true),
        MakeMember(3, false, true),
    };
    RosterReadinessPolicy pol;
    auto rShort = EvaluateRosterReadiness(shortParty, pol);
    assert(rShort.ready && !rShort.hasAnyHealerSlot && rShort.totalSlots == 2);

    // 3-player party with dead healer -> NOT ready for EITHER initial pull or chain pull!
    std::vector<RosterMember> withHealer = {
        MakeMember(1, false, false, true),
        MakeMember(2, true, false),
        MakeMember(3, false, true),
    };
    withHealer[1].alive = false;
    auto rDeadInit = EvaluateRosterReadiness(withHealer, pol);
    assert(!rDeadInit.ready && rDeadInit.reason == "healer_dead");

    RosterReadinessPolicy chainPol;
    chainPol.isChainPull = true;
    chainPol.engagedCount = 1;
    auto rDeadChain = EvaluateRosterReadiness(withHealer, chainPol);
    assert(!rDeadChain.ready && rDeadChain.reason == "healer_dead");

    // Revive healer, put party in combat -> initial pull blocked by member_in_combat, chain pull READY!
    withHealer[1].alive = true;
    withHealer[0].inCombat = true;
    assert(EvaluateRosterReadiness(withHealer, pol).reason == "member_in_combat");
    assert(EvaluateRosterReadiness(withHealer, chainPol).ready);

    // Owner warrior (no mana) with bot healer at 0% mana -> BOTH initial and chain pull MUST block!
    withHealer[0].inCombat = false;
    withHealer[1].manaPct = 0;
    assert(EvaluateRosterReadiness(withHealer, pol).reason == "healer_low_mana");
    assert(EvaluateRosterReadiness(withHealer, chainPol).reason == "healer_low_mana");
}

int main()
{
    TestExactInstanceAndDisconnectReconnect();
    TestDeadHealerShortPartyAndChainPullConsistency();
    std::cout << "ALL_ISSUE39_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue39PullReadiness(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_pull_readiness_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue39.cpp"
            exe = pathlib.Path(td) / "test_issue39"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            compile_cmd = [
                CXX,
                "-std=c++17",
                "-Wall",
                "-Wextra",
                "-Werror",
                f"-I{BOT_DIR}",
                str(src),
                "-o",
                str(exe),
            ]
            res = subprocess.run(compile_cmd, capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, msg=f"Compile failed:\n{res.stderr}")
            run = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, msg=f"Test binary failed:\n{run.stderr}\n{run.stdout}")
            self.assertIn("ALL_ISSUE39_TESTS_PASSED", run.stdout)

    def test_exact_instance_and_complete_roster_wiring(self) -> None:
        text = LEAD_CPP.read_text(encoding="utf-8")
        self.assertIn('#include "CompanionPullReadinessLogic.h"', text)
        self.assertIn("bool SameExactInstance(Player const* a, WorldObject const* b)", text)
        self.assertIn("BuildRosterSnapshot(", text)
        self.assertIn("CompanionPullReadinessLogic::EvaluateRosterReadiness(roster, pol)", text)
        # EngagedWithGroup and GroupMemberBehind must iterate GetMemberSlots + map-local GetPlayer.
        eng_idx = text.find("bool EngagedWithGroup(")
        self.assertNotEqual(eng_idx, -1)
        self.assertIn("group->GetMemberSlots()", text[eng_idx : eng_idx + 500])
        behind_idx = text.find("bool GroupMemberBehind(")
        self.assertNotEqual(behind_idx, -1)
        self.assertIn("group->GetMemberSlots()", text[behind_idx : behind_idx + 800])
        self.assertIn("SameExactInstance(bot, member)", text[behind_idx : behind_idx + 800])


if __name__ == "__main__":
    unittest.main()
