"""Regression tests for healer assist exclusion and cross-faction RDF teleport eligibility."""
from __future__ import annotations

import dataclasses
import os
import re
import unittest
from pathlib import Path
from unittest import mock

from hearthcore.dungeons import (
    DUNGEON_BY_ID,
    check_character_eligibility,
    dungeon_allows_faction,
    rdf_teleport_enabled,
)
from hearthcore.opportunities import _match_single_faction_party

ROOT = Path(__file__).resolve().parents[1]
BOT_MGR_CPP = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionBotMgr.cpp"
LEAD_STRATEGY_CPP = (
    ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp"
)


class TestHealerAssistExclusion(unittest.TestCase):
    def test_companion_bot_mgr_excludes_healers_from_assist(self) -> None:
        src = BOT_MGR_CPP.read_text(encoding="utf-8")
        self.assertRegex(
            src,
            r"bool\s+wantAssist\s*=\s*on\s*&&\s*!lead\s*&&\s*!PlayerbotAI::IsHeal\(bot\);",
        )
        self.assertRegex(
            src,
            r"bool\s+wantChain\s*=\s*wantLead;",
        )
        self.assertIn('sync("companion chain", wantChain, BOT_STATE_COMBAT);', src)
        lead_src = LEAD_STRATEGY_CPP.read_text(encoding="utf-8")
        # Bot-only coop runs must never chain-pull unengaged skull packs; they only engage CoopGroupAttacker.
        self.assertIn("if (bot && !sCompanionBotMgr.IsGroupedWithOwner(bot))", lead_src)
        self.assertIn("CoopGroupAttacker(botAI)", lead_src)

    def test_lead_strategy_helpers_exclude_healers(self) -> None:
        src = LEAD_STRATEGY_CPP.read_text(encoding="utf-8")
        for fn_sig in (
            r"Unit\*\s+AssistTarget\(",
            r"Unit\*\s+LeadDpsTarget\(",
            r"void\s+LockFallbackTarget\(",
        ):
            m = re.search(fn_sig, src)
            self.assertIsNotNone(m, f"Missing function {fn_sig}")
            window = src[m.start() : m.start() + 500]
            self.assertIn(
                "PlayerbotAI::IsHeal(bot)",
                window,
                f"{fn_sig} must guard against healers",
            )


class TestCrossFactionRdfTeleport(unittest.TestCase):
    def test_walkin_enforces_dungeon_faction(self) -> None:
        rfc = DUNGEON_BY_ID["ragefire_chasm_n"]
        stockade = DUNGEON_BY_ID["stockade_n"]
        dm = DUNGEON_BY_ID["deadmines_n"]

        self.assertFalse(dungeon_allows_faction(rfc, "alliance", via_rdf=False))
        self.assertTrue(dungeon_allows_faction(rfc, "horde", via_rdf=False))
        self.assertFalse(dungeon_allows_faction(stockade, "horde", via_rdf=False))
        self.assertTrue(dungeon_allows_faction(stockade, "alliance", via_rdf=False))
        self.assertTrue(dungeon_allows_faction(dm, "alliance", via_rdf=False))
        self.assertTrue(dungeon_allows_faction(dm, "horde", via_rdf=False))

    def test_rdf_teleport_allows_cross_faction_with_lfg_id(self) -> None:
        rfc = DUNGEON_BY_ID["ragefire_chasm_n"]
        stockade = DUNGEON_BY_ID["stockade_n"]
        no_lfg_rfc = dataclasses.replace(rfc, lfg_dungeon_id=0)

        self.assertTrue(dungeon_allows_faction(rfc, "alliance", via_rdf=True))
        self.assertTrue(dungeon_allows_faction(stockade, "horde", via_rdf=True))
        self.assertFalse(dungeon_allows_faction(rfc, "unknown", via_rdf=True))
        self.assertFalse(dungeon_allows_faction(no_lfg_rfc, "alliance", via_rdf=True))

    def test_check_character_eligibility_respects_via_rdf(self) -> None:
        rfc = DUNGEON_BY_ID["ragefire_chasm_n"]
        common = dict(
            level=18,
            faction="alliance",
            viable_roles=["tank"],
            dungeon=rfc,
            available_minutes=120,
            locked_maps=set(),
            allow_pilot_shadow=True,
        )
        ok_walk, reason_walk = check_character_eligibility(**common, via_rdf=False)
        self.assertFalse(ok_walk)
        self.assertEqual(reason_walk, "faction_mismatch:alliance!=horde")

        ok_rdf, reason_rdf = check_character_eligibility(**common, via_rdf=True)
        self.assertTrue(ok_rdf, f"Expected RDF eligibility, got {reason_rdf}")
        self.assertEqual(reason_rdf, "eligible")

    def test_single_faction_party_matching_for_rfc_via_rdf_never_mixes_factions(self) -> None:
        rfc = DUNGEON_BY_ID["ragefire_chasm_n"]

        def _cand(guid: int, pid: str, faction: str, role: str) -> dict:
            return {
                "character_guid": guid,
                "slug": pid,
                "name": pid,
                "level": 18,
                "persona_id": pid,
                "faction": faction,
                "primary_role": role,
                "viable_roles": [role],
                "available_minutes": 180,
                "travel_minutes": 1,
                "prep_minutes": 0,
            }

        alliance_party = [
            _cand(101, "a1", "alliance", "tank"),
            _cand(102, "a2", "alliance", "healer"),
            _cand(103, "a3", "alliance", "damage"),
            _cand(104, "a4", "alliance", "damage"),
            _cand(105, "a5", "alliance", "damage"),
        ]
        walk_match = _match_single_faction_party(alliance_party, rfc, via_rdf=False)
        self.assertFalse(walk_match["complete"])

        rdf_match = _match_single_faction_party(alliance_party, rfc, via_rdf=True)
        self.assertTrue(rdf_match["complete"])
        self.assertEqual({m["faction"] for m in rdf_match["party"]}, {"alliance"})

        mixed_party = [
            _cand(201, "a1", "alliance", "tank"),
            _cand(202, "a2", "alliance", "healer"),
            _cand(203, "a3", "alliance", "damage"),
            _cand(204, "h4", "horde", "damage"),
            _cand(205, "h5", "horde", "damage"),
        ]
        mixed_match = _match_single_faction_party(mixed_party, rfc, via_rdf=True)
        self.assertFalse(mixed_match["complete"])

    def test_rdf_teleport_enabled_env_parsing(self) -> None:
        with mock.patch.dict(os.environ, {"HEARTHCORE_COOP_RDF_TELEPORT": "1"}):
            self.assertTrue(rdf_teleport_enabled())
        with mock.patch.dict(os.environ, {"HEARTHCORE_COOP_RDF_TELEPORT": "0"}):
            self.assertFalse(rdf_teleport_enabled())


if __name__ == "__main__":
    unittest.main()
