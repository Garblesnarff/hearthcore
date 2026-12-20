"""#355 Phase 2c: compiled checks for the walk-back hold (bot-only coop only).

Compiles a C++17 check against CompanionCoopReturnLogic.h and CompanionPullReadinessLogic.h. Checks the approved
rules: 450 yd -> party holds; 10 yd -> released; 10 min -> timeout; owner-led (never returning) -> unchanged; and the
readiness gate returns member_returning only when the coop flag is on.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
CALLSITE = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp"

CPP = r'''
#include "CompanionCoopReturnLogic.h"
#include "CompanionPullReadinessLogic.h"
#include <cstdio>
#include <string>
using namespace CompanionCoopReturn;
using namespace CompanionPullReadinessLogic;
static int fails = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); ++fails; } } while (0)

int main()
{
    // hold rule: 450 yd holds, 10 yd releases, not returning never holds
    CHECK(ReturnHoldActive(true, 450.0f));
    CHECK(!ReturnHoldActive(true, 10.0f));
    CHECK(!ReturnHoldActive(true, 15.0f));
    CHECK(!ReturnHoldActive(false, 450.0f));
    CHECK(kReturnTimeoutSec == 600u);

    // transitions: start -> stays -> arrived -> stays; one event per transition
    ReturnState s = ReturnState::IDLE;
    ReturnState n = NextReturnState(s, {true, false, 450.0f});
    CHECK(n == ReturnState::RETURNING);
    CHECK(ReturnTransitionEvent(s, n) == ReturnEvent::START);
    s = n; n = NextReturnState(s, {true, false, 300.0f});
    CHECK(n == ReturnState::RETURNING);
    CHECK(ReturnTransitionEvent(s, n) == ReturnEvent::NONE);
    s = n; n = NextReturnState(s, {true, false, 10.0f});
    CHECK(n == ReturnState::ARRIVED);
    CHECK(ReturnTransitionEvent(s, n) == ReturnEvent::ARRIVED);
    s = n; n = NextReturnState(s, {true, false, 10.0f});
    CHECK(n == ReturnState::ARRIVED);
    CHECK(ReturnTransitionEvent(s, n) == ReturnEvent::NONE);

    // timeout: returns TIMEOUT once, then IDLE when the return stops
    s = ReturnState::RETURNING;
    n = NextReturnState(s, {true, true, 450.0f});
    CHECK(n == ReturnState::TIMEOUT);
    CHECK(ReturnTransitionEvent(s, n) == ReturnEvent::TIMEOUT);
    s = n; n = NextReturnState(s, {false, false, 450.0f});
    CHECK(n == ReturnState::IDLE);
    CHECK(ReturnTransitionEvent(s, n) == ReturnEvent::NONE);

    // owner-led / never returning: the state never leaves IDLE and nothing logs
    s = ReturnState::IDLE;
    for (int i = 0; i < 100; ++i) {
        n = NextReturnState(s, {false, false, 450.0f});
        CHECK(n == ReturnState::IDLE);
        CHECK(ReturnTransitionEvent(s, n) == ReturnEvent::NONE);
        s = n;
    }

    // readiness gate: a returning member at 450 yd blocks the pull only when the coop flag is on
    auto make = [](bool coop) {
        std::vector<RosterMember> r(2);
        r[0].lowGuid = 1; r[0].isSelf = true; r[0].connected = true; r[0].inSameInstance = true; r[0].alive = true;
        r[0].healthPct = 100.0f; r[0].distance = 0.0f; r[0].inLos = true;
        r[1].lowGuid = 2; r[1].connected = true; r[1].inSameInstance = true; r[1].alive = true;
        r[1].healthPct = 100.0f; r[1].distance = 450.0f; r[1].isReturning = true; r[1].inLos = false;
        RosterReadinessPolicy pol; pol.isCoopGroup = coop; pol.requireInRange = false;
        return EvaluateRosterReadiness(r, pol);
    };
    RosterReadinessResult coop = make(true);
    CHECK(!coop.ready);
    CHECK(coop.reason == "member_returning");
    RosterReadinessResult owner = make(false);
    CHECK(owner.reason != "member_returning");

    std::printf(fails ? "FAILED %d\n" : "OK\n", fails);
    return fails ? 1 : 0;
}
'''


class TestCoopReturnHold355(unittest.TestCase):
    def test_compiled_hold_rules(self) -> None:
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

    def test_callsite_is_coop_gated_and_logs_approved_lines(self) -> None:
        src = CALLSITE.read_text(encoding="utf-8")
        self.assertIn("if (coopGroup && !rm.isSelf)", src)
        self.assertIn("rm.isReturning = rs.returning;", src)
        for line in ("coop_return start", "coop_return arrived", "coop_return_timeout"):
            self.assertIn(line, src)
        self.assertIn("kReturnTimeoutSec", src)
        self.assertIn("kReturnWindowSec", src)
        self.assertNotIn("> 120u)", src)


if __name__ == "__main__":
    unittest.main()
