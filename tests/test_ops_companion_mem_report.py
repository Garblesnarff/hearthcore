"""Tests for ops/companion_mem_report.py. Synthetic logs only; no server, no database."""
from __future__ import annotations

import contextlib
import datetime as dt
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path

from hearthcore.core import ROOT

_spec = importlib.util.spec_from_file_location("companion_mem_report", ROOT / "ops" / "companion_mem_report.py")
cmr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cmr)

T0 = dt.datetime(2026, 12, 15, 8, 0, 0)


def line(t: dt.datetime, **kv) -> str:
    base = {"bots": 60, "humans": 1, "maps": 5, "grids_loaded": 200, "creatures": 9000, "gameobjects": 4000}
    base.update(kv)
    body = " ".join(f"{k}={v}" for k, v in base.items())
    return f"{t:%Y-%m-%d %H:%M:%S} companion_mem: {body}"


def series(n: int, start: dt.datetime = T0, **fn) -> list[str]:
    """fn maps key -> callable(i) -> value."""
    out = []
    for i in range(n):
        t = start + dt.timedelta(minutes=10 * i)
        out.append(line(t, **{k: f(i) for k, f in fn.items()}))
    return out


def run_main(args: list[str]) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cmr.main(args)
    return code, out.getvalue(), err.getvalue()


def analyse(lines: list[str]):
    samples, bad = cmr.parse_companion_mem_lines(lines)
    return cmr.run_analysis(samples, bad, None, None)


MIXED = dict(
    grow=lambda i: 100 + 7 * i,
    flat=lambda i: 50,
    bounded=lambda i: 20 + (5 if i % 2 else 0),
)


class ClassificationTests(unittest.TestCase):
    def test_one_growing_key_among_flat_and_bounded(self):
        res = analyse(series(12, **MIXED))
        keys = res["runs"][0]["keys"]
        self.assertEqual(keys["grow"]["class"], "GROWING")
        self.assertEqual(keys["flat"]["class"], "FLAT")
        self.assertEqual(keys["bounded"]["class"], "BOUNDED")
        self.assertEqual(keys["grow"]["first"], 100)
        self.assertEqual(keys["grow"]["last"], 177)
        self.assertAlmostEqual(keys["grow"]["slope_per_hour"], 42.0, places=6)  # 7 per 10 minutes
        self.assertEqual(keys["grow"]["monotonic"], 1.0)
        self.assertAlmostEqual(keys["grow"]["growth_per_bot_per_hour"], 42.0 / 60, places=6)
        self.assertEqual([k for k, _ in cmr.growing_containers(res["runs"][0])], ["grow"])

    def test_growing_needs_monotonic_score(self):
        vals = [10, 30, 5, 40, 8, 50, 6, 60]  # rising trend, mostly not monotonic
        res = analyse(series(8, noisy=lambda i: vals[i]))
        self.assertEqual(res["runs"][0]["keys"]["noisy"]["class"], "BOUNDED")

    def test_too_few_samples_is_never_growing(self):
        res = analyse(series(3, grow=lambda i: 10 * (i + 1)))
        self.assertEqual(res["runs"][0]["keys"]["grow"]["class"], "TOO_FEW")
        self.assertIn("not enough data", " ".join(res["conclusion"]).lower())
        res4 = analyse(series(4, grow=lambda i: 10 * (i + 1)))
        self.assertEqual(res4["runs"][0]["keys"]["grow"]["class"], "GROWING")

    def test_no_growing_container_conclusion(self):
        res = analyse(series(10, flat=lambda i: 5))
        self.assertTrue(any("no companion container grows" in c for c in res["conclusion"]))


class ParsingTests(unittest.TestCase):
    def test_malformed_lines_skipped_and_counted(self):
        good = series(5, k=lambda i: i)
        bad = [
            "2026-12-15 09:00:00 companion_mem: bots=abc humans=1",
            "2026-12-15 09:00:00 companion_mem: bots=5 k=-3",
            "companion_mem: bots=5 k=3",
            "2026-12-15 09:00:00 companion_mem: humans=1 k=3",
            "2026-12-15 09:00:00 unrelated line",
        ]
        samples, malformed = cmr.parse_companion_mem_lines(good[:2] + bad + good[2:])
        self.assertEqual(len(samples), 5)
        self.assertEqual(malformed, 4)

    def test_level_prefix_after_timestamp_is_accepted(self):
        samples, bad = cmr.parse_companion_mem_lines(["2026-12-15 08:00:00 [INFO] companion_mem: bots=2 k=3"])
        self.assertEqual((len(samples), bad), (1, 0))
        self.assertEqual(samples[0]["values"], {"bots": 2, "k": 3})


class RestartTests(unittest.TestCase):
    def test_restart_by_drop_in_the_middle(self):
        first = series(8, grow=lambda i: 100 + 10 * i, other=lambda i: 40 + i)
        t1 = T0 + dt.timedelta(minutes=80)
        second = series(8, start=t1, bots=lambda i: 3, grow=lambda i: 2 + i, other=lambda i: 1)
        res = analyse(first + second)
        self.assertEqual(len(res["runs"]), 2)
        self.assertEqual(res["runs"][0]["detected_by"], "start")
        self.assertEqual(res["runs"][1]["detected_by"], "drop")
        self.assertEqual(res["runs"][0]["keys"]["grow"]["last"], 170)
        self.assertEqual(res["runs"][1]["keys"]["grow"]["first"], 2)
        text = cmr.format_text(res, 15)
        self.assertIn("start detected by: drop", text)

    def test_restart_by_gap(self):
        a = series(6, grow=lambda i: i)
        b = series(6, start=T0 + dt.timedelta(hours=3), grow=lambda i: i)
        res = analyse(a + b)
        self.assertEqual([r["detected_by"] for r in res["runs"]], ["start", "gap"])

    def test_no_restart_for_normal_steps(self):
        self.assertEqual(len(analyse(series(10, grow=lambda i: i))["runs"]), 1)

    def test_bots_drop_alone_is_not_a_restart(self):
        a = series(5, grow=lambda i: 100 + i)
        b = series(5, start=T0 + dt.timedelta(minutes=50), bots=lambda i: 3, grow=lambda i: 105 + i)
        self.assertEqual(len(analyse(a + b)["runs"]), 1)


MEM_HEADER = "ts_utc,status,pid,uptime_s,rss_kb,swap_kb,total_kb,mem_available_kb,swap_total_kb,swap_free_kb,zram_orig_kb,zram_used_kb,tmp_used_kb,bots_online"


def mem_csv(totals_mib: list[float], start_utc: dt.datetime) -> str:
    rows = [MEM_HEADER]
    for i, mib in enumerate(totals_mib):
        t = start_utc + dt.timedelta(minutes=10 * i)
        kb = int(mib * 1024)
        rows.append(f"{t:%Y-%m-%dT%H:%M:%SZ},ok,1,{600 * i + 600},{kb // 2},{kb // 2},{kb},1000000,4000000,2000000,,,,")
    return "\n".join(rows) + "\n"


class CorrelationTests(unittest.TestCase):
    OFFSET = -360  # log clock is UTC-6

    def _run(self, totals, creatures_fn):
        log = series(12, creatures=creatures_fn, grow=lambda i: 100 + 7 * i)
        start_utc = T0 - dt.timedelta(minutes=self.OFFSET)
        with tempfile.TemporaryDirectory() as d:
            lp, mp = Path(d, "Playerbots.log"), Path(d, "mem.csv")
            lp.write_text("\n".join(log) + "\n")
            mp.write_text(mem_csv(totals, start_utc))
            return run_main([str(lp), "--mem-csv", str(mp), "--log-utc-offset-minutes", str(self.OFFSET), "--json"])

    def test_strong_correlation(self):
        code, out, _ = self._run([4000 + 5 * i for i in range(12)], lambda i: 9000 + 100 * i)
        self.assertEqual(code, 0)
        c = json.loads(out)["correlations"][0]
        self.assertEqual(c["aligned"], 12)
        self.assertGreater(c["keys"]["creatures"]["r"], 0.99)
        self.assertIn("grow", c["keys"])

    def test_uncorrelated(self):
        totals = [4000, 4010, 3995, 4020, 3990, 4015, 4000, 3985, 4012, 3998, 4005, 3992]
        creatures = [9000, 9100, 9000, 9100, 9000, 9100, 9000, 9100, 9000, 9100, 9000, 9100]
        code, out, _ = self._run(totals, lambda i: creatures[i])
        self.assertEqual(code, 0)
        r = json.loads(out)["correlations"][0]["keys"]["creatures"]["r"]
        self.assertLess(abs(r), 0.5)

    def test_wrong_offset_aligns_nothing(self):
        log = series(12, creatures=lambda i: 9000 + i)
        with tempfile.TemporaryDirectory() as d:
            lp, mp = Path(d, "p.log"), Path(d, "m.csv")
            lp.write_text("\n".join(log) + "\n")
            mp.write_text(mem_csv([4000 + i for i in range(12)], T0))  # CSV claims T0 UTC; offset says log is 6 h away
            code, out, _ = run_main([str(lp), "--mem-csv", str(mp), "--log-utc-offset-minutes", "-360", "--json"])
        self.assertEqual(json.loads(out)["correlations"][0]["aligned"], 0)

    def test_n_too_small(self):
        log = series(12, creatures=lambda i: 9000 + i)
        start_utc = T0 - dt.timedelta(minutes=self.OFFSET)
        with tempfile.TemporaryDirectory() as d:
            lp, mp = Path(d, "p.log"), Path(d, "m.csv")
            lp.write_text("\n".join(log) + "\n")
            mp.write_text(mem_csv([4000 + i for i in range(4)], start_utc))
            code, out, _ = run_main([str(lp), "--mem-csv", str(mp), "--log-utc-offset-minutes", str(self.OFFSET)])
        self.assertEqual(code, 0)
        self.assertIn("n too small", out)
        self.assertIn("Correlation is not cause", out)
        self.assertIn("element counts, not bytes", out)

    def test_timezone_refusal_without_offset(self):
        with tempfile.TemporaryDirectory() as d:
            lp, mp = Path(d, "p.log"), Path(d, "m.csv")
            lp.write_text("\n".join(series(6, k=lambda i: i)) + "\n")
            mp.write_text(mem_csv([4000] * 6, T0))
            code, out, err = run_main([str(lp), "--mem-csv", str(mp)])
        self.assertEqual(code, 2)
        self.assertIn("--log-utc-offset-minutes", err)
        self.assertEqual(out, "")


class CliTests(unittest.TestCase):
    def test_no_line_exit_2(self):
        with tempfile.TemporaryDirectory() as d:
            lp = Path(d, "p.log")
            lp.write_text("2026-12-15 08:00:00 something else\n")
            code, out, err = run_main([str(lp)])
        self.assertEqual(code, 2)
        self.assertIn("no companion_mem: line", err)

    def test_missing_file_exit_2(self):
        self.assertEqual(run_main(["/nonexistent/path/Playerbots.log"])[0], 2)

    def test_text_json_csv_and_since(self):
        lines = series(12, **MIXED) + ["garbage companion_mem: x"]
        with tempfile.TemporaryDirectory() as d:
            lp, co = Path(d, "p.log"), Path(d, "out.csv")
            lp.write_text("\n".join(lines) + "\n")
            code, out, _ = run_main([str(lp), "--top", "3", "--csv-out", str(co)])
            self.assertEqual(code, 0)
            self.assertIn("grow", out)
            self.assertIn("1 malformed", out)
            self.assertIn("Conclusion:", out)
            rows = co.read_text().splitlines()
            self.assertEqual(rows[0], "timestamp,run,key,value")
            self.assertEqual(len(rows), 1 + 12 * 9)
            code, out, _ = run_main([str(lp), "--json", "--since", "2026-12-15 09:00:00"])
            data = json.loads(out)
            self.assertEqual(data["runs"][0]["samples"], 6)
            self.assertIn("conclusion", data)


if __name__ == "__main__":
    unittest.main()
