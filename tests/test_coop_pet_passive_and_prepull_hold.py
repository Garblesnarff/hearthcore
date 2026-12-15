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
    // 7. Tank dead/absent: NEVER passive
    { auto in = BasePet(); in.tankAliveSameInstance = false; assert(!ShouldCoopPetHoldPassive(in)); }

    // --- ShouldCoopMemberHoldPrePull ---
    // 8. Bot-only coop dungeon, tank walking out of combat, member unattacked: hold
    assert(ShouldCoopMemberHoldPrePull(BaseMember()));
    // 9. Tank enters combat: member may engage
    { auto in = BaseMember(); in.tankInCombat = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 10. Tank has aggro: member may engage
    { auto in = BaseMember(); in.tankHasAggro = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 11. Member is attacked: may defend itself
    { auto in = BaseMember(); in.memberAttacked = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
    // 12. Owner-led group: NEVER held
    { auto in = BaseMember(); in.isGroupedWithOwner = true; assert(!ShouldCoopMemberHoldPrePull(in)); }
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
        self.assertIn("ShouldCoopPetHoldPassive(in)", cls)
        self.assertIn("pet->SetReactState(REACT_PASSIVE)", cls)
        self.assertIn("pet->SetReactState(REACT_DEFENSIVE)", cls)
        self.assertIn("cls_coop_pet", cls)
        self.assertIn("ShouldCoopMemberHoldPrePull(preIn)", lead)
        self.assertIn("coop_prepull_hold", lead)


if __name__ == "__main__":
    unittest.main()
