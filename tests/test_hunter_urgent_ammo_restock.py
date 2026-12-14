"""Regression test for urgent Hunter ammo restock (< 250 ammo, zero travel penalty, top-up to 1000)."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DUTY_CPP = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionDuty.cpp"


class TestHunterUrgentAmmoRestock(unittest.TestCase):
    def test_urgent_ammo_threshold_zero_travel_and_1000_target(self) -> None:
        src = DUTY_CPP.read_text(encoding="utf-8")
        self.assertIn("if (haveAmmo < 250 && wantAmmoSub != 0", src)
        self.assertIn("sellNeed = std::max(sellNeed, 160.0f);", src)
        self.assertIn("float const sellTravelW = hunterNeedsAmmo ? 0.0f : travelW;", src)
        self.assertIn("FillFar(sell, \"sell\", sellNeed, sellW, sellTravelW, ammoSpot, bot);", src)
        self.assertIn("for (int tries = 0; tries < 5 && haveAmmo < 1000 && bot->GetMoney() >= bestPrice; ++tries)", src)


if __name__ == "__main__":
    unittest.main()
