"""Wiring tests for gather-farm hearthstone delegation through CompanionTransport (#271)."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CRAFT_STRAT = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionCraftStrategy.cpp"


class GatherHearthTransportTests(unittest.TestCase):
    def test_delegates_to_companion_transport_and_no_hardcoded_hearth(self) -> None:
        text = CRAFT_STRAT.read_text(encoding="utf-8")
        self.assertIn('#include "CompanionTransport.h"', text)
        self.assertIn("CompanionTransport::HearthEnabled()", text)
        self.assertIn("CompanionTransport::HearthSameContinent()", text)
        self.assertIn("CompanionTransport::Step(", text)
        self.assertIn("CompanionTransport::Drive::Busy", text)
        self.assertIn("CompanionTransport::Reset(low);", text)
        # Never bypass CompanionTransport with a hardcoded spell id or raw CastSpell
        self.assertNotIn("CastSpell(bot, 8690", text)
        self.assertNotIn("HasSpellCooldown(8690)", text)


if __name__ == "__main__":
    unittest.main()
