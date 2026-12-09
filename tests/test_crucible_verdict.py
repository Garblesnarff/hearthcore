"""Verdict discipline and the frozen evaluator (Lane C). SYNTHETIC numbers: they prove the decision rules only."""
import hashlib
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from hearthcore.crucible import verdict as V  # noqa: E402
from hearthcore.crucible.compare import perm_pvalue  # noqa: E402
from hearthcore.crucible.evidence import validate_bundle, write_bundle  # noqa: E402
from hearthcore.crucible.executors import SyntheticExecutor  # noqa: E402
from hearthcore.crucible.runner import run_scenario  # noqa: E402
from hearthcore.crucible.spec import load_scenario  # noqa: E402

CFG = hashlib.sha256(b"cfg").hexdigest()
PLAN = V.Plan(V.MetricPlan("deaths", margin_abs=1.0, lower_better=True), (), 6, 0.05)


def runs(values, *, rev, first_id, prov="live", assisted=False, valid=True, conclusive=True, cfg=CFG):
    return [V.RunSummary(first_id + i, rev, cfg, prov, {"deaths": v}, valid, conclusive, assisted) for i, v in enumerate(values)]


def decide(b, c, plan=PLAN, **kw):
    return V.decide(b, c, plan, check_evaluator=False, **kw)


A = [5, 6, 5, 6, 5, 6, 5, 6]


class FiveVerdicts(unittest.TestCase):
    def test_only_five_verdicts_exist(self):
        self.assertEqual(V.VERDICTS, ("SUPERIOR", "NON_INFERIOR", "INFERIOR", "INCONCLUSIVE", "INVALID"))

    def test_superior(self):
        r = decide(runs(A, rev="rev-aaaaaaa", first_id=1), runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101))
        self.assertEqual(r["verdict"], "SUPERIOR")
        self.assertTrue(r["counts_as_evidence"])

    def test_non_inferior_only_when_the_interval_stays_inside_the_declared_margin(self):
        r = decide(runs(A, rev="rev-aaaaaaa", first_id=1), runs([5, 6, 5, 6, 5, 6, 5, 6], rev="rev-bbbbbbb", first_id=101))
        self.assertEqual(r["verdict"], "NON_INFERIOR")
        self.assertLess(r["metrics"][0]["upper_bound"], 1.0)

    def test_inferior(self):
        r = decide(runs(A, rev="rev-aaaaaaa", first_id=1), runs([9, 10, 9, 10, 9, 10, 9, 10], rev="rev-bbbbbbb", first_id=101))
        self.assertEqual(r["verdict"], "INFERIOR")

    def test_no_verdict_other_than_the_five_ever_escapes(self):
        for cand in ([1] * 8, A, [9] * 8, [0, 20] * 4, [5, 5]):
            r = decide(runs(A, rev="rev-aaaaaaa", first_id=1), runs(cand, rev="rev-bbbbbbb", first_id=101))
            self.assertIn(r["verdict"], V.VERDICTS)


class SmallSamplesAndOverlap(unittest.TestCase):
    def test_small_samples_are_inconclusive_even_when_the_numbers_are_identical(self):
        for n in (1, 2, 3, 5):
            with self.subTest(n=n):
                r = decide(runs([5] * n, rev="rev-aaaaaaa", first_id=1), runs([5] * n, rev="rev-bbbbbbb", first_id=101))
                self.assertEqual(r["verdict"], "INCONCLUSIVE")
                self.assertIn("fewer than 6", r["reasons"][0])

    def test_small_sample_that_looks_much_worse_is_still_not_called_inferior(self):
        r = decide(runs([5, 5, 5], rev="rev-aaaaaaa", first_id=1), runs([50, 50, 50], rev="rev-bbbbbbb", first_id=101))
        self.assertEqual(r["verdict"], "INCONCLUSIVE")

    def test_overlapping_interval_is_inconclusive_never_equivalent(self):
        base = [0, 10, 0, 10, 0, 10]
        cand = [0, 10, 0, 10, 0, 10]
        p = perm_pvalue([float(x) for x in base], [float(x) for x in cand])
        self.assertGreater(p, 0.5)                           # "no significant difference" ...
        r = decide(runs(base, rev="rev-aaaaaaa", first_id=1), runs(cand, rev="rev-bbbbbbb", first_id=101))
        self.assertEqual(r["verdict"], "INCONCLUSIVE")       # ... is not equivalence
        self.assertNotIn(r["verdict"], ("NON_INFERIOR", "SUPERIOR"))
        self.assertIn("overlaps the margin", r["metrics"][0]["reason"])

    def test_interval_that_straddles_the_margin_is_inconclusive_not_inferior(self):
        r = decide(runs([5, 6, 5, 6, 5, 6], rev="rev-aaaaaaa", first_id=1), runs([4, 9, 5, 8, 4, 10], rev="rev-bbbbbbb", first_id=101))
        self.assertEqual(r["verdict"], "INCONCLUSIVE")

    def test_zero_margin_cannot_show_anything(self):
        plan = V.Plan(V.MetricPlan("deaths", margin_abs=0.0), (), 6, 0.05)
        r = decide(runs(A, rev="rev-aaaaaaa", first_id=1), runs(A, rev="rev-bbbbbbb", first_id=101), plan)
        self.assertEqual(r["verdict"], "INCONCLUSIVE")

    def test_a_guard_metric_that_is_inconclusive_blocks_superiority(self):
        plan = V.Plan(V.MetricPlan("deaths", margin_abs=1.0), (V.MetricPlan("stuck", margin_abs=1.0),), 6, 0.05)
        b = [V.RunSummary(i, "rev-aaaaaaa", CFG, "live", {"deaths": d, "stuck": s}) for i, (d, s) in enumerate(zip(A, [0, 8] * 4))]
        c = [V.RunSummary(100 + i, "rev-bbbbbbb", CFG, "live", {"deaths": d, "stuck": s}) for i, (d, s) in enumerate(zip([1, 2] * 4, [0, 8] * 4))]
        r = decide(b, c, plan)
        self.assertEqual(r["verdict"], "INCONCLUSIVE")
        self.assertEqual([m["verdict"] for m in r["metrics"]], ["SUPERIOR", "INCONCLUSIVE"])

    def test_a_confident_regression_in_one_guard_wins_over_inconclusive_elsewhere(self):
        plan = V.Plan(V.MetricPlan("deaths", margin_abs=1.0), (V.MetricPlan("stuck", margin_abs=1.0),), 6, 0.05)
        b = [V.RunSummary(i, "rev-aaaaaaa", CFG, "live", {"deaths": d, "stuck": s}) for i, (d, s) in enumerate(zip(A, [1, 2] * 4))]
        c = [V.RunSummary(100 + i, "rev-bbbbbbb", CFG, "live", {"deaths": d, "stuck": s}) for i, (d, s) in enumerate(zip([0, 12] * 4, [9, 10] * 4))]
        self.assertEqual(decide(b, c, plan)["verdict"], "INFERIOR")


class MissingIsNotZero(unittest.TestCase):
    def test_a_missing_metric_makes_the_verdict_inconclusive_and_is_not_dropped(self):
        b = runs(A, rev="rev-aaaaaaa", first_id=1)
        c = runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101)
        c[3].metrics["deaths"] = None
        r = decide(b, c)
        self.assertEqual(r["verdict"], "INCONCLUSIVE")
        self.assertEqual(r["metrics"][0]["missing"], 1)
        self.assertEqual(r["n_candidate"], 8)                # the run is still counted, not silently removed

    def test_counterfactual_zero_would_have_flattered_the_candidate(self):
        b = runs(A, rev="rev-aaaaaaa", first_id=1)
        c = runs([5, 6, 5, 6, 5, 6, 5, 6], rev="rev-bbbbbbb", first_id=101)
        for i in (0, 2, 4, 6):
            c[i].metrics["deaths"] = None
        self.assertEqual(decide(b, c)["verdict"], "INCONCLUSIVE")
        for i in (0, 2, 4, 6):
            c[i].metrics["deaths"] = 0                       # what a careless 'None -> 0' would do
        self.assertEqual(decide(b, c)["verdict"], "SUPERIOR")

    def test_conditional_metric_uses_only_successful_runs_and_needs_some(self):
        plan = V.Plan(V.MetricPlan("t", margin_abs=60.0, conditional_on="ok"), (), 6, 0.05)
        b = [V.RunSummary(i, "rev-aaaaaaa", CFG, "live", {"t": 600.0 + i, "ok": 1}) for i in range(7)]
        c = [V.RunSummary(100 + i, "rev-bbbbbbb", CFG, "live", {"t": None, "ok": 0}) for i in range(7)]
        r = decide(b, c, plan)
        self.assertEqual(r["verdict"], "INCONCLUSIVE")
        self.assertIn("no run succeeded", r["metrics"][0]["reason"])


class InvalidInputs(unittest.TestCase):
    def setUp(self):
        self.b = runs(A, rev="rev-aaaaaaa", first_id=1)
        self.c = runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101)

    def invalid(self, b, c, needle, plan=PLAN):
        r = decide(b, c, plan)
        self.assertEqual(r["verdict"], "INVALID", r)
        self.assertTrue(any(needle in x for x in r["reasons"]), r["reasons"])
        return r

    def test_synthetic_and_live_are_never_pooled_or_compared(self):
        self.c[2].provenance = "synthetic"
        self.invalid(self.b, self.c, "mixed")

    def test_all_synthetic_is_computed_but_never_evidence(self):
        for r in self.b + self.c:
            r.provenance = "synthetic"
        r = decide(self.b, self.c)
        self.assertEqual(r["verdict"], "SUPERIOR")
        self.assertFalse(r["counts_as_evidence"])
        self.assertTrue(r["synthetic"])
        self.assertIn("never gameplay evidence", " ".join(r["reasons"]))

    def test_candidate_and_baseline_need_distinct_build_identities(self):
        for r in self.c:
            r.build_revision = "rev-aaaaaaa"
        self.invalid(self.b, self.c, "self-comparison")

    def test_a_missing_or_too_short_build_identity_is_invalid(self):
        self.c[0].build_revision = None
        self.invalid(self.b, self.c, "no recorded build identity")
        self.c[0].build_revision = "abc"
        self.invalid(self.b, self.c, "no recorded build identity")

    def test_mixed_builds_inside_one_side(self):
        self.b[1].build_revision = "rev-zzzzzzz"
        self.invalid(self.b, self.c, "more than one build revision")

    def test_different_configuration_between_sides(self):
        for r in self.c:
            r.config_hash = hashlib.sha256(b"other").hexdigest()
        self.invalid(self.b, self.c, "configuration hash")

    def test_duplicate_attempt_ids(self):
        self.c[0].attempt_id = self.b[0].attempt_id
        self.invalid(self.b, self.c, "unique")

    def test_an_invalid_run_makes_the_comparison_invalid(self):
        self.c[5].valid = False
        self.c[5].problems = ["rows from two runs"]
        self.invalid(self.b, self.c, "integrity INVALID")

    def test_empty_side(self):
        self.invalid(self.b, [], "both sides")

    def test_unknown_provenance_label(self):
        for r in self.b + self.c:
            r.provenance = "staging"
        self.invalid(self.b, self.c, "unknown provenance")


class AssistedAndInconclusiveRuns(unittest.TestCase):
    def test_assisted_runs_leave_the_unattended_set_and_are_listed(self):
        b = runs(A, rev="rev-aaaaaaa", first_id=1)
        c = runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101)
        for r in c[:3]:
            r.assisted = True
        r = decide(b, c)
        self.assertEqual(r["verdict"], "INCONCLUSIVE")       # 5 unattended runs left < 6
        self.assertEqual(r["n_candidate"], 5)
        self.assertEqual(len(r["excluded"]), 3)

    def test_assisted_baseline_runs_are_excluded_too(self):
        b = runs(A, rev="rev-aaaaaaa", first_id=1)
        c = runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101)
        for r in b[:3]:
            r.assisted = True
        r = decide(b, c)
        self.assertEqual((r["verdict"], r["n_baseline"], r["n_candidate"]), ("INCONCLUSIVE", 5, 8))

    def test_undeclared_assistance_is_excluded_like_assisted(self):
        b = runs(A, rev="rev-aaaaaaa", first_id=1)
        c = runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101)
        c[0].assisted = None
        r = decide(b, c)
        self.assertEqual(r["n_candidate"], 7)
        self.assertIn("undeclared", r["excluded"][0])

    def test_assisted_runs_cannot_rescue_a_comparison(self):
        b = runs(A, rev="rev-aaaaaaa", first_id=1)
        c = runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101)
        for r in c:
            r.assisted = True
        self.assertEqual(decide(b, c)["verdict"], "INCONCLUSIVE")

    def test_an_inconclusive_run_makes_the_comparison_inconclusive(self):
        b = runs(A, rev="rev-aaaaaaa", first_id=1)
        c = runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101, conclusive=False)
        self.assertEqual(decide(b, c)["verdict"], "INCONCLUSIVE")


class FrozenEvaluator(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lock = Path(self.tmp.name) / "lock.json"
        self.b = runs(A, rev="rev-aaaaaaa", first_id=1)
        self.c = runs([1, 2, 1, 2, 1, 2, 1, 2], rev="rev-bbbbbbb", first_id=101)

    def test_without_a_lock_the_comparison_is_invalid_and_records_the_hash(self):
        with mock.patch.object(V, "LOCK_PATH", self.lock):
            r = V.decide(self.b, self.c, PLAN)
        self.assertEqual(r["verdict"], "INVALID")
        self.assertIn("not frozen", r["reasons"][0])
        self.assertEqual(len(r["evaluator_sha256"]), 64)

    def test_with_a_matching_lock_the_verdict_carries_the_hash(self):
        with mock.patch.object(V, "LOCK_PATH", self.lock):
            V.write_lock("test freeze")
            r = V.decide(self.b, self.c, PLAN)
        self.assertEqual(r["verdict"], "SUPERIOR")
        self.assertTrue(r["evaluator_frozen"])
        self.assertEqual(r["evaluator_sha256"], V.evaluator_sha256())

    def test_a_lock_for_other_code_makes_the_comparison_invalid(self):
        self.lock.write_text(json.dumps({"sha256": "0" * 64}))
        with mock.patch.object(V, "LOCK_PATH", self.lock):
            r = V.decide(self.b, self.c, PLAN)
        self.assertEqual(r["verdict"], "INVALID")

    def test_a_refreeze_needs_a_reason(self):
        with self.assertRaises(ValueError):
            V.write_lock("  ", self.lock)

    def test_any_change_to_an_evaluator_file_changes_the_hash(self):
        copy_root = Path(self.tmp.name) / "tree"
        for rel in V.EVALUATOR_FILES:
            (copy_root / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / rel, copy_root / rel)
        before = V.evaluator_sha256(copy_root)
        self.assertEqual(before, V.evaluator_sha256())
        for rel in V.EVALUATOR_FILES:
            with self.subTest(rel):
                p = copy_root / rel
                orig = p.read_bytes()
                p.write_bytes(orig + b"\n ")
                self.assertNotEqual(V.evaluator_sha256(copy_root), before)
                p.write_bytes(orig)
        # line endings are normalised: a CRLF checkout does not change the hash
        p = copy_root / V.EVALUATOR_FILES[0]
        p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
        self.assertEqual(V.evaluator_sha256(copy_root), before)

    def test_committed_lock_matches_the_code_in_this_tree(self):
        st = V.evaluator_status()
        self.assertTrue(st["frozen"], "evaluator changed without a re-freeze: python -m hearthcore.crucible evaluator --write-lock --reason '...'")

    def test_every_bundle_records_the_frozen_hash_and_validation_catches_a_different_one(self):
        s = load_scenario(ROOT / "experiments" / "scenarios" / "tank-pull-healer-ready.json")
        r = run_scenario(s, SyntheticExecutor(), profile={"label": "x"})
        with tempfile.TemporaryDirectory() as t:
            d = write_bundle(r, s, t)
            m = json.loads((d / "manifest.json").read_text())
            self.assertEqual(m["evaluator_sha256"], V.evaluator_sha256())
            self.assertEqual(validate_bundle(d), [])
            m["evaluator_sha256"] = "1" * 64
            (d / "manifest.json").write_text(json.dumps(m))
            self.assertTrue(any("differs from the frozen evaluator" in e for e in validate_bundle(d)))
            del m["evaluator_sha256"]
            (d / "manifest.json").write_text(json.dumps(m))
            self.assertTrue(any("no evaluator_sha256" in e for e in validate_bundle(d)))


class DeadminesWiring(unittest.TestCase):
    """compare_analyses returns a verdict too, built from the same decision code."""

    def test_compare_analyses_carries_one_of_five_verdicts_and_the_hash(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_crucible_adversarial_compare import side
        from hearthcore.crucible.deadmines import compare_analyses
        r = compare_analyses(side(1, 8), side(100, 8, tick=20.0, build="synthetic-rev-b"))
        self.assertIn(r["verdict"], V.VERDICTS)
        self.assertEqual(r["evaluator_sha256"], V.evaluator_sha256())
        inv = compare_analyses(side(1, 8), side(100, 8, build="synthetic-rev-a"))   # same build both sides
        self.assertEqual(inv["verdict"], "INVALID")
        self.assertEqual(inv["guard_exit"], 5)
        self.assertTrue(any("self-comparison" in x for x in inv["input_findings"]["invalid"]))

    def test_mixed_synthetic_and_live_analyses_are_invalid_in_the_legacy_path_too(self):
        sys.path.insert(0, str(ROOT / "tests"))
        from test_crucible_adversarial_compare import side
        from hearthcore.crucible.deadmines import compare_analyses
        base = side(1, 8)
        cand = side(100, 8, build="synthetic-rev-b")
        cand[0]["synthetic"] = False
        r = compare_analyses(base, cand)
        self.assertEqual((r["verdict"], r["guard_exit"]), ("INVALID", 5))
        self.assertTrue(any("mixed" in x for x in r["input_findings"]["invalid"]))


if __name__ == "__main__":
    unittest.main()
