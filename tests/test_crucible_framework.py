"""Crucible: spec validation, classification, determinism, evidence bundles and comparison.

All executions here are SYNTHETIC. They test the framework, never gameplay.
"""
import copy
import json
import tempfile
import unittest
from pathlib import Path

from hearthcore.crucible import OUTCOMES, SYNTHETIC_BANNER
from hearthcore.crucible.compare import compare_runs, perm_pvalue
from hearthcore.crucible.evidence import validate_bundle, write_bundle
from hearthcore.crucible.executors import NativeExecutor, SyntheticExecutor
from hearthcore.crucible.ingest import ingest_capture
from hearthcore.crucible.runner import run_scenario
from hearthcore.crucible.spec import SpecError, load_scenario, load_suite, validate_scenario

ROOT = Path(__file__).resolve().parents[1]
SCEN = ROOT / "experiments" / "scenarios"
PROF = ROOT / "experiments" / "profiles"
FIXED = {"hearthcore_sha": "test", "label": "t"}


def sc(name):
    return load_scenario(SCEN / f"{name}.json")


def prof(name, **extra):
    p = json.loads((PROF / f"{name}.json").read_text())
    p.update(hearthcore_sha="test", **extra)
    return p


class SpecTests(unittest.TestCase):
    def test_all_eight_fixtures_valid(self):
        suite = load_suite(SCEN)
        self.assertEqual(len(suite), 8)

    def test_unsafe_safety_block_rejected(self):
        s = copy.deepcopy(sc("hunter-ranged-melee"))
        s["safety"]["production_access"] = True
        s["safety"]["network"] = "lan"
        errs = validate_scenario(s)
        self.assertTrue(any("production_access" in e for e in errs))
        self.assertTrue(any("network" in e for e in errs))

    def test_path_escape_and_unknown_keys_rejected(self):
        s = copy.deepcopy(sc("hunter-ranged-melee"))
        s["artifacts"]["dir_template"] = "../x/{scenario_id}"
        s["bogus"] = 1
        errs = validate_scenario(s)
        self.assertTrue(any("dir_template" in e for e in errs))
        self.assertTrue(any("unknown" in e for e in errs))

    def test_bad_values(self):
        s = copy.deepcopy(sc("hunter-ranged-melee"))
        s["seed"] = "x"
        s["max_duration_sec"] = 0
        s["participants"][0]["character"] = "Nobody"
        s["metrics"] = [{"name": "bogus_metric", "max": 1}]
        self.assertGreaterEqual(len(validate_scenario(s)), 4)
        with self.assertRaises(SpecError):
            run_scenario(s, SyntheticExecutor())

    def test_sweep_cannot_exceed_max_bots(self):
        s = copy.deepcopy(sc("perf-population-sweep"))
        s["sweep"]["values"] = [50, 5000]
        self.assertTrue(any("max_bots" in e for e in validate_scenario(s)))


class ClassificationTests(unittest.TestCase):
    def run_fault(self, scen, fault):
        return run_scenario(sc(scen), SyntheticExecutor(), profile=prof(fault))

    def test_baseline_success_all_fixtures(self):
        for s in load_suite(SCEN):
            r = run_scenario(s, SyntheticExecutor(), profile=FIXED)
            self.assertEqual(r["classification"], "success", (s["scenario_id"], r["reasons"]))
            self.assertEqual(r["banner"], SYNTHETIC_BANNER)

    def test_infrastructure_failure(self):
        self.assertEqual(self.run_fault("dungeon-5bot-deadmines", "fault-infra")["classification"], "infrastructure_failure")

    def test_missing_telemetry_is_not_success(self):
        r = self.run_fault("dungeon-5bot-deadmines", "fault-drop-telemetry")
        self.assertEqual(r["classification"], "missing_telemetry")

    def test_aborted(self):
        self.assertEqual(self.run_fault("dungeon-5bot-deadmines", "fault-abort")["classification"], "aborted")

    def test_legitimate_failure_unmet_outcome_and_invariant(self):
        r = self.run_fault("dungeon-5bot-deadmines", "fault-no-boss")
        self.assertEqual(r["classification"], "legitimate_gameplay_failure")
        self.assertTrue(any("boss_final" in x for x in r["reasons"]))
        r = self.run_fault("dungeon-5bot-deadmines", "fault-unsafe-disband")
        self.assertEqual(r["classification"], "legitimate_gameplay_failure")
        self.assertTrue(any("no_unsafe_disband" in x for x in r["reasons"]))

    def test_unsupported_environment_native(self):
        r = run_scenario(sc("dungeon-5bot-deadmines"), NativeExecutor(), profile=FIXED)
        self.assertEqual(r["classification"], "unsupported_environment")
        self.assertFalse(r["synthetic"])
        self.assertNotIn("success", [p["classification"] for p in r["points"]])

    def test_executor_not_allowed_by_scenario(self):
        s = copy.deepcopy(sc("hunter-ranged-melee"))
        s["requires"]["environments"] = ["native"]
        r = run_scenario(s, SyntheticExecutor(), profile=FIXED)
        self.assertEqual(r["classification"], "unsupported_environment")

    def test_timeout_class_follows_scenario(self):
        s = copy.deepcopy(sc("hunter-ranged-melee"))
        s["max_duration_sec"] = 60
        s["synthetic"]["duration_sec"] = 120
        self.assertEqual(run_scenario(s, SyntheticExecutor(), profile=FIXED)["classification"], "legitimate_gameplay_failure")
        s["classification"]["on_timeout"] = "aborted"
        self.assertEqual(run_scenario(s, SyntheticExecutor(), profile=FIXED)["classification"], "aborted")

    def test_overcommit_invariant_detects_bug(self):
        extra = [{"t": 2, "type": "reservation_granted", "item": 2772, "qty": 9, "stock": 10}]
        r = run_scenario(sc("guild-concurrent-reservations"), SyntheticExecutor(),
                         profile=dict(FIXED, extra_events=extra))
        self.assertEqual(r["classification"], "legitimate_gameplay_failure")
        self.assertTrue(any("never_overcommit" in x for x in r["reasons"]))

    def test_sweep_reports_each_point(self):
        r = run_scenario(sc("perf-population-sweep"), SyntheticExecutor(), profile=FIXED)
        self.assertEqual([p["point"] for p in r["points"]], [50, 100, 200, 400])
        p99 = [next(m["value"] for m in p["metrics"] if m["name"] == "tick_p99_ms") for p in r["points"]]
        self.assertEqual(p99, sorted(p99))

    def test_only_known_outcomes(self):
        for f in ("fault-infra", "fault-abort", "fault-drop-telemetry", "fault-no-boss"):
            self.assertIn(self.run_fault("dungeon-5bot-deadmines", f)["classification"], OUTCOMES)


class DeterminismAndEvidenceTests(unittest.TestCase):
    def test_same_seed_same_result_and_bundle_hash(self):
        s = sc("dungeon-5bot-deadmines")
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            ra = run_scenario(s, SyntheticExecutor(), profile=FIXED)
            rb = run_scenario(s, SyntheticExecutor(), profile=FIXED)
            self.assertEqual(ra, rb)
            da, db = write_bundle(ra, s, a), write_bundle(rb, s, b)
            self.assertEqual((da / "manifest.json").read_bytes(), (db / "manifest.json").read_bytes())

    def test_different_seed_differs(self):
        s = sc("dungeon-5bot-deadmines")
        a = run_scenario(s, SyntheticExecutor(), profile=FIXED, seed_offset=0)
        b = run_scenario(s, SyntheticExecutor(), profile=FIXED, seed_offset=1)
        self.assertNotEqual(a["points"][0]["events"], b["points"][0]["events"])

    def test_bundle_validates_and_detects_tampering(self):
        s = sc("tank-pull-healer-ready")
        r = run_scenario(s, SyntheticExecutor(), profile=FIXED)
        with tempfile.TemporaryDirectory() as t:
            d = write_bundle(r, s, t)
            self.assertEqual(validate_bundle(d), [])
            (d / "events.jsonl").write_text("{}\n")
            self.assertTrue(any("hash mismatch" in e for e in validate_bundle(d)))
            (d / "extra.txt").write_text("x")
            self.assertTrue(any("unlisted" in e for e in validate_bundle(d)))

    def test_bundle_content_and_banner(self):
        s = sc("tank-pull-healer-ready")
        r = run_scenario(s, SyntheticExecutor(), profile=FIXED)
        with tempfile.TemporaryDirectory() as t:
            d = write_bundle(r, s, t)
            m = json.loads((d / "manifest.json").read_text())
            self.assertTrue(m["synthetic"])
            self.assertIn("SYNTHETIC", m["banner"])
            self.assertEqual(m["classification"], "success")
            self.assertTrue((d / "events.jsonl").read_text().strip())

    def test_secret_like_content_refused(self):
        s = sc("tank-pull-healer-ready")
        r = run_scenario(s, SyntheticExecutor(), profile=FIXED,)
        r["points"][0]["events"].append({"t": 1, "type": "x", "note": "password=hunter2hunter2"})
        with tempfile.TemporaryDirectory() as t, self.assertRaises(ValueError):
            write_bundle(r, s, t)

    def test_template_cannot_escape(self):
        s = copy.deepcopy(sc("tank-pull-healer-ready"))
        r = run_scenario(s, SyntheticExecutor(), profile=FIXED)
        s["artifacts"]["dir_template"] = "{scenario_id}/../../../etc"
        with tempfile.TemporaryDirectory() as t, self.assertRaises(ValueError):
            write_bundle(r, s, t)


class CompareTests(unittest.TestCase):
    def runs(self, scen, profile, n=5):
        return [run_scenario(sc(scen), SyntheticExecutor(), profile=profile, seed_offset=i) for i in range(n)]

    def test_detects_injected_difference_with_banner(self):
        base = self.runs("perf-population-sweep", FIXED)
        cand = self.runs("perf-population-sweep", prof("candidate-faster"))
        out = compare_runs(base, cand)
        self.assertEqual(out["banner"], SYNTHETIC_BANNER)
        self.assertIn("never a gameplay", out["notice"])
        v = {(m["metric"], m["point"]): m["verdict"] for m in out["metrics"]}
        self.assertEqual(v[("tick_p99_ms", 400)], "candidate_better")

    def test_slower_candidate_is_worse(self):
        out = compare_runs(self.runs("perf-population-sweep", FIXED), self.runs("perf-population-sweep", prof("candidate-slower")))
        self.assertIn("candidate_worse", {m["verdict"] for m in out["metrics"]})

    def test_identical_builds_show_no_difference(self):
        out = compare_runs(self.runs("perf-population-sweep", FIXED), self.runs("perf-population-sweep", FIXED))
        self.assertEqual({m["verdict"] for m in out["metrics"] if "p_value" in m}, {"no_detectable_difference"})

    def test_insufficient_samples(self):
        out = compare_runs(self.runs("perf-population-sweep", FIXED, 2), self.runs("perf-population-sweep", FIXED, 2))
        self.assertEqual({m["verdict"] for m in out["metrics"]}, {"insufficient_data"})

    def test_correctness_regression_flagged(self):
        base = self.runs("dungeon-5bot-deadmines", FIXED, 3)
        cand = self.runs("dungeon-5bot-deadmines", prof("fault-unsafe-disband"), 3)
        out = compare_runs(base, cand)
        self.assertTrue(out["correctness_regression"])

    def test_incomparable_scenarios_refused(self):
        a = self.runs("perf-population-sweep", FIXED, 3)
        b = self.runs("hunter-ranged-melee", FIXED, 3)
        with self.assertRaises(ValueError):
            compare_runs(a, b)

    def test_permutation_pvalue_basics(self):
        self.assertLess(perm_pvalue([1, 2, 3, 4], [10, 11, 12, 13]), 0.05)
        self.assertGreater(perm_pvalue([1, 2, 3, 4], [1, 2, 3, 4]), 0.9)


class IngestTests(unittest.TestCase):
    def test_actual_capture_path_not_labelled_synthetic(self):
        from hearthcore.benchmark import build_benchmark_artifact
        s = sc("tank-pull-healer-ready")
        samples = [{"tick_series": [{"t": 1_700_000_000 - i, "ms": 12.0}], "mem_avail_mib": 1500.0} for i in range(5)]
        art = build_benchmark_artifact(scenario="x", samples=samples, correctness={}, hearthcore_sha="t",
                                       mod_playerbots_sha="t", now_ts=1_700_000_001, run_info={"duration_sec": 100})
        with tempfile.TemporaryDirectory() as t:
            tp = Path(t)
            (tp / "b.json").write_text(json.dumps(art))
            (tp / "e.jsonl").write_text('{"t":5,"type":"healer_ready"}\n{"t":20,"type":"tank_pull"}\n')
            r = ingest_capture(s, tp / "b.json", tp / "e.jsonl")
            self.assertFalse(r["synthetic"])
            self.assertEqual(r["classification"], "success", r["reasons"])
            d = write_bundle(r, s, tp / "out")
            self.assertEqual(validate_bundle(d), [])
            # tampered benchmark digest -> never success
            art["metrics"]["tick_p99_ms"] = 1.0
            (tp / "b.json").write_text(json.dumps(art))
            self.assertNotEqual(ingest_capture(s, tp / "b.json", tp / "e.jsonl")["classification"], "success")

    def test_event_map_renames_source_types(self):
        from hearthcore.benchmark import build_benchmark_artifact
        s = sc("dungeon-5bot-deadmines")
        samples = [{"tick_series": [{"t": 1_700_000_000 - i, "ms": 12.0}], "mem_avail_mib": 1500.0} for i in range(5)]
        art = build_benchmark_artifact(scenario="x", samples=samples, correctness={}, hearthcore_sha="t",
                                       mod_playerbots_sha="t", now_ts=1_700_000_001, run_info={"duration_sec": 10})
        with tempfile.TemporaryDirectory() as t:
            tp = Path(t)
            (tp / "b.json").write_text(json.dumps(art))
            (tp / "e.jsonl").write_text('{"t":5,"type":"boss_kill","boss":"Edwin VanCleef"}\n')
            r = ingest_capture(s, tp / "b.json", tp / "e.jsonl", event_map={"boss_kill": "boss_killed"})
            ev = r["points"][0]["events"][0]
            self.assertEqual((ev["type"], ev["source_type"]), ("boss_killed", "boss_kill"))
            # other expected outcomes are unmet, so this is a failure rather than a success
            self.assertEqual(r["classification"], "legitimate_gameplay_failure")

    def test_blind_pull_in_capture_fails(self):
        from hearthcore.benchmark import build_benchmark_artifact
        s = sc("tank-pull-healer-ready")
        samples = [{"tick_series": [{"t": 1_700_000_000 - i, "ms": 12.0}], "mem_avail_mib": 1500.0} for i in range(5)]
        art = build_benchmark_artifact(scenario="x", samples=samples, correctness={}, hearthcore_sha="t",
                                       mod_playerbots_sha="t", now_ts=1_700_000_001, run_info={"duration_sec": 10})
        with tempfile.TemporaryDirectory() as t:
            tp = Path(t)
            (tp / "b.json").write_text(json.dumps(art))
            (tp / "e.jsonl").write_text('{"t":5,"type":"tank_pull"}\n{"t":20,"type":"healer_ready"}\n')
            r = ingest_capture(s, tp / "b.json", tp / "e.jsonl")
            self.assertEqual(r["classification"], "legitimate_gameplay_failure")


if __name__ == "__main__":
    unittest.main()
