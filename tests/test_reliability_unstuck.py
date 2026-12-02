"""Progress-aware unstuck (issue #43): pure logic compiled with g++ -Werror, plus wiring checks.

Evidence level: native C++17 compile + run of header-only logic. Not a game-client or worldserver run."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cassert>
#include "CompanionUnstuckLogic.h"
using namespace CompanionUnstuck;

static CombatInput C(std::uint32_t t, std::uint32_t n, std::uint64_t hp)
{ CombatInput i; i.nowSec = t; i.inCombat = true; i.attackers = n; i.attackerHealth = hp; return i; }

int main()
{
    CombatConfig cc; cc.noProgressSec = 600;
    // long productive elite fight: 40 minutes, health keeps falling -> never unstuck
    {
        CombatWatch w; TeleportBudget b; std::uint64_t hp = 1000000;
        for (std::uint32_t t = 1000; t < 1000 + 2400; t += 5, hp -= 400)
            assert(w.Sample(C(t, 1, hp), cc, b) == Step::None);
    }
    // true combat lock: in combat, no attackers -> Clear at the window, never a teleport
    {
        CombatWatch w; TeleportBudget b;
        for (std::uint32_t t = 1000; t < 1000 + 600; t += 5)
            assert(w.Sample(C(t, 0, 0), cc, b) == Step::None);
        assert(w.Sample(C(1600, 0, 0), cc, b) == Step::Clear);
        for (std::uint32_t t = 1605; t < 5000; t += 5)
            assert(w.Sample(C(t, 0, 0), cc, b) == Step::None);
        assert(b.Used(5000) == 0);
    }
    // evading attacker that never loses health: Clear first, Teleport only after a second full window
    {
        CombatWatch w; TeleportBudget b; std::uint32_t t = 1000; Step s = Step::None; int clears = 0, tele = 0;
        for (; t < 1000 + 2000; t += 5)
        {
            s = w.Sample(C(t, 1, 5000), cc, b);
            if (s == Step::Clear) { ++clears; assert(tele == 0); }
            if (s == Step::Teleport) ++tele;
        }
        assert(clears == 1 && tele >= 1 && tele <= (int)MAX_TELEPORTS_PER_HOUR);   // bounded by the hourly budget
    }
    // new adds or a kill count as progress and restart the window
    {
        CombatWatch w; TeleportBudget b;
        for (std::uint32_t t = 1000; t < 1590; t += 10) assert(w.Sample(C(t, 1, 5000), cc, b) == Step::None);
        assert(w.Sample(C(1590, 2, 9000), cc, b) == Step::None);     // an add arrived: progress at 1590
        for (std::uint32_t t = 1600; t < 2190; t += 10) assert(w.Sample(C(t, 2, 9000), cc, b) == Step::None);
        assert(w.Sample(C(2190, 2, 9000), cc, b) == Step::Clear);
    }
    // out of combat, death or a long gap ends the fight: the clock never spans two fights
    {
        CombatWatch w; TeleportBudget b;
        assert(w.Sample(C(1000, 1, 5000), cc, b) == Step::None);
        CombatInput out; out.nowSec = 1500; out.inCombat = false;
        assert(w.Sample(out, cc, b) == Step::None);
        assert(w.Sample(C(1700, 1, 5000), cc, b) == Step::None);
        assert(w.NoProgressSec(1700) == 0);
        CombatInput dead = C(1710, 1, 5000); dead.alive = false;
        assert(w.Sample(dead, cc, b) == Step::None && w.NoProgressSec(1710) == 0);
    }
    // ineligible (owner group, instance): never acts
    {
        CombatWatch w; TeleportBudget b;
        for (std::uint32_t t = 1000; t < 9000; t += 5)
        { CombatInput i = C(t, 1, 5000); i.eligible = false; assert(w.Sample(i, cc, b) == Step::None); }
    }
    // no teleport loop: the hourly budget is two, then one Exhausted report, then silence
    {
        TeleportBudget b; int tele = 0, ex = 0;
        for (int fight = 0; fight < 6; ++fight)
        {
            CombatWatch w; std::uint32_t base = 1000 + fight * 3000;   // 6 fights inside ~5 hours; budget is per hour
            for (std::uint32_t t = base; t < base + 1500; t += 5)
            {
                Step s = w.Sample(C(t, 1, 5000), cc, b);
                if (s == Step::Teleport) ++tele;
                if (s == Step::Exhausted) ++ex;
            }
        }
        assert(tele >= 2 && tele <= 6);
        TeleportBudget b2; int tele2 = 0, ex2 = 0, clears2 = 0;
        for (int fight = 0; fight < 5; ++fight)
        {
            CombatWatch w; std::uint32_t base = 1000 + fight * 1600;   // 5 stuck fights within ~2.2 hours
            for (std::uint32_t t = base; t < base + 1500; t += 5)
            {
                Step s = w.Sample(C(t, 1, 5000), cc, b2);
                if (s == Step::Teleport) ++tele2;
                if (s == Step::Exhausted) ++ex2;
                if (s == Step::Clear) ++clears2;
            }
        }
        assert(tele2 <= 5 && ex2 + tele2 >= 1 && clears2 == 5);
        (void)ex;
    }
    // hourly budget direct
    { TeleportBudget b; assert(b.Spend(0) && b.Spend(10) && !b.Spend(20) && b.Spend(3600)); }

    // ---- idle watchdog ----
    IdleConfig ic; ic.idleLimitSec = 900;
    auto I = [](std::uint32_t t, float x, Still s = Still::None) { IdleInput i; i.nowSec = t; i.x = x; i.still = s; return i; };
    // a moving companion is never touched
    { IdleWatch w; TeleportBudget b; for (std::uint32_t t = 1; t < 5000; t += 10) assert(w.Sample(I(t, t * 0.5f), ic, b) == Step::None); }
    // boat wait of 25 minutes (Transport cap 2x) and an idle group follower are not stuck
    { IdleWatch w; TeleportBudget b; for (std::uint32_t t = 1; t < 1500; t += 10) assert(w.Sample(I(t, 0, Still::Transport), ic, b) == Step::None); }
    { IdleWatch w; TeleportBudget b; for (std::uint32_t t = 1; t < 90000; t += 100) assert(w.Sample(I(t, 0, Still::GroupFollow), ic, b) == Step::None); }
    // genuinely motionless: Clear at the limit, Teleport only after a further half window, then bounded
    {
        IdleWatch w; TeleportBudget b; int clear = 0, tele = 0, ex = 0;
        for (std::uint32_t t = 1; t < 3000; t += 10)   // inside one hour: two teleports, then exhausted once
        {
            Step s = w.Sample(I(t, 0), ic, b);
            if (s == Step::Clear) { ++clear; if (!tele) assert(t >= 900); }
            if (s == Step::Teleport) { ++tele; assert(clear >= 1); }
            if (s == Step::Exhausted) ++ex;
        }
        assert(clear >= 1 && tele == 2 && ex == 1);   // two teleports, then exhausted once, never a loop
    }
    // a stuck craft: legitimate for 3 limits, then recovered
    { IdleWatch w; TeleportBudget b; Step last = Step::None;
      for (std::uint32_t t = 1; t < 3 * 900 + 20; t += 10) { Step s = w.Sample(I(t, 0, Still::Craft), ic, b); if (s != Step::None) last = s; }
      assert(last == Step::Clear); }
    // a long fight must not end in an unstuck: combat makes the sample ineligible and resets the clock
    {
        IdleWatch w; TeleportBudget b;
        for (std::uint32_t t = 1; t < 800; t += 10) assert(w.Sample(I(t, 0), ic, b) == Step::None);
        IdleInput fight = I(900, 0); fight.eligible = false;
        for (std::uint32_t t = 810; t < 4000; t += 10) { fight.nowSec = t; assert(w.Sample(fight, ic, b) == Step::None); }
        assert(w.Sample(I(4010, 0), ic, b) == Step::None);   // first sample after the fight starts a new clock
    }
    // relog / reset starts a clean clock
    { IdleWatch w; TeleportBudget b; for (std::uint32_t t = 1; t < 880; t += 10) w.Sample(I(t, 0), ic, b); w.Reset();
      assert(w.Sample(I(1000, 0), ic, b) == Step::None); assert(w.Sample(I(1890, 0), ic, b) == Step::None); }
    return 0;
}
"""


class UnstuckLogicTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_unstuck_logic(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src),
                                   "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)

    def test_bot_mgr_wiring(self):
        mgr = (SRC / "Bot/CompanionBotMgr.cpp").read_text()
        self.assertIn('#include "CompanionUnstuckLogic.h"', mgr)
        self.assertIn("CompanionUnstuck::CombatWatch", (SRC / "Bot/CompanionBotMgr.h").read_text())
        self.assertIn("watch.Sample(", mgr)
        # the old elapsed-time-only trigger is gone
        self.assertNotIn("combatSec < sPlayerbotAIConfig.companionCombatStuckSeconds", mgr)
        self.assertNotIn("st.combatSince", mgr)


if __name__ == "__main__":
    unittest.main()
