import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cstdio>
#include "CompanionBankPickupLogic.h"
#define CHECK(e) if (!(e)) { std::printf("FAIL line %d: %s\n", __LINE__, #e); return 1; }
using namespace CompanionBankPickup;
int main()
{
    // Supplies: potions, ammunition and profession tools, topped up only as far as needed
    {
        Candidate p; p.itemClass = 0; p.canUse = true; p.potion = Potion::Healing; CHECK(Decide(p) == Kind::Potion);
        p.alreadyHolds = true; p.carried = 4; CHECK(Decide(p) == Kind::Potion);
        p.carried = 5; CHECK(Decide(p) == Kind::None);
        p.carried = 0; p.potion = Potion::Mana; CHECK(Decide(p) == Kind::None); p.usesMana = true; CHECK(Decide(p) == Kind::Potion);
        p.canUse = false; CHECK(Decide(p) == Kind::None);
        Candidate a; a.itemClass = CLASS_PROJECTILE; a.canUse = true; CHECK(Decide(a) == Kind::None);
        a.ammoFits = true; CHECK(Decide(a) == Kind::Ammo); a.carried = 500; CHECK(Decide(a) == Kind::None);
        Candidate t; t.itemClass = CLASS_WEAPON; t.canUse = true; t.isTool = true; CHECK(Decide(t) == Kind::Tool);
        t.carried = 1; CHECK(Decide(t) == Kind::None);
        CHECK(TakeCount(Kind::Potion, 3, 20) == 2 && TakeCount(Kind::Potion, 0, 3) == 3 && TakeCount(Kind::Potion, 9, 20) == 0);
        CHECK(TakeCount(Kind::Ammo, 0, 200) == 200 && TakeCount(Kind::Ammo, 900, 200) == 100);
        CHECK(TakeCount(Kind::Recipe, 0, 3) == 1 && TakeCount(Kind::Tool, 0, 1) == 1 && TakeCount(Kind::None, 0, 5) == 0);
        CHECK(NeverPurge(CLASS_PROJECTILE, 1) && NeverPurge(CLASS_WEAPON, 1, true) && !NeverPurge(CLASS_WEAPON, 1));
    }
    // Guild tax: above the kept gold only, at least 1 gold, off at 0
    CHECK(TaxDue(1100000, 50) == 600000 && TaxDue(500000, 50) == 0 && TaxDue(509999, 50) == 0);
    CHECK(TaxDue(510000, 50) == 10000 && TaxDue(9999999, 0) == 0 && TaxDue(0, 50) == 0);

    // Bank clearing belongs to the named companion; with no name, to anyone
    CHECK(IsClearer("", "Wren") && IsClearer("Brannoc", "Brannoc") && !IsClearer("Brannoc", "Wren"));

    // Personal bank: supplies come back when the guild bank has under a stack, or a needed reagent ran out
    CHECK(StashComesBack(19, 20, false, 0) && !StashComesBack(20, 20, false, 0) && !StashComesBack(0, 20, false, 20));
    CHECK(StashComesBack(500, 20, true, 0) && !StashComesBack(0, 20, true, 3));

    // Never vendored out of the bank: bags, recipes, green+ equipment
    CHECK(NeverPurge(CLASS_CONTAINER, 1) && NeverPurge(CLASS_RECIPE, 1));
    CHECK(NeverPurge(CLASS_ARMOR, 2) && NeverPurge(CLASS_WEAPON, 3));
    CHECK(!NeverPurge(CLASS_ARMOR, 1) && !NeverPurge(7, 3) && NeverPurge(CLASS_CONSUMABLE, 1));

    Candidate r; r.itemClass = CLASS_RECIPE; r.canUse = true; r.teachesSpell = true;
    CHECK(Decide(r) == Kind::Recipe);
    r.knowsSpell = true; CHECK(Decide(r) == Kind::None);
    r.knowsSpell = false; r.alreadyHolds = true; CHECK(Decide(r) == Kind::None);
    r.alreadyHolds = false; r.canUse = false; CHECK(Decide(r) == Kind::None);

    Candidate b; b.itemClass = CLASS_CONTAINER; b.canUse = true; b.emptyBagSlot = true;
    CHECK(Decide(b) == Kind::Bag);
    b.subClass = 1; CHECK(Decide(b) == Kind::None);           // soul bag etc.
    b.subClass = 0; b.emptyBagSlot = false; CHECK(Decide(b) == Kind::None);
    b.biggerBag = true; CHECK(Decide(b) == Kind::Bag);        // replaces a smaller bag

    Candidate g; g.itemClass = CLASS_ARMOR; g.canUse = true; g.isUpgrade = true; g.equipAllowed = true;
    CHECK(Decide(g) == Kind::Gear);
    g.equipAllowed = false; CHECK(Decide(g) == Kind::None);   // heirloom / armor type rules
    g.equipAllowed = true; g.isUpgrade = false; CHECK(Decide(g) == Kind::None);

    Candidate m; m.itemClass = 7; m.canUse = true; m.isUpgrade = true; m.equipAllowed = true;
    CHECK(Decide(m) == Kind::None);                           // materials stay with the craft duty
    return 0;
}
"""


class BankPickupTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(
                ["g++", "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src),
                 "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout)

    def test_organizer_and_duty_triggers_use_the_guard(self):
        gb = (SRC / "Ai/Base/Actions/GuildBankAction.cpp").read_text()
        duty = (SRC / "Bot/CompanionDuty.cpp").read_text()
        brain = (SRC / "Bot/CompanionBrain.cpp").read_text()
        craft = (SRC / "Bot/CompanionCraft.cpp").read_text()

        self.assertIn("if (CompanionBankPickup::NeverPurge(proto->Class, proto->Quality, IsToolItem(proto)))", gb)
        self.assertEqual(duty.count("CompanionBankPickup::NeverPurge("), 2)
        # P1-1: per-guild mutex around companion guild bank mutations
        self.assertIn("GuildBankMutexFor(guildId)", gb)
        # P1-2 / P2-6 / P2-9: RunPickup runs after WantedConsumables, checks deposit rights, and verifies equip/return
        self.assertLess(gb.index("WantedConsumables(bot)"), gb.index("RunPickup(slots, pickupTabs, deposited)"))
        # an invalidated snapshot is unavailable until the next world tick: never drop it right before pickup
        self.assertNotIn("BankSnapshot(guildId, freshTabs, freshSlots)", gb)
        self.assertIn("GUILD_BANK_RIGHT_DEPOSIT_ITEM", gb)
        self.assertIn("CountFreeGeneralSlots(bot) < 2", gb)
        # P1-3 & P1-4: never sell BoP-tradeable, refundable, future-level gear, or WantedConsumables food
        self.assertIn("!item->IsBOPTradable() && !item->IsRefundable()", brain)
        self.assertIn("proto->RequiredLevel <= bot->GetLevel()", brain)
        self.assertIn("CompanionClass::WantedConsumables(bot)", brain)
        # P2-8 & P3: wrapper learn spells, retry cap, stationary/unmounted guard, smallint randomProperty, Alliance check
        self.assertIn("SPELL_EFFECT_LEARN_SPELL", gb)
        self.assertIn("MAX_RECIPE_LEARN_ATTEMPTS", gb)
        self.assertIn("bot->IsMounted() || bot->isMoving()", gb)
        self.assertIn("fields[4].Get<int16>()", duty)
        self.assertIn("bot->GetTeamId() == TEAM_ALLIANCE", craft)


if __name__ == "__main__":
    unittest.main()
