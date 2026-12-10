import json
import tempfile
import unittest
from pathlib import Path

from hearthcore.crucible import logchannel
from hearthcore.crucible.__main__ import main
from hearthcore.crucible.deadmines import analyze_capture, compare_analyses, load_spec
from hearthcore.crucible.deadmines_fixture import write_capture


class LogChannelTests(unittest.TestCase):
    def test_master_log_formats(self):
        lines = [
            "2026-01-01 20:00:00 [CompanionCoop] Tankbot accepted native LFG proposal 9 for opp #3 (lfgId=6)",
            "2026-01-01 20:00:01 Companion Tankbot: lease end owner=trip dest=x reason=done outcome=ok dur=12s paused=0s fails=0",
            "2026-01-01 20:00:02 Companion Tankbot: lease stall owner=trip dest=x noProgressFor=30s fails=1 cooldownUntil=9",
            "2026-01-01 20:00:03 [Companion] wipe in instance 55 (last death: Dpsbot)",
            "2026-01-01 20:00:04 [CompanionCoop] Group 7 defeated final boss Edwin VanCleef (entry 639) on map 36 — starting loot grace",
            "2026-01-01 20:00:05 [Companion] Tankbot chain pull Rat (engaged 2, owner mana 40%)",
            "2026-01-01 20:00:06 [Companion] Healbot healer tether wait: reason=far healer=H dist=40.0 los=0",
            "2026-01-01 20:00:07 not a recognised line",
            "garbage without a timestamp",
        ]
        ev = logchannel.parse_playerbots_log(lines)
        self.assertEqual([e["kind"] for e in ev], ["lfg_accepted", "lease_end", "lease_stall", "wipe", "boss_kill",
                                                   "chain_pull", "tether_wait"])
        self.assertEqual(ev[1]["fields"]["outcome"], "ok")
        self.assertEqual(ev[4]["fields"]["entry"], "639")
        self.assertEqual(ev[5]["fields"]["owner_mana_pct"], "40")

    def test_tick_diff_and_slow_ticks(self):
        self.assertEqual(logchannel.parse_tick_diffs(["x Update time diff: 25, players 3", "nothing", "Update time diff:7"]), [25, 7])
        slow = logchannel.parse_slow_ticks(
            ["2026-01-01 20:00:00 [SlowTickBot] Bob total=120ms lease=1ms combat=5ms duty=0ms quest=0ms"])
        self.assertEqual(slow[0]["ms"], 120)

    def test_empty_inputs(self):
        self.assertEqual(logchannel.parse_live_positions(Path("/nonexistent/x.jsonl")), [])
        self.assertIsNone(logchannel.percentile([], 0.5))


class SpecTests(unittest.TestCase):
    def test_every_metric_declares_a_source(self):
        spec = load_spec()
        names = set()
        for st in spec["stages"]:
            for m in st["metrics"]:
                self.assertIn(m["source"], {"existing", "new", "missing"}, m["name"])
                self.assertTrue(m["channel"])
                names.add(m["name"])
        self.assertEqual(len(spec["stages"]), 10)
        self.assertIn("threat_table_samples", names)
        for st in spec["stages"]:
            for c in st["checks"]:
                self.assertIn(c["op"], {"ge", "le", "gt", "eq"})

    def test_metrics_computed_match_spec(self):
        with tempfile.TemporaryDirectory() as t:
            write_capture(t + "/c")
            res = analyze_capture(t + "/c")
        declared = {m["name"] for st in load_spec()["stages"] for m in st["metrics"]}
        computed = set(res["metrics"])
        self.assertFalse(declared - computed, declared - computed)
        # missing-by-design metrics never get a value
        for n in ("threat_table_samples", "ability_success_rate", "overheal_share", "decision_cost_us"):
            self.assertIsNone(res["metrics"][n])


class AnalysisTests(unittest.TestCase):
    def run_variant(self, variant):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        write_capture(t.name + "/c", variant=variant)
        return analyze_capture(t.name + "/c")

    def test_completed(self):
        r = self.run_variant("completed")
        self.assertEqual((r["completion_state"], r["outcome_class"]), ("completed", "success"))
        self.assertTrue(r["synthetic"])
        self.assertIn("SYNTHETIC", r["evidence_level"])
        self.assertEqual(r["metrics"]["distinct_route_bosses_killed"], 6)
        self.assertEqual({s["id"]: s["verdict"] for s in r["stages"]}["completion"], "pass")

    def test_wiped_and_partial(self):
        w = self.run_variant("wiped")
        self.assertEqual(w["completion_state"], "wiped")
        self.assertEqual(w["outcome_class"], "legitimate_gameplay_failure")
        self.assertEqual(w["metrics"]["party_wipes"], 1)
        self.assertEqual(self.run_variant("partial")["completion_state"], "partial")

    def test_empty_capture_is_no_evidence_not_zero(self):
        with tempfile.TemporaryDirectory() as t:
            r = analyze_capture(t)
        self.assertEqual((r["completion_state"], r["outcome_class"]), ("no_evidence", "missing_telemetry"))
        self.assertIsNone(r["metrics"]["deaths"])
        self.assertIsNone(r["metrics"]["tick_diff_p95_ms"])
        self.assertTrue(all(s["verdict"] == "no_evidence" for s in r["stages"]))

    def test_log_only_capture_keeps_telemetry_metrics_none(self):
        # CHANGED (adversarial audit, defect "final-boss kill alone establishes completion"): this test used to assert
        # completion_state == "completed" from one master log line. A log line is a claim, not evidence: with the telemetry
        # file gone the capture no longer matches its recorded hash, and a log line can never confirm a completion.
        with tempfile.TemporaryDirectory() as t:
            write_capture(t + "/c")
            (Path(t) / "c" / "telemetry.jsonl").unlink()
            r = analyze_capture(t + "/c")
        self.assertIsNone(r["metrics"]["deaths"])
        self.assertEqual(r["metrics"]["final_boss_kill_logged"], 1)
        self.assertNotEqual(r["completion_state"], "completed")
        self.assertNotEqual(r["outcome_class"], "success")
        self.assertFalse(r["final_boss_completion"]["confirmed"])
        self.assertIsNotNone(r["metrics"]["tick_diff_p95_ms"])


class CompareTests(unittest.TestCase):
    def runs(self, variant, n=8):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        out = []
        for s in range(n):
            write_capture(f"{t.name}/{s}", seed=s, variant=variant)
            out.append(analyze_capture(f"{t.name}/{s}"))
        return out

    def test_cheaper_same_gameplay_is_ok(self):
        # CHANGED (adversarial audit, defect "non-significance read as non-inferiority"): this used 4 runs per side and
        # reached "ok" because no gameplay metric differed SIGNIFICANTLY. With 4 runs nothing can differ significantly,
        # so "ok" was reachable by a candidate that is much worse. "ok" now needs a non-inferiority proof against the
        # predeclared margins (comparison block of stages.json), which needs min_runs_per_side (6). 8 runs per side here.
        # Round 3: 20 runs per side. 8 of 8 successes on both sides cannot exclude a 15-point drop (Newcombe interval).
        r = compare_analyses(self.runs("completed", 20), self.runs("cheap", 20))
        self.assertEqual(r["guard"]["status"], "ok", r["guard"])
        self.assertEqual(r["guard_exit"], 0)
        self.assertTrue(any(x["metric"].startswith("tick_diff") and x["verdict"] == "candidate_better" for x in r["metrics"]))
        gameplay = [x for x in r["metrics"] if x["kind"] == "gameplay"]
        self.assertTrue(all(x["verdict"] in {"non_inferior", "candidate_better"} for x in gameplay), gameplay)

    def test_four_runs_per_side_can_never_be_ok(self):
        r = compare_analyses(self.runs("completed", 4), self.runs("cheap", 4))
        self.assertEqual((r["guard"]["status"], r["guard_exit"]), ("inconclusive", 3), r["guard"])

    def test_cheaper_but_worse_is_blocked(self):
        r = compare_analyses(self.runs("completed"), self.runs("cheap_worse"))
        self.assertEqual(r["guard"]["status"], "block", r["guard"])
        self.assertEqual(r["guard_exit"], 4)

    def test_too_few_runs_is_inconclusive(self):
        r = compare_analyses(self.runs("completed", 2), self.runs("cheap", 2))
        self.assertTrue(all(x["verdict"] == "insufficient_data" for x in r["metrics"]))
        self.assertEqual((r["guard"]["status"], r["guard_exit"]), ("inconclusive", 3))
        self.assertIn("SYNTHETIC", r["banner"])

    def test_success_rate_drop_is_flagged(self):
        r = compare_analyses(self.runs("completed"), self.runs("wiped"))
        self.assertTrue(r["correctness_regression"])


class CliTests(unittest.TestCase):
    def test_cli_analyze_and_compare(self):
        with tempfile.TemporaryDirectory() as t:
            for v in ("completed", "cheap_worse"):
                for s in range(4):
                    write_capture(f"{t}/{v}{s}", seed=s, variant=v)
            self.assertEqual(main(["deadmines-analyze", f"{t}/completed0", "--out", t + "/out"]), 0)
            self.assertTrue(json.loads((Path(t) / "out" / "analysis.json").read_text())["synthetic"])
            rc = main(["deadmines-compare", "--baseline"] + [f"{t}/completed{s}" for s in range(4)]
                      + ["--candidate"] + [f"{t}/cheap_worse{s}" for s in range(4)])
            self.assertEqual(rc, 4)


if __name__ == "__main__":
    unittest.main()
