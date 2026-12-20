"""#355 C walk-back hold: compiled rules and call-site wiring (revised on review of PR #362).

Rules, from the owner's approval and the review: the party holds (no new pulls) only for a bot-only coop group while a
member is returning and more than 25 yd away (the rejoin end). The return times out after 480 s, below the 600 s coop
stall timer. Start, arrived and timeout are logged where the rejoin starts or ends, before the timers are erased.
The owner-led sweep is in tests/test_owner_led_invariance.py (test_return_hold_gate).
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
LEAD = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp"
READINESS = BOT_DIR / "CompanionPullReadinessLogic.h"

CPP = r'''
#include "CompanionCoopReturnLogic.h"
#include "CompanionPullReadinessLogic.h"
#include <cstdio>
using namespace CompanionCoopReturn;
using namespace CompanionPullReadinessLogic;
static int fails = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); ++fails; } } while (0)
int main()
{
    CHECK(kArrivedYards == 25.0f);
    CHECK(kReturnTimeoutSec == 480u);
    CHECK(kReturnTimeoutSec < 600u);                 // below DEFAULT_STALL_TIMEOUT_SEC
    CHECK(ReturnHoldActive(true, true, 450.0f));     // 450 yd: hold
    CHECK(!ReturnHoldActive(true, true, 25.0f));     // at the rejoin end: release
    CHECK(!ReturnHoldActive(true, false, 450.0f));   // not returning: no hold
    CHECK(!ReturnHoldActive(false, true, 450.0f));   // owner-led / not bot-only: no hold
    CHECK(ReturnArrived(10.0f) && !ReturnArrived(450.0f));
    CHECK(!ReturnTimedOut(1000u, 1480u) && ReturnTimedOut(1000u, 1481u));
    CHECK(!ReturnTimedOut(2000u, 1000u));            // clock before start: not timed out

    // readiness gate: a returning member at 450 yd blocks the pull only in a bot-only coop group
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
    CHECK(make(false).reason != "member_returning");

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

    def test_readiness_call_site_passes_the_coop_gate(self) -> None:
        src = READINESS.read_text(encoding="utf-8")
        self.assertIn("CompanionCoopReturn::ReturnHoldActive(pol.isCoopGroup, m.isReturning, m.distance)", src)
        self.assertIn('firstFailure = "member_returning";', src)

    def test_lead_logs_start_arrived_timeout_before_erase(self) -> None:
        src = LEAD.read_text(encoding="utf-8")
        start = src.index("bool FindCoopRejoinWaypointForFollower(")
        body = src[start:src.index("\n}\n", start)]
        for field in ("coop_return start", "coop_return_timeout", "coop_return arrived"):
            self.assertIn(field, body)
        # the timeout log's seconds come from the value captured before the erase
        self.assertLess(body.index("rejoinStartedAtSec = sit->second"), body.index("gRejoinStartedAt.erase(low);"))
        self.assertNotIn("UpdateCoopReturnLog", src)
        self.assertNotIn("gCoopReturnTrack", src)
        # the roster reads only the rejoin timers, so owner-led (not coop) rosters are unchanged
        self.assertIn("if (coopGroup && !rm.isSelf)", src)

    def test_logout_prunes_return_timers(self) -> None:
        src = LEAD.read_text(encoding="utf-8")
        logout = src[src.index("void OnLogout(uint32 lowGuid)"):]
        self.assertIn("gMemberDiedAt.erase(lowGuid)", logout[:400])
        self.assertIn("gRejoinStartedAt.erase(lowGuid)", logout[:400])


if __name__ == "__main__":
    unittest.main()
