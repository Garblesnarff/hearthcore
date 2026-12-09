"""AutoResearch measurement logic: ABBA interleaving, paired statistics, outcome classification. No compiler."""
import math
import random
import unittest

from hearthcore.autoresearch import measure as m
from hearthcore.autoresearch.engine import decide_perf_stage


def synth(ratio, blocks=14, n_w=3, noise=0.01, seed=1, aa=False):
    rng = random.Random(seed)
    raw = []
    for b, w, label in m.schedule(blocks, n_w):
        drift = 1 + 0.02 * (b / blocks)                                  # slow drift that ABBA must cancel
        v = 100.0 * (w + 1) * drift * (ratio if label == "B" else 1.0) * (1 + rng.gauss(0, noise))
        raw.append([b, w, label, v])
    return m.summarize(raw, blocks, n_w, 0.05, 1000)


class Schedule(unittest.TestCase):
    def test_every_cell_is_abba_or_baab(self):
        s = m.schedule(6, 4)
        self.assertEqual(len(s), 6 * 4 * 4)
        for b in range(6):
            for w in range(4):
                labels = "".join(l for bb, ww, l in s if bb == b and ww == w)
                self.assertEqual(labels, "ABBA" if b % 2 == 0 else "BAAB")

    def test_runs_of_one_cell_are_adjacent_in_time(self):
        s = m.schedule(4, 3)
        for i in range(0, len(s), 4):
            self.assertEqual(len({(b, w) for b, w, _ in s[i:i + 4]}), 1)

    def test_balanced_positions_and_counts(self):
        s = m.schedule(10, 4)
        self.assertEqual(sum(l == "A" for *_, l in s), sum(l == "B" for *_, l in s))
        pos = {"A": 0, "B": 0}
        for i, (*_, l) in enumerate(s):
            if i % 4 == 0:
                pos[l] += 1
        self.assertEqual(pos["A"], pos["B"])             # each arm starts half of the cells

    def test_workload_order_rotates_and_is_deterministic(self):
        s = m.schedule(4, 4)
        firsts = [s[b * 16][1] for b in range(4)]
        self.assertEqual(len(set(firsts)), 4)
        self.assertEqual(s, m.schedule(4, 4))

    def test_run_pairs_calls_in_schedule_order_and_checks_checksums(self):
        seen = []

        def run(label, w):
            seen.append((label, w))
            return 10.0, "c%d" % w
        out = m.run_pairs(run, 2, 2)
        self.assertEqual(seen, [(l, w) for _, w, l in m.schedule(2, 2)])
        self.assertTrue(out["chk_consistent"])
        out = m.run_pairs(lambda l, w: (10.0, l), 2, 2)       # A and B disagree on the checksum
        self.assertFalse(out["chk_consistent"])


class Stats(unittest.TestCase):
    def test_true_speedup_is_recovered_and_drift_cancels(self):
        s = synth(0.80)
        self.assertAlmostEqual(s["agg"]["ratio"], 0.80, delta=0.02)
        self.assertLess(s["agg"]["hi"], 0.85)

    def test_aa_run_is_centred_on_one_and_gives_a_noise_floor(self):
        s = synth(1.0, noise=0.03)
        self.assertAlmostEqual(s["agg"]["ratio"], 1.0, delta=0.03)
        margin, floor = m.noise_margin(s, 0.03)
        self.assertGreaterEqual(margin, 0.03)
        self.assertGreaterEqual(margin, floor)
        self.assertGreater(floor, 0.0)

    def test_incomplete_cell_is_an_error(self):
        raw = [[b, w, l, 1.0] for b, w, l in m.schedule(6, 2)][:-1]
        with self.assertRaises(ValueError):
            m.summarize(raw, 6, 2, 0.05, 200)

    def test_non_finite_timing_is_refused(self):
        raw = [[b, w, l, (float("nan") if i == 3 else 1.0)] for i, (b, w, l) in enumerate(m.schedule(6, 2))]
        with self.assertRaises(ValueError):
            m.summarize(raw, 6, 2, 0.05, 200)


class Classification(unittest.TestCase):
    margin, tol = 0.05, 0.03

    def test_clear_win(self):
        v, _ = m.classify_perf(synth(0.80), self.margin, self.tol)
        self.assertEqual(v, "WIN")

    def test_clear_loss_or_no_gain_is_no_win(self):
        self.assertEqual(m.classify_perf(synth(1.00, noise=0.005), self.margin, self.tol)[0], "NO_WIN")
        self.assertEqual(m.classify_perf(synth(1.20), self.margin, self.tol)[0], "NO_WIN")

    def test_gain_inside_the_noise_is_inconclusive(self):
        v, why = m.classify_perf(synth(0.95, noise=0.04, seed=3), 0.05, self.tol)
        self.assertEqual(v, "INCONCLUSIVE", why)

    def test_one_slower_workload_blocks_a_win(self):
        raw = []
        for b, w, label in m.schedule(14, 3):
            r = 0.7 if w < 2 else 1.25
            raw.append([b, w, label, 100.0 * (r if label == "B" else 1.0)])
        s = m.summarize(raw, 14, 3, 0.05, 500)
        self.assertLess(s["agg"]["hi"], 0.95)                # the aggregate alone would win
        self.assertEqual(m.classify_perf(s, 0.05, 0.03)[0], "NO_WIN")

    def test_outcome_mapping_and_checksum_mismatch(self):
        self.assertEqual(decide_perf_stage(synth(0.8), 0.05, 0.03, True)["outcome"], "ACCEPTED")
        self.assertEqual(decide_perf_stage(synth(1.0, noise=0.005), 0.05, 0.03, True)["outcome"], "REJECTED")
        self.assertEqual(decide_perf_stage(synth(0.95, noise=0.04, seed=3), 0.05, 0.03, True)["outcome"], "INCONCLUSIVE")
        self.assertEqual(decide_perf_stage(synth(0.5), 0.05, 0.03, False)["outcome"], "INVALID_EQUIVALENCE")


if __name__ == "__main__":
    unittest.main()
