#!/usr/bin/env python3
"""Compiled C++17 unit tests for Issue #40: centralized item-instance disposition & protection policy."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Bot"
BRAIN_CPP = BOT_DIR / "CompanionBrain.cpp"
DUTY_CPP = BOT_DIR / "CompanionDuty.cpp"

CPP_TEST = r"""
#include <cassert>
#include <iostream>
#include "CompanionItemDisposition.h"

using namespace CompanionItemDisposition;

int main()
{
    // 1. Ambiguous / zero-entry / zero-count state ALWAYS fails closed to KEEP (no sell/disenchant).
    {
        ItemContext ctx;
        ctx.itemEntry = 1234;
        ctx.count = 1;
        ctx.ambiguousState = true;
        auto d = EvaluateProtection(ctx);
        assert(d.action == DispositionAction::KEEP);
        assert(d.tier == ProtectionTier::AMBIGUOUS_FAIL_CLOSED);
        assert(!d.allowSell && !d.allowDisenchant);
        assert(!CanExecuteSell(ctx, 1234, 1));
        assert(!CanExecuteDisenchant(ctx, 1234));
    }

    // 2. Owner-protected & enchanted heirloom: never sold or disenchanted, even with full bags.
    {
        ItemContext ctx;
        ctx.itemEntry = 48685;
        ctx.isEquipment = true;
        ctx.isHeirloom = true;
        ctx.permEnchantId = 1891;
        ctx.bagsTight = true;
        auto d = EvaluateProtection(ctx);
        assert(d.action == DispositionAction::KEEP);
        assert(d.tier == ProtectionTier::OWNER_PROTECTED);
        assert(!d.allowSell && !d.allowDisenchant);
    }

    // 3. Enchanted spare gear (non-heirloom): never sold/disenchanted; stashes when bags are tight.
    {
        ItemContext ctx;
        ctx.itemEntry = 9999;
        ctx.isEquipment = true;
        ctx.permEnchantId = 2504;
        ctx.bagsTight = false;
        auto d1 = EvaluateProtection(ctx);
        assert(d1.action == DispositionAction::KEEP);
        assert(!d1.allowSell && !d1.allowDisenchant);

        ctx.bagsTight = true;
        auto d2 = EvaluateProtection(ctx);
        assert(d2.action == DispositionAction::STASH);
        assert(!d2.allowSell && !d2.allowDisenchant);
    }

    // 4. Needed tank shield in bags: protected at OWNER_PROTECTED tier, never sold even if soulbound.
    {
        ItemContext ctx;
        ctx.itemEntry = 2362;
        ctx.isEquipment = true;
        ctx.isSoulbound = true;
        ctx.isNeededTankShield = true;
        auto d = EvaluateProtection(ctx);
        assert(d.action == DispositionAction::KEEP);
        assert(d.tier == ProtectionTier::OWNER_PROTECTED);
        assert(!d.allowSell && !d.allowDisenchant);
    }

    // 5. Work-order commitments: mail delivery stays KEEP; bank-routed guild stock goes BANK even if enchanted/tool!
    {
        ItemContext ctx;
        ctx.itemEntry = 4245; // Small Silk Pack
        ctx.isPendingOrderDelivery = true;
        ctx.pendingDeliveryIsBankRouted = false;
        ctx.isEquipment = true;
        ctx.permEnchantId = 1891;
        ctx.bagsTight = true; // Must NOT stash a committed mail delivery!
        auto dMail = EvaluateProtection(ctx);
        assert(dMail.action == DispositionAction::KEEP);
        assert(dMail.tier == ProtectionTier::COMMITMENT);
        assert(!dMail.allowSell && !dMail.allowDisenchant && !dMail.allowPersonalStash);

        ctx.pendingDeliveryIsBankRouted = true;
        ctx.isProfessionTool = true; // Bank-routed tool order still deposits to BANK!
        auto dBank = EvaluateProtection(ctx);
        assert(dBank.action == DispositionAction::BANK);
        assert(dBank.allowGuildBank && !dBank.allowSell && !dBank.allowDisenchant);
    }

    // 6. Planned crafting materials stay KEEP even with tight bags.
    {
        ItemContext ctx;
        ctx.itemEntry = 4306; // Silk Cloth
        ctx.count = 20;
        ctx.isPlannedCraftMat = true;
        ctx.bagsTight = true;
        auto d = EvaluateProtection(ctx);
        assert(d.action == DispositionAction::KEEP);
        assert(d.tier == ProtectionTier::COMMITMENT);
        assert(!d.allowSell && !d.allowDisenchant);
    }

    // 7. Future-level gear upgrade: uncommon+ near-term stays KEEP, soulbound far-future stashes,
    //    grey/white junk future gear defers to ordinary (no hoarding!).
    {
        ItemContext ctx;
        ctx.itemEntry = 7777;
        ctx.isEquipment = true;
        ctx.quality = QUALITY_UNCOMMON;
        ctx.isUsableByBotClass = true;
        ctx.botLevel = 15;
        ctx.requiredLevel = 18; // +3 levels (within lookahead)
        auto dNear = EvaluateProtection(ctx);
        assert(dNear.action == DispositionAction::KEEP);
        assert(dNear.tier == ProtectionTier::CURRENT_OR_FUTURE_GEAR);
        assert(!dNear.allowSell && !dNear.allowDisenchant);

        ctx.bagsTight = true;
        auto dTight = EvaluateProtection(ctx);
        assert(dTight.action == DispositionAction::STASH);
        assert(!dTight.allowSell && !dTight.allowDisenchant);

        ctx.bagsTight = false;
        ctx.isSoulbound = true;
        ctx.requiredLevel = 30; // +15 levels soulbound -> stash to avoid hoarding in bags
        auto dFar = EvaluateProtection(ctx);
        assert(dFar.action == DispositionAction::STASH);
        assert(!dFar.allowSell && !dFar.allowDisenchant);

        // Grey/white junk with RequiredLevel > botLevel must NOT be protected/hoarded!
        ItemContext junk;
        junk.itemEntry = 7778;
        junk.isEquipment = true;
        junk.quality = 1; // Normal white junk
        junk.botLevel = 15;
        junk.requiredLevel = 20;
        assert(EvaluateProtection(junk).action == DispositionAction::DEFER_TO_ORDINARY);
    }

    // 8. Alternate-role gear: never sold or disenchanted.
    {
        ItemContext ctx;
        ctx.itemEntry = 8888;
        ctx.isEquipment = true;
        ctx.isAlternateRoleGear = true;
        auto d = EvaluateProtection(ctx);
        assert(d.action == DispositionAction::KEEP);
        assert(!d.allowSell && !d.allowDisenchant);
    }

    // 9. Ordinary grey trash defers to ordinary disposition and passes execution-time revalidation.
    {
        ItemContext ctx;
        ctx.itemEntry = 2222;
        ctx.count = 5;
        auto d = EvaluateProtection(ctx);
        assert(d.action == DispositionAction::DEFER_TO_ORDINARY);
        assert(d.allowSell);
        assert(CanExecuteSell(ctx, 2222, 5));
        assert(!CanExecuteSell(ctx, 9999, 5)); // mismatched entry fails closed!
        assert(!CanExecuteSell(ctx, 2222, 6)); // insufficient stack count fails closed!
    }

    // 10. Non-upgrade white crafted/drop gear sells; green+ or bank-wanted or zero-sell-price stays protected.
    {
        assert(ShouldSellNonUpgradeWhiteGear(1, true, 50, false));
        assert(!ShouldSellNonUpgradeWhiteGear(2, true, 50, false));   // green BoE never sold by this rule
        assert(!ShouldSellNonUpgradeWhiteGear(1, true, 50, true));    // bank-wanted item never sold
        assert(!ShouldSellNonUpgradeWhiteGear(1, true, 0, false));    // zero sell price cannot be vendored
        assert(!ShouldSellNonUpgradeWhiteGear(1, false, 50, false));  // non-equipment not affected
    }

    // 11. Excess raw cooking meats (class=7, subclass=8): keep <= 1 stack, sell surplus stacks.
    {
        assert(!ShouldSellExcessCookingMeat(7, 8, 1, 10, false, 20, 20, 20)); // exactly 1 stack kept
        assert(!ShouldSellExcessCookingMeat(7, 8, 1, 10, false, 21, 20, 20)); // 20 + 1: the full stack stays
        assert(ShouldSellExcessCookingMeat(7, 8, 1, 10, false, 21, 20, 1));   // ... and the loose piece goes
        assert(!ShouldSellExcessCookingMeat(7, 8, 1, 10, true, 40, 20, 20));   // bank-wanted mat never sold
        assert(!ShouldSellExcessCookingMeat(7, 7, 1, 10, false, 40, 20, 20));  // metal/stone (subclass 7) never sold
        assert(!ShouldSellExcessCookingMeat(7, 8, 2, 10, false, 40, 20, 20));  // uncommon+ never sold
    }

    // 10. Orphaned quest item cleanup: only non-active, non-starter, non-key/epic quest items are orphaned.
    {
        OrphanedQuestItemInput q;
        q.isQuestClassOrBinding = true;
        assert(!IsOrphanedQuestItem(q));   // no known quest: kept
        q.knownQuests = 2; q.knownQuestsOver = 1;
        assert(!IsOrphanedQuestItem(q));   // one of its quests can still be done: kept
        q.knownQuestsOver = 2;
        assert(IsOrphanedQuestItem(q));

        assert(IsQuestOverForBot(true, false, 20, 20));
        assert(!IsQuestOverForBot(false, false, 10, 24));  // not done, 14 levels below: the bot can still do it
        assert(IsQuestOverForBot(false, false, 10, 25));   // 15 levels below
        assert(!IsQuestOverForBot(true, true, 1, 80));     // repeatable hand-in: never over
        assert(!IsQuestOverForBot(false, false, -1, 80));  // level scales with the player

        auto active = q; active.neededByActiveQuest = true;
        assert(!IsOrphanedQuestItem(active));

        auto starter = q; starter.startsUnrewardedQuest = true;
        assert(!IsOrphanedQuestItem(starter));

        auto key = q; key.isKeyOrSpecial = true;
        assert(!IsOrphanedQuestItem(key));

        auto eq = q; eq.isEquipped = true;
        assert(!IsOrphanedQuestItem(eq));

        auto nonQuest = q; nonQuest.isQuestClassOrBinding = false;
        assert(!IsOrphanedQuestItem(nonQuest));
    }

    std::cout << "ITEM_DISPOSITION_OK\n";
    return 0;
}
"""


class Issue40ItemDispositionTests(unittest.TestCase):
    def test_cpp17_item_disposition(self) -> None:
        gpp = shutil.which("g++")
        self.assertIsNotNone(gpp, "g++ required to compile CompanionItemDisposition.h")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test_disp.cpp"
            exe = Path(tmp) / "test_disp"
            src.write_text(CPP_TEST, encoding="utf-8")
            comp = subprocess.run(
                [gpp, "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(exe)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(comp.returncode, 0, f"Compile failed:\n{comp.stderr}")
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, f"Run failed:\n{run.stderr}")
            self.assertEqual(run.stdout.strip(), "ITEM_DISPOSITION_OK")

    def test_wiring_in_brain_and_duty(self) -> None:
        brain = BRAIN_CPP.read_text(encoding="utf-8")
        duty = DUTY_CPP.read_text(encoding="utf-8")
        self.assertIn("CompanionItemDisposition::EvaluateProtection", brain)
        self.assertIn("CompanionItemDisposition::ShouldSellNonUpgradeWhiteGear", brain)
        self.assertIn("CompanionItemDisposition::ShouldSellExcessCookingMeat", brain)
        self.assertEqual(brain.count("!IsNeededByActiveQuest(bot, proto->ItemId)"), 3)
        self.assertIn("CompanionItemDisposition::IsOrphanedQuestItem", brain)
        self.assertIn("in.neededByActiveQuest = IsNeededByActiveQuest(bot, proto->ItemId);", brain)
        self.assertIn("sObjectMgr->GetQuestTemplates()", brain)
        self.assertIn("CompanionBrain::IsOrphanedQuestItemForBot", duty)
        self.assertIn("PERM_ENCHANTMENT_SLOT", brain)
        self.assertIn("bot->GetItemByGuid(itemGuid)", duty)


if __name__ == "__main__":
    unittest.main()
