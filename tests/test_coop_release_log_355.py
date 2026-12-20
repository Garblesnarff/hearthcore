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
#include <cstdio>
using namespace CompanionCoopCorpse;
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
