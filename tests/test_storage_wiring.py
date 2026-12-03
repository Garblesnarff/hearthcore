import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src"


class StorageWiringTests(unittest.TestCase):
    def test_bankers_are_loaded_as_errand_spots(self):
        mgr = (SRC / "Bot/CompanionBotMgr.cpp").read_text()
        mask = mgr[mgr.index("constexpr uint32 NPC_VENDOR_REPAIR_OR_TRAINER"):]
        self.assertIn("UNIT_NPC_FLAG_BANKER", mask[:mask.index(";")])

    def test_clearing_has_a_brake_and_a_full_bank_stays_visitable(self):
        duty = (SRC / "Bot/CompanionDuty.cpp").read_text()
        self.assertIn("GuildBankAction::OrganizeDue(bot->GetGuildId())", duty)
        self.assertIn("HasEmptyBankSlot(bot)", duty)
        self.assertIn("bool const bankSeen = bankOk || BankViewable(bot, &evalBankSnap);", duty)

    def test_mail_collection_needs_no_spare_slot_margin(self):
        self.assertNotIn("MIN_FREE_SLOTS", (SRC / "Bot/CompanionMail.cpp").read_text())


if __name__ == "__main__":
    unittest.main()
