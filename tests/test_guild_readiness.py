"""Unit tests for hearthcore.guild_readiness."""
from __future__ import annotations

import unittest

from hearthcore.guild_readiness import (
    ShiftMember,
    evaluate_guild_readiness,
    format_readiness_report,
)


def _m(
    guid: int,
    name: str,
    shift: str,
    cls: str,
    level: int,
    role: str,
    *,
    shield: bool = False,
    enrolled: bool = True,
) -> ShiftMember:
    return ShiftMember(
        guid=guid,
        name=name,
        slug=name.lower(),
        shift_group=shift,
        class_name=cls,
        level=level,
        role=role,
        has_shield=shield,
        enrolled_coop=enrolled,
    )


class TestGuildReadiness(unittest.TestCase):
    def test_detects_overleveled_blocker_and_suggests_exact_cross_shift_swap(self) -> None:
        """Reproduces the 2026-12-29 Alaric (Lv30 in early-birds) <-> Moonwhisper (Lv16 in night-owls) swap."""
        members = [
            # night-owls: 6 Stockade-ready (25-30) + Moonwhisper (16, stranded)
            _m(1630, "Boogalooper", "night-owls", "warrior", 30, "tank", shield=True),
            _m(1653, "Vaelen", "night-owls", "shaman", 25, "healer", shield=True),
            _m(1644, "Fizzlespark", "night-owls", "mage", 29, "damage"),
            _m(1651, "Vespera", "night-owls", "warlock", 29, "damage"),
            _m(1645, "Mordecai", "night-owls", "warlock", 27, "damage"),
            _m(1646, "Moonwhisper", "night-owls", "druid", 16, "damage"),
            # early-birds: 4 Deadmines-ready (16-24) + Alaric (30, blocks Deadmines!)
            _m(1641, "Ironbulwark", "early-birds", "paladin", 17, "tank", shield=True),
            _m(1647, "Aelindra", "early-birds", "priest", 16, "healer"),
            _m(1654, "Pipwick", "early-birds", "rogue", 19, "damage"),
            _m(1660, "Korrath", "early-birds", "shaman", 24, "damage"),
            _m(1650, "Alaric", "early-birds", "mage", 30, "damage"),
            # Core & lab must be ignored
            _m(1556, "Brannoc", "core-wonky", "warrior", 41, "tank", shield=True),
            _m(1670, "Proofwarden", "dungeon-lab", "druid", 21, "tank"),
        ]
        rep = evaluate_guild_readiness(members, dungeon_ids=("deadmines_n", "stockade_n"))
        self.assertNotIn("core-wonky", rep["shifts"])
        self.assertNotIn("dungeon-lab", rep["shifts"])
        self.assertEqual(rep["shifts"]["night-owls"]["ready_dungeons"], ["stockade_n"])
        self.assertEqual(rep["shifts"]["early-birds"]["ready_dungeons"], [])

        dm_eval = next(d for d in rep["shifts"]["early-birds"]["dungeons"] if d["dungeon_id"] == "deadmines_n")
        self.assertIn("Alaric:level_too_high(30>25)", dm_eval["blockers"])

        swaps = rep["swap_suggestions"]
        self.assertTrue(swaps, "expected Alaric <-> Moonwhisper swap suggestion")
        top = swaps[0]
        self.assertIn("Alaric", top["swap"])
        self.assertIn("Moonwhisper", top["swap"])
        self.assertIn("deadmines_n", top["unlocked_a"] + top["unlocked_b"])

        txt = format_readiness_report(rep)
        self.assertIn("Suggested Cross-Shift Swaps", txt)
        self.assertIn("Alaric", txt)

    def test_tank_missing_shield_blocks_dungeon(self) -> None:
        members = [
            _m(1, "NoShieldTank", "early-birds", "paladin", 18, "tank", shield=False),
            _m(2, "Healer", "early-birds", "priest", 18, "healer"),
            _m(3, "Dps1", "early-birds", "rogue", 19, "damage"),
            _m(4, "Dps2", "early-birds", "mage", 20, "damage"),
            _m(5, "Dps3", "early-birds", "warlock", 20, "damage"),
        ]
        rep = evaluate_guild_readiness(members, dungeon_ids=("deadmines_n",))
        self.assertEqual(rep["shifts"]["early-birds"]["ready_dungeons"], [])
        dm = rep["shifts"]["early-birds"]["dungeons"][0]
        self.assertIn("NoShieldTank:tank_missing_shield", dm["blockers"])
        self.assertIn("tank", dm["missing_roles"])


if __name__ == "__main__":
    unittest.main()
