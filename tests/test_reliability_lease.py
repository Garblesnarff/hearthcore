"""Lease outcome contract (#28) and lease history lifecycle (#29): pure logic compiled with g++ -Werror + wiring checks.

Evidence level: native C++17 compile + run of header-only logic. The AzerothCore wiring is not compiled here."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cassert>
#include <map>
#include <string>
#include "CompanionLeaseLogic.h"
using namespace CompanionLeaseLogic;

static EndRecord R(EndKind k, char const* reason, std::uint32_t gen = 7)
{ EndRecord r; r.generation = gen; r.kind = k; r.reason = reason; return r; }

int main()
{
    // ---- #28 ----
    // three owner interruptions in a row never count as failed work, so three never reach the abandon limit
    {
        int counted = 0;
        for (char const* why : {"replaced:duty:bank", "interrupt:owner-cmd", "interrupt:group", "idle-unstuck", "logout"})
            counted += CountsAsWorkFailure("lease-ended", false, R(EndKind::Neutral, why)) ? 1 : 0;
        assert(counted == 0);
        // an unknown cause (lease disabled, record replaced) is neutral too
        assert(!CountsAsWorkFailure("lease-ended", false, EndRecord()));
        // a Neutral record is never a failure, whatever the quest code reported
        assert(!CountsAsWorkFailure("fail:unreachable", false, R(EndKind::Neutral, "interrupt:group")));
    }
    // genuine failures stay bounded and counted
    assert(CountsAsWorkFailure("lease-ended", false, R(EndKind::Failure, "stall")));
    assert(CountsAsWorkFailure("lease-ended", false, R(EndKind::Failure, "timeout")));
    assert(CountsAsWorkFailure("lease-ended", false, R(EndKind::Failure, "danger")));
    assert(CountsAsWorkFailure("fail:unreachable", false, EndRecord()));
    assert(CountsAsWorkFailure("fail:danger-zone", false, EndRecord()));
    assert(!CountsAsWorkFailure("lease-ended", false, R(EndKind::Failure, "fail:something-else")));
    // transport-only failures are distinguished
    for (char const* t : {"fail:no-transport", "fail:taxi", "fail:no-flight-master"})
        assert(!CountsAsWorkFailure(t, false, EndRecord()));
    // success never counts
    assert(!CountsAsWorkFailure("turned-in", true, EndRecord()));
    // stale cleanup must not end a replacement lease with the same owner string
    assert(MayEndLease(3, 3) && !MayEndLease(3, 4) && MayEndLease(0, 4) && MayEndLease(3, 0));

    // ---- #29 ----
    std::uint32_t const budget = 3, cd = 900;
    // 3 failures: cooldown after each, budget hold after the third
    {
        DestHistory d; std::uint32_t t = 1000;
        for (int i = 0; i < 3; ++i)
        {
            assert(Check(d, t, 20, budget) == Gate::Open);
            NoteFailure(d, t, 20, cd);
            assert(Check(d, t + 1, 20, budget) == (i < 2 ? Gate::Cooldown : Gate::Budget));
            t += cd + 1;
        }
        assert(Check(d, t, 20, budget) == Gate::Budget);                 // cooldown over, budget still holds
        assert(Check(d, t + BUDGET_HOLD_SEC - 2000, 20, budget) == Gate::Budget);
        // 6 hours after the last failure: one probing attempt, then a new failure re-exhausts
        std::uint32_t const later = d.lastFailSec + BUDGET_HOLD_SEC;
        assert(Check(d, later, 20, budget) == Gate::Open && d.fails == budget - 1);
        NoteFailure(d, later, 20, cd);
        assert(Check(d, later + cd + 1, 20, budget) == Gate::Budget);
    }
    // two levels stronger lifts the hold immediately (material change)
    { DestHistory d; for (int i = 0; i < 3; ++i) NoteFailure(d, 100, 20, 0);
      assert(Check(d, 200, 21, budget) == Gate::Budget); assert(Check(d, 200, 22, budget) == Gate::Open); }
    // success between failures resets the count, so the destination never reaches the budget
    { DestHistory d; NoteFailure(d, 10, 20, 0); NoteFailure(d, 20, 20, 0); NoteSuccess(d, 30, 0);
      assert(d.fails == 0 && d.successes == 1);
      NoteFailure(d, 40, 20, 0); NoteFailure(d, 50, 20, 0); assert(Check(d, 60, 20, budget) == Gate::Open); }
    // success with cooldownOnSuccess keeps the far-duty cooldown but clears the failures
    { DestHistory d; NoteFailure(d, 10, 20, 0); NoteSuccess(d, 30, cd); assert(d.fails == 0 && Check(d, 31, 20, budget) == Gate::Cooldown); }

    // area and time: two fights in the same area count; a different area does not; old events fall out; lease change keeps
    {
        AreaEvents e;
        e.Add(1000, 10); e.Add(1100, 20);
        assert(e.CountLatestArea() == 1);
        e.Add(1200, 20);
        assert(e.CountLatestArea() == 2 && e.FirstSecLatestArea() == 1100);
        e.Prune(1000 + 600, 600);
        assert(e.Size() == 2 && e.CountLatestArea() == 2);    // the 1000 entry fell out of the window
        e.Prune(5000, 600);
        assert(e.Empty());
        for (std::uint32_t i = 0; i < 100; ++i) e.Add(i, i);
        assert(e.Size() == AreaEvents::CAP);                  // hard cap
    }
    // eviction: idle destinations expire, pending ones stay, per-character cap holds
    {
        std::map<std::string, DestHistory> m;
        m["old"].lastAttemptSec = 100;
        m["fresh"].lastAttemptSec = 90000;
        m["cooling"].lastAttemptSec = 100; m["cooling"].cooldownUntilSec = 200000;
        assert(Evict(m, 100000, 86400, 256) == 1 && m.count("fresh") && m.count("cooling") && !m.count("old"));
        std::map<std::string, DestHistory> big;
        for (int i = 0; i < 400; ++i) big["k" + std::to_string(i)].lastAttemptSec = 100000 + i;
        Evict(big, 100500, 86400, 256);
        assert(big.size() == 256 && big.count("k399") && !big.count("k0"));
    }
    return 0;
}
"""


class LeaseLogicTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_lease_logic(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src),
                                   "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_wiring(self):
        lease = (SRC / "Bot/CompanionLease.cpp").read_text()
        self.assertIn("CompanionLeaseLogic::Check(", lease)
        self.assertIn("CompanionLeaseLogic::NoteSuccess(", lease)
        self.assertNotIn("st.dangerSecs.clear();\n    st.deathSecs.clear();", lease)   # Begin no longer erases evidence
        self.assertIn("IsNonMeleeSpellCast(false)", lease)                          # hearth escape checks the cast state
        quest = (SRC / "Bot/CompanionQuest.cpp").read_text()
        self.assertIn("CompanionLeaseLogic::CountsAsWorkFailure(", quest)
        self.assertIn("CompanionLease::EndIfGeneration(", quest)
        self.assertNotIn("if (!success && trip.kind == TripKind::Work && !trip.zUnknown)", quest)
        hook = (SRC / "Script/Playerbots.cpp").read_text()
        self.assertIn("OnBotLogout(", hook)


if __name__ == "__main__":
    unittest.main()
