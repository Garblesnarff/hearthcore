"""compare-sets: statistics against known values, and synthetic dump sets (same builders as the runcheck tests).
The dumps are SYNTHETIC; these tests prove the decision logic and the CLI, not any real run."""
import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from hearthcore.crucible import compare_sets as CS  # noqa: E402
from hearthcore.crucible.__main__ import main  # noqa: E402
from test_crucible_dumpfile import write_dump  # noqa: E402
from test_crucible_runcheck import build  # noqa: E402
from test_crucible_runsummary import T0  # noqa: E402

TZ = -360


def logline(t_sec, text, offset=TZ):
    utc = dt.datetime.fromtimestamp((T0 + int(t_sec * 1000)) / 1000.0, dt.timezone.utc).replace(tzinfo=None)
    return f"{(utc + dt.timedelta(minutes=offset)).strftime('%Y-%m-%d %H:%M:%S')} {text}"


class Statistics(unittest.TestCase):
    def test_wilson_known_values(self):
        self.assertIsNone(CS.wilson(0, 0))
        lo, hi = CS.wilson(0, 5)
        self.assertEqual(lo, 0.0)
        self.assertAlmostEqual(hi, 0.4345, places=3)
        for (k, n), (elo, ehi) in {(2, 2): (0.3424, 1.0), (1, 2): (0.0945, 0.9055), (3, 7): (0.1582, 0.7495)}.items():
            lo, hi = CS.wilson(k, n)
            self.assertAlmostEqual(lo, elo, places=3)
            self.assertAlmostEqual(hi, ehi, places=3)
        with self.assertRaises(ValueError):
            CS.wilson(3, 2)

    def test_fisher_known_values(self):
        self.assertAlmostEqual(CS.fisher_exact_two_sided(1, 1, 3, 3), 1.0, places=9)
        self.assertAlmostEqual(CS.fisher_exact_two_sided(0, 5, 5, 0), 2 / 252, places=9)   # 0.00794
        self.assertAlmostEqual(CS.fisher_exact_two_sided(3, 1, 1, 3), 34 / 70, places=9)   # 0.4857
        self.assertAlmostEqual(CS.fisher_exact_two_sided(1, 0, 0, 1), 1.0, places=9)
        self.assertAlmostEqual(CS.fisher_exact_two_sided(5, 0, 0, 5), 2 / 252, places=9)   # symmetric
        self.assertAlmostEqual(CS.fisher_exact_two_sided(8, 2, 1, 5), 0.0350, places=3)    # R: fisher.test(matrix(c(8,1,2,5),2))
        self.assertIsNone(CS.fisher_exact_two_sided(0, 0, 1, 1))

    def test_fisher_is_symmetric_and_bounded(self):
        for t in [(2, 3, 4, 1), (0, 4, 3, 2), (6, 1, 2, 7)]:
            a, b, c, d = t
            p = CS.fisher_exact_two_sided(a, b, c, d)
            self.assertTrue(0 < p <= 1)
            self.assertAlmostEqual(p, CS.fisher_exact_two_sided(c, d, a, b), places=9)
            self.assertAlmostEqual(p, CS.fisher_exact_two_sided(b, a, d, c), places=9)

    def test_verdict_rules(self):
        def s(name, k, n):
            return {"name": name, "counted": n, "clears": k, "stalls": 0}
        v = CS.verdict(s("A", 1, 2), s("B", 3, 5), CS.fisher_exact_two_sided(1, 1, 3, 2))
        self.assertIn("cannot tell the sets apart on clear rate", v[0])
        self.assertIn("n=2 vs 5", v[0])
        self.assertNotIn("better", " ".join(v))
        self.assertNotIn("worse", " ".join(v))
        v = CS.verdict(s("A", 0, 10), s("B", 9, 10), CS.fisher_exact_two_sided(0, 10, 9, 1))
        self.assertIn("clear rate is higher in B", v[0])
        self.assertNotIn("better", v[0])
        self.assertIn("no comparison", CS.verdict(s("A", 0, 0), s("B", 1, 2), None)[0])


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.n = 0

    def dump(self, **kw):
        self.n += 1
        return str(write_dump(self.tmp / f"d{self.n}", *build(self.n, **kw)))

    def log(self, lines):
        p = self.tmp / "Playerbots.log"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return str(p)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["compare-sets", *map(str, args)])
        return rc, out.getvalue(), err.getvalue()

    def js(self, *args):
        rc, out, err = self.cli(*args, "--format", "json")
        self.assertEqual(rc, 0, err)
        return json.loads(out)


class Runs(Base):
    def sets(self):
        a = [self.dump(), self.dump(bosses=(644, 643), wipes=1)]
        b = [self.dump(), self.dump(), self.dump(humans=2), self.dump(bosses=(), minutes=30)]
        return a, b

    def test_report_counts_exclusions_and_stalls(self):
        a, b = self.sets()
        rep = self.js("--a", *a, "--b", *b, "--a-name", "C", "--b-name", "D")
        sa, sb = rep["sets"]["C"]["summary"], rep["sets"]["D"]["summary"]
        self.assertEqual((sa["counted"], sa["clears"], sa["stalls"]), (2, 1, 0))
        self.assertEqual((sb["counted"], sb["excluded"], sb["clears"], sb["stalls"]), (3, 1, 2, 1))   # the stalled run is counted, not cleared
        human = next(r for r in rep["sets"]["D"]["runs"] if not r["counted"])
        self.assertTrue(any("human online" in x for x in human["exclusion_reasons"]))
        stalled = next(r for r in rep["sets"]["D"]["runs"] if r["stall"]["stalled"])
        self.assertEqual(stalled["stall"]["source"], "telemetry state")
        self.assertEqual(sa["wipes_total"], 1)
        self.assertEqual(sa["minutes_min"], 40.0)
        self.assertEqual(rep["sets"]["C"]["runs"][0]["wipe_labels"], "needs --log")
        self.assertEqual(rep["comparison"]["label_counts"], "needs --log")
        self.assertIn("cannot tell the sets apart", rep["verdict"][0])
        self.assertTrue(any("p=" in r or "p <" in r for r in rep["rules"]))

    def test_markdown_prints_rules_and_exclusion(self):
        a, b = self.sets()
        rc, out, err = self.cli("--a", *a, "--b", *b)
        self.assertEqual(rc, 0, err)
        self.assertIn("EXCLUDED: human online", out)
        self.assertIn("Rules behind the verdict", out)
        self.assertIn("Wilson 95%", out)
        self.assertIn("needs --log", out)

    def test_incomplete_dump_is_excluded(self):
        a = [self.dump(), self.dump(run_end=False)]
        rep = self.js("--a", *a, "--b", self.dump())
        bad = rep["sets"]["A"]["runs"][1]
        self.assertFalse(bad["counted"])
        self.assertTrue(any("incomplete dump" in x for x in bad["exclusion_reasons"]))

    def test_log_stall_reason_and_pattern_count(self):
        d1, d2 = self.dump(), self.dump(minutes=30)
        log = self.log([
            logline(100, "[Companion] Tank coop_pre_tank_block healerDist=70"),
            logline(200, "[Companion] Tank coop_pre_tank_block healerDist=71"),
            logline(250, "[Companion] Tank other line"),
            logline(1800, "[CompanionCoop] Opportunity #5 finalized as 'aborted' (coop_tank_stuck_water)"),
            logline(99999, "[Companion] Tank coop_pre_tank_block outside every run"),
        ])
        rep = self.js("--a", d1, "--b", d2, "--log", log, "--log-utc-offset-minutes", TZ, "--count-log-pattern", "block=coop_pre_tank_block")
        r1, r2 = rep["sets"]["A"]["runs"][0], rep["sets"]["B"]["runs"][0]
        self.assertEqual(r1["patterns"]["block"], 2)       # run 1 spans 0..2400 s
        self.assertEqual(r2["patterns"]["block"], 2)       # run 2 spans 0..1800 s
        self.assertTrue(r2["stall"]["stalled"] and r2["stall"]["source"] == "log final state")
        self.assertTrue(r1["stall"]["stalled"])            # the same log line is inside run 1's window too: the log is one shared file
        self.assertEqual(rep["sets"]["A"]["summary"]["patterns"]["block"], {"total": 2, "per_run": 2.0})
        self.assertEqual(r1["wipe_labels"], {k: 0 for k in CS.LABEL_ORDER})
        self.assertEqual(rep["sets"]["B"]["summary"]["labels"]["status"], "ok")

    def test_log_needs_offset_and_patterns_need_log(self):
        d = self.dump()
        log = self.log([logline(1, "x")])
        rc, _, err = self.cli("--a", d, "--b", self.dump(), "--log", log)
        self.assertEqual(rc, 2)
        self.assertIn("--log-utc-offset-minutes", err)
        rc, _, err = self.cli("--a", d, "--b", self.dump(), "--count-log-pattern", "x=y")
        self.assertEqual(rc, 2)
        rc, _, err = self.cli("--a", d, "--b", self.dump(), "--log", log, "--log-utc-offset-minutes", TZ, "--count-log-pattern", "x=(")
        self.assertEqual(rc, 2)
        self.assertNotIn("Traceback", err)


class Significant(Base):
    def test_clear_difference_with_p_below_005(self):
        a = [self.dump(bosses=(644,)) for _ in range(8)]
        b = [self.dump() for _ in range(8)]
        rep = self.js("--a", *a, "--b", *b)
        self.assertLess(rep["comparison"]["fisher_exact_p_two_sided"], 0.05)
        self.assertIn("clear rate is higher in B", rep["verdict"][0])


class BadInput(Base):
    def test_empty_set_exits_2(self):
        rc, out, err = self.cli("--a", "--b", self.dump())
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("at least one dump directory", err)
        self.assertNotIn("Traceback", err)

    def test_missing_dir_and_duplicate_exit_2(self):
        d = self.dump()
        rc, _, err = self.cli("--a", self.tmp / "nope", "--b", d)
        self.assertEqual(rc, 2)
        self.assertIn("not a dump directory", err)
        rc, _, err = self.cli("--a", d, "--b", d)
        self.assertEqual(rc, 2)
        self.assertIn("listed twice", err)

    def test_all_runs_excluded_still_reports(self):
        rep = self.js("--a", self.dump(humans=1), "--b", self.dump())
        self.assertEqual(rep["sets"]["A"]["summary"]["counted"], 0)
        self.assertIn("no comparison", rep["verdict"][0])

    def test_participants_auto_without_record_exits_2(self):
        rc, _, err = self.cli("--a", self.dump(), "--b", self.dump(), "--participants", "auto")
        self.assertEqual(rc, 2)
        self.assertIn("participants", err)


if __name__ == "__main__":
    unittest.main()
