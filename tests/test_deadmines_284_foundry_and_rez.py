"""Compiled C++17 tests for #284 Deadmines Foundry |dz| pull guard, mid-combat rez wait, and solo-tank rejoin."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestDeadmines284FoundryAndRez(unittest.TestCase):
    def test_coop_corpse_logic_bot_only_combat_and_post_combat_window(self) -> None:
        header_dir = MIRROR / "src/Bot"
        cpp = r"""
#include <cassert>
#include "CompanionCoopCorpseLogic.h"
using namespace CompanionCoopCorpse;

int main() {
    // 1. Positional aggregate init compatibility (existing callers)
    assert(DecideCoopDungeonRelease({true, true, true, false, 1, kWaitForHealerRezSec - 1}) == ReleaseDecision::WAIT_FOR_REZ);
    assert(DecideCoopDungeonRelease({true, true, true, false, 1, kWaitForHealerRezSec}) == ReleaseDecision::ALLOW_RELEASE);

    // 2. Bot-only group + alive rez-capable member still in combat: wait past 30s (up to 180s)
    ReleaseInput in;
    in.isCompanion = true;
    in.inLfgGroup = true;
    in.inDungeonMap = true;
    in.aliveSameInstanceMembers = 4;
    in.deadSeconds = 60;
    in.aliveSameInstanceInCombat = true;
    in.botOnlyCoopGroup = true;
    in.aliveRezCapableInInstance = true;
    in.postCombatSeconds = -1;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::WAIT_FOR_REZ);

    // 3. Once combat ends at 60s dead, postCombatSeconds resets the 30s rez grace window!
    in.aliveSameInstanceInCombat = false;
    in.postCombatSeconds = 5;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::WAIT_FOR_REZ);
    in.postCombatSeconds = 29;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::WAIT_FOR_REZ);
    in.postCombatSeconds = 30;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE);

    // 4. Owner-led group (botOnlyCoopGroup = false): unchanged, does NOT extend wait to 180s
    in.botOnlyCoopGroup = false;
    in.aliveSameInstanceInCombat = true;
    in.deadSeconds = 40;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE);

    // 5. No rez-capable class alive: does NOT extend wait past 30s
    in.botOnlyCoopGroup = true;
    in.aliveRezCapableInInstance = false;
    in.aliveSameInstanceInCombat = true;
    in.deadSeconds = 40;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE);

    // 6. Bounded cap: >= 180s allows release even if combat is stuck
    in.aliveRezCapableInInstance = true;
    in.deadSeconds = 180;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE);

    // 7. Full wipe (0 alive): releases immediately regardless of combat flag
    in.aliveSameInstanceMembers = 0;
    in.deadSeconds = 5;
    assert(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t.cpp"
            exe = Path(tmp) / "t"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(["g++", "-std=c++17", f"-I{header_dir}", str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_pull_readiness_dz_and_rejoin_pure_helpers(self) -> None:
        header_dir = MIRROR / "src/Bot"
        cpp = r"""
#include <cassert>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

int main() {
    // Owner-led groups (Brannoc): NEVER deferred and NEVER dz_walk
    assert(!ShouldDeferNearPullForElevation(true, 20.0f));
    assert(!ShouldWalkDownToElevation(true, true, true, 20.0f));

    // Bot-only groups: |dz| > 8 deferred from near-pull
    assert(!ShouldDeferNearPullForElevation(false, 7.9f));
    assert(ShouldDeferNearPullForElevation(false, 8.1f));
    assert(ShouldDeferNearPullForElevation(false, -31.9f));

    // Bot-only dz_walk: only when far && inLos && |dz| > 8 (out-of-LOS preserves #291 approach)
    assert(ShouldWalkDownToElevation(false, true, true, -31.9f));
    assert(!ShouldWalkDownToElevation(false, true, false, -31.9f));
    assert(!ShouldWalkDownToElevation(false, false, true, -31.9f));
    assert(!ShouldWalkDownToElevation(false, true, true, 5.0f));

    // Rejoin party ahead: requires no hostile near tank, tank > 25 yd from wp, party >= 20 yd closer
    assert(ShouldRejoinPartyAhead(120.0f, 30.0f, false));
    assert(!ShouldRejoinPartyAhead(120.0f, 30.0f, true));    // hostile nearby blocks rejoin
    assert(!ShouldRejoinPartyAhead(20.0f, 5.0f, false));     // tank already at wp
    assert(!ShouldRejoinPartyAhead(50.0f, 40.0f, false));    // party not significantly ahead
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t2.cpp"
            exe = Path(tmp) / "t2"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(["g++", "-std=c++17", f"-I{header_dir}", str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_wiring_in_native_sources(self) -> None:
        lead = (MIRROR / "src/Ai/Base/Strategy/CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("ShouldDeferNearPullForElevation(", lead)
        self.assertIn("ShouldWalkDownToElevation(", lead)
        self.assertIn('NoteLeadBranch(bot, "dz_walk", waivedAhead)', lead)
        self.assertIn("ShouldRejoinPartyAhead(", lead)
        self.assertIn('NoteLeadBranch(bot, "rejoin_waypoint")', lead)

        rel = (MIRROR / "src/Ai/Base/Actions/ReleaseSpiritAction.cpp").read_text(encoding="utf-8")
        self.assertIn("in.botOnlyCoopGroup = !sCompanionBotMgr.IsGroupedWithOwner(bot);", rel)
        self.assertIn("in.postCombatSeconds = TrackCoopPostCombatSeconds(", rel)


if __name__ == "__main__":
    unittest.main()
