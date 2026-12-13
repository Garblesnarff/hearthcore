"""Tests for #284 Deadmines Foundry |dz| pull guard, mid-combat rez wait, and solo-tank rejoin."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestDeadmines284FoundryAndRez(unittest.TestCase):
    def test_coop_corpse_logic_waits_while_party_in_combat(self) -> None:
        header = MIRROR / "src/Bot/CompanionCoopCorpseLogic.h"
        cpp = r"""
#include <cassert>
#include "CompanionCoopCorpseLogic.h"
using namespace CompanionCoopCorpse;

int main() {
    // Alive party members still fighting: wait past 30s (up to 180s)
    ReleaseInput in;
    in.isCompanion = true;
    in.inLfgGroup = true;
    in.inDungeonMap = true;
    in.aliveSameInstanceMembers = 4;
    in.aliveSameInstanceInCombat = true;
    in.deadSeconds = 60;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::WAIT_FOR_REZ);

    // Bounded cap: >= 180s allows release even if combat is stuck
    in.deadSeconds = 180;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE);

    // Out of combat after 30s: allows release as before
    in.aliveSameInstanceInCombat = false;
    in.deadSeconds = 35;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE);

    // Full wipe (0 alive): releases immediately regardless of combat flag
    in.aliveSameInstanceMembers = 0;
    in.aliveSameInstanceInCombat = true;
    in.deadSeconds = 5;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t.cpp"
            exe = Path(tmp) / "t"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", f"-I{header.parent}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_foundry_dz_guards_and_rejoin_present(self) -> None:
        lead = (MIRROR / "src/Ai/Base/Strategy/CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("std::fabs(unit->GetPositionZ() - botZ) > CompanionPullReadinessLogic::MAX_GATHER_LEVEL_DELTA_Z", lead)
        self.assertIn("std::fabs(target->GetPositionZ() - bot->GetPositionZ()) >", lead)
        self.assertIn('NoteLeadBranch(bot, "rejoin_waypoint")', lead)

        rel = (MIRROR / "src/Ai/Base/Actions/ReleaseSpiritAction.cpp").read_text(encoding="utf-8")
        self.assertIn("in.aliveSameInstanceInCombat = aliveInCombat;", rel)


if __name__ == "__main__":
    unittest.main()
