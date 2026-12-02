"""Pull readiness from one roster snapshot (issues #39, #35): pure logic, compiled natively with g++ -Werror.

Evidence level: native C++17 compile + run of the header-only logic. It does NOT prove the AzerothCore wiring or any
in-game behavior."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cassert>
#include <vector>
#include "CompanionReadinessLogic.h"
using namespace CompanionReadiness;

static Member M(std::uint32_t id) { Member m; m.id = id; m.connected = m.present = m.alive = true; return m; }
static Member Tank() { Member m = M(1); m.self = true; return m; }
static Member Healer(std::uint32_t id, float d = 10.0f) { Member m = M(id); m.healerRole = true; m.distance = d; return m; }
static Member Dps(std::uint32_t id, float d = 10.0f) { Member m = M(id); m.distance = d; return m; }

int main()
{
    Policy p;
    // owner is the healer
    { Member o = Healer(2); o.isOwner = true; assert(Evaluate({Tank(), o, Dps(3)}, p).Ready()); }
    // owner warrior (no mana) with a BOT healer at zero mana: must NOT be ready (old code only read the owner)
    {
        Member o = Dps(2); o.isOwner = true; o.usesMana = false;
        Member h = Healer(3); h.manaPct = 0;
        Verdict v = Evaluate({Tank(), o, h}, p);
        assert(v.reason == Reason::HealerLowMana && v.subject == 3 && v.healerId == 3);
    }
    // multiple healers: nearest is selected; one with mana is enough; any drinking healer holds the pull
    {
        Member far = Healer(4, 30.0f), near = Healer(5, 5.0f); far.manaPct = 100; near.manaPct = 0;
        Verdict v = Evaluate({Tank(), far, near}, p);
        assert(v.Ready() && v.healerId == 5);
        far.drinking = true;
        assert(Evaluate({Tank(), far, near}, p).reason == Reason::HealerDrinking);
    }
    // no healer slot at all: a deliberately healer-less group is not blocked by healer checks
    assert(Evaluate({Tank(), Dps(2), Dps(3)}, p).Ready());
    // disconnected healer: healer-absent, and a grace period never waives it
    {
        Member h = Healer(6); h.connected = h.present = false; h.alive = false;
        Absence a;
        assert(Evaluate({Tank(), h, Dps(2)}, p, 1, 0, &a).reason == Reason::HealerAbsent);
        assert(Evaluate({Tank(), h, Dps(2)}, p, 1, 100000, &a).reason == Reason::HealerAbsent);
    }
    // dead healer is its own reason
    { Member h = Healer(6); h.alive = false; assert(Evaluate({Tank(), h}, p).reason == Reason::HealerAbsent); }
    // same map id, other instance: connected but not present
    { Member d = Dps(7); d.present = false; assert(Evaluate({Tank(), d}, p).reason == Reason::MemberElsewhere); }
    // offline DPS blocks, then a deliberately short run proceeds after the grace; reconnect resets the clock
    {
        Member d = Dps(8); d.connected = d.present = false;
        Absence a;
        assert(Evaluate({Tank(), d}, p, 1, 1000, &a).reason == Reason::MemberOffline);
        assert(Evaluate({Tank(), d}, p, 1, 1000 + p.offlineGraceSec - 1, &a).reason == Reason::MemberOffline);
        assert(Evaluate({Tank(), d}, p, 1, 1000 + p.offlineGraceSec, &a).Ready());
        d.connected = d.present = true;
        assert(Evaluate({Tank(), d}, p, 1, 2000, &a).Ready() && a.Size() == 0);
        d.connected = d.present = false;
        assert(Evaluate({Tank(), d}, p, 1, 2100, &a).reason == Reason::MemberOffline);   // clock restarted
        a.Forget(1);
        assert(a.Size() == 0);
    }
    // a short party (fewer slots) is simply ready
    assert(Evaluate({Tank(), Dps(2)}, p).Ready());
    // combat, health, AFK owner, range
    { Member d = Dps(2); d.inCombat = true; Verdict v = Evaluate({Tank(), d}, p); assert(v.reason == Reason::GroupCombat && v.groupInCombat); }
    { Member d = Dps(2); d.healthPct = 10; assert(Evaluate({Tank(), d}, p).reason == Reason::MemberLowHealth); }
    { Member d = Dps(2); d.alive = false; assert(Evaluate({Tank(), d}, p).reason == Reason::MemberDead); }
    { Member o = Dps(2); o.isOwner = o.afk = true; assert(Evaluate({Tank(), o}, p).reason == Reason::OwnerAfk); }
    {
        Policy r = p; r.withRange = true;
        Member d = Dps(2, 100.0f), g = Dps(3, 100.0f); g.gathering = true;
        assert(Evaluate({Tank(), d}, r).reason == Reason::MemberOutOfRange);
        assert(Evaluate({Tank(), g}, r).Ready());                       // gatherer not waited for
        Member h = Healer(4, 100.0f);                                    // healer range belongs to the tether
        assert(Evaluate({Tank(), h}, r).Ready());
        r.healerTether = false;
        assert(Evaluate({Tank(), h}, r).reason == Reason::MemberOutOfRange);
    }
    // chain pull: same snapshot, combat ignored, stricter thresholds still apply to the SAME healer
    {
        Policy c = p; c.ignoreCombat = true; c.minHealerManaPct = 20; c.minHealthPct = 25;
        Member d = Dps(2); d.inCombat = true; d.healthPct = 30;
        Member h = Healer(3); h.manaPct = 10;
        assert(Evaluate({Tank(), d, h}, c).reason == Reason::HealerLowMana);
        h.manaPct = 50;
        assert(Evaluate({Tank(), d, h}, c).Ready());
    }
    // the tank itself counts: in combat, dead or hurt blocks a new pull
    { Member t = Tank(); t.inCombat = true; assert(Evaluate({t, Dps(2)}, p).reason == Reason::GroupCombat); }
    { Member t = Tank(); t.alive = false; assert(Evaluate({t, Dps(2)}, p).reason == Reason::MemberDead); }
    // a drinking non-healer owner holds the pull; a drinking healer owner reports as healer
    { Member o = Dps(2); o.isOwner = o.drinking = true; assert(Evaluate({Tank(), o}, p).reason == Reason::OwnerAfk); }
    { Member o = Healer(2); o.isOwner = o.drinking = true; assert(Evaluate({Tank(), o}, p).reason == Reason::HealerDrinking); }
    // chain pull: an absent non-healer never blocks, an absent healer always does
    {
        Policy c = p; c.ignoreCombat = true; c.absentBlocks = false;
        Member d = Dps(2); d.connected = d.present = false;
        assert(Evaluate({Tank(), d}, c).Ready());
        Member h = Healer(3); h.connected = h.present = false;
        assert(Evaluate({Tank(), d, h}, c).reason == Reason::HealerAbsent);
    }
    // hard vs soft reasons
    assert(IsHard(Reason::HealerAbsent) && IsHard(Reason::MemberDead) && !IsHard(Reason::GroupCombat) && !IsHard(Reason::MemberOutOfRange));

    // tether: wait -> announce once -> regroup -> stalled once; bounded, never infinite silence
    {
        Tether t;
        std::uint32_t const wait = 8000;
        assert(t.Step(1000, true, 60.0f, true, 40.0f, wait) == TetherAction::Wait);
        assert(t.Step(1000 + wait, true, 60.0f, true, 40.0f, wait) == TetherAction::Announce);
        assert(t.Step(1000 + wait + 1, true, 60.0f, true, 40.0f, wait) == TetherAction::Wait);
        assert(t.Step(1000 + wait + TETHER_REGROUP_DELAY_MS, true, 60.0f, true, 40.0f, wait) == TetherAction::Regroup);
        assert(t.Step(1000 + TETHER_STALL_MS, true, 60.0f, true, 40.0f, wait) == TetherAction::Stalled);
        assert(t.Step(1000 + TETHER_STALL_MS + 1, true, 60.0f, true, 40.0f, wait) == TetherAction::Regroup);
        assert(t.Step(1000 + TETHER_STALL_MS + 2, true, 10.0f, true, 40.0f, wait) == TetherAction::Proceed && !t.Waiting());
        // out of line of sight counts as out of range
        assert(t.Step(500000, true, 10.0f, false, 40.0f, wait) == TetherAction::Wait);
    }
    // owner override: ends a range/LOS wait for 15 s, never an absent or dead healer
    {
        Tether t;
        assert(t.Step(1000, true, 60.0f, true, 40.0f, 8000) == TetherAction::Wait);
        assert(t.OwnerOverride(2000));
        assert(t.Step(3000, true, 60.0f, true, 40.0f, 8000) == TetherAction::Proceed);
        assert(t.Step(2000 + TETHER_OVERRIDE_MS, true, 60.0f, true, 40.0f, 8000) == TetherAction::Wait);
        Tether u;
        u.OwnerOverride(1000);
        assert(u.Step(2000, false, 999.0f, false, 40.0f, 8000) == TetherAction::Blocked);
    }
    return 0;
}
"""


class ReadinessLogicTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_readiness_logic(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src),
                                   "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            self.assertEqual(subprocess.run([str(exe)]).returncode, 0)

    def test_lead_strategy_wiring(self):
        lead = (SRC / "Ai/Base/Strategy/CompanionLeadStrategy.cpp").read_text()
        self.assertIn('#include "CompanionReadinessLogic.h"', lead)
        self.assertIn("CompanionReadiness::Evaluate(", lead)
        # the old owner-only mana / drink reads are gone from the readiness path
        self.assertNotIn("owner->isAFK() || IsDrinking(owner)", lead)
        # the lookup stays map-local (exact instance)
        self.assertIn("ObjectAccessor::GetPlayer(*bot, slot.guid)", lead)


if __name__ == "__main__":
    unittest.main()
