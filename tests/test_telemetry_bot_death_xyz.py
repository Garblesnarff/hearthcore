"""Verify Crucible bot_death telemetry records victim x, y, z position (#284)."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TELEM = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionTelemetry.cpp"


class TestBotDeathTelemetryPosition(unittest.TestCase):
    def test_on_bot_death_uses_push_for_at_bot(self) -> None:
        src = TELEM.read_text(encoding="utf-8")
        self.assertIn('PushForAtBot(CT::EventType::BotDeath, victim, 0, 0, "");', src)
        self.assertNotIn('PushFor(CT::EventType::BotDeath, victim, 0, 0, "");', src)


if __name__ == "__main__":
    unittest.main()
