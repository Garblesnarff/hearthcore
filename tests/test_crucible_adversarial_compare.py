"""Adversarial regression tests for the Deadmines baseline-versus-candidate comparison.

SYNTHETIC inputs. They prove the comparison refuses to read noise, duplicates, shortcuts or taint as evidence.
"""
import hashlib
import tempfile
import unittest
from pathlib import Path

import crucible_adv_helpers as H

from hearthcore.crucible.deadmines import analyze_capture, compare_analyses
from hearthcore.crucible.deadmines_fixture import write_capture

CFG = hashlib.sha256(b"synthetic-fixture-config").hexdigest()


def fake(attempt, *, deaths=0.0, tick=30.0, success=True, build="synthetic-rev-a", cfg=CFG, validity="valid", synthetic=True,
         tel_sha=None, completion=600.0, extra=None):
    m = {"deaths": deaths, "party_wipes": 0, "pulls_without_healer": 0, "stuck_events": 0, "nav_failures": 0,
         "completion_time_sec": completion, "low_health_sample_share": 0.05, "low_mana_sample_share": 0.1,
         "spread_p95_yd": 10.0, "straggler_sample_share": 0.0, "max_dead_sec": 0.0, "lease_stalls": 0, "combat_stuck_lines": 0,
         "healer_not_ready_events": 0, "time_to_entry_sec": 20.0, "damage_done": 200000.0, "healing_done": 60000.0,
         "bosses_killed": 6, "distinct_route_bosses_killed": 6, "damage_per_member_sec": 100.0, "members_entered": 5,
         "tick_diff_p50_ms": tick, "tick_diff_p95_ms": tick, "tick_diff_p99_ms": tick, "tick_diff_max_ms": tick,
         "slow_tick_count": 1, "slow_tick_p95_ms": 80.0}
    m.update(extra or {})
    return {"experiment_id": "deadmines-autonomous", "capture": f"c{attempt}", "synthetic": synthetic, "validity": validity,
            "outcome_class": "success" if success else "legitimate_gameplay_failure", "full_autonomous_success": success,
            "problems": [], "metrics": m,
            "identity_summary": {"attempt_id": attempt, "scenario_id": "deadmines-autonomous", "build_revision": build,
                                 "config_hash": cfg, "channel_sha256": {"telemetry": tel_sha or f"{attempt:064x}"}}}


def side(start, n, **kw):
    return [fake(start + i, **{k: (v(i) if callable(v) else v) for k, v in kw.items()}) for i in range(n)]


class DuplicateTests(unittest.TestCase):
    def test_duplicate_attempt_ids_are_refused(self):
        base = side(1, 8)
        cand = side(8, 8, tick=20.0, build="synthetic-rev-b")      # attempt 8 appears on both sides
        r = compare_analyses(base, cand)
        self.assertEqual((r["guard"]["status"], r["guard_exit"]), ("invalid", 5))
        self.assertTrue(any("duplicate attempt id 8" in x for x in r["input_findings"]["invalid"]))

    def test_the_same_capture_submitted_twice_is_refused(self):
        base = side(1, 8)
        cand = side(100, 8, tick=20.0, build="synthetic-rev-b")
        cand[3]["identity_summary"]["channel_sha256"]["telemetry"] = base[2]["identity_summary"]["channel_sha256"]["telemetry"]
        r = compare_analyses(base, cand)
        self.assertEqual(r["guard_exit"], 5)
        self.assertTrue(any("same telemetry file" in x for x in r["input_findings"]["invalid"]))

    def test_one_capture_directory_listed_twice_on_real_captures(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        write_capture(f"{t.name}/a", seed=1, variant="completed")
        a = analyze_capture(f"{t.name}/a")
        r = compare_analyses([a] * 6, [a] * 6)
        self.assertEqual(r["guard_exit"], 5)

    def test_mixed_build_revisions_inside_one_side_are_refused(self):
        base = side(1, 8)
        base[4]["identity_summary"]["build_revision"] = "synthetic-rev-x"
        r = compare_analyses(base, side(100, 8, build="synthetic-rev-b"))
        self.assertEqual(r["guard_exit"], 5)

    def test_different_workload_configuration_between_sides_is_refused(self):
        r = compare_analyses(side(1, 8), side(100, 8, build="synthetic-rev-b", cfg=hashlib.sha256(b"other").hexdigest()))
        self.assertEqual(r["guard_exit"], 5)
        self.assertTrue(any("configuration" in x for x in r["input_findings"]["invalid"]))


class InputQualityTests(unittest.TestCase):
    def test_an_invalid_run_in_the_input_is_refused(self):
        base = side(1, 8)
        base[2]["validity"], base[2]["problems"] = "invalid", ["rows of another attempt"]
        r = compare_analyses(base, side(100, 8, build="synthetic-rev-b"))
        self.assertEqual(r["guard_exit"], 5)

    def test_an_inconclusive_run_makes_the_comparison_inconclusive_never_ok(self):
        cand = side(100, 8, build="synthetic-rev-b", tick=20.0)
        cand[1]["validity"], cand[1]["problems"] = "inconclusive", ["channel server_log failed"]
        r = compare_analyses(side(1, 8), cand)
        self.assertEqual((r["guard"]["status"], r["guard_exit"]), ("inconclusive", 3))

    def test_synthetic_taint_in_any_run_taints_the_whole_comparison(self):
        base = side(1, 8, synthetic=False)
        cand = side(100, 8, build="synthetic-rev-b", synthetic=False)
        cand[5]["synthetic"] = True
        r = compare_analyses(base, cand)
        self.assertTrue(r["synthetic"])
        self.assertFalse(r["counts_as_evidence"])
        self.assertIn("SYNTHETIC", r["banner"])

    def test_clean_genuine_input_counts_as_evidence_only_when_valid(self):
        r = compare_analyses(side(1, 8, synthetic=False), side(100, 8, build="synthetic-rev-b", synthetic=False))
        self.assertFalse(r["synthetic"])
        self.assertTrue(r["counts_as_evidence"])


class NoninferiorityTests(unittest.TestCase):
    def test_non_significance_is_not_non_inferiority(self):
        # candidate deaths average 1.5 higher than baseline (margin is 1.0) but the spread is wide: p is far above 0.05
        base = side(1, 8, deaths=lambda i: [0, 4, 1, 5, 0, 6, 2, 3][i])
        cand = side(100, 8, build="synthetic-rev-b", tick=20.0, deaths=lambda i: [2, 7, 2, 8, 1, 9, 4, 5][i])
        r = compare_analyses(base, cand)
        row = next(x for x in r["metrics"] if x["metric"] == "deaths")
        self.assertEqual(row["verdict"], "inconclusive", row)
        self.assertNotEqual(r["guard"]["status"], "ok")
        self.assertEqual(r["guard_exit"], 3)

    def test_clearly_equal_gameplay_with_enough_runs_is_ok(self):
        # 20 runs per side: 8 of 8 on both sides cannot exclude a 15-point drop in the success rate (Newcombe), 20 of 20 can
        r = compare_analyses(side(1, 20), side(100, 20, build="synthetic-rev-b", tick=20.0))
        self.assertEqual(r["guard"]["status"], "ok", r["guard"])

    def test_missing_metric_in_some_runs_is_inconclusive_not_dropped(self):
        cand = side(100, 8, build="synthetic-rev-b", tick=20.0)
        for c in cand[:2]:
            c["metrics"]["low_health_sample_share"] = None
        r = compare_analyses(side(1, 8), cand)
        row = next(x for x in r["metrics"] if x["metric"] == "low_health_sample_share")
        self.assertEqual(row["verdict"], "inconclusive")
        self.assertEqual(row["missing_candidate"], 2)
        self.assertNotEqual(r["guard_exit"], 0)

    def test_severe_degradation_with_too_few_runs_is_never_ok(self):
        # 3 runs: not even the cost win can reach p < 0.05 (exact permutation minimum 0.1), so nothing can be "ok" and the
        # observed degradation stays in the findings instead of vanishing.
        r = compare_analyses(side(1, 3), side(100, 3, build="synthetic-rev-b", tick=20.0, deaths=6.0))
        self.assertEqual(r["guard_exit"], 3)
        self.assertTrue(any("degraded" in f for f in r["guard"]["findings"]), r["guard"])
        row = next(x for x in r["metrics"] if x["metric"] == "deaths")
        self.assertEqual(row["verdict"], "insufficient_data")
        self.assertTrue(row["observed_degradation_beyond_margin"])
        # 4 runs: the cost win is provable (p = 2/70) and the underpowered degradation beyond the margin turns it into a block
        r = compare_analyses(side(1, 4), side(100, 4, build="synthetic-rev-b", tick=20.0, deaths=6.0))
        self.assertEqual(r["guard"]["status"], "block", r["guard"])

    def test_severe_degradation_with_enough_runs_is_flagged_worse(self):
        r = compare_analyses(side(1, 10), side(100, 10, build="synthetic-rev-b", tick=20.0, deaths=6.0))   # 10: zero spread is judged from n = 10
        self.assertEqual(r["guard"]["status"], "block")
        self.assertEqual(next(x for x in r["metrics"] if x["metric"] == "deaths")["verdict"], "candidate_worse")

    def test_metric_without_predeclared_margin_cannot_clear_a_cost_win(self):
        spec = __import__("hearthcore.crucible.deadmines", fromlist=["load_spec"]).load_spec()
        del spec["comparison"]["margins"]["deaths"]
        r = compare_analyses(side(1, 8), side(100, 8, build="synthetic-rev-b", tick=20.0), spec=spec)
        row = next(x for x in r["metrics"] if x["metric"] == "deaths")
        self.assertEqual((row["verdict"], row["reason"]), ("inconclusive", "no predeclared margin for this metric"))
        self.assertEqual(r["guard_exit"], 3)


class ShortcutTests(unittest.TestCase):
    def test_faster_completion_by_skipping_required_activities_is_not_an_improvement(self):
        base = side(1, 8, completion=600.0)
        cand = side(100, 8, build="synthetic-rev-b", success=False, completion=250.0, tick=20.0,
                    extra={"distinct_route_bosses_killed": 1, "bosses_killed": 1})
        r = compare_analyses(base, cand)
        self.assertTrue(r["correctness_regression"])
        row = next(x for x in r["metrics"] if x["metric"] == "completion_time_sec")
        self.assertEqual(row["n_candidate"], 0)                           # only full successes have a completion time
        self.assertTrue(row["conditional_on_full_autonomous_success"])
        self.assertEqual(r["guard"]["status"], "block")                   # cheaper, but the success rate collapsed
        self.assertEqual(next(x for x in r["metrics"] if x["metric"] == "full_autonomous_success_rate")["verdict"], "candidate_worse")

    def test_real_captures_that_skip_bosses_are_not_counted_as_faster_successes(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        runs = []
        for s in range(8):
            d = Path(t.name) / f"s{s}"
            write_capture(d, seed=s, variant="completed", attempt_id=500 + s)

            def skip(ev, ct):
                keep = {644, 643, 1763, 646, 647}
                ev[:] = [r for r in ev if not (r["event_type"] in ("boss_killed", "boss_engaged", "tank_pull") and r["val_a"] in keep)]
                for i, r in enumerate(sorted(ev, key=lambda r: r["seq"]), 1):
                    r["seq"] = i
            H.edit_rows(d, skip)
            runs.append(analyze_capture(d))
        self.assertTrue(all(not r["full_autonomous_success"] for r in runs))
        self.assertTrue(all(r["final_boss_completion"]["confirmed"] for r in runs))
        self.assertTrue(all(r["outcome_class"] != "success" for r in runs))


if __name__ == "__main__":
    unittest.main()
