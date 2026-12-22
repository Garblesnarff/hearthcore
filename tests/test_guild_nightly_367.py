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
    MAX_RUNS_PER_NIGHT,
    maybe_run_guild_nightly_volunteer,
)
from hearthcore.opportunities import OpportunityCoordinator

CT = ZoneInfo("America/Chicago")


def _ts_ct(year: int, month: int, day: int, hour: int, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=CT).timestamp())


def _seed_db(db_path: Path, extra_personas: list[tuple[str, str, str, int]] | None = None) -> OpportunityCoordinator:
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
    rows = [
        ("per_boogalooper", "boogalooper", "night-owls", 1),
        ("per_vaelen", "vaelen", "night-owls", 1),
        ("per_fizzlespark", "fizzlespark", "night-owls", 1),
        ("per_moonwhisper", "moonwhisper", "night-owls", 1),
        ("per_mordecai", "mordecai", "night-owls", 1),
    ]
    if extra_personas:
        rows.extend(extra_personas)
    for pid, slug, og, enr in rows:
        conn.execute(
            "INSERT OR REPLACE INTO personas (persona_id, slug, owner_group, enrolled_coop) VALUES (?, ?, ?, ?)",
            (pid, slug, og, enr),
        )
    conn.commit()
    conn.close()
    return coord


def _make_member(pid: str, guid: int, slug: str, name: str, role: str) -> dict:
    return {
        "persona_id": pid,
        "character_guid": guid,
        "slug": slug,
        "name": name,
        "role": role,
        "primary_role": role,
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
                    world_ctx={"humans_online": 0},
                    db_path=db,
                    runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0),
                    shadow_fn=_fake_shadow(_valid_night_owls()),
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
                    world_ctx={"humans_online": 0},
                    db_path=db,
                    runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0),
                    shadow_fn=_fake_shadow(_valid_night_owls()),
                )
            self.assertFalse(res["created"])
            self.assertEqual(res["reason"], "coop_disabled")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_refuses_outside_window_and_near_0500_cutoff(self) -> None:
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
                    now_ts=_ts_ct(2026, 12, 21, 23, 30), shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                r_after = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 5, 5), shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                # 04:30 CT -> only 30 min before 05:00 < 45 min estimated for Deadmines
                r_short = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 4, 30), shadow_fn=_fake_shadow(_valid_night_owls()),
                )
            self.assertEqual(r_late["reason"], "outside_nightly_window")
            self.assertEqual(r_after["reason"], "outside_nightly_window")
            self.assertEqual(r_short["reason"], "insufficient_time_before_0500")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_refuses_when_humans_online_or_unknown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {"HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1", "HEARTHCORE_COOP_MODE": "enabled"}
            with mock.patch.dict(os.environ, env, clear=True):
                r1 = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 1}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                r2 = maybe_run_guild_nightly_volunteer(
                    world_ctx={}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), shadow_fn=_fake_shadow(_valid_night_owls()),
                )
            self.assertEqual(r1["reason"], "humans_online")
            self.assertEqual(r2["reason"], "unknown_humans_online")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_refuses_when_active_opportunity_exists_local_or_mysql(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            coord = _seed_db(db)
            env = {"HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1", "HEARTHCORE_COOP_MODE": "enabled"}
            with mock.patch.dict(os.environ, env, clear=True):
                # MySQL active lab run blocks even when brain.db has 0 rows
                r_mysql = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0),
                    sql_query=lambda q: [(1,)],
                    shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertEqual(r_mysql["reason"], "active_opportunity_exists")
                # Local active opportunity also blocks
                coord.create_opportunity(dungeon_id="deadmines_n", creator_guid=1670, now_ts=_ts_ct(2026, 12, 22, 0, 30), is_shadow=False)
                r_local = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0),
                    shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertEqual(r_local["reason"], "active_opportunity_exists")

    def test_hard_refuses_core_logan_even_if_enrolled_coop_1_and_lab_bots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(
                db,
                extra_personas=[
                    ("per_bramblepaw", "bramblepaw", "core-logan", 1),
                    ("per_proofwarden", "proofwarden", "dungeon-lab", 1),
                ],
            )
            env = {"HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1", "HEARTHCORE_COOP_MODE": "enabled"}
            # Replace guild tank with core-logan tank (enrolled_coop=1) -> must be refused!
            party_with_logan = [
                _make_member("per_bramblepaw", 1637, "bramblepaw", "Bramblepaw", "tank"),
                *_valid_night_owls()[1:],
            ]
            # Replace guild tank with lab bot (1670) -> must be refused!
            party_with_lab = [
                _make_member("per_proofwarden", 1670, "proofwarden", "Proofwarden", "tank"),
                *_valid_night_owls()[1:],
            ]
            with mock.patch.dict(os.environ, env, clear=True):
                r_logan = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), shadow_fn=_fake_shadow(party_with_logan),
                )
                r_lab = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=_ts_ct(2026, 12, 22, 1, 0), shadow_fn=_fake_shadow(party_with_lab),
                )
            self.assertFalse(r_logan["created"])
            self.assertEqual(r_logan["reason"], "core_owner_group_refused")
            self.assertFalse(r_lab["created"])
            self.assertEqual(r_lab["reason"], "lab_bot_refused")
            self.assertEqual(self._count_opps(db), (0, 0))

    def test_happy_path_nightly_cap_and_failed_cooldown(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            _seed_db(db)
            env = {"HEARTHCORE_COOP_GUILD_NIGHTLY": "1", "HEARTHCORE_COOP_ENABLED": "1", "HEARTHCORE_COOP_MODE": "enabled"}
            t1 = _ts_ct(2026, 12, 22, 1, 0)
            with mock.patch.dict(os.environ, env, clear=True):
                res = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=t1, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertTrue(res["created"], res)
                self.assertEqual(res["expressed"], 5)
                self.assertEqual(self._count_opps(db), (1, 5))

                # Mark run #1 as aborted -> member is on 30-min cooldown at t1 + 10 min
                conn = sqlite3.connect(db)
                conn.execute("UPDATE opportunities SET state='aborted' WHERE id=?", (res["opportunity_id"],))
                conn.execute("UPDATE opportunity_interests SET updated_at=? WHERE opportunity_id=?", (t1, res["opportunity_id"]))
                conn.commit()
                conn.close()

                r_cd = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=t1 + 600, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertFalse(r_cd["created"])
                self.assertEqual(r_cd["reason"], "member_failed_cooldown")

                # After 30-min cooldown, runs #2 and #3 succeed; run #4 hits MAX_RUNS_PER_NIGHT=3
                for run_idx in range(2, MAX_RUNS_PER_NIGHT + 1):
                    t_next = t1 + run_idx * 2400
                    r_ok = maybe_run_guild_nightly_volunteer(
                        world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                        now_ts=t_next, shadow_fn=_fake_shadow(_valid_night_owls()),
                    )
                    self.assertTrue(r_ok["created"], r_ok)
                    conn = sqlite3.connect(db)
                    conn.execute("UPDATE opportunities SET state='completed' WHERE id=?", (r_ok["opportunity_id"],))
                    conn.commit()
                    conn.close()

                r_cap = maybe_run_guild_nightly_volunteer(
                    world_ctx={"humans_online": 0}, db_path=db, runtime_dir=Path(td),
                    now_ts=t1 + 4 * 2400, shadow_fn=_fake_shadow(_valid_night_owls()),
                )
                self.assertFalse(r_cap["created"])
                self.assertEqual(r_cap["reason"], "nightly_cap_reached")


if __name__ == "__main__":
    unittest.main()
