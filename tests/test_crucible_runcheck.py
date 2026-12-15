"""check-run: automatic PASS/FAIL/UNKNOWN for one run. The dumps are SYNTHETIC (same helpers as the runsummary tests);
these tests prove the decision logic and the CLI, not any real run."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from hearthcore.crucible import runcheck as RC  # noqa: E402
from hearthcore.crucible.__main__ import main  # noqa: E402
from hearthcore.crucible.telemetry import EVENT_TYPES, IMPLEMENTED_EVENTS  # noqa: E402
from test_crucible_dumpfile import write_dump  # noqa: E402
from test_crucible_runsummary import Builder, IDENT, TANK  # noqa: E402

FULL = sum(1 << i for i, n in enumerate(EVENT_TYPES) if n in IMPLEMENTED_EVENTS)
BOSSES = (644, 643, 1763, 646, 647, 639)


def mask_without(*names):
    return sum(1 << i for i, n in enumerate(EVENT_TYPES) if n in IMPLEMENTED_EVENTS and n not in names)


def build(attempt=1, *, mask=FULL, bosses=BOSSES, wipes=0, stalls=0, minutes=40, dropped=0, seq_max=None, humans=0, drop_counters=(),
          run_end=True, ident=IDENT, late_boss=None):
    b = Builder(attempt, mask=mask)
    b.rows[0]["detail"] = ident
    for i, e in enumerate(bosses):
        b.ev(60 * (i + 1), "boss_killed", TANK, e)
    for i in range(wipes):
        b.ev(30 + i, "party_wipe", TANK, 0, 0, "", (1.0, 2.0, 3.0))
    for i in range(stalls):
        b.ev(40 + i, "stuck_detected", TANK, 0, 0, "combat")
    if run_end:
        rows, counters = b.finish(minutes * 60, dropped=dropped, seq_max=seq_max)
    else:
        rows, counters = b.rows, [{"guid": 0, "counter_key": "_dropped_total", "value": dropped},
                                  {"guid": 0, "counter_key": "_seq_max", "value": len(b.rows)}]
    if late_boss is not None:  # a row after run_end (the counters then need to match)
        b.ev(minutes * 60 + 5, "boss_killed", TANK, late_boss)
        counters = [{**c, "value": len(rows)} if c["counter_key"] in ("_emitted", "_seq_max") else c for c in counters]
    counters = [c for c in counters if c["counter_key"] not in drop_counters]
    if humans is not None:
        counters.append({"guid": 0, "counter_key": "_humans_online_max", "value": humans})
    return rows, counters


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.n = 0

    def dump(self, **kw):
        self.n += 1
        return write_dump(self.tmp / f"d{self.n}", *build(self.n, **kw))

    def check(self, **kw):
        cli = {k: kw.pop(k) for k in ("max_wipes", "max_minutes") if k in kw}
        return RC.check_run(self.dump(**kw), **cli)

    def st(self, r, cid):
        return next(c for c in r["criteria"] if c["id"] == cid)["status"]

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["check-run", *map(str, args)])
        return rc, out.getvalue(), err.getvalue()


class Criteria(Base):
    def test_clean_run_passes_everything(self):
        r = self.check()
        self.assertEqual([c["status"] for c in r["criteria"]], ["PASS"] * 9)
        self.assertEqual((r["overall"], r["exit_code"]), ("PASS", 0))
        self.assertIn("rev=abc123", r["criteria"][0]["evidence"])
        self.assertEqual(r["max_wipes_source"], "default")

    def test_1_run_start_identity(self):
        self.assertEqual(self.st(self.check(ident="schema1"), 1), "UNKNOWN")  # legacy detail
        self.assertEqual(self.st(self.check(ident="schema1|rev=abc|core=x|realm=1"), 1), "UNKNOWN")  # no boot=

    def test_1_no_run_start_fails(self):
        rows, counters = build()
        rows = [r for r in rows if r["event_type"] != "run_start"]
        d = write_dump(self.tmp / "nors", rows, counters)
        r = RC.check_run(d)
        self.assertEqual((self.st(r, 1), r["overall"], r["exit_code"]), ("FAIL", "FAIL", 1))

    def test_2_run_end(self):
        r = self.check(run_end=False)
        self.assertEqual(self.st(r, 2), "FAIL")
        r = self.check(run_end=False, mask=mask_without("run_end"))
        self.assertEqual(self.st(r, 2), "UNKNOWN")

    def test_3_integrity(self):
        self.assertEqual(self.st(self.check(dropped=4), 3), "FAIL")
        self.assertEqual(self.st(self.check(seq_max=999), 3), "FAIL")
        self.assertEqual(self.st(self.check(drop_counters=("_seq_max",)), 3), "UNKNOWN")
        self.assertEqual(self.st(self.check(drop_counters=("_dropped_total", "_seq_max")), 3), "UNKNOWN")

    def test_4_humans(self):
        r = self.check(humans=2)
        self.assertEqual(self.st(r, 4), "FAIL")
        self.assertEqual(r["exit_code"], 1)
        self.assertIn("ONLINE is not the same as a human IN THE GROUP", r["criteria"][3]["note"])
        r = self.check(humans=None)
        self.assertEqual((self.st(r, 4), r["exit_code"]), ("UNKNOWN", 2))

    def test_5_bosses(self):
        r = self.check(bosses=(644, 643, 1763))
        self.assertEqual(self.st(r, 5), "FAIL")
        ev = r["criteria"][4]["evidence"]
        self.assertIn("Mr. Smite (646)", ev)
        self.assertIn("Edwin VanCleef (639)", ev)
        self.assertEqual(self.st(self.check(bosses=(644, 643, 1763), mask=mask_without("boss_killed")), 5), "UNKNOWN")
        self.assertEqual(self.st(self.check(bosses=(644,), dropped=2), 5), "UNKNOWN")  # a drop may hide a kill

    def test_5_kill_after_run_end_does_not_count_and_fails_2(self):
        r = self.check(bosses=BOSSES[:-1], late_boss=639)
        self.assertEqual(self.st(r, 5), "FAIL")
        self.assertIn("Edwin VanCleef (639)", r["criteria"][4]["evidence"])
        self.assertEqual(self.st(r, 2), "FAIL")
        self.assertEqual(r["exit_code"], 1)
        self.assertEqual(self.st(self.check(late_boss=639), 2), "FAIL")  # any late row fails 2

    def test_4_allow_humans_online_is_unknown_never_pass(self):
        r = RC.check_run(self.dump(humans=2), allow_humans_online=True)
        self.assertEqual((self.st(r, 4), r["overall"], r["exit_code"]), ("UNKNOWN", "UNKNOWN", 2))
        self.assertIn("human online on the server; group membership is not recorded", r["criteria"][3]["note"])
        r = RC.check_run(self.dump(humans=0), allow_humans_online=True)
        self.assertEqual(r["exit_code"], 0)
        r = RC.check_run(self.dump(humans=2, wipes=9), allow_humans_online=True)
        self.assertEqual(r["exit_code"], 1)

    def test_7_derived_stalled_state_is_unknown_when_bit_cleared(self):
        r = self.check(bosses=(), mask=mask_without("boss_killed"))
        self.assertEqual(r["criteria"][6]["evidence"], "stuck_detected=0 telemetry_state=stalled")
        self.assertEqual(self.st(r, 7), "UNKNOWN")
        self.assertEqual(self.st(self.check(bosses=(), mask=mask_without("stuck_detected")), 7), "UNKNOWN")
        self.assertEqual(self.st(self.check(bosses=(), mask=0), 7), "UNKNOWN")
        self.assertEqual(self.st(self.check(bosses=()), 7), "FAIL")  # bits set: derived state is trustworthy
        self.assertEqual(self.st(self.check(bosses=(), stalls=1, mask=mask_without("boss_killed")), 7), "FAIL")

    def test_6_wipes(self):
        self.assertEqual(self.st(self.check(wipes=2), 6), "PASS")
        self.assertEqual(self.st(self.check(wipes=3), 6), "FAIL")
        self.assertEqual(self.st(self.check(wipes=3, max_wipes=3), 6), "PASS")
        r = self.check(wipes=1, max_wipes=0)
        self.assertEqual((self.st(r, 6), r["max_wipes_source"]), ("FAIL", "given"))
        self.assertIn("default used", self.check()["criteria"][5]["threshold"])
        self.assertEqual(self.st(self.check(mask=mask_without("party_wipe")), 6), "UNKNOWN")
        self.assertEqual(self.st(self.check(dropped=1), 6), "UNKNOWN")  # lower bound only
        self.assertEqual(self.st(self.check(wipes=5, dropped=1), 6), "FAIL")

    def test_7_stall(self):
        self.assertEqual(self.st(self.check(stalls=1), 7), "FAIL")
        self.assertEqual(self.st(self.check(mask=mask_without("stuck_detected")), 7), "UNKNOWN")

    def test_8_duration(self):
        self.assertEqual(self.st(self.check(minutes=121), 8), "FAIL")
        self.assertEqual(self.st(self.check(minutes=121, max_minutes=180), 8), "PASS")
        self.assertEqual(self.st(self.check(minutes=30, max_minutes=20), 8), "FAIL")
        self.assertEqual(self.st(self.check(run_end=False), 8), "UNKNOWN")

    def test_9_cleared_bit_makes_dependents_unknown_not_pass(self):
        r = self.check(mask=mask_without("boss_killed"))
        self.assertEqual(self.st(r, 9), "UNKNOWN")
        self.assertIn("boss_killed", r["criteria"][8]["evidence"])
        self.assertEqual(r["overall"], "UNKNOWN")
        self.assertEqual(r["exit_code"], 2)

    def test_9_missing_mask_never_passes(self):
        r = self.check(mask=0, wipes=0, stalls=0)
        self.assertEqual(self.st(r, 9), "UNKNOWN")
        self.assertEqual((self.st(r, 6), self.st(r, 7)), ("UNKNOWN", "UNKNOWN"))
        self.assertEqual(r["exit_code"], 2)
        self.assertEqual(self.st(self.check(mask=0, stalls=2), 7), "FAIL")  # a present row proves itself

    def test_fail_beats_unknown(self):
        r = self.check(humans=None, wipes=9)
        self.assertEqual((r["overall"], r["exit_code"]), ("FAIL", 1))

    def test_overall_rule(self):
        self.assertEqual(RC.overall(["PASS", "UNKNOWN"]), "UNKNOWN")
        self.assertEqual(RC.overall(["PASS", "FAIL", "UNKNOWN"]), "FAIL")
        self.assertEqual(RC.overall([]), "UNKNOWN")

    def test_unknown_route_refused(self):
        with self.assertRaises(ValueError):
            RC.check_run(self.dump(), route="nope")


class Cli(Base):
    def test_exit_codes(self):
        self.assertEqual(self.cli(self.dump())[0], 0)
        self.assertEqual(self.cli(self.dump(wipes=3))[0], 1)
        self.assertEqual(self.cli(self.dump(humans=None))[0], 2)
        self.assertEqual(self.cli(self.tmp / "nothing")[0], 2)  # unreadable dump: cannot decide

    def test_flags(self):
        d = self.dump(wipes=3, minutes=90)
        self.assertEqual(self.cli(d, "--max-wipes", 3)[0], 0)
        self.assertEqual(self.cli(d, "--max-wipes", 3, "--max-minutes", 60)[0], 1)

    def test_markdown_output(self):
        rc, out, _ = self.cli(self.dump(humans=1))
        self.assertIn("check-run: FAIL (exit 1)", out)
        self.assertIn("| 4 | no human | FAIL | _humans_online_max=1 |", out)
        self.assertIn("does not prove the bots returned to normal play", out)

    def test_json_output(self):
        rc, out, _ = self.cli(self.dump(wipes=3), "--format", "json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["overall"], doc["exit_code"], len(doc["criteria"])), (1, "FAIL", 1, 9))
        c6 = doc["criteria"][5]
        self.assertEqual((c6["status"], c6["evidence"]), ("FAIL", "wipes=3"))
        self.assertIn("human_note", doc)

    def test_several_dirs_without_set_is_an_error(self):
        rc, _, err = self.cli(self.dump(), self.dump())
        self.assertEqual(rc, 1)
        self.assertIn("--set", err)

    def test_cli_allow_humans_online_flag_and_set(self):
        d = self.dump(humans=3)
        self.assertEqual(self.cli(d)[0], 1)
        self.assertEqual(self.cli(d, "--allow-humans-online")[0], 2)
        rc, out, _ = self.cli("--set", d, self.dump(), "--allow-humans-online", "--format", "json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["set"]["unknown"], doc["set"]["pass"]), (0, 1, 1))

    def test_set_of_three(self):
        ds = [self.dump(), self.dump(wipes=3), self.dump(humans=None)]
        rc, out, _ = self.cli("--set", *ds)
        self.assertEqual(rc, 0)
        self.assertIn("PASS 1 / FAIL 1 / UNKNOWN 1 of 3 runs", out)
        self.assertIn("Pass rate 33.3% (95% Wilson interval 6.1% to 79.2%", out)
        self.assertIn("n runs: this interval is wide; do not compare sets on fewer than 10 runs each", out)
        self.assertEqual(out.count("| PASS |") + out.count("| FAIL |") + out.count("| UNKNOWN |"), 3)

    def test_set_json_and_ten_runs_no_warning(self):
        ds = [self.dump() for _ in range(10)]
        rc, out, _ = self.cli("--set", *ds, "--format", "json")
        doc = json.loads(out)
        self.assertEqual((rc, doc["set"]["pass"], doc["set"]["runs"], doc["set"]["warning"]), (0, 10, 10, None))
        self.assertEqual(len(doc["runs"]), 10)
        rc, out, _ = self.cli("--set", ds[0], "--format", "json")
        self.assertIsNotNone(json.loads(out)["set"]["warning"])

    def test_set_unreadable_dump_exits_nonzero(self):
        rc, _, err = self.cli("--set", self.dump(), self.tmp / "nothing")
        self.assertEqual(rc, 1)
        self.assertIn("nothing", err)

    def test_summarize_run_json_still_works(self):
        s = RC.summarize_run(self.dump())
        self.assertEqual(s["integrity"]["humans_online_max"], 0)
        self.assertEqual(s["integrity"]["identity"]["rev"], "abc123")


if __name__ == "__main__":
    unittest.main()
