"""Compiled C++17 unit tests & wiring checks for #300 off-spec / alternate-role gear protection."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestOffSpecGearProtection(unittest.TestCase):
    def test_compiled_alternate_role_rules(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <initializer_list>
#include "CompanionItemDisposition.h"
using namespace CompanionItemDisposition;

static AlternateRoleItemInfo base(uint8_t cls, BotRole role) {
    AlternateRoleItemInfo i;
    i.playerClass = cls;
    i.activeRole = role;
    i.botLevel = 40;
    i.requiredLevel = 38;
    i.quality = 2;
    i.itemLevel = 43;
    i.isEquipment = true;
    i.isUsableByBotClass = true;
    i.isSoulbound = true;
    return i;
}

int main() {
    // 1. Pure DPS classes (Hunter=3, Rogue=4, Mage=8, Warlock=9) NEVER qualify.
    for (uint8_t cls : {3, 4, 8, 9}) {
        auto a = base(cls, BotRole::MELEE_DPS);
        a.hasTankStats = true; a.hasHealerCasterStats = true; a.hasMeleeStats = true; a.isShield = true;
        assert(!IsAlternateRoleGearCandidate(a));
    }

    // 2. Hybrid Tank alt-role: Warrior/Paladin/DK DPS keeping shield or tank-stat piece; Druid keeping feral tank leather.
    for (uint8_t cls : {1, 2, 6}) {
        auto s = base(cls, BotRole::MELEE_DPS); s.isShield = true;
        assert(IsAlternateRoleGearCandidate(s));
        auto t = base(cls, BotRole::MELEE_DPS); t.hasTankStats = true;
        assert(IsAlternateRoleGearCandidate(t));
        // Already Tank -> tank stats are NOT alternate-role
        auto already = base(cls, BotRole::TANK); already.hasTankStats = true; already.isShield = true;
        assert(!IsAlternateRoleGearCandidate(already));
    }
    {
        auto d = base(11, BotRole::HEALER); d.hasFeralTankStats = true;
        assert(IsAlternateRoleGearCandidate(d));
    }

    // 3. Hybrid Healer/Caster alt-role: Paladin/Shaman/Druid melee or tank keeping Int+Spi/SP gear; Priest dual role.
    for (uint8_t cls : {2, 7, 11}) {
        auto h = base(cls, BotRole::TANK); h.hasHealerCasterStats = true;
        assert(IsAlternateRoleGearCandidate(h));
        auto same = base(cls, BotRole::HEALER); same.hasHealerCasterStats = true;
        assert(!IsAlternateRoleGearCandidate(same));
    }
    {
        auto p = base(5, BotRole::HEALER); p.hasHealerCasterStats = true;
        assert(IsAlternateRoleGearCandidate(p));
    }

    // 4. Hybrid Melee alt-role: Tank/Healer Warrior/Paladin/DK/Shaman/Druid keeping 2H or Str/Agi/AP gear.
    for (uint8_t cls : {1, 2, 6, 7, 11}) {
        auto m = base(cls, BotRole::HEALER); m.hasMeleeStats = true;
        assert(IsAlternateRoleGearCandidate(m));
        auto w = base(cls, BotRole::TANK); w.isTwoHandWeapon = true;
        assert(IsAlternateRoleGearCandidate(w));
    }

    // 5. Common quality (white) or far-future BoE (> botLevel + 6) rejected.
    {
        auto white = base(2, BotRole::TANK); white.quality = 1; white.hasHealerCasterStats = true;
        assert(!IsAlternateRoleGearCandidate(white));
        auto farBoe = base(2, BotRole::TANK); farBoe.isSoulbound = false; farBoe.requiredLevel = 55; farBoe.hasHealerCasterStats = true;
        assert(!IsAlternateRoleGearCandidate(farBoe));
    }

    // 6. Per-slot 1-item highest-iLvl cap.
    assert(IsBestAltRoleForSlot(45, 1000, 45, 1000));
    assert(!IsBestAltRoleForSlot(40, 2000, 45, 1000));
    assert(IsBestAltRoleForSlot(45, 2000, 45, 1000));
    assert(!IsBestAltRoleForSlot(45, 999, 45, 1000));

    // 7. EvaluateProtection denies sell, disenchant, and guild bank when isAlternateRoleGear is true.
    {
        ItemContext ctx;
        ctx.itemEntry = 12345;
        ctx.count = 1;
        ctx.isEquipment = true;
        ctx.isAlternateRoleGear = true;
        auto dec = EvaluateProtection(ctx);
        assert(dec.action == DispositionAction::KEEP);
        assert(!dec.allowSell && !dec.allowDisenchant && !dec.allowGuildBank && dec.allowPersonalStash);
        ctx.bagsTight = true;
        auto tight = EvaluateProtection(ctx);
        assert(tight.action == DispositionAction::STASH);
        assert(!tight.allowSell && !tight.allowDisenchant);
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_offspec.cpp"
            exe = Path(tmp) / "t_offspec"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_default_off_switch_and_wiring(self) -> None:
        brain = (MIRROR / "src" / "Bot" / "CompanionBrain.cpp").read_text(encoding="utf-8")
        self.assertIn('GetOption<bool>("AiPlayerbot.Companion.ProtectOffSpecGear", false)', brain)
        self.assertIn("IsProtectedAlternateRoleGear(bot, item, proto, dctx.isUsableByBotClass)", brain)
        self.assertIn("CompanionItemDisposition::IsAlternateRoleGearCandidate(", brain)
        self.assertIn("CompanionItemDisposition::IsBestAltRoleForSlot(", brain)


if __name__ == "__main__":
    unittest.main()
