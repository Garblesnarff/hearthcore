"""Bounded, filtered capture (adversarial audit, concern 2: run-deadmines.sh used to `cp` whole server logs).

The log text below is SYNTHETIC. These tests prove the extraction rules and the identity block, not gameplay.
"""
import datetime as dt
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hearthcore.crucible import capture, deadmines_fixture as fx
from hearthcore.crucible.deadmines import analyze_capture

PARTS = [{"guid": g, "role": r, "name": fx.NAMES[g]} for g, r in fx.ROLES.items()]
SECRET = "2026-01-01 20:01:00 [Chat] Whisper from Someplayer: my password=hunter2 account=SOMEACCT ip=203.0.113.9"


def stamp(sec):
    return (fx.START + dt.timedelta(seconds=sec)).strftime("%Y-%m-%d %H:%M:%S")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.t = Path(self.tmp.name)
        # a finished synthetic run: its telemetry is the "exported" file; its logs become the SOURCE logs
        fx.write_capture(self.t / "run", seed=1)
        self.out = self.t / "out"
        self.out.mkdir()
        (self.out / "telemetry.jsonl").write_bytes((self.t / "run" / "telemetry.jsonl").read_bytes())
        self.src = self.t / "src"
        self.src.mkdir()
        self.pb, self.sv = self.src / "Playerbots.log", self.src / "Server.log"
        # OLD content that was in the files before this attempt, including a boss kill of an earlier attempt
        self.pb.write_text("2025-12-31 20:09:00 [CompanionCoop] Group 7 defeated final boss Edwin VanCleef (entry 639) on map 36 — starting loot grace\n"
                           + SECRET + "\n", encoding="utf-8")
        self.sv.write_text("2025-12-31 20:00:00 Update time diff: 9999\n", encoding="utf-8")
        self.begin = capture.begin(self.out, playerbots_log=self.pb, server_log=self.sv, now=fx.START)

    def append_run_logs(self, junk=True):
        run_pb = (self.t / "run" / "Playerbots.log").read_text(encoding="utf-8").splitlines()
        extra = [SECRET, f"{stamp(40)} [CompanionCoop] Otherbot accepted native LFG proposal 9 for opp #3 (lfgId=6)",
                 f"{stamp(41)} some line from another system containing token=abc123"] if junk else []
        with open(self.pb, "a", encoding="utf-8") as f:
            f.write("\n".join(extra + run_pb) + "\n")
        with open(self.sv, "a", encoding="utf-8") as f:
            f.write((self.t / "run" / "Server.log").read_text(encoding="utf-8"))
            f.write(f"{stamp(50)} Player Evil logged in from 203.0.113.9\n")

    def fin(self, **kw):
        args = dict(participants=PARTS, build_revision="synthetic-completed", config_hash=fx.CONFIG_HASH, gm_intervention=False,
                    human_intervention=False, log_utc_offset_minutes=0, positions_src=self.t / "run" / "live_positions.jsonl",
                    now=fx.START + dt.timedelta(seconds=900), origin="worldserver_log_extract")
        args.update(kw)
        return capture.finalize(self.out, **args)


class ExtractionTests(Base):
    def test_output_never_contains_unrelated_lines_secrets_or_old_attempts(self):
        self.append_run_logs()
        self.fin()
        text = (self.out / "Playerbots.log").read_text() + (self.out / "Server.log").read_text()
        for bad in ("hunter2", "SOMEACCT", "203.0.113.9", "token=abc123", "Otherbot", "2025-12-31", "logged in", "9999"):
            self.assertNotIn(bad, text)
        n_src = len(self.pb.read_text().splitlines())
        self.assertLess(len((self.out / "Playerbots.log").read_text().splitlines()), n_src)

    def test_raw_logs_are_never_copied_whole(self):
        self.append_run_logs()
        self.fin()
        self.assertFalse(any(p.read_bytes() == self.pb.read_bytes() for p in self.out.iterdir() if p.is_file()))

    def test_extract_then_analyze_is_valid_and_ignores_the_old_boss_kill(self):
        self.append_run_logs()
        ident = self.fin()
        self.assertEqual({k: v["status"] for k, v in ident["channels"].items()},
                         {"telemetry": "collected", "playerbots_log": "collected", "server_log": "collected", "live_positions": "collected"})
        r = analyze_capture(self.out)
        self.assertEqual(r["validity"], "valid", r["problems"])
        self.assertEqual(r["metrics"]["final_boss_kill_logged"], 1)        # this run's kill only; the 2025 one was before begin
        self.assertEqual(r["completion_state"], "completed")
        self.assertNotIn(9999.0, [r["metrics"]["tick_diff_max_ms"]])

    def test_source_byte_range_and_hashes_are_recorded(self):
        self.append_run_logs()
        ident = self.fin()
        ch = ident["channels"]["playerbots_log"]
        self.assertEqual(ch["source_byte_range"][0], self.begin["logs"]["playerbots_log"]["offset"])
        self.assertEqual(ch["source_byte_range"][1], self.pb.stat().st_size)
        self.assertEqual(len(ch["source_sha256"]), 64)
        self.assertEqual(len(ch["sha256"]), 64)

    def test_positions_of_other_players_are_dropped(self):
        self.append_run_logs()
        pos = self.t / "pos.jsonl"
        snaps = [json.loads(x) for x in (self.t / "run" / "live_positions.jsonl").read_text().splitlines()]
        for s in snaps:
            s["units"].append({"g": 777, "m": 36, "x": 1.0, "y": 2.0, "hp": 5, "d": False})
        pos.write_text("\n".join(json.dumps(s) for s in snaps) + "\n")
        self.fin(positions_src=pos)
        self.assertNotIn('"g":777', (self.out / "live_positions.jsonl").read_text())


class ChannelStatusTests(Base):
    def test_zero_matching_lines_is_empty_not_failed(self):
        with open(self.pb, "a") as f:
            f.write(f"{stamp(10)} [Companion] unrelated line\n")
        with open(self.sv, "a") as f:
            f.write("")
        ident = self.fin()
        self.assertEqual(ident["channels"]["playerbots_log"]["status"], "empty")
        self.assertEqual(ident["channels"]["server_log"]["status"], "empty")

    def test_missing_source_log_is_failed(self):
        self.append_run_logs()
        os.unlink(self.sv)
        ident = self.fin()
        self.assertEqual(ident["channels"]["server_log"]["status"], "failed")
        r = analyze_capture(self.out)
        self.assertEqual(r["outcome_class"], "infrastructure_failure")
        self.assertIsNone(r["metrics"]["tick_diff_p95_ms"])

    def test_rotated_log_is_failed_not_silently_partial(self):
        self.append_run_logs()
        self.pb.rename(self.src / "Playerbots.log.1")
        self.pb.write_text("new file after rotation\n")
        ident = self.fin()
        self.assertEqual(ident["channels"]["playerbots_log"]["status"], "failed")
        self.assertIn("rotated", ident["channels"]["playerbots_log"]["reason"])

    def test_size_cap_marks_truncated_and_bounds_the_read(self):
        self.append_run_logs()
        ident = self.fin(max_log_bytes=300)
        ch = ident["channels"]["playerbots_log"]
        self.assertEqual(ch["status"], "truncated")
        self.assertLessEqual(ch["source_bytes_read"], 300)
        self.assertEqual(analyze_capture(self.out)["validity"], "inconclusive")

    def test_no_dungeon_entry_cannot_become_a_valid_capture(self):
        self.append_run_logs()
        lines = [x for x in (self.out / "telemetry.jsonl").read_text().splitlines() if "dungeon_entered" not in x]
        (self.out / "telemetry.jsonl").write_text("\n".join(lines) + "\n")
        with self.assertRaises(capture.CaptureError):
            self.fin()

    def test_two_instances_in_one_run_are_refused(self):
        self.append_run_logs()
        rows = [json.loads(x) for x in (self.out / "telemetry.jsonl").read_text().splitlines()]
        for r in rows:
            if r.get("event_type") == "dungeon_entered" and r["guid"] == 105:
                r["instance_id"] = 56
        (self.out / "telemetry.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        with self.assertRaises(capture.CaptureError):
            self.fin()


class FlushTests(Base):
    def test_async_flush_incomplete_export_is_detected(self):
        ok, _ = capture.flush_complete(self.out)
        self.assertTrue(ok)
        lines = (self.out / "telemetry.jsonl").read_text().splitlines()
        events = [i for i, x in enumerate(lines) if '"kind": "event"' in x or '"kind":"event"' in x]
        del lines[events[5]]                               # the server had not written this row yet
        (self.out / "telemetry.jsonl").write_text("\n".join(lines) + "\n")
        ok, why = capture.flush_complete(self.out)
        self.assertFalse(ok)
        self.assertIn("export again", why)

    def test_no_integrity_counter_means_not_complete(self):
        lines = [x for x in (self.out / "telemetry.jsonl").read_text().splitlines() if "_emitted" not in x]
        (self.out / "telemetry.jsonl").write_text("\n".join(lines) + "\n")
        self.assertFalse(capture.flush_complete(self.out)[0])


class DeclarationTests(unittest.TestCase):
    def test_intervention_flags_have_no_default(self):
        with mock.patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(capture.CaptureError):
                capture.env_flag("HEARTHCORE_GM_INTERVENTION")
        with mock.patch.dict(os.environ, {"HEARTHCORE_GM_INTERVENTION": "yes"}):
            with self.assertRaises(capture.CaptureError):
                capture.env_flag("HEARTHCORE_GM_INTERVENTION")
        with mock.patch.dict(os.environ, {"HEARTHCORE_GM_INTERVENTION": "1"}):
            self.assertTrue(capture.env_flag("HEARTHCORE_GM_INTERVENTION"))


class ScriptTests(unittest.TestCase):
    def test_script_no_longer_copies_whole_logs(self):
        text = (Path(__file__).resolve().parents[1] / "ops" / "crucible" / "run-deadmines.sh").read_text()
        self.assertNotIn('cp "$logs/', text)
        self.assertNotIn("cp ", text.replace("# ", ""))
        self.assertIn("deadmines-finalize", text)


if __name__ == "__main__":
    unittest.main()
