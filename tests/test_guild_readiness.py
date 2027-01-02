"""Unit tests for hearthcore.guild_readiness."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hearthcore.guild_readiness import (
    DEFAULT_DUNGEONS,
    ShiftMember,
    check_coop_config_parity,
    check_coop_config_parity_files,
    evaluate_guild_readiness,
    format_readiness_report,
    live_guild_readiness_report,
    resolve_role_from_talents,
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
    def test_real_roster_talent_roles_giggle_cassian_pooferz_solara(self) -> None:
        """Real live talent spells from acore_characters.character_talent resolve via Talent.dbc + SPEC_TAB_PRIMARY_ROLE."""
        # Giggle (Paladin, Holy tab 0: 20208, 20238) -> healer even when holding a shield
        self.assertEqual(resolve_role_from_talents("paladin", [20208, 20238]), ("healer", 0))
        # Quis (Paladin, Holy tab 0: 20208, 20239) -> healer even when holding a shield
        self.assertEqual(resolve_role_from_talents("paladin", [20208, 20239]), ("healer", 0))
        # Cassian (Priest, Shadow tab 2: 15310, 15327, 15336, 15338) -> damage
        self.assertEqual(resolve_role_from_talents("priest", [15310, 15327, 15336, 15338]), ("damage", 2))
        # Pooferz (Druid, Restoration tab 2: 17051, 17066, 17119) -> healer
        self.assertEqual(resolve_role_from_talents("druid", [17051, 17066, 17119]), ("healer", 2))
        # Solara (Paladin, Retribution tab 2: 20105, 20121, 20337, 20375, 25957, 26023, 32043) -> damage
        self.assertEqual(resolve_role_from_talents("paladin", [20105, 20121, 20337, 20375, 25957, 26023, 32043]), ("damage", 2))
        # Ironbulwark (Paladin, Protection tab 1: 20098, 20266) -> tank
        self.assertEqual(resolve_role_from_talents("paladin", [20098, 20266]), ("tank", 1))
        # Unknown / empty talents -> unknown (never guessed from class or shield)
        self.assertEqual(resolve_role_from_talents("paladin", []), ("unknown", None))

    def test_unknown_dungeon_id_raises_and_default_dungeons_are_valid(self) -> None:
        self.assertIn("sfk_n", DEFAULT_DUNGEONS)
        with self.assertRaises(ValueError):
            evaluate_guild_readiness([], dungeon_ids=("shadowfang_keep_n",))

    def test_unrouted_dungeons_show_no_route_and_never_mark_ready_or_suggest_swaps(self) -> None:
        members = [
            _m(1630, "Boogalooper", "night-owls", "warrior", 26, "tank", shield=True),
            _m(1653, "Vaelen", "night-owls", "shaman", 25, "healer", shield=True),
            _m(1644, "Fizzlespark", "night-owls", "mage", 26, "damage"),
            _m(1651, "Vespera", "night-owls", "warlock", 26, "damage"),
            _m(1645, "Mordecai", "night-owls", "warlock", 25, "damage"),
            # Second shift missing 1 DPS for RFK (unrouted) with an overleveled DPS
            _m(1, "Tank2", "early-birds", "paladin", 25, "tank", shield=True),
            _m(2, "Heal2", "early-birds", "priest", 25, "healer"),
            _m(3, "Dps2a", "early-birds", "rogue", 25, "damage"),
            _m(4, "Dps2b", "early-birds", "mage", 25, "damage"),
            _m(5, "Dps2Hi", "early-birds", "warlock", 40, "damage"),
        ]
        rep = evaluate_guild_readiness(members, dungeon_ids=("wailing_caverns_n", "bfd_n"))
        self.assertEqual(rep["shifts"]["night-owls"]["ready_dungeons"], [])
        bfd = next(d for d in rep["shifts"]["night-owls"]["dungeons"] if d["dungeon_id"] == "bfd_n")
        self.assertFalse(bfd["has_route"])
        self.assertFalse(bfd["ready"])
        self.assertEqual(bfd["status"], "no_route")
        self.assertEqual(rep["swap_suggestions"], [])
        self.assertIn("no route", format_readiness_report(rep))

    def test_unproven_routes_show_route_not_proven_and_never_mark_ready_or_suggest_swaps(self) -> None:
        """Routes with a closed door in the way (SFK, SM Armory, SM Cathedral) must show `route not proven`,
        never mark READY, and never generate swap suggestions until proven."""
        members = [
            _m(1630, "TankA", "night-owls", "warrior", 34, "tank", shield=True),
            _m(1653, "HealA", "night-owls", "shaman", 34, "healer", shield=True),
            _m(1644, "DpsA1", "night-owls", "mage", 34, "damage"),
            _m(1651, "DpsA2", "night-owls", "warlock", 34, "damage"),
            _m(1645, "DpsA3", "night-owls", "warlock", 34, "damage"),
            # Second shift missing 1 DPS for SFK/RFK/SM Library because of an overleveled DPS
            _m(1, "TankB", "early-birds", "paladin", 22, "tank", shield=True),
            _m(2, "HealB", "early-birds", "priest", 22, "healer"),
            _m(3, "DpsB1", "early-birds", "rogue", 22, "damage"),
            _m(4, "DpsB2", "early-birds", "mage", 22, "damage"),
            _m(5, "DpsBHi", "early-birds", "warlock", 45, "damage"),
        ]
        unproven = (
            "sfk_n",
            "gnomeregan_n",
            "razorfen_downs_n",
            "scarlet_monastery_armory_n",
            "scarlet_monastery_cathedral_n",
        )
        rep = evaluate_guild_readiness(members, dungeon_ids=unproven)
        self.assertEqual(rep["shifts"]["night-owls"]["ready_dungeons"], [])
        self.assertEqual(set(rep["shifts"]["night-owls"]["unproven_route_dungeons"]), set(unproven))
        for d in rep["shifts"]["night-owls"]["dungeons"]:
            self.assertTrue(d["has_route"])
            self.assertFalse(d["route_proven"])
            self.assertFalse(d["ready"])
            self.assertEqual(d["status"], "route_not_proven")
        self.assertEqual(rep["swap_suggestions"], [])
        formatted = format_readiness_report(rep)
        self.assertIn("route not proven", formatted)
        self.assertNotIn("no route", formatted)

    def test_proven_routes_still_mark_ready(self) -> None:
        members = [
            _m(1, "Tank", "night-owls", "warrior", 30, "tank", shield=True),
            _m(2, "Heal", "night-owls", "shaman", 30, "healer", shield=True),
            _m(3, "Dps1", "night-owls", "mage", 30, "damage"),
            _m(4, "Dps2", "night-owls", "warlock", 30, "damage"),
            _m(5, "Dps3", "night-owls", "rogue", 30, "damage"),
        ]
        rep = evaluate_guild_readiness(
            members,
            dungeon_ids=("scarlet_monastery_graveyard_n", "razorfen_kraul_n", "scarlet_monastery_armory_n"),
        )
        self.assertEqual(rep["shifts"]["night-owls"]["ready_dungeons"],
                         ["scarlet_monastery_graveyard_n", "razorfen_kraul_n"])
        self.assertEqual(rep["shifts"]["night-owls"]["unproven_route_dungeons"], ["scarlet_monastery_armory_n"])

    def test_detects_overleveled_blocker_and_suggests_exact_cross_shift_swap(self) -> None:
        members = [
            _m(1630, "Boogalooper", "night-owls", "warrior", 30, "tank", shield=True),
            _m(1653, "Vaelen", "night-owls", "shaman", 25, "healer", shield=True),
            _m(1644, "Fizzlespark", "night-owls", "mage", 29, "damage"),
            _m(1651, "Vespera", "night-owls", "warlock", 29, "damage"),
            _m(1645, "Mordecai", "night-owls", "warlock", 27, "damage"),
            _m(1646, "Moonwhisper", "night-owls", "druid", 16, "damage"),
            _m(1641, "Ironbulwark", "early-birds", "paladin", 17, "tank", shield=True),
            _m(1647, "Aelindra", "early-birds", "priest", 16, "healer"),
            _m(1654, "Pipwick", "early-birds", "rogue", 19, "damage"),
            _m(1660, "Korrath", "early-birds", "shaman", 24, "damage"),
            _m(1650, "Alaric", "early-birds", "mage", 30, "damage"),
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
        self.assertTrue(rep["swap_suggestions"])
        self.assertIn("Alaric", rep["swap_suggestions"][0]["swap"])
        self.assertIn("Moonwhisper", rep["swap_suggestions"][0]["swap"])

    def test_live_report_tank_missing_shield_unknown_role_and_missing_brain_db_row(self) -> None:
        """Prot tank without shield triggers tank_missing_shield live; missing brain.db row -> not enrolled."""
        fake_rows = [
            # Prot paladin (20098,20266) with has_shield=0, NOT in brain.db -> not_enrolled_coop
            (1641, "MissingFromDb", "early-birds", 2, 18, 0, 1, "20098,20266"),
            # Prot paladin with has_shield=0 -> role=tank from talents, fails tank_missing_shield
            (1642, "NoShieldProt", "early-birds", 2, 18, 0, 1, "20098,20266"),
            # Untalented priest -> role=unknown, does not count
            (1643, "NoTalents", "early-birds", 5, 18, 0, 1, ""),
        ]
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            import sqlite3
            conn = sqlite3.connect(db)
            conn.execute("CREATE TABLE personas (slug TEXT, enrolled_coop INTEGER)")
            conn.execute("INSERT INTO personas VALUES ('noshieldprot', 1), ('notalents', 1)")
            conn.commit()
            conn.close()
            rep = live_guild_readiness_report(
                sql_query=lambda _q: fake_rows,
                db_path=db,
                dungeon_ids=("deadmines_n",),
            )
        dm = rep["shifts"]["early-birds"]["dungeons"][0]
        self.assertIn("MissingFromDb:not_enrolled_coop", dm["blockers"])
        self.assertIn("NoShieldProt:tank_missing_shield", dm["blockers"])
        self.assertIn("NoTalents:role_unknown", dm["blockers"])

    def test_coop_config_parity_matches_and_detects_one_sided_dungeons(self) -> None:
        # Exact match
        ok = check_coop_config_parity(
            ["scarlet_monastery_graveyard_n", "razorfen_kraul_n", "stockade_n", "deadmines_n"],
            [36, 34, 189, 47],
            [6, 12, 18, 16],
        )
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["errors"], [])

        # Enabled in .env only (missing from playerbots.conf) + enabled in playerbots.conf only (RFC 389/4)
        mismatch = check_coop_config_parity(
            ["deadmines_n", "stockade_n", "scarlet_monastery_graveyard_n"],
            [36, 34, 389],
            [6, 12, 4],
        )
        self.assertFalse(mismatch["ok"])
        joined = "\n".join(mismatch["errors"])
        self.assertIn("scarlet_monastery_graveyard_n", joined)
        self.assertIn("missing from playerbots.conf", joined)
        self.assertIn("ragefire_chasm_n", joined)
        self.assertIn("enabled in playerbots.conf only", joined)
        self.assertIn("map 389", joined)

        # Multi-wing map 189: map present, second wing LFG missing from conf
        wing_miss = check_coop_config_parity(
            ["scarlet_monastery_graveyard_n", "scarlet_monastery_library_n"],
            [189],
            [18],
        )
        self.assertFalse(wing_miss["ok"])
        self.assertIn("lfg 165", "\n".join(wing_miss["errors"]))

    def test_coop_config_parity_files_and_report_formatting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            env_p = Path(td) / ".env"
            conf_p = Path(td) / "playerbots.conf"
            env_p.write_text(
                "# comment\nHEARTHCORE_COOP_DUNGEONS=scarlet_monastery_graveyard_n,deadmines_n\n",
                encoding="utf-8",
            )
            conf_p.write_text(
                '# AiPlayerbot.Companion.Coop.EnabledDungeonMaps = "999"\n'
                'AiPlayerbot.Companion.Coop.EnabledDungeonMaps = "36,189"\n'
                'AiPlayerbot.Companion.Coop.EnabledLfgDungeons = "6,18"\n',
                encoding="utf-8",
            )
            res = check_coop_config_parity_files(env_p, conf_p)
            self.assertTrue(res["ok"], res)
            rep = evaluate_guild_readiness([], dungeon_ids=("deadmines_n",))
            rep["config_parity"] = res
            self.assertIn("OK: 2 dungeon(s) match", format_readiness_report(rep))

            # Break parity in playerbots.conf
            conf_p.write_text(
                'AiPlayerbot.Companion.Coop.EnabledDungeonMaps = "36"\n'
                'AiPlayerbot.Companion.Coop.EnabledLfgDungeons = "6"\n',
                encoding="utf-8",
            )
            bad = check_coop_config_parity_files(env_p, conf_p)
            self.assertFalse(bad["ok"])
            rep["config_parity"] = bad
            self.assertIn("ERROR: scarlet_monastery_graveyard_n", format_readiness_report(rep))

    def test_scarlet_key_missing_and_owned_in_guild_readiness(self) -> None:
        # 5-bot shift fitting SM Armory (32-42) and SM Cathedral (35-45) at Lv 38, none owning Scarlet Key 7146
        base_roster = [
            ShiftMember(1, "Tank", "tank", "night-owls", "warrior", 38, "tank", has_shield=True),
            ShiftMember(2, "Healer", "healer", "night-owls", "priest", 38, "healer"),
            ShiftMember(3, "DpsA", "dpsa", "night-owls", "mage", 38, "damage"),
            ShiftMember(4, "DpsB", "dpsb", "night-owls", "warlock", 38, "damage"),
            ShiftMember(5, "DpsC", "dpsc", "night-owls", "hunter", 38, "damage"),
        ]
        rep = evaluate_guild_readiness(
            base_roster,
            dungeon_ids=("scarlet_monastery_armory_n", "scarlet_monastery_cathedral_n", "scarlet_monastery_library_n"),
        )
        dmap = {d["dungeon_id"]: d for d in rep["shifts"]["night-owls"]["dungeons"]}
        self.assertEqual(dmap["scarlet_monastery_armory_n"]["missing_keys"], [7146])
        self.assertIn("missing_key(7146)", dmap["scarlet_monastery_armory_n"]["blockers"])
        self.assertFalse(dmap["scarlet_monastery_armory_n"]["ready"])
        self.assertEqual(dmap["scarlet_monastery_cathedral_n"]["missing_keys"], [7146])
        self.assertIn("missing_key(7146)", dmap["scarlet_monastery_cathedral_n"]["blockers"])
        # Library does NOT require key 7146
        self.assertEqual(dmap["scarlet_monastery_library_n"]["missing_keys"], [])
        self.assertTrue(dmap["scarlet_monastery_library_n"]["ready"])

        txt = format_readiness_report(rep)
        self.assertIn("missing_key(7146)", txt)

        # An unenrolled member owning 7146 does NOT satisfy the key requirement
        unenrolled_key = list(base_roster) + [
            ShiftMember(6, "Bench", "bench", "night-owls", "rogue", 38, "damage", enrolled_coop=False, owned_keys=frozenset({7146})),
        ]
        rep_un = evaluate_guild_readiness(unenrolled_key, dungeon_ids=("scarlet_monastery_armory_n",))
        self.assertEqual(rep_un["shifts"]["night-owls"]["dungeons"][0]["missing_keys"], [7146])

        # Once a fitting member owns key 7146, missing_keys clears
        with_key = [
            ShiftMember(1, "Tank", "tank", "night-owls", "warrior", 38, "tank", has_shield=True, owned_keys=frozenset({7146})),
            *base_roster[1:],
        ]
        rep_ok = evaluate_guild_readiness(with_key, dungeon_ids=("scarlet_monastery_armory_n", "scarlet_monastery_cathedral_n"))
        for d in rep_ok["shifts"]["night-owls"]["dungeons"]:
            self.assertEqual(d["missing_keys"], [])
            self.assertNotIn("missing_key(7146)", d["blockers"])


if __name__ == "__main__":
    unittest.main()
