"""Compiled C++17 unit tests & wiring checks for #308 N7 (coop pre-pull pet passive & member hold)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopPetPassiveAndPrePullHold(unittest.TestCase):
    def test_compiled_n7_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

static CoopPetHoldInput BasePet() {
    CoopPetHoldInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.inDungeon = true;
    in.tankAliveSameInstance = true;
    in.tankInCombat = false;
    in.tankHasAggro = false;
    in.groupInCombat = false;
    return in;
}

static CoopPrePullHoldInput BaseMember() {
    CoopPrePullHoldInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.inDungeon = true;
    in.isTank = false;
    in.isHealer = false;
    in.tankAliveSameInstance = true;
    in.tankInCombat = false;
    in.tankHasAggro = false;
    in.memberAttacked = false;
    in.groupInCombat = false;
    return in;
}

int main() {
    // --- ShouldCoopPetHoldPassive ---
    // 1. Bot-only coop dungeon, tank walking out of combat: pet holds passive
    assert(ShouldCoopPetHoldPassive(BasePet()));
    // 2. Tank enters combat: restore defensive
    { auto in = BasePet(); in.tankInCombat = true; assert(!ShouldCoopPetHoldPassive(in)); }
    // 3. Tank has aggro: restore defensive
    { auto in = BasePet(); in.tankHasAggro = true; assert(!ShouldCoopPetHoldPassive(in)); }
    // 4. Group already in combat: restore defensive
    { auto in = BasePet(); in.groupInCombat = true; assert(!ShouldCoopPetHoldPassive(in)); }
    // 5. Owner-led group: NEVER passive
    { auto in = BasePet(); in.isGroupedWithOwner = true; assert(!ShouldCoopPetHoldPassive(in)); }
    // 6. Outside dungeon: NEVER passive
    { auto in = BasePet(); in.inDungeon = false; assert(!ShouldCoopPetHoldPassive(in)); }
    // 7. Tank dead/absent/other instance: NEVER passive
    { auto in = BasePet(); in.tankAliveSameInstance = false; assert(!ShouldCoopPetHoldPassive(in)); }
    // 7b. Not authorized coop group: NEVER passive
    { auto in = BasePet(); in.inAuthorizedCoopGroup = false; assert(!ShouldCoopPetHoldPassive(in)); }

    // --- ShouldRestoreTrackedCoopPetDefensive (restore ONLY what this module set) ---
    // Owner-ordered passive in an owner-led dungeon (not tracked by us): stays passive!
    assert(!ShouldRestoreTrackedCoopPetDefensive(/*coopTracked=*/false, /*wantCoopPassive=*/false));
    // Open-world or raid passive (e.g. AQ40 twins) not set by us: stays passive!
    assert(!ShouldRestoreTrackedCoopPetDefensive(/*coopTracked=*/false, /*wantCoopPassive=*/false));
    // Our passive + still holding pre-pull: stays passive
    assert(!ShouldRestoreTrackedCoopPetDefensive(/*coopTracked=*/true, /*wantCoopPassive=*/true));
    // Our passive + left dungeon / group became owner-led / tank engaged / coop off: restored!
    assert(ShouldRestoreTrackedCoopPetDefensive(/*coopTracked=*/true, /*wantCoopPassive=*/false));

    // --- ShouldRestoreCoopPetOnLoginCrash (one-shot login crash recovery only) ---
    // Crash case at login: companion + pet passive + dungeon map + NOT grouped with owner -> restored!
    assert(ShouldRestoreCoopPetOnLoginCrash(true, true, true, false));
    // Owner-ordered passive in owner-led dungeon -> stays passive!
    assert(!ShouldRestoreCoopPetOnLoginCrash(true, true, true, true));
    // Open-world passive not in a dungeon -> stays passive!
    assert(!ShouldRestoreCoopPetOnLoginCrash(true, true, false, false));
    // Already defensive -> no-op
    assert(!ShouldRestoreCoopPetOnLoginCrash(true, false, true, false));
    // Non-companion (human/random bot) -> never touch
    assert(!ShouldRestoreCoopPetOnLoginCrash(false, true, true, false));

    // --- ShouldCoopMemberHoldPrePull ---
    // 8. Bot-only coop dungeon, tank walking out of combat, member unattacked, group out of combat: hold
    assert(ShouldCoopMemberHoldPrePull(BaseMember()));
    // 9. Tank enters combat: member may engage
    { auto in = BaseMember(); in.tankInCombat = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 10. Tank has aggro: member may engage
    { auto in = BaseMember(); in.tankHasAggro = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 11. Member is attacked: may defend itself
    { auto in = BaseMember(); in.memberAttacked = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 11b. Group in combat (e.g. patrol attacks healer while tank walks): release immediately!
    { auto in = BaseMember(); in.groupInCombat = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 12. Owner-led group: NEVER held
    { auto in = BaseMember(); in.isGroupedWithOwner = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 12b. Not authorized coop group / not in dungeon / tank dead or in another instance: NEVER held
    { auto in = BaseMember(); in.inAuthorizedCoopGroup = false; assert(!ShouldCoopMemberHoldPrePull(in)); }
    { auto in = BaseMember(); in.inDungeon = false; assert(!ShouldCoopMemberHoldPrePull(in)); }
    { auto in = BaseMember(); in.tankAliveSameInstance = false; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 13. Tank or healer: NEVER held
    { auto in = BaseMember(); in.isTank = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    { auto in = BaseMember(); in.isHealer = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_n7.cpp"
            exe = Path(tmp) / "t_n7"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_n7_wiring(self) -> None:
        cls = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionClassStrategy.cpp").read_text(encoding="utf-8")
        lead = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        pb = (MIRROR / "src" / "Script" / "Playerbots.cpp").read_text(encoding="utf-8")
        self.assertIn("ShouldCoopPetHoldPassive(in)", cls)
        self.assertIn("ShouldRestoreTrackedCoopPetDefensive(coopTracked, wantPassive)", cls)
        self.assertIn("ShouldRestoreCoopPetOnLoginCrash(", cls)
        self.assertNotIn("ShouldRestorePetDefensive(", cls)
        self.assertIn("void OnLogin(Player* player)", cls)
        self.assertIn("void OnLogout(Player* player)", cls)
        self.assertIn("logout before save", cls)
        self.assertIn("pet->SetReactState(REACT_PASSIVE)", cls)
        self.assertIn("pet->SetReactState(REACT_DEFENSIVE)", cls)
        self.assertIn("cls_coop_pet", cls)
        self.assertIn("ShouldCoopMemberHoldPrePull(preIn)", lead)
        self.assertIn("preIn.groupInCombat = GroupInCombat(group, bot)", lead)
        self.assertIn("gPreTankLogAt.erase(lowGuid)", lead)
        self.assertIn("coop_pre_tank_block member={} target={} tankDist={:.1f}", lead)
        self.assertIn("CompanionClass::OnLogin(player)", pb)
        self.assertIn("CompanionClass::OnLogout(player)", pb)
        self.assertIn("CompanionLead::OnLogout(lowGuid)", pb)
        self.assertNotIn("OnPlayerMapChanged(Player* player)", pb)


if __name__ == "__main__":
    unittest.main()
