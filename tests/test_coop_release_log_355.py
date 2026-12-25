"""#355 Phase 2a: compiled checks for the coop release / rez logging rules (logging only, no behaviour change).

Compiles a small C++17 translation unit against mod-playerbots-companions/src/Bot/CompanionCoopCorpseLogic.h and
runs it. Checks: a decision logs once per change (the first decision counts as a change, a repeat does not);
the rez-attempt log is rate limited to 5 s per (healer, dead member); the reason order puts no_strategy first.
Also static wiring checks on ReleaseSpiritAction.cpp (the log lines carry the approved fields).
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
RELEASE = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Actions" / "ReleaseSpiritAction.cpp"

CPP = r'''
#include "CompanionCoopCorpseLogic.h"
#include "CompanionCoopLifecycleLogic.h"
#include <cstdio>
using namespace CompanionCoopCorpse;
using namespace CompanionCoopLifecycle;
static int fails = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); ++fails; } } while (0)

int main()
{
    // decision logging: first decision logs, a repeat does not, a change logs once
    ReleaseDecision last = ReleaseDecision::NOT_APPLICABLE;
    CHECK(ReleaseDecisionChanged(last, ReleaseDecision::WAIT_FOR_REZ));
    last = ReleaseDecision::WAIT_FOR_REZ;
    CHECK(!ReleaseDecisionChanged(last, ReleaseDecision::WAIT_FOR_REZ));
    CHECK(!ReleaseDecisionChanged(last, ReleaseDecision::WAIT_FOR_REZ));
    CHECK(ReleaseDecisionChanged(last, ReleaseDecision::ALLOW_RELEASE));
    last = ReleaseDecision::ALLOW_RELEASE;
    CHECK(!ReleaseDecisionChanged(last, ReleaseDecision::ALLOW_RELEASE));
    CHECK(!ReleaseDecisionChanged(ReleaseDecision::WAIT_FOR_REZ, ReleaseDecision::NOT_APPLICABLE));

    // rate limit: first line due, repeats within 5 s not due, due again at 5 s
    CHECK(RezLogDue(0u, 1000u));
    CHECK(!RezLogDue(1000u, 1000u));
    CHECK(!RezLogDue(1000u, 5999u));
    CHECK(RezLogDue(1000u, 6000u));

    // reason order: no_strategy wins over combat; then combat, drinking, moving, range, los, cooldown, none
    RezAttemptInput ok; ok.healerHasNonCombatStrategy = true; ok.targetInRange = true; ok.targetInLineOfSight = true;
    CHECK(DecideRezAttemptReason(ok) == RezAttemptReason::NONE);
    RezAttemptInput in = ok; in.healerHasNonCombatStrategy = false; in.healerInCombat = true;
    CHECK(DecideRezAttemptReason(in) == RezAttemptReason::NO_STRATEGY);
    in = ok; in.healerInCombat = true; CHECK(DecideRezAttemptReason(in) == RezAttemptReason::COMBAT);
    in = ok; in.healerDrinking = true; CHECK(DecideRezAttemptReason(in) == RezAttemptReason::DRINKING);
    in = ok; in.healerMoving = true; CHECK(DecideRezAttemptReason(in) == RezAttemptReason::MOVING);
    in = ok; in.targetInRange = false; CHECK(DecideRezAttemptReason(in) == RezAttemptReason::RANGE);
    in = ok; in.targetInLineOfSight = false; CHECK(DecideRezAttemptReason(in) == RezAttemptReason::LOS);
    in = ok; in.rezOnCooldown = true; CHECK(DecideRezAttemptReason(in) == RezAttemptReason::COOLDOWN);
    CHECK(std::string(RezAttemptReasonName(RezAttemptReason::NO_STRATEGY)) == "no_strategy");
    CHECK(std::string(RezAttemptReasonName(RezAttemptReason::NONE)) == "none");

    // #355 rez approach: bot-only coop healer walks when out of LOS or > 25 yd; yields when in range + LOS
    CoopRezApproachInput ra;
    ra.groupedWithOwner = false; ra.inAuthorizedCoopGroup = true; ra.inDungeon = true;
    ra.healerAlive = true; ra.hasRezSpell = true; ra.targetDeadCorpseSameInstance = true;
    ra.distToTargetYd = 11.9f; ra.targetInLineOfSight = false;
    CHECK(ShouldWalkToCoopRezTarget(ra));           // dm-i21b Run 1 case: 11.9 yd out of LOS
    ra.targetInLineOfSight = true;
    CHECK(!ShouldWalkToCoopRezTarget(ra));          // already in range (<=25 yd) and LOS -> cast rez
    ra.distToTargetYd = 35.0f;
    CHECK(ShouldWalkToCoopRezTarget(ra));           // out of 25 yd range even with LOS -> walk closer
    ra.distToTargetYd = 125.0f;
    CHECK(!ShouldWalkToCoopRezTarget(ra));          // beyond 120 yd safety cap
    ra.distToTargetYd = 11.9f; ra.targetInLineOfSight = false; ra.groupInCombat = true;
    CHECK(!ShouldWalkToCoopRezTarget(ra));          // never walk to corpse while group is in combat
    ra.groupInCombat = false; ra.healerDrinking = true;
    CHECK(!ShouldWalkToCoopRezTarget(ra));          // finish drinking first
    ra.healerDrinking = false; ra.groupedWithOwner = true;
    CHECK(!ShouldWalkToCoopRezTarget(ra));          // owner-led groups untouched

    // #355 monotonic rejoin waypoint: reproduces dm-i21b Run 1 wp=0 <-> wp=1 oscillation trap
    DungeonRouteSpec route;
    route.mapId = 36;
    route.waypoints = {
        {0.0f, 0.0f, 0.0f},
        {40.0f, 0.0f, 0.0f},
        {80.0f, 0.0f, 0.0f},
        {120.0f, 0.0f, 0.0f},
    };
    float ox = 0.0f, oy = 0.0f, oz = 0.0f;
    std::size_t wp = 99;
    // Bot arrives within 12 yd of wp[0] -> advances to wp[1]
    CHECK(SelectRejoinWaypointTowardsTank(route, 10.0f, 0.0f, 0.0f, 120.0f, 0.0f, 0.0f, ox, oy, oz, &wp, 0));
    CHECK(wp == 1);
    // Bot walks 15 yd past wp[0] (still closer to wp[0] than wp[1]!): with minWpIdx=1, NEVER regresses to wp[0]
    CHECK(SelectRejoinWaypointTowardsTank(route, 15.0f, 0.0f, 0.0f, 120.0f, 0.0f, 0.0f, ox, oy, oz, &wp, 1));
    CHECK(wp == 1);
    // Bot reaches within 12 yd of wp[1] -> advances to wp[2]
    CHECK(SelectRejoinWaypointTowardsTank(route, 35.0f, 0.0f, 0.0f, 120.0f, 0.0f, 0.0f, ox, oy, oz, &wp, 1));
    CHECK(wp == 2);
    // Bot moves slightly past wp[1] (55 yd, closer to wp[1] than wp[2]): with minWpIdx=2, stays on wp[2]
    CHECK(SelectRejoinWaypointTowardsTank(route, 55.0f, 0.0f, 0.0f, 120.0f, 0.0f, 0.0f, ox, oy, oz, &wp, 2));
    CHECK(wp == 2);

    // The last leg: the floor is already the tank's waypoint, but the member is still far away -> keep walking.
    for (float x = 85.0f; x < 95.0f; x += 3.0f)
    {
        CHECK(SelectRejoinWaypointTowardsTank(route, x, 0.0f, 0.0f, 120.0f, 0.0f, 0.0f, ox, oy, oz, &wp, 3));
        CHECK(wp == 3);
    }
    CHECK(!SelectRejoinWaypointTowardsTank(route, 101.0f, 0.0f, 0.0f, 120.0f, 0.0f, 0.0f, ox, oy, oz, &wp, 3));
    // The tank walked back behind the floor: go to the tank, not past it.
    CHECK(SelectRejoinWaypointTowardsTank(route, 15.0f, 0.0f, 0.0f, 80.0f, 0.0f, 0.0f, ox, oy, oz, &wp, 3));
    CHECK(wp == 2);

    std::printf(fails ? "FAILED %d\n" : "OK\n", fails);
    return fails ? 1 : 0;
}
'''.replace("#include <cstdio>", "#include <cstdio>\n#include <string>")


class TestCoopReleaseLog355(unittest.TestCase):
    def test_compiled_logging_rules(self) -> None:
        cxx = shutil.which("g++") or shutil.which("clang++")
        if not cxx:
            self.skipTest("no C++ compiler available")
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "t.cpp"
            exe = Path(td) / "t"
            src.write_text(CPP, encoding="utf-8")
            subprocess.run([cxx, "-std=c++17", "-Wall", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(exe)],
                           check=True, capture_output=True, text=True)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("OK", run.stdout)

    def test_release_log_lines_carry_approved_fields(self) -> None:
        src = RELEASE.read_text(encoding="utf-8")
        for field in ("coop_release decision=", "deadSec=", "postCombatSec=", "aliveInInstance=",
                      "aliveInCombat=", "rezCapableAlive=", "healer=", "healerDist=", "healerState="):
            self.assertIn(field, src)
        self.assertIn("coop_rez target=", src)
        self.assertIn("ReleaseDecisionChanged(", src)
        self.assertIn("RezLogDue(", src)
        self.assertIn('HasStrategy("nc", BOT_STATE_NON_COMBAT)', src)


if __name__ == "__main__":
    unittest.main()
