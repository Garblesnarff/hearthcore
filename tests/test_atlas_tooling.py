"""Atlas offline tooling tests. All inputs are SYNTHETIC; they prove the tools, not any server."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.atlas import histogram
from hearthcore.atlas.__main__ import main as atlas_main
from hearthcore.atlas.hostsample import parse_host_csv
from hearthcore.atlas.perf_parse import parse_lines
from hearthcore.atlas.pmon import parse_pmon
from hearthcore.atlas.report import perf_report, steps_report
from hearthcore.atlas.steps import analyse_step, load_step_file, marginal
from hearthcore.atlas.ticklog import parse_ticklog

ROOT = Path(__file__).resolve().parent.parent


def perf_line(n=100, sum_ns=100_000, max_ns=2000, bucket_total=None, t=1000, cat="sql", extra=None):
    idx = histogram.bucket_index(1000)
    obj = {"schema": "hc-perf/1", "t_ms": t, "interval_ms": 60000,
           "cats": {cat: {"n": n, "sum_ns": sum_ns, "max_ns": max_ns, "p50_ns": 1000, "p95_ns": 1000, "p99_ns": 1000,
                          "b": [[idx, bucket_total if bucket_total is not None else n]]}},
           "ctr": extra or {}}
    return json.dumps(obj)


def host_csv(start, secs, ticks_per_s, swapout=0, restart=False):
    rows = ["# clk_tck=100 pid=1 sampler=hearthcore-atlas/1",
            "epoch_s,cpu_ticks,rss_kb,threads,mem_avail_kb,swap_free_kb,pswpin,pswpout,psi_cpu_some_avg10,"
            "psi_mem_some_avg10,load1"]
    for i in range(0, secs + 1, 5):
        ticks = i * ticks_per_s
        if restart and i > secs // 2:
            ticks = (i - secs // 2) * ticks_per_s
        rows.append(f"{start + i},{ticks},{2_000_000 + i},40,3000000,0,0,{swapout if i == secs else 0},0.5,0.0,1.2")
    return rows


def ticklog(n=4, p99=80):
    out = []
    for i in range(n):
        out += [f"2026-12-02 INFO time.update Update time diff: 30ms with 5 players online",
                "Last 500 diffs summary:", "|- Mean: 20ms", "|- Median: 18ms",
                f"|- Percentiles (95, 99, max): 40ms, {p99}ms, 120ms"]
    return out


class PerfParseTests(unittest.TestCase):
    def test_merge_and_percentiles(self):
        s = parse_lines([perf_line(), perf_line(t=2000)])
        self.assertEqual(s.intervals, 2)
        self.assertEqual(s.cats["sql"].count, 200)
        self.assertEqual(s.wall_s, 120.0)
        p = s.cats["sql"].percentile(0.99)
        self.assertGreaterEqual(p, 1000)
        self.assertLessEqual(p, 2000)       # clamped to observed max

    def test_bad_lines_rejected_not_half_merged(self):
        bad = [
            "not json",
            json.dumps({"schema": "other/1"}),
            perf_line(n=100, bucket_total=5),           # bucket total disagrees with n
            perf_line(cat="made_up_category"),
            json.dumps({"schema": "hc-perf/1", "t_ms": 1, "interval_ms": 0, "cats": {}, "ctr": {}}),
            perf_line(n=-1),
        ]
        s = parse_lines(bad + [perf_line()])
        self.assertEqual(s.intervals, 1)
        self.assertEqual(len(s.rejected), len(bad))
        self.assertEqual(s.cats["sql"].count, 100)       # only the valid line contributed

    def test_straddle_tolerance_is_bounded(self):
        s = parse_lines([perf_line(n=100, bucket_total=101)])    # off by one is the documented straddle
        self.assertEqual(s.intervals, 1)
        s = parse_lines([perf_line(n=100, bucket_total=110)])
        self.assertEqual(s.intervals, 0)

    def test_report_renders_and_labels_evidence(self):
        s = parse_lines([perf_line(extra={"shadow_total_questing": 100, "shadow_skip_questing": 60})])
        text = perf_report(s)
        self.assertIn("| sql |", text)
        self.assertIn("SHADOW", text)
        self.assertIn("60.0%", text)
        self.assertIn("Nothing was skipped in the game", text)


class TickLogTests(unittest.TestCase):
    def test_parses_core_format(self):
        t = parse_ticklog(ticklog(3))
        self.assertEqual(len(t), 3)
        self.assertEqual((t[0].mean_ms, t[0].p50_ms, t[0].p95_ms, t[0].p99_ms, t[0].max_ms), (20, 18, 40, 80, 120))
        self.assertEqual(t[0].players, 5)

    def test_incomplete_block_dropped(self):
        lines = ticklog(1)[:3] + ticklog(1)
        self.assertEqual(len(parse_ticklog(lines)), 1)


class PmonTests(unittest.TestCase):
    FMT = "{:7.3f}% {:10.3f}s | {:7.1f} .. {:7.1f} ({:10.3f} of {:10d}) - {:6}    : {}"

    def lines(self):
        rows = [(12.5, 3.2, 0.1, 9.0, 0.02, 160000, "Trigger", "has aura Test"),
                (30.1, 8.0, 0.2, 40.0, 0.5, 16000, "Trigger", "enemy out of spell"),
                (45.0, 11.0, 0.1, 5.0, 0.01, 1100000, "Value", "attackers"),
                (60.0, 11.2, 0.0, 40.0, 0.03, 370000, "Trigger", "Total")]
        return ["[playerbots] " + self.FMT.format(*r) for r in rows] + ["garbage line", ""]

    def test_parse_matches_cpp_format_and_sorts(self):
        r = parse_pmon(self.lines())
        self.assertEqual([x.name for x in r["Trigger"]], ["enemy out of spell", "has aura Test"])
        self.assertEqual(r["Trigger"][0].count, 16000)
        self.assertAlmostEqual(r["Trigger"][0].total_s, 8.0)
        self.assertEqual(r["Total:Trigger"][0].count, 370000)
        self.assertEqual(r["Value"][0].name, "attackers")

    def test_cli(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "w.log"
            p.write_text("\n".join(self.lines()))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(atlas_main(["pmon", "--log", str(p), "--top", "1"]), 0)
            self.assertIn("enemy out of spell", buf.getvalue())
            self.assertNotIn("has aura Test", buf.getvalue())


class HostSampleTests(unittest.TestCase):
    def test_cpu_and_swap(self):
        h = parse_host_csv(host_csv(1000, 1200, 150, swapout=7))
        self.assertAlmostEqual(h.cpu_cores_mean, 1.5, places=3)
        self.assertEqual(h.swapout_pages, 7)
        self.assertEqual(h.wall_s, 1200)

    def test_restart_detected(self):
        with self.assertRaises(ValueError):
            parse_host_csv(host_csv(1000, 1200, 150, restart=True))

    def test_needs_two_samples(self):
        with self.assertRaises(ValueError):
            parse_host_csv(host_csv(1000, 0, 1))

    @unittest.skipUnless(os.path.exists("/proc/self/stat") and shutil.which("bash"), "needs /proc and bash")
    def test_real_sampler_script_roundtrip(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "h.csv"
            burner = subprocess.Popen(["python3", "-c", "import time\nt=time.time()\nwhile time.time()-t<6: pass"])
            try:
                r = subprocess.run([str(ROOT / "ops/atlas/sample-host.sh"), str(burner.pid), "1", str(out), "3"],
                                   capture_output=True, text=True, timeout=30)
                self.assertEqual(r.returncode, 0, r.stderr)
                h = parse_host_csv(out.read_text().splitlines())
            finally:
                burner.kill()
                burner.wait()
            self.assertGreaterEqual(h.samples, 3)
            self.assertGreater(h.cpu_cores_mean, 0.3)      # a busy loop uses a large part of a core
            self.assertLess(h.cpu_cores_mean, 1.5)

    def test_sampler_rejects_bad_args(self):
        r = subprocess.run([str(ROOT / "ops/atlas/sample-host.sh"), "999999999", "1", "/tmp/x.csv"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


class StepTests(unittest.TestCase):
    def step(self, bots, cores, secs=1800, swapout=0, gameplay=True, p99=80, nticks=4):
        host = parse_host_csv(host_csv(0, secs, int(cores * 100), swapout=swapout))
        return analyse_step(f"{bots}", bots, host, parse_ticklog(ticklog(nticks, p99)), None, gameplay)

    def test_cost_per_bot_hour_and_marginal(self):
        a, b = self.step(50, 0.5), self.step(100, 0.9)
        self.assertTrue(a.valid and b.valid)
        # 0.5 cores * 3600 s / 50 bots = 36 core-seconds per bot-hour
        self.assertAlmostEqual(a.cpu_core_seconds_per_bot_hour, 36.0, places=1)
        m = marginal([b, a])[0]
        self.assertAlmostEqual(m["marginal_cpu_cores_per_bot"], 0.008, places=4)
        self.assertTrue(m["valid"])

    def test_invalid_reasons(self):
        self.assertIn("swap-out", " ".join(self.step(50, 0.5, swapout=5).reasons))
        self.assertIn("FAILED", " ".join(self.step(50, 0.5, gameplay=False).reasons))
        self.assertIn("not recorded", " ".join(self.step(50, 0.5, gameplay=None).reasons))
        self.assertIn("window", " ".join(self.step(50, 0.5, secs=120).reasons))
        self.assertIn("tick samples", " ".join(self.step(50, 0.5, nticks=1).reasons))
        self.assertIn("p99", " ".join(self.step(50, 0.5, p99=900).reasons))

    def test_marginal_of_invalid_step_is_flagged(self):
        a, b = self.step(50, 0.5), self.step(100, 0.9, swapout=9)
        m = marginal([a, b])[0]
        self.assertFalse(m["valid"])
        self.assertIn("do not quote", m["note"])
        self.assertIn("NO", steps_report([a, b]))

    def test_zero_bots_rejected(self):
        host = parse_host_csv(host_csv(0, 1800, 50))
        with self.assertRaises(ValueError):
            analyse_step("x", 0, host, [], None, True)

    def test_cli_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            dp = Path(d)
            steps = []
            for bots, cores in ((50, 0.5), (100, 0.9)):
                (dp / f"h{bots}.csv").write_text("\n".join(host_csv(0, 1800, int(cores * 100))))
                (dp / f"t{bots}.log").write_text("\n".join(ticklog(4)))
                steps.append({"label": f"s{bots}", "bots": bots, "host_csv": f"h{bots}.csv",
                              "ticklog": f"t{bots}.log", "gameplay_ok": True})
            (dp / "steps.json").write_text(json.dumps({"steps": steps}))
            self.assertEqual(len(load_step_file(str(dp / "steps.json"))), 2)
            import contextlib
            import io
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                self.assertEqual(atlas_main(["steps", "--steps", str(dp / "steps.json"), "--json"]), 0)
            data = json.loads(buf.getvalue())
            self.assertEqual(len(data["marginal"]), 1)
            self.assertIn("not a capacity promise", data["disclaimer"])
            # missing file -> exit code 2, no traceback
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(atlas_main(["steps", "--steps", str(dp / "nope.json")]), 2)


if __name__ == "__main__":
    unittest.main()
