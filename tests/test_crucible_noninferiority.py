"""Non-significance is not non-inferiority (adversarial audit, concern 4).

SYNTHETIC numbers only: these tests prove the statistics and the guard, never a gameplay or performance result.
"""
import json
import math
import tempfile
import unittest
from pathlib import Path

from hearthcore.crucible.compare import MIN_RUNS_NONINF, compare_runs, noninferiority, t_quantile
from hearthcore.crucible.telemetry import load_telemetry_lenient


def run(cost, deaths, ok=True):
    return {"scenario_id": "s", "scenario_sha256": "x" * 64, "synthetic": True,
            "classification": "success" if ok else "legitimate_gameplay_failure",
            "points": [{"point": None, "metrics": [{"name": "tick_p99_ms", "value": cost},
                                                   {"name": "deaths", "value": deaths}]}]}


class StatsTests(unittest.TestCase):
    def test_t_quantile_table_values(self):
        self.assertAlmostEqual(t_quantile(0.95, 5), 2.015)
        self.assertAlmostEqual(t_quantile(0.975, 10), 2.228)
        self.assertGreater(t_quantile(0.95, 1.9), t_quantile(0.95, 5))      # df rounds DOWN: conservative
        self.assertTrue(math.isinf(t_quantile(0.9, 2)))                     # no safe value, no claim

    def test_rate_is_judged_by_the_wilson_based_interval_not_a_point(self):
        r = noninferiority([0.0] * 8, [0.0] * 8, margin=1.0, lower_better=True, rate=True)
        self.assertEqual(r["method"], "newcombe_wilson_one_sided")
        self.assertGreater(r["upper_bound"], 0.0)          # 0 of 8 does not prove a zero rate
        self.assertEqual(noninferiority([0.0] * 8, [0.0] * 8, margin=1.0, lower_better=True)["verdict"], "inconclusive")   # a value, not a rate

    def test_clearly_worse_is_candidate_worse(self):
        r = noninferiority([1, 2, 1, 2, 1, 2, 1, 2], [4, 5, 4, 5, 4, 5, 4, 5], margin=1.0, lower_better=True)
        self.assertEqual(r["verdict"], "candidate_worse")

    def test_noisy_small_experiment_is_inconclusive_not_non_inferior(self):
        a = [0, 4, 1, 5, 0, 6]
        b = [3, 7, 2, 8, 1, 9]            # worse on average, but too noisy to exclude the margin
        r = noninferiority(a, b, margin=2.0, lower_better=True)
        self.assertEqual(r["verdict"], "inconclusive")

    def test_higher_is_better_direction(self):
        wob = [-0.2, 0.1, 0.0, 0.2, -0.1, 0.0, 0.1, -0.1]
        self.assertEqual(noninferiority([100.0 + w for w in wob], [60.0 + w for w in wob], margin=10.0, lower_better=False)["verdict"], "candidate_worse")
        self.assertEqual(noninferiority([100.0 + w for w in wob], [140.0 + w for w in wob], margin=10.0, lower_better=False)["verdict"], "candidate_better")

    def test_margin_must_be_positive_and_predeclared(self):
        with self.assertRaises(ValueError):
            noninferiority([1.0, 1.0], [1.0, 1.0], margin=0.0, lower_better=True)

    def test_single_run_per_side_is_inconclusive(self):
        self.assertEqual(noninferiority([1.0], [1.0], margin=1.0, lower_better=True)["verdict"], "inconclusive")


class GenericGuardTests(unittest.TestCase):
    cheaper = staticmethod(lambda n, d: [run(100.0 - i * 0.2, d) for i in range(n)])
    baseline = staticmethod(lambda n, d: [run(200.0 + i * 0.2, d) for i in range(n)])

    def test_cost_win_without_margin_is_inconclusive(self):
        out = compare_runs(self.baseline(8, 0), self.cheaper(8, 0))
        self.assertEqual(out["guard"]["status"], "inconclusive", out["guard"])

    def test_cost_win_with_margin_and_power_is_ok(self):
        # 10 runs: deaths is 0 in every run (zero spread), which is judged only from 10 runs per side (ZERO_VARIANCE_MIN_N)
        out = compare_runs(self.baseline(10, 0), self.cheaper(10, 0), margins={"deaths": {"abs": 1.0}})
        self.assertEqual(out["guard"]["status"], "ok", out["guard"])

    def test_cost_win_with_severe_degradation_and_power_blocks(self):
        out = compare_runs(self.baseline(8, 0), self.cheaper(8, 5), margins={"deaths": {"abs": 1.0}})
        self.assertEqual(out["guard"]["status"], "block", out["guard"])

    def test_severe_degradation_without_power_is_not_ok_and_not_silent(self):
        out = compare_runs(self.baseline(4, 0), self.cheaper(4, 5), margins={"deaths": {"abs": 1.0}})
        row = next(r for r in out["metrics"] if r["metric"] == "deaths")
        self.assertEqual(row["verdict"], "insufficient_data")
        self.assertTrue(row["observed_degradation_beyond_margin"])
        self.assertEqual(out["guard"]["status"], "block")


class LenientLoaderTests(unittest.TestCase):
    def test_truncated_and_corrupt_telemetry_never_raises(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "telemetry.jsonl"
            good = json.dumps({"kind": "event", "seq": 1, "event_type": "run_start"})
            p.write_text(good + "\n{not json}\n" + good[:20], encoding="utf-8")
            r = load_telemetry_lenient(p)
        self.assertEqual(len(r["rows"]), 1)
        self.assertEqual(r["bad_lines"], 2)
        self.assertTrue(r["torn_tail"])

    def test_clean_file(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "telemetry.jsonl"
            p.write_text(json.dumps({"kind": "counter", "guid": 0, "counter_key": "_emitted", "value": 1}) + "\n", encoding="utf-8")
            r = load_telemetry_lenient(p)
        self.assertEqual((len(r["counters"]), r["bad_lines"], r["torn_tail"]), (1, 0, False))


if __name__ == "__main__":
    unittest.main()
