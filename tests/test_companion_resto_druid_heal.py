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
    in.healerManaPct = 100.0f;
    in.inCombat = true;
    in.ownerHealerCovers = false;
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

    // 2. At <= 90% HP without Rejuv -> Rejuvenation; with Rejuv -> None
    assert(SelectRestoDruidHeal(Base(90.0f)) == RestoDruidHealSpell::Rejuvenation);
    assert(SelectRestoDruidHeal(Base(75.0f)) == RestoDruidHealSpell::Rejuvenation);
    { auto in = Base(85.0f); in.hasRejuv = true; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::None); }

    // 3. Mana gates (#334 must-fix 2):
    // In combat < 40% mana: skip > 65% HP, still heal <= 65% HP
    { auto in = Base(80.0f); in.healerManaPct = 39.0f; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::None); }
    { auto in = Base(80.0f); in.healerManaPct = 40.0f; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::Rejuvenation); }
    { auto in = Base(65.0f); in.healerManaPct = 20.0f; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::Regrowth); }
    // Out of combat < 60% mana: skip HoT top-offs (> 65% HP) so healer drinks; >= 60% tops off
    { auto in = Base(80.0f); in.inCombat = false; in.healerManaPct = 59.0f; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::None); }
    { auto in = Base(80.0f); in.inCombat = false; in.healerManaPct = 60.0f; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::Rejuvenation); }

    // 4. Owner-led HealerCovers (#334 should-fix 3): skip > 45% HP, still emergency-heal <= 45%
    { auto in = Base(75.0f); in.ownerHealerCovers = true; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::None); }
    { auto in = Base(50.0f); in.ownerHealerCovers = true; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::None); }
    { auto in = Base(45.0f); in.ownerHealerCovers = true; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::HealingTouch); }

    // 5. At <= 65% HP: Regrowth if no HoT; Healing Touch if Regrowth HoT active; Rejuv-only fallback
    assert(SelectRestoDruidHeal(Base(65.0f)) == RestoDruidHealSpell::Regrowth);
    { auto in = Base(60.0f); in.hasRegrowth = true; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::HealingTouch); }
    { auto in = Base(60.0f); in.canRegrowth = false; in.canHealingTouch = false; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::Rejuvenation); }

    // 6. Emergency <= 45% HP: Swiftmend needs a HoT; without HoT falls through to Healing Touch
    { auto in = Base(35.0f); in.canSwiftmend = true; in.hasRejuv = false; in.hasRegrowth = false; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::HealingTouch); }
    { auto in = Base(35.0f); in.canSwiftmend = true; in.hasRejuv = true; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::Swiftmend); }
    { auto in = Base(60.0f); in.hasNaturesSwiftnessAura = true; assert(SelectRestoDruidHeal(in) == RestoDruidHealSpell::HealingTouch); }

    // 7. Spell names & tank urgency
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
        self.assertIn("AiPlayerbot.Companion.Class.DruidHeal.RejuvBelowPct", cls)
        self.assertIn("HealerCovers(bot)", cls)
        self.assertIn("form != FORM_NONE && form != FORM_TREE", cls)
        self.assertIn("resto_druid_heal target=", cls)
        # HP filter must come BEFORE IsWithinLOSInMap
        fn_body = cls[cls.index("FindRestoDruidHealWork("):cls.index("class PaladinHealTrigger")]
        self.assertLess(fn_body.index("hpPct > maxHpFilter"), fn_body.index("IsWithinLOSInMap(member)"))
        # Paladin path unchanged
        self.assertIn('botAI->CastSpell("flash of light", target)', cls)


if __name__ == "__main__":
    unittest.main()
