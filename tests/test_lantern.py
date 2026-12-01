"""Lantern recap: sentences come only from recognised, recorded events."""
from __future__ import annotations

import unittest

from hearthcore.core import Invalid
from hearthcore.lantern import adventure_recap, sentences

EVENTS = [
    ("Kelda", "craft_done", "Crafted Wool Bandage (First Aid)", 100),
    ("Kelda", "craft_done", "Crafted Wool Bandage (First Aid)", 101),
    ("Kelda", "craft_done", "Crafted Light Armor Kit (Leatherworking)", 99),
    ("Kelda", "craft_done", "Crafted Linen Bag (Tailoring)", 98),
    ("Aldric", "level_up", "Reached level 9 in Teldrassil", 90),
    ("Aldric", "death", "Fell to a Murloc in Westfall", 95),
    ("Aldric", "quest_done", "something unexpected", 96),
    ("Aldric", "quest_done", "Finished quest Classic Random 35-45 (Nth)", 97),
    ("Aldric", "boss_kill", "Defeated Viscous Fallout", 50),
]


class LanternTests(unittest.TestCase):
    def test_only_recorded_and_recognised_events_are_told_in_turns(self) -> None:
        told = [text for text, _ in sentences(EVENTS)]
        self.assertEqual(told, [
            "Aldric helped defeat Viscous Fallout.",
            "Aldric reached level 9 in Teldrassil.",
            "Kelda made Wool Bandage with First Aid.",
            "Kelda made Light Armor Kit with Leatherworking.",
        ])
        self.assertEqual(len(sentences(EVENTS, limit=2)), 2)

    def test_recap_text_and_name_check(self) -> None:
        asked: list[str] = []

        def run_sql(sql: str):
            asked.append(sql)
            return [[a, b, c, str(d)] for a, b, c, d in EVENTS]

        text = adventure_recap(["Aldric", "Kelda"], run_sql=run_sql, now=100_000)
        self.assertIn("# Our adventure", text)
        self.assertIn("Words to look for: Teldrassil, Viscous, Fallout", text)
        self.assertIn("c.name IN ('Aldric','Kelda')", asked[0])
        with self.assertRaises(Invalid):
            adventure_recap(["x'; DROP"], run_sql=run_sql)
        self.assertIn("No adventures", adventure_recap(["Aldric"], run_sql=lambda sql: []))


if __name__ == "__main__":
    unittest.main()
