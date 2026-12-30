"""#367 Part C: Tests for hearthcore.guild_nightly (HEARTHCORE_COOP_GUILD_NIGHTLY)."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from hearthcore.guild_nightly import (
    MAX_RUNS_BEFORE_WINDOW_STOPS,
    maybe_run_guild_nightly_volunteer,
)
from hearthcore.native_lfg_bridge import sync_coop_native_lfg_bridge
from hearthcore.opportunities import OpportunityCoordinator

CT = ZoneInfo("America/Chicago")
GOOD_VITALS = {
    "mem_avail_gib": 1.2,
    "tick_p99": 18.0,
    "online_population": 67,
    "max_online_population": 80,
}


def _ts_ct(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=CT).timestamp())


def _seed_db(db_path: Path, extra_personas: list[tuple[str, str, str, int, int]] | None = None) -> OpportunityCoordinator:
    coord = OpportunityCoordinator(db_path)
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS personas (
            persona_id TEXT PRIMARY KEY,
            slug TEXT NOT NULL,
            faction TEXT NOT NULL DEFAULT 'alliance',
            owner_group TEXT NOT NULL DEFAULT '',
            enrolled_coop INTEGER NOT NULL DEFAULT 1,
            state TEXT NOT NULL DEFAULT 'active',
            updated_at INTEGER NOT NULL DEFAULT 0,
            core_protected INTEGER NOT NULL DEFAULT 0,
            quarantine_reason TEXT NOT NULL DEFAULT '',
            coop_override_at INTEGER NOT NULL DEFAULT 0,
            faction_verified INTEGER NOT NULL DEFAULT 1
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS persona_characters (
            persona_id TEXT NOT NULL,
            realm_id INTEGER NOT NULL DEFAULT 1,
            character_guid INTEGER NOT NULL,
            character_slug TEXT NOT NULL,
            incarnation INTEGER NOT NULL DEFAULT 1,
            slot_kind TEXT NOT NULL DEFAULT 'main',
            active INTEGER NOT NULL DEFAULT 1,
            created_at INTEGER NOT NULL DEFAULT 0,
            PRIMARY KEY (persona_id, realm_id, character_guid)
        )
        """
    )
    rows = [
        ("per_boogalooper", "boogalooper", "night-owls", 1, 1630),
        ("per_vaelen", "vaelen", "night-owls", 1, 1653),
        ("per_fizzlespark", "fizzlespark", "night-owls", 1, 1644),
        ("per_moonwhisper", "moonwhisper", "night-owls", 1, 1646),
        ("per_mordecai", "mordecai", "night-owls", 1, 1645),
    ]
    if extra_personas:
        rows.extend(extra_personas)
    for pid, slug, og, enr, guid in rows:
        conn.execute(
            "INSERT OR REPLACE INTO personas (persona_id, slug, owner_group, enrolled_coop) VALUES (?, ?, ?, ?)",
            (pid, slug, og, enr),
        )
        conn.execute(
            "INSERT OR REPLACE INTO persona_characters (persona_id, realm_id, character_guid, character_slug, incarnation, active) VALUES (?, 1, ?, ?, 1, 1)",
            (pid, guid, slug),
        )
    conn.commit()
    conn.close()
    return coord


def _make_member(pid: str, guid: int, slug: str, name: str, role: str, level: int = 20) -> dict:
    return {
        "persona_id": pid,
        "character_guid": guid,
        "slug": slug,
        "name": name,
        "role": role,
        "primary_role": role,
        "level": level,
        "available_minutes": 180,
    }


def _fake_shadow(members: list[dict], *, admit_ok: bool = True, pilot_enabled_live: bool = True):
    def _fn(*args, **kwargs):
        return {
            "headroom": {"admit_ok": admit_ok},
            "shadow_dungeons": [
                {
                    "dungeon_id": "deadmines_n",
                    "pilot_enabled_live": pilot_enabled_live,
                    "stages": {"available": {"members": list(members)}},
                }
            ],
        }
    return _fn


def _valid_night_owls() -> list[dict]:
    return [
        _make_member("per_boogalooper", 1630, "boogalooper", "Boogalooper", "tank"),
        _make_member("per_vaelen", 1653, "vaelen", "Vaelen", "healer"),
        _make_member("per_fizzlespark", 1644, "fizzlespark", "Fizzlespark", "damage"),
        _make_member("per_moonwhisper", 1646, "moonwhisper", "Moonwhisper", "damage"),
        _make_member("per_mordecai", 1645, "mordecai", "Mordecai", "damage"),
    ]


def _mysql_none(_q: str) -> list[tuple[int]]:
    return [(0,)]


class TestGuildNightlyVolunteer367(unittest.TestCase):
    def _count_opps(self, db_path: Path) -> tuple[int, int]:
        conn = sqlite3.connect(db_path)
        opps = conn.execute("SELECT COUNT(*) FROM opportunities").fetchone()[0]
        ints = conn.execute("SELECT COUNT(*) FROM opportunity_interests").fetchone()[0]
        conn.close()
        return int(opps), int(ints)

    def test_default_off_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {"HEARTHCORE_COOP_ENABLED": "1", "HEARTHCORE_COOP_MODE": "enabled", "HEARTHCORE_COOP_DUNGEONS": "deadmines_n"}
            with mock.patch.dict(os.environ, env, clear=True):
                res = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
            self.assertFalse(res["created"])
            self.assertEqual(res["reason"], "guild_nightly_disabled")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_coop_disabled_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {"HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "0"}
            with mock.patch.dict(os.environ, env, clear=True):
                res = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
            self.assertFalse(res["created"])
            self.assertEqual(res["reason"], "coop_disabled")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_refuses_outside_window_and_near_0415_cutoff(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {
                "HEARTHCORE_COOP_GUILD_NIGHTLY": "1",
                "HEARTHCORE_COOP_ENABLED": "1",
                "HEARTHCORE_COOP_MODE": "enabled",
                "HEARTHCORE_COOP_DUNGEONS": "deadmines_n",
            }
            with mock.patch.dict(os.environ, env, clear=True):
                r_late = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 21, 23, 30), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                r_after = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 4, 20), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                # 03:40 CT -> only 35 min before 04:15 CT < 45 min estimated for Deadmines
                r_short = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 3, 40), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
            self.assertEqual(r_late["reason"], "outside_nightly_window")
            self.assertEqual(r_after["reason"], "outside_nightly_window")
            self.assertEqual(r_short["reason"], "insufficient_time_before_cutoff")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_refuses_when_humans_online_or_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {"HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1", "HEARTHCORE_COOP_MODE": "enabled"}
            with mock.patch.dict(os.environ, env, clear=True):
                r1 = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 1}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                r2 = maybe_run_guild_nightly_volunteer(
                    world_ctx={}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
            self.assertEqual(r1["reason"], "humans_online")
            self.assertEqual(r2["reason"], "unknown_humans_online")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_fail_closed_on_mysql_assembling_sql_error_empty_or_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {"HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1", "HEARTHCORE_COOP_MODE": "enabled"}
            seen_sql: list[str] = []

            def _capture_assembling(q: str):
                seen_sql.append(q)
                return [(1,)]

            def _raise_sql(_q: str):
                raise RuntimeError("mysql connection lost")

            with mock.patch.dict(os.environ, env, clear=True):
                r_assem = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_capture_assembling, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                r_err = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_raise_sql, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                r_empty = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=lambda _q: [], shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                r_none = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=None, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                r_missing_db = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=Path(td) / "missing.db", runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
            self.assertEqual(r_assem["reason"], "active_opportunity_exists")
            self.assertIn("'assembling'", seen_sql[0])
            self.assertIn("'active'", seen_sql[0])
            self.assertTrue(r_err["reason"].startswith("mysql_query_error:"))
            self.assertEqual(r_empty["reason"], "mysql_query_empty")
            self.assertEqual(r_none["reason"], "mysql_query_unavailable")
            self.assertEqual(r_missing_db["reason"], "brain_db_missing")

    def test_hard_refuses_core_logan_even_if_enrolled_coop_1_and_lab_bots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(
                db,
                extra_personas=[
                    ("per_bramblepaw", "bramblepaw", "core-logan", 1, 1637),
                    ("per_proofwarden", "proofwarden", "dungeon-lab", 1, 1670),
                ],
            )
            env = {
                "HEARTHCORE_COOP_GUILD_NIGHTLY": "1",
                "HEARTHCORE_COOP_ENABLED": "1",
                "HEARTHCORE_COOP_MODE": "enabled",
                "HEARTHCORE_COOP_DUNGEONS": "deadmines_n",
            }
            party_with_logan = [
                _make_member("per_bramblepaw", 1637, "bramblepaw", "Bramblepaw", "tank"),
                *_valid_night_owls()[1:],
            ]
            party_with_lab = [
                _make_member("per_proofwarden", 1670, "proofwarden", "Proofwarden", "tank"),
                *_valid_night_owls()[1:],
            ]
            with mock.patch.dict(os.environ, env, clear=True):
                r_logan = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(party_with_logan),
                )
                r_lab = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(party_with_lab),
                )
            self.assertFalse(r_logan["created"])
            self.assertEqual(r_logan["reason"], "core_owner_group_refused")
            self.assertFalse(r_lab["created"])
            self.assertEqual(r_lab["reason"], "lab_bot_refused")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_real_shadow_match_to_confirmed_and_mysql_publish(self) -> None:
        """End-to-end: real run_shadow_match_snapshot + real vitals -> confirmed -> MySQL publish SQL."""
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            t1 = _ts_ct(2026, 12, 22, 1, 0)
            # Build realistic world_ctx matching fetch_world_context() for the 5 night-owl guild bots
            def _comp(guid: int, name: str, cls: str, lvl: int, role_mask: int, spec_tab: int) -> dict:
                return {
                    "guid": guid,
                    "name": name,
                    "level": lvl,
                    "class": cls,
                    "faction": "alliance",
                    "online": True,
                    "in_combat": False,
                    "in_group": False,
                    "in_lfg_queue": False,
                    "is_dead": False,
                    "dead": False,
                    "paused": False,
                    "native_lfg_eligible": True,
                    "live_telemetry": {
                        "class_name": cls,
                        "native_role_mask": role_mask,
                        "spec_tab": spec_tab,
                        "is_dead": False,
                        "in_combat": False,
                        "in_group": False,
                        "in_lfg_queue": False,
                        "native_lfg_eligible": True,
                        "known_spells": (
                            [71, 355] if cls == "warrior"
                            else [331, 8004] if cls == "shaman"
                            else []
                        ),
                        "equipped": {"has_main_hand": True, "has_shield": (cls == "warrior")},
                    },
                    "locked_maps": [],
                    "available_minutes": 180,
                    "schedule": {"shift_group": "night-owls", "start_hour": 0, "end_hour": 5, "days_mask": 127},
                    "telemetry_fresh": True,
                    "observed_at": t1,
                }
            world_ctx = {
                "humans_online": 0,
                "live_pos_fresh": True,
                "observed_at": t1,
                "companions": {
                    "boogalooper": _comp(1630, "Boogalooper", "warrior", 25, 2, 2),
                    "vaelen": _comp(1653, "Vaelen", "shaman", 24, 4, 2),
                    "fizzlespark": _comp(1644, "Fizzlespark", "mage", 25, 8, 1),
                    "moonwhisper": _comp(1646, "Moonwhisper", "druid", 16, 8, 0),
                    "mordecai": _comp(1645, "Mordecai", "warlock", 22, 8, 0),
                },
            }
            env = {
                "HEARTHCORE_COOP_GUILD_NIGHTLY": "1",
                "HEARTHCORE_COOP_ENABLED": "1",
                "HEARTHCORE_COOP_MODE": "enabled",
                "HEARTHCORE_COOP_DUNGEONS": "deadmines_n",
                "HEARTHCORE_COOP_MAX_ONLINE_POPULATION": "80",
            }
            published_sql: list[str] = []

            def _fake_sql_exec(sql: str):
                published_sql.append(sql)
                up = sql.upper()
                if "INFORMATION_SCHEMA.COLUMNS" in up:
                    return [["5"]]
                if "SELECT O.CORRELATION_KEY" in up:
                    conn = sqlite3.connect(db)
                    row = conn.execute("SELECT correlation_key, revision FROM opportunities WHERE id=1").fetchone()
                    conn.close()
                    ck = (row[0] if row and row[0] else f"opp:1:r{row[1] if row else 2}")
                    return [[ck, "5"]]
                return []

            with mock.patch.dict(os.environ, env, clear=True):
                res = maybe_run_guild_nightly_volunteer(
                    world_ctx=world_ctx,
                    db_path=db,
                    runtime_dir=Path(td),
                    now_ts=t1,
                    vitals=GOOD_VITALS,
                    sql_query=_mysql_none,
                    # NO shadow_fn override — uses the REAL run_shadow_match_snapshot!
                )
                self.assertTrue(res["created"], res)
                self.assertEqual(res["state"], "confirmed")
                self.assertEqual(res["confirmed"], 5)

                sync_res = sync_coop_native_lfg_bridge(
                    db_path=db,
                    sql_exec=_fake_sql_exec,
                    now_ts=t1,
                )
                self.assertTrue(sync_res.get("ok"), sync_res)
                self.assertGreaterEqual(int(sync_res.get("published") or 0), 1, sync_res)

            joined_sql = "\n".join(published_sql)
            self.assertIn("companion_opportunities", joined_sql)
            self.assertIn("INSERT INTO companion_opportunities", joined_sql)
            self.assertIn("INSERT INTO companion_opportunity_interests", joined_sql)

    def test_new_id_is_above_every_mysql_row(self) -> None:
        """Lab runs insert into MySQL directly; a reused id would never be published."""
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {
                "HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1",
                "HEARTHCORE_COOP_MODE": "enabled", "HEARTHCORE_COOP_DUNGEONS": "deadmines_n",
            }

            def _max_109(q: str):
                return [(109,)] if "MAX(id)" in q else [(0,)]

            def _max_fails(q: str):
                return [] if "MAX(id)" in q else [(0,)]

            kw = dict(
                world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS, shadow_fn=_fake_shadow(_valid_night_owls()),
            )
            with mock.patch.dict(os.environ, env, clear=True):
                r_fail = maybe_run_guild_nightly_volunteer(sql_query=_max_fails, **kw)
                self.assertTrue(r_fail["reason"].startswith("mysql_max_id_error:"), r_fail)
                self.assertEqual(self._count_opps(db), (0, 0))
                res = maybe_run_guild_nightly_volunteer(sql_query=_max_109, **kw)
            self.assertTrue(res["created"], res)
            self.assertEqual(res["opportunity_id"], 110)

    def test_failed_step_cancels_the_opportunity_and_frees_members(self) -> None:
        env = {
            "HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1",
            "HEARTHCORE_COOP_MODE": "enabled", "HEARTHCORE_COOP_DUNGEONS": "deadmines_n",
        }
        real_confirm = OpportunityCoordinator.confirm_member
        calls = {"n": 0}

        def _confirm_but_wrong_state(self, *a, **k):
            calls["n"] += 1
            res = real_confirm(self, *a, **k)
            # The 5th member is really confirmed (row state 'confirmed'), then the step reports a failure.
            return {"ok": False, "reason": "injected"} if calls["n"] == 5 else res

        broken = {
            "reserve": mock.patch("hearthcore.guild_nightly.admit_cooperative_opportunity",
                                  return_value={"ok": False, "reason": "injected"}),
            "confirm": mock.patch.object(OpportunityCoordinator, "confirm_member", _confirm_but_wrong_state),
        }
        for name, patcher in broken.items():
            with self.subTest(step=name), tempfile.TemporaryDirectory() as td:
                db = Path(td) / "brain.db"
                _seed_db(db)
                with mock.patch.dict(os.environ, env, clear=True), patcher:
                    res = maybe_run_guild_nightly_volunteer(
                        world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                        now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                        sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                    )
                self.assertFalse(res["created"], res)
                conn = sqlite3.connect(db)
                states = [r[0] for r in conn.execute("SELECT state FROM opportunities")]
                held = conn.execute(
                    "SELECT COUNT(*) FROM opportunity_interests WHERE state IN ('reserved','accepted','active')"
                ).fetchone()[0]
                conn.close()
                self.assertEqual(states, ["cancelled"])
                self.assertEqual(held, 0)

    def test_deadmines_band_matches_the_installed_dbc(self) -> None:
        """LFGDungeons.dbc row 6 is 15-25 (docs/dungeon-lab-fixture.md). A wider band matched three level-26 bots that
        the server then refused with level_out_of_lfg_band (opp #111 and #112, 2026-12-23)."""
        from hearthcore.dungeons import DUNGEON_BY_ID
        spec = DUNGEON_BY_ID["deadmines_n"]
        self.assertEqual((spec.min_level, spec.max_level), (15, 25))

    def test_member_far_below_the_dungeon_is_not_picked(self) -> None:
        env = {"HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1", "HEARTHCORE_COOP_MODE": "enabled",
               "HEARTHCORE_COOP_DUNGEONS": "deadmines_n"}
        for level, reason in ((15, "member_level_too_low"), (0, "member_level_too_low"), (16, None)):
            with self.subTest(level=level), tempfile.TemporaryDirectory() as td:
                db = Path(td) / "brain.db"
                _seed_db(db)
                party = _valid_night_owls()
                party[3]["level"] = level
                with mock.patch.dict(os.environ, env, clear=True):
                    res = maybe_run_guild_nightly_volunteer(
                        world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                        now_ts=_ts_ct(2026, 12, 22, 1, 0), vitals=GOOD_VITALS,
                        sql_query=_mysql_none, shadow_fn=_fake_shadow(party),
                    )
                if reason:
                    self.assertFalse(res["created"], res)
                    self.assertEqual(res["reason"], reason)
                    self.assertEqual(self._count_opps(db)[0], 0)
                else:
                    self.assertTrue(res["created"], res)

    def test_nightly_cap_and_failed_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {
                "HEARTHCORE_COOP_GUILD_NIGHTLY": "1",
                "HEARTHCORE_COOP_ENABLED": "1",
                "HEARTHCORE_COOP_MODE": "enabled",
                "HEARTHCORE_COOP_DUNGEONS": "deadmines_n",
            }
            t1 = _ts_ct(2026, 12, 22, 0, 15)
            with mock.patch.dict(os.environ, env, clear=True):
                res = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=t1, vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertTrue(res["created"], res)
                self.assertEqual(res["state"], "confirmed")

                # Mark run #1 as aborted -> member is on 30-min cooldown at t1 + 10 min
                conn = sqlite3.connect(db)
                conn.execute("UPDATE opportunities SET state='aborted' WHERE id=?", (res["opportunity_id"],))
                conn.execute("UPDATE opportunity_interests SET updated_at=? WHERE opportunity_id=?", (t1, res["opportunity_id"]))
                conn.commit()
                conn.close()

                r_cd = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=t1 + 600, vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertFalse(r_cd["created"])
                self.assertEqual(r_cd["reason"], "member_failed_cooldown")

                # After 30-min cooldown, run #2 succeeds; run #3 hits the night-owls limit of 2
                for run_idx in range(2, MAX_RUNS_BEFORE_WINDOW_STOPS["night-owls"] + 1):
                    t_next = t1 + run_idx * 2400
                    r_ok = maybe_run_guild_nightly_volunteer(
                        world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                        now_ts=t_next, vitals=GOOD_VITALS,
                        sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                    )
                    self.assertTrue(r_ok["created"], r_ok)
                    conn = sqlite3.connect(db)
                    conn.execute("UPDATE opportunities SET state='completed' WHERE id=?", (r_ok["opportunity_id"],))
                    conn.commit()
                    conn.close()

                r_cap = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=t1 + 3 * 2400, vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertFalse(r_cap["created"])
                self.assertEqual(r_cap["reason"], "window_cap_reached")

    def test_early_birds_window_backup_blackout_shift_time_multi_dungeon_and_shared_cap(self) -> None:
        """#367 Step 5B: 05:00-09:00 CT early-birds, 04:00-04:05 backup blackout, <60m shift refusal,
        first-fit dungeon selection when >1 dungeon enabled, and max-3 cap shared across both windows."""
        early_personas = [
            ("per_ironbulwark", "ironbulwark", "early-birds", 1, 1631),
            ("per_aelindra", "aelindra", "early-birds", 1, 1632),
            ("per_korrath", "korrath", "early-birds", 1, 1647),
            ("per_pipwick", "pipwick", "early-birds", 1, 1654),
            ("per_alaric", "alaric", "early-birds", 1, 1655),
        ]

        def _early_birds(alaric_level: int = 22, avail_min: int = 180) -> list[dict]:
            members = [
                _make_member("per_ironbulwark", 1631, "ironbulwark", "Ironbulwark", "tank", level=18),
                _make_member("per_aelindra", 1632, "aelindra", "Aelindra", "healer", level=18),
                _make_member("per_korrath", 1647, "korrath", "Korrath", "damage", level=24),
                _make_member("per_pipwick", 1654, "pipwick", "Pipwick", "damage", level=19),
                _make_member("per_alaric", 1655, "alaric", "Alaric", "damage", level=alaric_level),
            ]
            for m in members:
                m["available_minutes"] = avail_min
            return members

        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db, extra_personas=early_personas)
            env = {
                "HEARTHCORE_COOP_GUILD_NIGHTLY": "1",
                "HEARTHCORE_COOP_ENABLED": "1",
                "HEARTHCORE_COOP_MODE": "enabled",
                "HEARTHCORE_COOP_DUNGEONS": "deadmines_n,stockade_n",
            }
            with mock.patch.dict(os.environ, env, clear=True):
                # 1. Backup blackout: 04:00-04:05 CT always refused with backup_window
                r_bak = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 29, 4, 2), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertFalse(r_bak["created"])
                self.assertEqual(r_bak["reason"], "backup_window")

                # 2. < 60 min of shift remaining: 04:06 CT (54 min before 05:00 shift end)
                r_shift_end = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 29, 4, 6), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertFalse(r_shift_end["created"])
                self.assertEqual(r_shift_end["reason"], "insufficient_shift_time")

                # 3. Per-member < 60 min shift remaining refused inside early-birds window
                r_mem_shift = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 29, 6, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_early_birds(avail_min=55)),
                )
                self.assertFalse(r_mem_shift["created"])
                self.assertEqual(r_mem_shift["reason"], "member_shift_time_low")

                # 4. 09:00 CT is outside early-birds [05:00, 09:00) window
                r_0900 = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 29, 9, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_fake_shadow(_early_birds()),
                )
                self.assertFalse(r_0900["created"])
                self.assertEqual(r_0900["reason"], "outside_nightly_window")

                # 5. Multi-dungeon selection: night-owls (Lv27-30) don't fit deadmines_n (15-25),
                #    so when deadmines_n,stockade_n are both enabled, it skips deadmines_n and picks stockade_n!
                high_owls = [
                    _make_member("per_boogalooper", 1630, "boogalooper", "Boogalooper", "tank", level=30),
                    _make_member("per_vaelen", 1653, "vaelen", "Vaelen", "healer", level=25),
                    _make_member("per_fizzlespark", 1644, "fizzlespark", "Fizzlespark", "damage", level=29),
                    _make_member("per_moonwhisper", 1646, "moonwhisper", "Moonwhisper", "damage", level=27),
                    _make_member("per_mordecai", 1645, "mordecai", "Mordecai", "damage", level=27),
                ]

                def _multi_shadow(dm_members: list[dict], stk_members: list[dict]):
                    def _fn(*args, **kwargs):
                        return {
                            "headroom": {"admit_ok": True},
                            "shadow_dungeons": [
                                {"dungeon_id": "stockade_n", "pilot_enabled_live": True,
                                 "stages": {"available": {"members": list(stk_members)}}},
                                {"dungeon_id": "deadmines_n", "pilot_enabled_live": True,
                                 "stages": {"available": {"members": list(dm_members)}}},
                            ],
                        }
                    return _fn

                # Run #1 (00:30 CT, night-owls): skips deadmines_n (level > 25), picks stockade_n
                r1 = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 29, 0, 30), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_multi_shadow(high_owls, high_owls),
                )
                self.assertTrue(r1["created"], r1)
                self.assertEqual(r1["window"], "night-owls")
                self.assertEqual(r1["dungeon_id"], "stockade_n")
                conn = sqlite3.connect(db)
                conn.execute("UPDATE opportunities SET state='completed' WHERE id=?", (r1["opportunity_id"],))
                conn.commit()
                conn.close()

                # Run #2 (02:00 CT, night-owls): 2nd run of the day
                r2 = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 29, 2, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_multi_shadow(high_owls, high_owls),
                )
                self.assertTrue(r2["created"], r2)
                conn = sqlite3.connect(db)
                conn.execute("UPDATE opportunities SET state='completed' WHERE id=?", (r2["opportunity_id"],))
                conn.commit()
                conn.close()

                # Run #3 (05:30 CT, early-birds): picks deadmines_n FIRST (configured order deadmines_n,stockade_n)
                r3 = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 29, 5, 30), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_multi_shadow(_early_birds(), _early_birds()),
                )
                self.assertTrue(r3["created"], r3)
                self.assertEqual(r3["window"], "early-birds")
                self.assertEqual(r3["dungeon_id"], "deadmines_n")
                conn = sqlite3.connect(db)
                conn.execute("UPDATE opportunities SET state='completed' WHERE id=?", (r3["opportunity_id"],))
                conn.commit()
                conn.close()

                # Run #4 (07:00 CT, early-birds): blocked because max 3 counts BOTH windows together!
                r4 = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 29, 7, 0), vitals=GOOD_VITALS,
                    sql_query=_mysql_none, shadow_fn=_multi_shadow(_early_birds(), _early_birds()),
                )
                self.assertFalse(r4["created"])
                self.assertEqual(r4["reason"], "nightly_cap_reached")


if __name__ == "__main__":
    unittest.main()
