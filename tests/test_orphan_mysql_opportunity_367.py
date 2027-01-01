"""#367: opp #117 ended in the brain DB but stayed ``assembling`` in MySQL, which blocks every later guild run."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hearthcore.native_lfg_bridge import sync_coop_native_lfg_bridge
from hearthcore.opportunities import OpportunityCoordinator

NOW = 1_767_170_000


class FakeMySql:
    def __init__(self, rows: dict[int, dict]) -> None:
        self.rows, self.updates = rows, []

    def __call__(self, sql: str):
        if "information_schema.columns" in sql:
            return [[5]]
        if sql.startswith("UPDATE"):
            self.updates.append(sql)
            for oid, r in self.rows.items():
                if f"WHERE id = {oid} AND" in sql:
                    r.update(state="aborted", reason="brain_ended_before_group")
            return []
        if sql.startswith("SELECT id,"):
            return [[i, r["state"], r.get("group", 0), 0, "", 18, "", 0, "", ""] for i, r in self.rows.items()
                    if r["state"] in ("assembling", "active")]
        return [[r["state"], r.get("reason", "")] for i, r in self.rows.items() if f"WHERE id = {i};" in sql]


class OrphanRows(unittest.TestCase):
    def _run(self, *, local_state="expired", ended_at=NOW - 600, shadow=0, mysql=None, enabled="1"):
        with tempfile.TemporaryDirectory() as td:
            db = Path(td) / "brain.db"
            OpportunityCoordinator(db)
            conn = sqlite3.connect(db)
            conn.execute(
                "INSERT INTO opportunities (id, kind, dungeon_id, dungeon_map_id, roles_json, state, created_at, "
                "recruit_until, ended_at, is_shadow) VALUES (117, 'dungeon', 'scarlet_monastery_graveyard_n', 189, "
                "'{}', ?, ?, ?, ?, ?)", (local_state, NOW - 3600, NOW - 3000, ended_at, shadow))
            conn.commit()
            conn.close()
            fake = FakeMySql(mysql or {117: {"state": "assembling"}})
            with mock.patch.dict(os.environ, {"HEARTHCORE_COOP_ENABLED": enabled, "HEARTHCORE_COOP_MODE": "enabled"}):
                res = sync_coop_native_lfg_bridge(db_path=db, sql_exec=fake, now_ts=NOW)
            return res, fake

    def test_ended_opportunity_is_cleared_in_mysql(self) -> None:
        res, fake = self._run()
        self.assertEqual((res["orphans_cancelled"], res["orphan_errors"]), (1, []))
        self.assertEqual(fake.rows[117]["state"], "aborted")

    def test_rows_that_must_stay(self) -> None:
        cases = {
            "a group is bound": dict(mysql={117: {"state": "assembling", "group": 9}}),
            "the run is active": dict(mysql={117: {"state": "active", "group": 9}}),
            "lab row, unknown to the brain": dict(mysql={900: {"state": "assembling"}}),
            "old local row with the same id": dict(ended_at=NOW - 3 * 86400),
            "shadow row with the same id": dict(shadow=1),
        }
        for name, kw in cases.items():
            with self.subTest(name):
                res, fake = self._run(**kw)
                self.assertEqual(res["orphans_cancelled"], 0)
                self.assertEqual(fake.updates, [])


if __name__ == "__main__":
    unittest.main()
