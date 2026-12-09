"""Adversarial regression tests for Atlas (#215). SYNTHETIC inputs; they test the tooling, never the server.
Each test pins one defect found by independent review (docs/validation/ATLAS_FINDINGS.md)."""
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from hearthcore.atlas import abort as A
from hearthcore.atlas import compare as C
from hearthcore.atlas import quality as Q
from hearthcore.atlas.stats import bootstrap_diff_ci
from tests.test_atlas_tooling import make_run, runs_for

ROOT = Path(__file__).resolve().parent.parent
OPS = ROOT / "ops" / "atlas"
NO_QUAL = dict(cores=1.0, quests=3.0)


class StatsAndCompareTests(unittest.TestCase):
    def test_zero_baseline_never_inf_or_nan(self):
        with self.assertRaises(ValueError):
            bootstrap_diff_ci([0.0, 0.0, 0.0], [1.0, 2.0, 3.0], relative=True)
        pt, lo, hi = bootstrap_diff_ci([0.0, 0.0, 0.0], [1.0, 2.0, 3.0], relative=False)
        self.assertTrue(all(x == x and abs(x) != float("inf") for x in (pt, lo, hi)))

    def test_non_finite_input_rejected(self):
        for bad in (float("nan"), float("inf"), True, "1"):
            with self.assertRaises(ValueError):
                bootstrap_diff_ci([1.0, 2.0, bad], [1.0, 2.0, 3.0], relative=False)

    def test_two_repeats_cannot_be_adopted(self):
        runs = runs_for(dict(cores=1.0, quests=3.0), dict(cores=0.8, quests=3.0), n=2)
        res = C.compare_all(runs)[0]
        self.assertNotEqual(res.get("grade"), "ADOPTION_GRADE")
        self.assertFalse(str(res["verdict"]).startswith("ADOPT"))

    def test_missing_boss_kill_metric_blocks_adoption(self):
        runs = runs_for(dict(cores=1.0, quests=3.0), dict(cores=0.8, quests=3.0), n=5)
        for r in runs:
            r.quality.pop("boss_kills_per_bot_hour")
        res = C.compare_all(runs)[0]
        self.assertNotEqual(res.get("grade"), "ADOPTION_GRADE")
        self.assertTrue(res.get("problems"))

    def test_boss_kill_regression_is_a_quality_failure(self):
        runs = runs_for(dict(cores=1.0, quests=3.0), dict(cores=0.8, quests=3.0), n=5)
        for r in runs:
            if r.arm == "candidate":
                r.quality["boss_kills_per_bot_hour"] = 0.0
        res = C.compare_all(runs)[0]
        self.assertNotIn(res["verdict"], ("ADOPT", "ADOPT_CANDIDATE"))


class EventsChannelTests(unittest.TestCase):
    def test_empty_strict_events_is_error(self):
        with self.assertRaises(Q.EventsChannelError):
            Q.parse_events_tsv([], strict=True)

    def test_unterminated_events_is_error(self):
        with self.assertRaises(Q.EventsChannelError):
            Q.parse_events_tsv(["event_type\tcount\n", "quest_complete\t3\n"], strict=True)

    def test_trailer_row_count_mismatch_is_error(self):
        with self.assertRaises(Q.EventsChannelError):
            Q.parse_events_tsv(["event_type\tcount\n", "quest_complete\t3\n", "# atlas-events-end rows=2\n"],
                               strict=True)

    def test_terminated_events_parse(self):
        ev = Q.parse_events_tsv(["event_type\tcount\n", "quest_complete\t3\n", "# atlas-events-end rows=1\n"],
                                strict=True)
        self.assertEqual(ev["quest_complete"], 3)


class AbortWindowTests(unittest.TestCase):
    def test_log_window_ignores_history(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.log"
            p.write_text("old line\n")
            off = p.stat().st_size
            with p.open("a") as fh:
                fh.write("new line\n")
            self.assertEqual(A.read_log_window(str(p), off), ["new line\n"])

    def test_rotation_and_truncation_fail_closed(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.log"
            p.write_text("0123456789\n")
            with self.assertRaises(ValueError):
                A.read_log_window(str(p), 500)
            with self.assertRaises(ValueError):
                A.read_log_window(str(p), 0, p.stat().st_ino + 1)


@unittest.skipUnless(shutil.which("bash") and Path("/proc/self/stat").exists(), "needs bash and /proc")
class ScriptSafetyTests(unittest.TestCase):
    def _fake_ws(self, d):
        # A copy of bash named "worldserver": comm == "worldserver", no children, no multi-call dispatch.
        # (Do NOT copy `sleep`: on Ubuntu 26.04 it is a uutils multi-call binary that dispatches on argv[0],
        # so a renamed copy exits 1 at once and the tests pass or fail for the wrong reason.)
        exe = Path(d) / "worldserver"
        shutil.copy(shutil.which("bash"), exe)
        ws = subprocess.Popen([str(exe), "-c", "read -t 60 _", ], stdin=subprocess.PIPE)
        time.sleep(0.3)
        if ws.poll() is not None:
            self.fail(f"harness error: fake worldserver died at start (rc={ws.returncode})")
        self.assertEqual(Path(f"/proc/{ws.pid}/comm").read_text().strip(), "worldserver")
        return ws

    def test_sampler_refuses_wrong_process_and_existing_file(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "h.csv"
            r = subprocess.run(["bash", str(OPS / "sample-host.sh"), str(os.getpid()), "1", str(out), "1"],
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)
            ws = self._fake_ws(d)
            try:
                out.write_text("old\n")
                r = subprocess.run(["bash", str(OPS / "sample-host.sh"), str(ws.pid), "1", str(out), "1"],
                                   capture_output=True, text=True)
                self.assertEqual(r.returncode, 2)
                self.assertEqual(out.read_text(), "old\n")
            finally:
                ws.kill(); ws.wait()

    def test_sampler_detects_process_exit(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._fake_ws(d)
            out = Path(d) / "h.csv"
            p = subprocess.Popen(["bash", str(OPS / "sample-host.sh"), str(ws.pid), "1", str(out), "30"],
                                 stderr=subprocess.PIPE, text=True)
            time.sleep(2); ws.kill(); ws.wait()
            p.wait(timeout=20)
            self.assertEqual(p.returncode, 5)

    def test_run_window_abort_stops_only_sampler_and_never_worldserver(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._fake_ws(d)
            log = Path(d) / "server.log"; log.write_text("history\n")
            env = dict(os.environ, ATLAS_MIN_WINDOW_S="5", ATLAS_SAMPLE_INTERVAL_S="1", ATLAS_WATCH_INTERVAL_S="1")
            p = subprocess.Popen(["bash", str(OPS / "run-window.sh"), "t1", str(Path(d) / "out"), str(ws.pid),
                                  str(log), "0", "60"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True)
            try:
                time.sleep(4)
                # abort-check needs >= 3 host rows; make the "memory" look bad via a sentinel the watcher would write
                Path(d, "out", "t1.ABORT").write_text("ABORT: synthetic\n")
                rc = p.wait(timeout=30)
                self.assertEqual(rc, 3)
                self.assertIsNone(ws.poll(), "worldserver must still be running after an abort")
                import json
                meta = json.loads(Path(d, "out", "t1.meta.json").read_text())
                self.assertEqual(meta["schema"], "atlas-window/2")
                self.assertTrue(meta["aborted"]); self.assertFalse(meta["valid"])
                self.assertNotIn("history", Path(d, "out", "t1.log").read_text())
            finally:
                if p.poll() is None:
                    p.kill()
                ws.kill(); ws.wait()

    def test_run_window_refuses_reuse(self):
        with tempfile.TemporaryDirectory() as d:
            ws = self._fake_ws(d)
            try:
                out = Path(d) / "out"; out.mkdir(); (out / "t1.host.csv").write_text("x")
                log = Path(d) / "s.log"; log.write_text("")
                env = dict(os.environ, ATLAS_MIN_WINDOW_S="5")
                r = subprocess.run(["bash", str(OPS / "run-window.sh"), "t1", str(out), str(ws.pid), str(log),
                                    "0", "10"], env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 2)
            finally:
                ws.kill(); ws.wait()

    def test_static_scan_scripts_never_signal_worldserver_or_swallow_errors(self):
        for name in ("run-window.sh", "abort-watch.sh", "sample-host.sh"):
            txt = (OPS / name).read_text()
            code = "\n".join(l for l in txt.splitlines() if not l.lstrip().startswith("#"))
            self.assertNotRegex(code, r"kill[^\n]*\$\{?ws_pid", name)
            self.assertNotRegex(code, r"\|\|\s*true\s*&", name)
            self.assertNotIn("pkill", code); self.assertNotIn("killall", code)
        self.assertNotRegex((OPS / "run-window.sh").read_text(), r"sample-host\.sh[^\n]*\|\|\s*true")


if __name__ == "__main__":
    unittest.main()
