"""Issue #35 (including consolidated #77): Unify actual healer readiness, selection,
owner-mark safety policy, and bounded tether recovery + stall watchdog.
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

static RosterMember Make(std::uint32_t guid, bool healer, bool owner, float dist = 12.0f, std::uint32_t manaPct = 100)
{
    RosterMember m;
    m.lowGuid = guid;
    m.name = "U" + std::to_string(guid);
    m.isHealer = healer;
    m.isOwner = owner;
    m.connected = true;
    m.inSameInstance = true;
    m.alive = true;
    m.healthPct = 100.0f;
    m.maxMana = healer ? 1000 : 0;
    m.manaPct = manaPct;
    m.distance = dist;
    m.inLos = true;
    return m;
}

static void TestOwnerHealerOwnerWarriorAndMultipleHealers()
{
    RosterReadinessPolicy pol;
    pol.minHealerManaPct = 40;

    // 1. Owner warrior (no mana) + bot healer at 0% mana -> MUST block BOTH initial and chain pull!
    std::vector<RosterMember> warOwner = {
        Make(1, false, false, 0.0f),
        Make(2, false, true, 10.0f, 0),    // owner warrior
        Make(3, true, false, 15.0f, 0),    // bot healer OOM
    };
    warOwner[0].isSelf = true;
    assert(EvaluateRosterReadiness(warOwner, pol).reason == "healer_low_mana");
    RosterReadinessPolicy chain = pol;
    chain.isChainPull = true;
    assert(EvaluateRosterReadiness(warOwner, chain).reason == "healer_low_mana");

    // 2. Owner healer at 20% mana + full-mana bot healer closer -> owner mana STILL blocks!
    std::vector<RosterMember> twoHealers = {
        Make(1, false, false, 0.0f),
        Make(2, true, true, 25.0f, 20),    // owner healer low mana
        Make(3, true, false, 10.0f, 100),  // nearer bot healer
    };
    twoHealers[0].isSelf = true;
    assert(SelectNearestAliveHealerIndex(twoHealers) == 2);
    assert(!EvaluateRosterReadiness(twoHealers, pol).ready);

    // 3. Multiple healers: second healer drinking blocks initial pull.
    twoHealers[1].manaPct = 90;
    twoHealers[1].isDrinking = true;
    assert(EvaluateRosterReadiness(twoHealers, pol).reason == "owner_drinking");
    twoHealers[1].isOwner = false;
    twoHealers[0].isOwner = true;  // self as owner to isolate non-owner second healer
    assert(EvaluateRosterReadiness(twoHealers, pol).reason == "healer_drinking");

    // 4. Disconnected healer -> explicit healer_disconnected (no fallback to non-healer owner).
    std::vector<RosterMember> discHealer = {
        Make(1, false, false, 0.0f),
        Make(2, false, true, 10.0f, 0),
        Make(3, true, false, 15.0f, 100),
    };
    discHealer[0].isSelf = true;
    discHealer[2].connected = false;
    discHealer[2].inSameInstance = false;
    assert(EvaluateRosterReadiness(discHealer, pol).reason == "healer_disconnected");

    // 5. Intentional no-healer owner-led run -> ready when owner is not AFK.
    std::vector<RosterMember> noHealer = {
        Make(1, false, false, 0.0f),
        Make(2, false, true, 10.0f, 0),
    };
    noHealer[0].isSelf = true;
    assert(EvaluateRosterReadiness(noHealer, pol).ready);
    noHealer[1].isAfk = true;
    assert(EvaluateRosterReadiness(noHealer, pol).reason == "owner_afk");
}

static void TestBoundedTetherRegroupWatchdogAndOwnerOverrideSafety()
{
    TetherInput in;
    in.hasAnyHealerSlot = true;
    in.healerAliveInInstance = true;
    in.healerInRangeAndLos = false;
    in.healerSafeForOwnerOverride = true;
    in.waitAnnounceMs = 5000;
    in.regroupAfterMs = 15000;
    in.stallWatchdogMs = 45000;

    // 1. Initial wait (< 5s).
    in.waitedMs = 2000;
    auto d1 = EvaluateHealerTether(in);
    assert(!d1.allowPull && d1.action == TetherAction::Wait && !d1.shouldRegroup);

    // 2. Announce at 5s.
    in.waitedMs = 5000;
    auto d2 = EvaluateHealerTether(in);
    assert(!d2.allowPull && d2.action == TetherAction::AnnounceAndWait && d2.shouldAnnounce);

    // 3. Regroup toward healer at 15s (does NOT wait in place forever!).
    in.alreadyAnnounced = true;
    in.waitedMs = 15000;
    auto d3 = EvaluateHealerTether(in);
    assert(!d3.allowPull && d3.action == TetherAction::RegroupToHealer && d3.shouldRegroup);

    // 4. Stall watchdog at 45s logs once and keeps regrouping.
    in.waitedMs = 45000;
    auto d4 = EvaluateHealerTether(in);
    assert(!d4.allowPull && d4.action == TetherAction::StallWatchdog && d4.shouldLogWatchdog && d4.shouldRegroup);

    // 5. Owner override allows pull when healer is alive & safe.
    in.ownerOverrideActive = true;
    auto d5 = EvaluateHealerTether(in);
    assert(d5.allowPull && d5.action == TetherAction::Proceed && d5.reason == "owner_override");

    // 6. Hard safety policy: owner override NEVER bypasses a dead/absent healer or 0%-mana drinking healer!
    in.healerSafeForOwnerOverride = false;
    assert(!EvaluateHealerTether(in).allowPull);
    in.healerAliveInInstance = false;
    in.healerSafeForOwnerOverride = true;
    assert(!EvaluateHealerTether(in).allowPull);

    // 7. No healer slot in group -> proceeds cleanly (never stalls on nonexistent healer).
    in.hasAnyHealerSlot = false;
    assert(EvaluateHealerTether(in).allowPull);
}

int main()
{
    TestOwnerHealerOwnerWarriorAndMultipleHealers();
    TestBoundedTetherRegroupWatchdogAndOwnerOverrideSafety();
    std::cout << "ALL_ISSUE35_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue35HealerReadiness(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_healer_readiness_and_tether_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue35.cpp"
            exe = pathlib.Path(td) / "test_issue35"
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
            self.assertIn("ALL_ISSUE35_TESTS_PASSED", run.stdout)

    def test_wiring_in_companion_lead_strategy(self) -> None:
        text = LEAD_CPP.read_text(encoding="utf-8")
        self.assertIn("CompanionPullReadinessLogic::EvaluateHealerTether(", text)
        self.assertIn("healer tether stall watchdog:", text)
        self.assertIn("regroupHealerGuid", text)
        self.assertIn("gKnownGroupHealers", text)
        self.assertIn("bot->GetGroup()->IsMember(regroupGuid)", text)
        self.assertIn("!bot->IsWithinLOSInMap(regroupHealer) || bot->GetDistance(regroupHealer) > tetherRange", text)
        # FindGroupHealer must NOT fall back to FindOwnerOnlineFor and must skip tank itself!
        fgh_idx = text.find("Player* FindGroupHealer(")
        self.assertNotEqual(fgh_idx, -1)
        fgh_body = text[fgh_idx : fgh_idx + 1800]
        self.assertNotIn("FindOwnerOnlineFor", fgh_body)
        self.assertIn("slot.guid == tank->GetGUID()", fgh_body)
        self.assertIn("SameExactInstance(tank, member)", fgh_body)
        self.assertIn("member->IsAlive()", fgh_body)


if __name__ == "__main__":
    unittest.main()
