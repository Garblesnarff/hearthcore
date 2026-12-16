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
#include "CompanionEvalContextLogic.h"
using namespace CompanionItemDisposition;

static AlternateRoleItemInfo base(uint8_t cls, BotRole role) {
    AlternateRoleItemInfo i;
    i.playerClass = cls;
    i.activeRole = role;
    i.botLevel = 40;
    i.requiredLevel = 38;
    i.quality = 2;
    i.itemLevel = 43;
    i.equippedItemLevel = 40;
    i.isEquipment = true;
    i.isUsableByBotClass = true;
    i.isSoulbound = true;
    return i;
}

int main() {
    // 1. Pure DPS classes (3,4,8,9) AND Priest (5) NEVER qualify.
    for (uint8_t cls : {3, 4, 5, 8, 9}) {
        auto a = base(cls, BotRole::HEALER);
        a.hasTankStats = true; a.hasHealerCasterStats = true; a.hasMeleeStats = true; a.isShield = true;
        assert(!IsAlternateRoleGearCandidate(a));
    }

    // 2. Hybrid Tank alt-role: Warrior/Paladin/DK DPS keeping shield or tank-stat piece; Druid keeping feral leather.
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

    // 3. Conservative tank rule: active Tanks (War/Pal/DK) keep ONLY 2H weapons for melee off-spec, NOT plain Str/AP armor/1H!
    for (uint8_t cls : {1, 2, 6}) {
        auto armor = base(cls, BotRole::TANK); armor.hasMeleeStats = true; armor.isTwoHandWeapon = false;
        assert(!IsAlternateRoleGearCandidate(armor));
        auto twoh = base(cls, BotRole::TANK); twoh.isTwoHandWeapon = true;
        assert(IsAlternateRoleGearCandidate(twoh));
    }

    // 4. Hybrid Healer/Caster alt-role (Paladin/Shaman/Druid when Tank or Melee DPS).
    for (uint8_t cls : {2, 7, 11}) {
        auto h = base(cls, BotRole::TANK); h.hasHealerCasterStats = true;
        assert(IsAlternateRoleGearCandidate(h));
        auto same = base(cls, BotRole::HEALER); same.hasHealerCasterStats = true;
        assert(!IsAlternateRoleGearCandidate(same));
    }

    // 5. Active Healer (Pal/Shaman/Druid) keeps 2H or pure melee gear lacking healer/caster stats.
    for (uint8_t cls : {2, 7, 11}) {
        auto m = base(cls, BotRole::HEALER); m.hasMeleeStats = true; m.hasHealerCasterStats = false;
        assert(IsAlternateRoleGearCandidate(m));
        auto mixed = base(cls, BotRole::HEALER); mixed.hasMeleeStats = true; mixed.hasHealerCasterStats = true;
        assert(!IsAlternateRoleGearCandidate(mixed));
    }

    // 6. Never protect item worse than equipped itemLevel, or stale soulbound (>10 iLvl below botLevel when slot empty).
    {
        auto worse = base(2, BotRole::TANK); worse.hasHealerCasterStats = true;
        worse.equippedItemLevel = 45; worse.itemLevel = 43;
        assert(!IsAlternateRoleGearCandidate(worse));
        auto stale = base(2, BotRole::TANK); stale.hasHealerCasterStats = true;
        stale.equippedItemLevel = 0; stale.botLevel = 40; stale.itemLevel = 25;
        assert(!IsAlternateRoleGearCandidate(stale));
    }

    // 7. Per-slot 1-item exact match: higher-iLvl trash item in the same slot is NOT protected!
    {
        CompanionEvalContext::InventoryEvalContext ectx;
        assert(!ectx.protectOffSpecGear);
        assert(ectx.bestAltRoleByInvType.empty());
        // Slot 5 winning verified alt-role candidate is (entry=1000, iLvl=45).
        assert(IsSelectedAltRoleItem(1000, 45, 1000, 45));
        // Higher-iLvl trash item (entry=9999, iLvl=50) in the same slot MUST NOT be protected!
        assert(!IsSelectedAltRoleItem(9999, 50, 1000, 45));
        // Lower-iLvl second candidate (entry=1001, iLvl=40) MUST NOT be protected!
        assert(!IsSelectedAltRoleItem(1001, 40, 1000, 45));
        // Empty slot winner (entry=0) MUST NOT protect anything!
        assert(!IsSelectedAltRoleItem(0, 0, 0, 0));
    }

    // 8. EvaluateProtection denies sell, disenchant, and guild bank when isAlternateRoleGear is true,
    //    and defers to ordinary rules when isAlternateRoleGear is false (switch off == master).
    {
        ItemContext ctx;
        ctx.itemEntry = 12345;
        ctx.count = 1;
        ctx.isEquipment = true;
        ctx.isAlternateRoleGear = false;
        auto offDec = EvaluateProtection(ctx);
        assert(offDec.action == DispositionAction::DEFER_TO_ORDINARY && offDec.allowSell && offDec.allowDisenchant);

        ctx.isAlternateRoleGear = true;
        auto onDec = EvaluateProtection(ctx);
        assert(onDec.action == DispositionAction::KEEP && !onDec.allowSell && !onDec.allowDisenchant && !onDec.allowGuildBank);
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

    def test_default_off_switch_and_o1_wiring(self) -> None:
        brain = (MIRROR / "src" / "Bot" / "CompanionBrain.cpp").read_text(encoding="utf-8")
        self.assertIn('GetOption<bool>("AiPlayerbot.Companion.ProtectOffSpecGear", false)', brain)
        self.assertIn("IsProtectedAlternateRoleGear(proto, *ctx)", brain)
        self.assertIn("evalCtx.bestAltRoleByInvType", brain)
        self.assertIn("CompanionItemDisposition::IsSelectedAltRoleItem(", brain)


if __name__ == "__main__":
    unittest.main()
