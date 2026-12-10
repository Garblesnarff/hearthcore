"""Verdicts for rates and zero-variance samples (Lane C). SYNTHETIC numbers: they prove the decision rules only.

Method of record: rates use the Newcombe hybrid score interval (two Wilson intervals), one-sided at alpha 0.05;
continuous metrics use Welch with a table t quantile, and refuse to judge a zero-variance side below 10 runs."""
import hashlib
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hearthcore.crucible import verdict as V  # noqa: E402
from hearthcore.crucible.compare import newcombe_difference, noninferiority, wilson_interval  # noqa: E402

CFG = hashlib.sha256(b"cfg").hexdigest()
RATE = V.Plan(V.MetricPlan("full_autonomous_success", margin_abs=0.15, lower_better=False, rate=True), (), 6, 0.05)
TIME = V.Plan(V.MetricPlan("completion_time_sec", margin_abs=30.0, lower_better=True), (), 6, 0.05)


def side(metric, values, rev, first):
    return [V.RunSummary(first + i, rev, CFG, "live", {metric: float(v)}) for i, v in enumerate(values)]


def outcomes(k, n):
    return [1] * k + [0] * (n - k)


def verdict(plan, metric, a, b):
    return V.decide(side(metric, a, "rev-aaaaaaa", 1), side(metric, b, "rev-bbbbbbb", 1001), plan, check_evaluator=False)


class RateVerdicts(unittest.TestCase):
    M = "full_autonomous_success"

    def v(self, ka, na, kb, nb):
        return verdict(RATE, self.M, outcomes(ka, na), outcomes(kb, nb))

    def test_six_of_six_on_both_sides_is_inconclusive_not_non_inferior(self):
        r = self.v(6, 6, 6, 6)
        self.assertEqual(r["verdict"], "INCONCLUSIVE")
        self.assertGreater(r["metrics"][0]["upper_bound"], 0.15)      # the margin is NOT excluded
        self.assertEqual(r["metrics"][0]["method"], "newcombe_wilson_one_sided")

    def test_zero_of_six_on_both_sides_is_inconclusive(self):
        self.assertEqual(self.v(0, 6, 0, 6)["verdict"], "INCONCLUSIVE")

    def test_zero_of_five_on_both_sides_is_inconclusive_by_minimum_runs(self):
        r = self.v(0, 5, 0, 5)
        self.assertEqual(r["verdict"], "INCONCLUSIVE")
        self.assertIn("fewer than 6", r["reasons"][0])

    def test_thirty_of_thirty_on_both_sides_reports_its_interval(self):
        r = self.v(30, 30, 30, 30)
        m = r["metrics"][0]
        # one-sided 95% Newcombe interval of (baseline - candidate): wide enough to be honest, narrow enough to exclude 0.15
        self.assertAlmostEqual(m["upper_bound"], 0.0830, places=3)
        self.assertAlmostEqual(m["lower_bound"], -0.0830, places=3)
        self.assertLess(m["upper_bound"], 0.15)
        self.assertEqual(r["verdict"], "NON_INFERIOR")

    def test_twenty_eight_of_thirty_against_five_of_thirty_is_inferior(self):
        r = self.v(28, 30, 5, 30)
        self.assertEqual(r["verdict"], "INFERIOR")
        self.assertGreater(r["metrics"][0]["lower_bound"], 0.15)

    def test_five_of_thirty_against_twenty_eight_of_thirty_is_superior(self):
        r = self.v(5, 30, 28, 30)
        self.assertEqual(r["verdict"], "SUPERIOR")
        self.assertLess(r["metrics"][0]["upper_bound"], 0.0)


class IntervalProperties(unittest.TestCase):
    def test_wilson_does_not_collapse_at_the_edges(self):
        for k, n in ((0, 6), (6, 6), (0, 30), (30, 30)):
            lo, hi = wilson_interval(k, n, 1.645)
            self.assertLess(lo, hi)
        self.assertAlmostEqual(wilson_interval(6, 6, 1.96)[0], 0.6097, places=3)       # textbook value

    def test_newcombe_matches_a_worked_example(self):
        # Newcombe (1998) example: 56/70 vs 48/80, two-sided 95% => (0.0524, 0.3339)
        d, lo, hi = newcombe_difference(56, 70, 48, 80, 1.96)
        self.assertAlmostEqual(d, 0.2, places=3)
        self.assertAlmostEqual(lo, 0.0524, places=3)
        self.assertAlmostEqual(hi, 0.3339, places=3)

    def test_direction_for_a_lower_is_better_rate(self):
        r = noninferiority(outcomes(25, 30), outcomes(5, 30), margin=0.15, lower_better=True, rate=True)       # candidate rate is far lower
        self.assertEqual(r["verdict"], "candidate_better")


class ContinuousZeroVariance(unittest.TestCase):
    M = "completion_time_sec"

    def test_identical_completion_times_at_n6_are_inconclusive(self):
        r = verdict(TIME, self.M, [600.0] * 6, [600.0] * 6)
        self.assertEqual(r["verdict"], "INCONCLUSIVE")
        self.assertIn("zero variance", r["reasons"][0])

    def test_zero_variance_on_one_side_below_the_threshold_is_inconclusive(self):
        r = noninferiority([600.0] * 8, [598, 603, 601, 599, 602, 600, 597, 604], margin=30.0, lower_better=True)
        self.assertEqual(r["verdict"], "inconclusive")

    def test_zero_spread_on_both_sides_at_n10_is_judged_on_the_difference_and_flagged(self):
        r = noninferiority([600.0] * 10, [600.0] * 10, margin=30.0, lower_better=True)
        self.assertEqual((r["verdict"], r["zero_spread"]), ("non_inferior", True))
        self.assertEqual(noninferiority([600.0] * 10, [900.0] * 10, margin=30.0, lower_better=True)["verdict"], "candidate_worse")
        self.assertEqual(noninferiority([600.0] * 9, [600.0] * 9, margin=30.0, lower_better=True)["verdict"], "inconclusive")   # below the threshold

    def test_a_point_estimate_beyond_the_margin_is_flagged_for_the_guard(self):
        r = noninferiority([600.0] * 6, [900.0] * 6, margin=30.0, lower_better=True)
        self.assertEqual(r["verdict"], "inconclusive")
        self.assertTrue(r["observed_degradation_beyond_margin"])

    def test_a_share_metric_that_is_zero_every_run_is_not_read_as_a_rate(self):
        r = noninferiority([0.0] * 20, [0.0] * 20, margin=0.05, lower_better=True)       # rate=False: a measured value, zero spread
        self.assertEqual((r["method"], r["verdict"], r["zero_spread"]), ("welch_t", "non_inferior", True))
        with self.assertRaises(ValueError):
            noninferiority([0.0, 0.5] * 5, [0.0, 0.5] * 5, margin=0.1, lower_better=True, rate=True)

    def test_noisy_continuous_data_still_gets_a_welch_interval(self):
        a = [600, 610, 590, 605, 595, 600, 608, 592]
        r = noninferiority(a, [x + 1 for x in a], margin=30.0, lower_better=True)
        self.assertEqual((r["method"], r["verdict"]), ("welch_t", "non_inferior"))


if __name__ == "__main__":
    unittest.main()
