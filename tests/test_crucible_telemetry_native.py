"""Native telemetry logic (header-only C++17) compiled with -Wall -Wextra -Werror and run, plus Python parity checks.

This proves the bounded-buffer, dedup, rate-limit, transition and SQL-builder logic. It does NOT prove that the
worldserver emits these events; that needs a staging run (docs/crucible/NATIVE_EXPERIMENT_GUIDE.md).
"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.crucible.telemetry import (COUNTER_CAPS, EVENT_TYPES, IMPLEMENTED_COUNTER_CAPS, decode_mask)

ROOT = Path(__file__).resolve().parents[1]
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"
HEADER = BOT / "CompanionTelemetryLogic.h"

HARNESS = r'''
#include "CompanionTelemetryLogic.h"
#include <cstdio>
#include <cstdlib>
#include <thread>
#include <vector>
using namespace CompanionTelemetryLogic;
static int fails = 0;
#define CHECK(c) do { if (!(c)) { std::printf("FAIL line %d: %s\n", __LINE__, #c); ++fails; } } while (0)

static Event ev(EventType t, uint32_t guid, int64_t a = 0, const char* d = "") {
    Event e; e.type = t; e.guid = guid; e.a = a; e.detail = d; return e;
}

int main() {
    // Disabled by default: nothing is accepted.
    { Buffer b; CHECK(b.Push(ev(EventType::BotLogin, 1), 1000) == PushResult::Inactive); CHECK(b.Pending() == 0); }

    Config c; c.enabled = true; c.ringCapacity = 4; c.maxRowsPerRun = 100; c.dedupWindowMs = 1000; c.perGuidTypePerMin = 3;

    // Dedup collapses identical events inside the window, not outside it, not for different payloads.
    { Buffer b(c);
      CHECK(b.Push(ev(EventType::StuckDetected, 7, 1, "idle"), 1000) == PushResult::Accepted);
      CHECK(b.Push(ev(EventType::StuckDetected, 7, 1, "idle"), 1500) == PushResult::Deduped);
      CHECK(b.Push(ev(EventType::StuckDetected, 7, 1, "combat"), 1500) == PushResult::Accepted);
      CHECK(b.Push(ev(EventType::StuckDetected, 7, 1, "idle"), 2500) == PushResult::Accepted);
      CHECK(b.GetStats().deduped == 1); }

    // Per (guid, type) rate cap, per minute window; a different guid is independent.
    { Config d = c; d.dedupWindowMs = 0; d.ringCapacity = 64; Buffer b(d);
      for (int i = 0; i < 3; ++i) CHECK(b.Push(ev(EventType::NavFailure, 9, i), 100 + i) == PushResult::Accepted);
      CHECK(b.Push(ev(EventType::NavFailure, 9, 99), 200) == PushResult::RateLimited);
      CHECK(b.Push(ev(EventType::NavFailure, 10, 99), 200) == PushResult::Accepted);
      CHECK(b.Push(ev(EventType::NavFailure, 9, 100), 61000) == PushResult::Accepted);   // new window
      CHECK(b.GetStats().rateLimited == 1); }

    // Milestones are exempt from dedup and rate limits.
    { Config d = c; d.ringCapacity = 64; Buffer b(d);
      for (int i = 0; i < 10; ++i) CHECK(b.Push(ev(EventType::PartyWipe, 5, 5, "all_members_dead"), 100) == PushResult::Accepted);
      CHECK(b.GetStats().deduped == 0 && b.GetStats().rateLimited == 0); }

    // Ring full: newest dropped and counted; RunEnd still fits in the reserve.
    { Config d = c; d.dedupWindowMs = 0; d.perGuidTypePerMin = 1000; Buffer b(d);
      for (int i = 0; i < 4; ++i) CHECK(b.Push(ev(EventType::BotLogin, 100 + i), 10) == PushResult::Accepted);
      CHECK(b.Push(ev(EventType::BotLogin, 200), 10) == PushResult::DroppedRing);
      CHECK(b.GetStats().droppedRing == 1);
      CHECK(b.Push(ev(EventType::RunEnd, 0), 10) == PushResult::Accepted); }

    // Row cap per run, with a reserve so RunEnd always lands.
    { Config d = c; d.ringCapacity = 1000; d.maxRowsPerRun = 5; d.dedupWindowMs = 0; d.perGuidTypePerMin = 1000; Buffer b(d);
      for (int i = 0; i < 5; ++i) CHECK(b.Push(ev(EventType::BotLogin, 300 + i), 10) == PushResult::Accepted);
      CHECK(b.Push(ev(EventType::BotLogin, 400), 10) == PushResult::DroppedRowCap);
      CHECK(b.Push(ev(EventType::RunEnd, 0), 10) == PushResult::Accepted);
      CHECK(b.GetStats().droppedRowCap == 1); }

    // Seq is monotonic from 1, Drain is FIFO and bounded, ShouldFlush honours batch size and interval.
    { Config d = c; d.ringCapacity = 64; d.maxRowsPerFlush = 3; d.flushIntervalSec = 10; d.dedupWindowMs = 0; d.perGuidTypePerMin = 1000; Buffer b(d);
      CHECK(!b.ShouldFlush(5000, 0));
      for (int i = 0; i < 5; ++i) b.Push(ev(EventType::BotLogin, 1 + i), 10 + i);
      CHECK(b.ShouldFlush(11, 10));              // batch full
      auto rows = b.Drain();
      CHECK(rows.size() == 3 && rows[0].seq == 1 && rows[2].seq == 3);
      CHECK(b.Pending() == 2);
      CHECK(!b.ShouldFlush(5000, 4000));          // under the interval
      CHECK(b.ShouldFlush(20000, 4000)); }

    // Details are sanitised: no quote, brace, semicolon, percent or backslash survives; length is capped.
    { Config d = c; d.ringCapacity = 64; Buffer b(d);
      b.Push(ev(EventType::ScenarioMark, 0, 0, "x'); DROP TABLE t;--{0}%s\\"), 1);
      auto r = b.Drain();
      CHECK(r.size() == 1);
      for (char ch : r[0].detail) CHECK(ch != '\'' && ch != ';' && ch != '{' && ch != '}' && ch != '%' && ch != '\\');
      std::string longd(500, 'a'); b.Push(ev(EventType::ScenarioMark, 0, 0, longd.c_str()), 2);
      CHECK(b.Drain()[0].detail.size() == MAX_DETAIL_LEN); }

    // Counters: additive deltas, key cap, no repeat of an already flushed delta.
    { CounterSet cs; cs.SetMaxKeys(3);
      cs.Add(1, SpellKey(133, "attempt")); cs.Add(1, SpellKey(133, "attempt")); cs.Add(1, SpellKey(133, "ok"));
      auto d1 = cs.DrainDeltas(); CHECK(d1.size() == 2);
      CHECK(cs.DrainDeltas().empty());
      cs.Add(1, SpellKey(133, "attempt"));
      auto d2 = cs.DrainDeltas(); CHECK(d2.size() == 1 && d2[0].delta == 1);
      CHECK(cs.Get(1, SpellKey(133, "attempt")) == 3);
      cs.Add(2, "a"); cs.Add(2, "b"); CHECK(cs.Overflow() == 1); CHECK(cs.Size() == 3); }

    // Snapshot transitions.
    { Snapshot a; a.online = true; Snapshot b = a;
      CHECK(DiffSnapshots(1, nullptr, a).empty());                 // baseline only
      CHECK(DiffSnapshots(1, &a, b).empty());                      // nothing changed
      b.inCombat = true; auto t = DiffSnapshots(1, &a, b);
      CHECK(t.size() == 1 && t[0].type == EventType::CombatEngaged);
      Snapshot c2 = b; c2.inCombat = false; t = DiffSnapshots(1, &b, c2);
      CHECK(t.size() == 1 && t[0].type == EventType::CombatEnded);
      Snapshot g = a; g.groupId = 44; g.groupSize = 5; t = DiffSnapshots(1, &a, g);
      CHECK(t.size() == 1 && t[0].type == EventType::PartyFormed && t[0].groupId == 44);
      Snapshot in = g; in.dungeonMap = true; in.mapId = 36; in.instanceId = 901; t = DiffSnapshots(1, &g, in);
      CHECK(t.size() == 1 && t[0].type == EventType::DungeonEntered && t[0].b == 901);
      Snapshot other = in; other.instanceId = 902; t = DiffSnapshots(1, &in, other);   // same map, new copy
      CHECK(t.size() == 2);
      Snapshot out = in; out.dungeonMap = false; out.mapId = 0; out.instanceId = 0; t = DiffSnapshots(1, &in, out);
      CHECK(t.size() == 1 && t[0].type == EventType::DungeonExited && t[0].a == 36 && t[0].b == 901);
      Snapshot eq = a; eq.equipHash = 99; t = DiffSnapshots(1, &a, eq);
      CHECK(t.size() == 1 && t[0].type == EventType::ItemEquipped); }

    // Edge tracker: first sight and changes only.
    { EdgeTracker e; CHECK(e.Changed(1, false)); CHECK(!e.Changed(1, false)); CHECK(e.Changed(1, true));
      bool v = false; CHECK(e.Peek(1, v) && v); CHECK(!e.Peek(2, v)); }

    // Wipe detector (issue #44): an actual wipe is every member dead in an instance, once.
    { WipeDetector w;
      CHECK(!w.NoteDeath(5, 901, 2, true));        // others alive
      CHECK(!w.NoteDeath(5, 0, 0, false));         // two dead companions in town are not a wipe
      CHECK(!w.NoteDeath(0, 901, 0, true));        // no group
      CHECK(w.NoteDeath(5, 901, 0, true));         // real wipe
      CHECK(!w.NoteDeath(5, 901, 0, true));        // repeated death event: not counted again
      CHECK(w.NoteDeath(5, 902, 0, true));         // a different copy of the same map is a different wipe
      w.NoteRecovered(5, 901);
      CHECK(w.NoteDeath(5, 901, 0, true)); }       // after recovery a new wipe counts

    // SQL builders.
    { Event e1 = ev(EventType::BossKilled, 3, 7001, "b"); e1.seq = 1; e1.tsMs = 5; e1.groupId = 2; e1.instanceId = 9; e1.mapId = 36;
      std::string sql = BuildEventInsert({e1}, "tank-pull-healer-ready", 4);
      CHECK(sql.find("INSERT INTO `companion_telemetry_events`") == 0);
      CHECK(sql.find("'boss_killed'") != std::string::npos);
      CHECK(sql.find("('tank-pull-healer-ready',4,1,5,'boss_killed',3,2,9,36,7001,0,'b',NULL,NULL,NULL)") != std::string::npos);
      CHECK(sql.find("`detail`,`x`,`y`,`z`) VALUES") != std::string::npos);
      Event e2 = e1; e2.hasPos = true; e2.x = -100.25f; e2.y = 12.5f; e2.z = 3.0f;
      CHECK(BuildEventInsert({e2}, "s1", 1).find("'b',-100.25,12.50,3.00)") != std::string::npos);
      Event e3 = e1; e3.hasPos = true; e3.x = 0.0f / 0.0f; e3.y = 1.0f; e3.z = 2.0f;   // NaN never reaches SQL
      CHECK(BuildEventInsert({e3}, "s1", 1).find("'b',NULL,NULL,NULL)") != std::string::npos);   // all three or none
      Event e4 = e1; e4.hasPos = true; e4.x = 1.0f; e4.y = 2.0e8f; e4.z = 3.0f;
      CHECK(BuildEventInsert({e4}, "s1", 1).find("'b',NULL,NULL,NULL)") != std::string::npos);
      CHECK(FormatPos(-12345.64f, 1.0f, -0.05f) == "-12345.6,1.0,-0.1" || FormatPos(-12345.64f, 1.0f, -0.05f) == "-12345.6,1.0,-0.0");
      CHECK(PartyKeyInput({40, 5, 12, 5}) == "5,12,40");   // sorted as integers, unique, decimal
      CHECK(PartyKeyInput({}).empty());
      CHECK(std::string(Name(EventType::DoorNear)) == "door_near");
      CHECK(std::string(Name(EventType::LegPath)) == "leg_path");
      CHECK(static_cast<unsigned>(EventType::Count) <= 32); }
    { Snapshot a; a.groupId = 7; a.groupSize = 2; a.partySig = "aaaa";
      Snapshot b = a; b.groupSize = 3; b.partySig = "bbbb";
      auto evs = DiffSnapshots(1, &a, b);
      CHECK(evs.size() == 1 && evs[0].type == EventType::PartyFormed && evs[0].b == 1 && evs[0].detail == "bbbb");
      Snapshot c = b;
      CHECK(DiffSnapshots(1, &b, c).empty());
      Snapshot none; Snapshot joined = b;
      auto ev2 = DiffSnapshots(1, &none, joined);
      CHECK(ev2.size() == 1 && ev2[0].b == 0 && ev2[0].detail == "bbbb"); }
    { Event e1 = ev(EventType::BossKilled, 3, 7001, "b"); e1.seq = 1; e1.tsMs = 5; e1.groupId = 2; e1.instanceId = 9; e1.mapId = 36;
      CHECK(BuildEventInsert({}, "x", 1).empty());
      std::string evil = BuildEventInsert({e1}, "a'); DROP TABLE x;--", 1);
      CHECK(evil.find("DROP TABLE x;") == std::string::npos);
      std::vector<CounterSet::Row> rows{{5, "spell:133:ok", 2}};
      std::string up = BuildCounterUpsert(rows, "scn", 1);
      CHECK(up.find("ON DUPLICATE KEY UPDATE `companion_telemetry_counters`.`value` = `companion_telemetry_counters`.`value` + new_row.`value`") != std::string::npos);
      CHECK(BuildCounterUpsert({}, "scn", 1).empty()); }
    { CounterSet cs;                                // integrity counters: a zero is written, once
      cs.AddAlways(0, "_dropped_total", 0); cs.Add(0, "_plain_zero", 0); cs.AddAlways(0, "_emitted", 4);
      auto d1 = cs.DrainDeltas();
      CHECK(d1.size() == 2);
      bool zero = false, four = false;
      for (auto const& r : d1) { zero |= (r.key == "_dropped_total" && r.delta == 0); four |= (r.key == "_emitted" && r.delta == 4); }
      CHECK(zero && four);
      CHECK(cs.DrainDeltas().empty());              // forced once, not every flush
      Config c; c.enabled = true; c.ringCapacity = 8; c.dedupWindowMs = 0; c.perGuidTypePerMin = 100; Buffer b(c);
      CHECK(b.LastSeq() == 0);
      b.Push(ev(EventType::BotDeath, 1, 0, ""), 10); b.Push(ev(EventType::BotDeath, 2, 0, ""), 20);
      CHECK(b.LastSeq() == 2); b.ResetRun(); CHECK(b.LastSeq() == 0); }

    CHECK(ValidScenarioId("tank-pull_1.a")); CHECK(!ValidScenarioId("ab")); CHECK(!ValidScenarioId("Bad Id")); CHECK(!ValidScenarioId("x'--"));
    CHECK(ValidMarkLabel("healer_drained")); CHECK(!ValidMarkLabel("a b")); CHECK(!ValidMarkLabel(""));

    // CombatAccumulator: lock-free totals, claimed slots, drain clears, overflow is counted not stored.
    { CombatAccumulator a;
      a.Add(11, CombatAccumulator::DamageDone, 100); a.Add(11, CombatAccumulator::DamageDone, 50);
      a.Add(11, CombatAccumulator::HealDone, 7); a.Add(12, CombatAccumulator::DamageTaken, 3);
      a.Add(0, CombatAccumulator::DamageDone, 999);                      // guid 0 is never stored
      auto rows = a.Drain(); uint64_t dd = 0, hd = 0, dt = 0; size_t n = 0;
      for (auto const& r : rows) { ++n; if (r.guid == 11 && r.field == CombatAccumulator::DamageDone) dd = r.value;
                                   if (r.guid == 11 && r.field == CombatAccumulator::HealDone) hd = r.value;
                                   if (r.guid == 12 && r.field == CombatAccumulator::DamageTaken) dt = r.value; }
      CHECK(dd == 150); CHECK(hd == 7); CHECK(dt == 3); CHECK(n == 3);
      CHECK(a.Drain().empty());                                          // drain cleared the totals
      a.Add(11, CombatAccumulator::DamageDone, 5); CHECK(a.Drain().size() == 1);   // slot is still claimed
      CombatAccumulator full;
      for (uint32_t g = 1; g <= CombatAccumulator::kSlots; ++g) full.Add(g, CombatAccumulator::SpellCasts, 1);
      CHECK(full.Dropped() == 0);
      full.Add(100000, CombatAccumulator::SpellCasts, 1); CHECK(full.Dropped() == 1);
      a.Reset(); CHECK(a.Drain().empty()); CHECK(a.Dropped() == 0);
      CHECK(std::string(CombatAccumulator::FieldKey(CombatAccumulator::HealReceived)) == "heal_received");
      CHECK(std::string(CombatAccumulator::FieldKey(99)).empty()); }
    // Concurrent adds from several threads lose nothing (the hooks fire on map threads).
    { CombatAccumulator a; std::vector<std::thread> ts;
      for (int t = 0; t < 4; ++t) ts.emplace_back([&a]() { for (int i = 0; i < 20000; ++i) a.Add(5 + (i % 3), CombatAccumulator::DamageDone, 2); });
      for (auto& t : ts) t.join();
      uint64_t sum = 0; for (auto const& r : a.Drain()) sum += r.value;
      CHECK(sum == 4ull * 20000ull * 2ull); CHECK(a.Dropped() == 0); }

    std::printf("MASK=%llu\n", static_cast<unsigned long long>(ImplementedMask()));
    std::printf("COUNT=%u\n", static_cast<unsigned>(EventType::Count));
    for (unsigned i = 0; i < static_cast<unsigned>(EventType::Count); ++i) std::printf("NAME=%s\n", Name(static_cast<EventType>(i)));
    return fails ? 1 : 0;
}
'''


class NativeTelemetryLogicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = None
        if not shutil.which("g++"):
            return
        cls.tmp = tempfile.TemporaryDirectory()
        src, exe = Path(cls.tmp.name) / "t.cpp", Path(cls.tmp.name) / "t"
        src.write_text(HARNESS)
        comp = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", "-pthread", f"-I{BOT}", str(src), "-o", str(exe)],
                              capture_output=True, text=True)
        cls.compile = comp
        if comp.returncode == 0:
            cls.proc = subprocess.run([str(exe)], capture_output=True, text=True)
            cls.out = cls.proc.stdout

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "tmp", None):
            cls.tmp.cleanup()

    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_header_compiles_clean_and_logic_checks_pass(self):
        self.assertEqual(self.compile.returncode, 0, self.compile.stderr)
        self.assertEqual(self.proc.returncode, 0, self.out)

    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_event_names_match_python_vocabulary(self):
        names = [ln[5:] for ln in self.out.splitlines() if ln.startswith("NAME=")]
        self.assertEqual(tuple(names), EVENT_TYPES)

    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_implemented_mask_matches_python_decoder(self):
        mask = int(re.search(r"MASK=(\d+)", self.out).group(1))
        caps = decode_mask(mask)
        self.assertEqual({c for c in caps if c.startswith("counter:")}, set(IMPLEMENTED_COUNTER_CAPS))
        self.assertIn("party_wipe", caps)
        self.assertIn("boss_engaged", caps)
        self.assertIn("scenario_mark", caps)
        # Event types with no hook yet must not be advertised.
        for missing in ("craft_failed", "lfg_admitted"):
            self.assertNotIn(missing, caps)
        self.assertTrue(set(COUNTER_CAPS) - caps)

    def test_default_off_and_no_per_tick_writes_documented_in_header(self):
        text = HEADER.read_text()
        self.assertIn("bool enabled = false;", text)
        self.assertNotIn("sConfigMgr", text)  # pure logic: no engine access


if __name__ == "__main__":
    unittest.main()
