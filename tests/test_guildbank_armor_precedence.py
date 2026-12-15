"""Compiled C++17 unit tests & wiring checks for #308 N6 (guild-bank pickup armor-type precedence)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestGuildBankArmorPrecedence(unittest.TestCase):
    def test_compiled_bank_pickup_precedence(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include "CompanionBankPickupLogic.h"
using namespace CompanionBankPickup;

static Candidate BaseArmor() {
    Candidate c;
    c.itemClass = CLASS_ARMOR;
    c.subClass = 1;  // cloth
    c.canUse = true;
    c.alreadyHolds = false;
    c.isUpgrade = true;
    c.equipAllowed = true;
    c.isArmorFallback = false;
    c.preferredGuildmateCanUse = false;
    return c;
}

int main() {
    // 1. Preferred armor type (not fallback): allowed even if another guildmate can also wear it
    {
        auto c = BaseArmor();
        c.isArmorFallback = false;
        c.preferredGuildmateCanUse = true;
        assert(Decide(c) == Kind::Gear);
    }
    // 2. Empty-slot lower-armor fallback when a preferred guildmate can use it: BLOCKED (None)
    {
        auto c = BaseArmor();
        c.isArmorFallback = true;
        c.preferredGuildmateCanUse = true;
        assert(Decide(c) == Kind::None);
    }
    // 3. Empty-slot lower-armor fallback when NO preferred guildmate can use it: ALLOWED (Gear)
    {
        auto c = BaseArmor();
        c.isArmorFallback = true;
        c.preferredGuildmateCanUse = false;
        assert(Decide(c) == Kind::Gear);
    }
    // 4. Weapons are unaffected by armor fallback flags
    {
        auto c = BaseArmor();
        c.itemClass = CLASS_WEAPON;
        c.isArmorFallback = true;
        c.preferredGuildmateCanUse = true;
        assert(Decide(c) == Kind::Gear);
    }
    // 5. Assigned item (isArmorFallback=false when assigned) with a preferred guildmate still returns Gear
    {
        auto c = BaseArmor();
        c.isUpgrade = true;
        c.isArmorFallback = false;
        c.preferredGuildmateCanUse = true;
        assert(Decide(c) == Kind::Gear);
    }
    // 6. Level window bound (RequiredLevel <= guildmateLevel <= RequiredLevel + 8)
    {
        assert(!GuildmateLevelInArmorWindow(19, 20));  // below RequiredLevel: does not block
        assert(GuildmateLevelInArmorWindow(20, 20));   // exact RequiredLevel: blocks
        assert(GuildmateLevelInArmorWindow(28, 20));   // RequiredLevel + 8: blocks
        assert(!GuildmateLevelInArmorWindow(29, 20));  // RequiredLevel + 9: does not block
        assert(!GuildmateLevelInArmorWindow(40, 15));  // level-40 caster does not block level-15 cloth
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_n6.cpp"
            exe = Path(tmp) / "t_n6"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_wiring_in_guild_bank_action(self) -> None:
        gb = (MIRROR / "src" / "Ai" / "Base" / "Actions" / "GuildBankAction.cpp").read_text(encoding="utf-8")
        mgr = (MIRROR / "src" / "Bot" / "CompanionBotMgr.cpp").read_text(encoding="utf-8")
        self.assertIn("c.isArmorFallback", gb)
        self.assertIn("HasPreferredArmorGuildmate(bot, proto, &preferredMate)", gb)
        self.assertIn("bank pickup refused: {} reserved for {} (armor precedence)", gb)
        self.assertIn("bool CompanionBotMgr::HasPreferredArmorGuildmate(", mgr)
        self.assertIn("CompanionBankPickup::GuildmateLevelInArmorWindow(entry->Level, proto->RequiredLevel)", mgr)


if __name__ == "__main__":
    unittest.main()
