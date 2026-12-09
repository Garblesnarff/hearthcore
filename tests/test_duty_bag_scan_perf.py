"""Verification tests for cached CompanionCraft::IsKnownReagent (P3 bag_scan optimization)."""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CRAFT_CPP = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionCraft.cpp"


class BagScanReagentCacheTests(unittest.TestCase):
    def test_is_known_reagent_uses_bounded_per_bot_cache(self) -> None:
        text = CRAFT_CPP.read_text(encoding="utf-8")
        start = text.index("bool CompanionCraft::IsKnownReagent(")
        end = text.index("void CompanionCraft::RequestForce(", start)
        body = text[start:end]
        self.assertIn("sReagentCacheMutex", body)
        self.assertIn("sReagentCache", body)
        self.assertIn("spellCount", body)
        self.assertIn("skillSig", body)
        self.assertIn("sReagentCache.size() > 128", body)
        self.assertIn("reagents.count(entry)", body)


if __name__ == "__main__":
    unittest.main()
