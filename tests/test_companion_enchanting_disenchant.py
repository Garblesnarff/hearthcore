"""Compiled C++ safety tests and source wiring checks for Companion Enchanting & Disenchanting (PR #293)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMP_SRC = ROOT / "mod-playerbots-companions" / "src"

CPP_HARNESS = r"""
#include <iostream>
#include <vector>
#include "Bot/CompanionEnchantLogic.h"

#define CHECK(cond) do { if (!(cond)) { std::cerr << "FAIL line " << __LINE__ << ": " #cond "\n"; return 1; } } while (0)

using namespace CompanionEnchantLogic;

static DisenchantCandidate ValidSellGreen()
{
    DisenchantCandidate c;
    c.featureEnabled = true;
    c.classifiedAsSell = true;
    c.isSoulbound = false;
    c.isEquipped = false;
    c.quality = ITEM_QUALITY_UNCOMMON_VAL;
    c.isArmorOrWeapon = true;
    c.disenchantId = 12;
    c.reqDisenchantSkill = 1;
    c.enchantSkill = 50;
    c.isQuestItem = false;
    c.maxCount = 0;
    c.isPlannedMaterial = false;
    c.sessionDisenchants = 0;
    c.maxPerSession = 10;
    return c;
}

int main()
{
    // 1. Baseline valid SELL green passes
    CHECK(CanDisenchantItem(ValidSellGreen()));

    // 2. Feature switch off -> never disenchants
    { auto c = ValidSellGreen(); c.featureEnabled = false; CHECK(!CanDisenchantItem(c)); }

    // 3. Not classified as SELL (e.g. KEEP, BANK, order delivery, mail-received, upgrade, owner-protected) -> blocked
    { auto c = ValidSellGreen(); c.classifiedAsSell = false; CHECK(!CanDisenchantItem(c)); }

    // 4. Soulbound, equipped, quest, planned material, unique (maxCount > 0) -> all blocked
    // Soulbound & SELL -> allowed (obsolete vendor-bound green); soulbound & NOT SELL -> refused
    { auto c = ValidSellGreen(); c.isSoulbound = true; c.classifiedAsSell = true; CHECK(CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.isSoulbound = true; c.classifiedAsSell = false; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.isEquipped = true; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.isQuestItem = true; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.isPlannedMaterial = true; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.maxCount = 1; CHECK(!CanDisenchantItem(c)); }

    // 5. Wrong quality (common, rare, epic) or non-gear or no DisenchantID or skill too low -> blocked
    { auto c = ValidSellGreen(); c.quality = 1; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.quality = 3; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.quality = 4; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.isArmorOrWeapon = false; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.disenchantId = 0; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.reqDisenchantSkill = 75; c.enchantSkill = 50; CHECK(!CanDisenchantItem(c)); }

    // 6. Session cap enforced
    { auto c = ValidSellGreen(); c.sessionDisenchants = 10; c.maxPerSession = 10; CHECK(!CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.sessionDisenchants = 9; c.maxPerSession = 10; CHECK(CanDisenchantItem(c)); }
    { auto c = ValidSellGreen(); c.maxPerSession = 0; CHECK(!CanDisenchantItem(c)); }

    // 7. Self-enchant slot selection: feature switch off -> -1
    {
        std::vector<EnchantSlotCandidate> slots = {{8, true, 0, false}};
        CHECK(PickSelfEnchantSlot(false, slots) == -1);
    }

    // 8. Never overwrites an existing guild/player enchant (currentPermEnchantId != 0 && !isSelfAppliedEnchant)
    {
        std::vector<EnchantSlotCandidate> slots = {
            {4, true, 1885, false},  // guild/player enchant on chest
            {8, true, 247, false},   // guild/player enchant on wrists
        };
        CHECK(PickSelfEnchantSlot(true, slots) == -1);
    }

    // 9. Prefers empty permanent-enchant slot over an already self-enchanted slot
    {
        std::vector<EnchantSlotCandidate> slots = {
            {4, true, 15, true},     // self-applied leveling enchant on chest
            {8, true, 0, false},     // empty slot on wrists
        };
        CHECK(PickSelfEnchantSlot(true, slots) == 8);
    }

    // 10. Re-enchants a self-applied leveling slot when no empty fitting slot exists
    {
        std::vector<EnchantSlotCandidate> slots = {
            {4, true, 1885, false},  // protected guild enchant
            {8, true, 15, true},     // self-applied leveling enchant
        };
        CHECK(PickSelfEnchantSlot(true, slots) == 8);
    }

    // 11. DecideBoEDisenchantRoute: obsolete/duplicate green BoEs route to DE (self for enchanters, mail for non-enchanters)
    {
        BoEDisenchantRouteInput in;
        in.featureEnabled = true;
        in.isArmorOrWeapon = true;
        in.quality = 2;
        in.isBoE = true;
        in.disenchantId = 10;
        in.requiredLevel = 10;
        in.senderCanDisenchant = false;
        CHECK(DecideBoEDisenchantRoute(in) == BoEDisenchantRoute::MailToEnchanter);

        // Enchanter who can DE it gets DisenchantSelf (zero mail ping-pong)
        in.senderCanDisenchant = true;
        CHECK(DecideBoEDisenchantRoute(in) == BoEDisenchantRoute::DisenchantSelf);

        // Higher-level green BoE NOT stocked in guild bank stays Keep
        in.requiredLevel = 25;
        in.guildBankStock = 0;
        CHECK(DecideBoEDisenchantRoute(in) == BoEDisenchantRoute::Keep);

        // Higher-level green BoE ALREADY in guild bank routes for DE
        in.guildBankStock = 1;
        in.senderCanDisenchant = false;
        CHECK(DecideBoEDisenchantRoute(in) == BoEDisenchantRoute::MailToEnchanter);

        // Feature OFF, Blue/Epic, enchanted, unique, or soulbound -> ALWAYS Keep
        auto off = in; off.featureEnabled = false;
        CHECK(DecideBoEDisenchantRoute(off) == BoEDisenchantRoute::Keep);
        auto blue = in; blue.quality = 3;
        CHECK(DecideBoEDisenchantRoute(blue) == BoEDisenchantRoute::Keep);
        auto ench = in; ench.permEnchantId = 803;
        CHECK(DecideBoEDisenchantRoute(ench) == BoEDisenchantRoute::Keep);
        auto uniq = in; uniq.maxCount = 1;
        CHECK(DecideBoEDisenchantRoute(uniq) == BoEDisenchantRoute::Keep);
        auto sb = in; sb.isBoE = false;
        CHECK(DecideBoEDisenchantRoute(sb) == BoEDisenchantRoute::Keep);
    }

    return 0;
}
"""


class TestCompanionEnchantingAndDisenchant(unittest.TestCase):
    def test_cpp_enchant_and_disenchant_safety_logic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_path = Path(tmp) / "test_enchant_logic.cpp"
            bin_path = Path(tmp) / "test_enchant_logic"
            src_path.write_text(CPP_HARNESS, encoding="utf-8")
            res = subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", f"-I{COMP_SRC}", str(src_path), "-o", str(bin_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"Compile failed:\n{res.stderr}")
            run = subprocess.run([str(bin_path)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, f"Harness failed:\n{run.stderr}")

    def test_native_source_wiring_and_opt_in_defaults(self) -> None:
        craft_cpp = (COMP_SRC / "Bot" / "CompanionCraft.cpp").read_text(encoding="utf-8")
        strat = (COMP_SRC / "Ai" / "Base" / "Strategy" / "CompanionCraftStrategy.cpp").read_text(encoding="utf-8")

        # Both config switches default OFF (0.0f)
        self.assertIn('Option("AiPlayerbot.Companion.Enchanting.SelfEnchant", 0.0f)', craft_cpp)
        self.assertIn('Option("AiPlayerbot.Companion.Enchanting.Disenchant", 0.0f)', craft_cpp)
        # Disenchant delegates item protection to CompanionBrain::ClassifyItem == SELL + pure logic header
        self.assertIn("CompanionBrain::ClassifyItem(botAI, item, &invCtx) == CompanionBrain::ItemClass::SELL", craft_cpp)
        self.assertIn("CompanionEnchantLogic::CanDisenchantItem(cand)", craft_cpp)
        # Self-enchant checks PERM_ENCHANTMENT_SLOT via CompanionEnchantLogic::PickSelfEnchantSlot
        self.assertIn("item->GetEnchantmentId(PERM_ENCHANTMENT_SLOT)", craft_cpp)
        self.assertIn("CompanionEnchantLogic::PickSelfEnchantSlot(true, slots)", craft_cpp)
        # Audit logs + GUID-verified self-enchant recording + no false work-order production credit on disenchant
        self.assertIn("craft disenchant start spell=", strat)
        self.assertIn("craft self-enchant spell=", strat)
        self.assertIn("CompanionCraft::NoteSelfAppliedEnchant(low, audit.guid, newEnch)", strat)
        self.assertIn("CompanionCraft::NoteDisenchantDone(low)", strat)
        de_block = strat[strat.index("if (r.disenchantItem)") : strat.index("if (r.disenchantItem)") + 700]
        self.assertNotIn("OnCraftMade", de_block)

        mail_cpp = (COMP_SRC / "Bot" / "CompanionMail.cpp").read_text(encoding="utf-8")
        brain_cpp = (COMP_SRC / "Bot" / "CompanionBrain.cpp").read_text(encoding="utf-8")
        self.assertIn("DecideBoEDisenchantRoute", mail_cpp)
        self.assertIn("SendDisenchantParcels", mail_cpp)
        self.assertIn("DecideBoEDisenchantRoute", brain_cpp)


if __name__ == "__main__":
    unittest.main()
