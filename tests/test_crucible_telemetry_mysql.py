"""Run the SQL that the worldserver telemetry builds against a real MySQL 8.4 (same guard as test_mysql_integration).

The statements are produced by the real header (CompanionTelemetryLogic.h) compiled with g++, so this proves the
INSERT and the counter upsert are valid MySQL and that the Python reader accepts what they store.
Run with ops/test-mysql.sh. Skipped unless HEARTHCORE_TEST_DB=1, a host, and a database name ending in _test.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.bridge import run_sql
from hearthcore.crucible.telemetry import counters_to_dict, fetch_telemetry, validate_stream

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"
MIGRATION = ROOT / "ops" / "sql" / "migrations" / "004_crucible_telemetry.sql"


def _safe() -> bool:
    return (os.getenv("HEARTHCORE_TEST_DB") == "1" and bool(os.getenv("HEARTHCORE_DB_HOST", "").strip())
            and os.getenv("HEARTHCORE_DB_NAME", "").strip().endswith("_test"))


PRINTER = r'''
#include "CompanionTelemetryLogic.h"
#include <cstdio>
using namespace CompanionTelemetryLogic;
int main() {
    Config c; c.enabled = true; c.ringCapacity = 64; c.dedupWindowMs = 0; c.perGuidTypePerMin = 1000; Buffer b(c);
    auto push = [&](EventType t, uint32_t g, int64_t a, int64_t bb, const char* d, uint64_t ts) {
        Event e; e.type = t; e.guid = g; e.a = a; e.b = bb; e.detail = d; e.groupId = 9; e.instanceId = 901; e.mapId = 36;
        b.Push(e, ts); };
    Event s; s.type = EventType::RunStart; s.a = 1; s.b = static_cast<int64_t>(ImplementedMask()); b.Push(s, 1000);
    push(EventType::PartyWipe, 11, 5, 0, "all_members_dead", 2000);
    push(EventType::ScenarioMark, 0, 0, 0, "x'); DROP TABLE companion_telemetry_events;--", 2500);
    Event en; en.type = EventType::RunEnd; b.Push(en, 3000);
    auto rows = b.Drain();
    std::printf("%s\n", BuildEventInsert(rows, "mysql-proof", 7).c_str());
    CounterSet cs; cs.Add(11, "nav_yards", 40); cs.Add(0, "_emitted", 4);
    std::printf("%s\n", BuildCounterUpsert(cs.DrainDeltas(), "mysql-proof", 7).c_str());
    cs.Add(11, "nav_yards", 2);
    std::printf("%s\n", BuildCounterUpsert(cs.DrainDeltas(), "mysql-proof", 7).c_str());
    return 0;
}
'''


@unittest.skipUnless(_safe(), "Requires HEARTHCORE_TEST_DB=1, HEARTHCORE_DB_HOST, and *_test DB name")
@unittest.skipUnless(shutil.which("g++"), "g++ not available")
class TelemetryMySQLTests(unittest.TestCase):
    def setUp(self):
        run_sql(MIGRATION.read_text(encoding="utf-8"))
        run_sql("DELETE FROM companion_telemetry_events WHERE scenario_id = 'mysql-proof';\n"
                "DELETE FROM companion_telemetry_counters WHERE scenario_id = 'mysql-proof';")

    def _statements(self) -> list[str]:
        with tempfile.TemporaryDirectory() as t:
            src, exe = Path(t) / "p.cpp", Path(t) / "p"
            src.write_text(PRINTER)
            subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(exe)], check=True)
            out = subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout
        return [ln for ln in out.splitlines() if ln.strip()]

    def test_migration_is_idempotent(self):
        run_sql(MIGRATION.read_text(encoding="utf-8"))
        rows = run_sql("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
                       "AND table_name IN ('companion_telemetry_events','companion_telemetry_counters');", expected_cols=1)
        self.assertEqual(int(rows[0][0]), 2)

    def test_migration_upgrades_a_table_created_without_xyz(self):
        # The first 004 created the table without x, y, z; CREATE TABLE IF NOT EXISTS alone would leave it so and the
        # native INSERT (which names x, y, z) would fail on every batch. The guarded ADD COLUMN must upgrade it.
        text = MIGRATION.read_text(encoding="utf-8")
        create = text[text.index("CREATE TABLE IF NOT EXISTS `companion_telemetry_events`"):]
        create = create[:create.index(";") + 1]
        old = "\n".join(ln for ln in create.splitlines() if not ln.strip().startswith(("`x`", "`y`", "`z`")))
        self.assertNotIn("`x` float", old)
        run_sql("DROP TABLE IF EXISTS companion_telemetry_events;")
        run_sql(old)
        cols = "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = DATABASE() " \
               "AND table_name = 'companion_telemetry_events' AND column_name IN ('x','y','z');"
        self.assertEqual(int(run_sql(cols, expected_cols=1)[0][0]), 0)
        run_sql(text)
        self.assertEqual(int(run_sql(cols, expected_cols=1)[0][0]), 3)
        run_sql(text)   # and again: idempotent
        self.assertEqual(int(run_sql(cols, expected_cols=1)[0][0]), 3)

    def test_builder_sql_runs_accumulates_and_is_read_back_clean(self):
        ins, up1, up2 = self._statements()
        run_sql(ins)
        run_sql(up1)
        run_sql(up2)
        rows = run_sql("SELECT event_type, detail FROM companion_telemetry_events WHERE scenario_id = 'mysql-proof' ORDER BY seq;")
        self.assertEqual([r[0] for r in rows], ["run_start", "party_wipe", "scenario_mark", "run_end"])
        # The hostile mark text was sanitised and did not execute: the table still exists and the text lost its quote.
        self.assertNotIn("'", rows[2][1])
        self.assertEqual(int(run_sql("SELECT value FROM companion_telemetry_counters WHERE scenario_id = 'mysql-proof' "
                                     "AND guid = 11 AND counter_key = 'nav_yards';", expected_cols=1)[0][0]), 42)
        cap = fetch_telemetry("mysql-proof", 7, lambda q: run_sql(q))
        self.assertEqual(len(cap["rows"]), 4)
        rep = validate_stream(cap["rows"], counters_to_dict(cap["counters"]), scenario_id="mysql-proof", attempt_id=7)
        self.assertEqual(rep.problems, [])
        self.assertIn("party_wipe", rep.supported)


if __name__ == "__main__":
    unittest.main()
