"""Compiled C++17 unit tests & wiring checks for companion Resto Druid healing rotation."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCompanionRestoDruidHeal(unittest.TestCase):
    def test_compiled_resto_druid_heal_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <cstring>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

static RestoDruidHealInput Base(float hp) {
    RestoDruidHealInput in;
    in.healthPct = hp;
    in.canRejuv = true;
    in.canRegrowth = true;
    in.canHealingTouch = true;
    in.canSwiftmend = false;
    return in;
}

int main() {
    // 1. Above 90% HP -> no heal
    assert(SelectRestoDruidHeal(Base(95.0f)) == RestoDruidHealSpell::None);
    assert(SelectRestoDruidHeal(Base(90.1f)) == RestoDruidHealSpell::None);

    // 2. At <= 90% HP (90.0%, 75.0%) without Rejuv -> Rejuvenation; with Rejuv -> None
    assert(SelectRestoDruidHeal(Base(90.0f)) == RestoDruidHealSpell::Rejuvenation);
    assert(SelectRestoDruidHeal(Base(75.0f)) == RestoDruidHealSpell::Rejuvenation);
    {
        auto in = Base(85.0f); in.hasRejuv = true;
        assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::None);
    }

    // 3. At <= 65% HP (65.0%, 50.0%): Regrowth if no Regrowth HoT; Healing Touch if Regrowth HoT already active
    assert(SelectRestoDruidHeal(Base(65.0f)) == RestoDruidHealSpell::Regrowth);
    assert(SelectRestoDruidHeal(Base(50.0f)) == RestoDruidHealSpell::Regrowth);
    {
        auto in = Base(60.0f); in.hasRegrowth = true;
        assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::HealingTouch);
    }
    // If Regrowth not known/usable at <= 65%, fall back to Healing Touch
    {
        auto in = Base(60.0f); in.canRegrowth = false;
        assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::HealingTouch);
    }

    // 4. Emergency (<= 45% HP): Healing Touch (or Swiftmend when known + HoT active)
    assert(SelectRestoDruidHeal(Base(45.0f)) == RestoDruidHealSpell::HealingTouch);
    assert(SelectRestoDruidHeal(Base(30.0f)) == RestoDruidHealSpell::HealingTouch);
    {
        auto in = Base(35.0f); in.canSwiftmend = true; in.hasRejuv = true;
        assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::Swiftmend);
    }
    // Nature's Swiftness active at <= 65% -> instant Healing Touch
    {
        auto in = Base(60.0f); in.hasNaturesSwiftnessAura = true;
        assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::HealingTouch);
    }

    // 5. Spell name mapping & tank priority
    assert(std::strcmp(RestoDruidHealSpellName(RestoDruidHealSpell::Rejuvenation), "rejuvenation") == 0);
    assert(std::strcmp(RestoDruidHealSpellName(RestoDruidHealSpell::Regrowth), "regrowth") == 0);
    assert(std::strcmp(RestoDruidHealSpellName(RestoDruidHealSpell::HealingTouch), "healing touch") == 0);
    assert(std::strcmp(RestoDruidHealSpellName(RestoDruidHealSpell::Swiftmend), "swiftmend") == 0);
    assert(RestoDruidTargetUrgencyScore(80.0f, true) < RestoDruidTargetUrgencyScore(80.0f, false));
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_resto.cpp"
            exe = Path(tmp) / "t_resto"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_resto_druid_wiring(self) -> None:
        cls = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionClassStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("SelectRestoDruidHeal(in)", cls)
        self.assertIn("FindRestoDruidHealWork(botAI, bot)", cls)
        self.assertIn("resto_druid_heal target=", cls)
        self.assertIn("case CLASS_DRUID:", cls)
        self.assertIn("PlayerbotAI::IsHeal(bot)", cls)


if __name__ == "__main__":
    unittest.main()
