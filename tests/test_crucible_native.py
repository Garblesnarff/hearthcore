"""Crucible native path: scenarios, telemetry ingest, capture executor, guard.

Every capture here is a HAND-BUILT FIXTURE that exercises the framework. None of them is gameplay evidence.
"""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from hearthcore.crucible.__main__ import main as cli
from hearthcore.crucible.checks import evaluate_counters
from hearthcore.crucible.compare import tradeoff_guard
from hearthcore.crucible.executors import NativeExecutor
from hearthcore.crucible.runner import run_scenario
from hearthcore.crucible.spec import load_scenario, load_suite
from hearthcore.crucible.telemetry import (COUNTER_CAPS, EVENT_TYPES, IMPLEMENTED_COUNTER_CAPS, IMPLEMENTED_EVENTS,
                                           derive_events, derive_metrics, dump_capture, fetch_telemetry, load_capture,
                                           normalize_rows, readiness, validate_stream)

ROOT = Path(__file__).resolve().parents[1]
NATIVE = ROOT / "experiments" / "native"
SCEN = NATIVE / "scenarios"
OLD = ROOT / "experiments" / "scenarios"

MASK = sum(1 << i for i, n in enumerate(EVENT_TYPES) if n in IMPLEMENTED_EVENTS) | \
    sum(1 << (32 + i) for i, n in enumerate(COUNTER_CAPS) if n in IMPLEMENTED_COUNTER_CAPS)


def sc(name):
    return load_scenario(SCEN / f"{name}.json")


def make_capture(sid, events, *, counters=(), mask=MASK, attempt=1, close=True, drop=0, skip_seq=None, emitted_delta=0):
    """events: (t_sec, type, guid, group, instance, map, a, b, detail)."""
    rows = [dict(scenario_id=sid, attempt_id=attempt, seq=1, ts_ms=1_000_000, event_type="run_start", guid=0, group_id=0,
                 instance_id=0, map_id=0, val_a=1, val_b=mask, detail="")]
    for t, typ, guid, grp, inst, mp, a, b, det in events:
        rows.append(dict(scenario_id=sid, attempt_id=attempt, seq=len(rows) + 1, ts_ms=1_000_000 + int(t * 1000), event_type=typ,
                         guid=guid, group_id=grp, instance_id=inst, map_id=mp, val_a=a, val_b=b, detail=det))
    if close:
        last = rows[-1]["ts_ms"]
        rows.append(dict(scenario_id=sid, attempt_id=attempt, seq=len(rows) + 1, ts_ms=last + 1000, event_type="run_end", guid=0,
                         group_id=0, instance_id=0, map_id=0, val_a=0, val_b=0, detail=""))
    if skip_seq is not None:
        rows = [r for r in rows if r["seq"] != skip_seq]
    ctr = [{"guid": 0, "counter_key": "_emitted", "value": len(rows) + emitted_delta},
           {"guid": 0, "counter_key": "_dropped_ring", "value": drop}] + list(counters)
    return {"rows": rows, "counters": ctr, "meta": {"scenario_id": sid, "attempt_id": attempt}, "benchmark": None}


def mark(t, label):
    return (t, "scenario_mark", 0, 0, 0, 0, 0, 0, label)


def ev(t, typ, guid=1, grp=0, inst=0, mp=0, a=0, b=0, det=""):
    return (t, typ, guid, grp, inst, mp, a, b, det)


def run_capture(scn, capture, tmp):
    d = Path(tmp) / scn["scenario_id"]
    dump_capture(capture, d)
    return run_scenario(scn, NativeExecutor(d))


class ScenarioSetTests(unittest.TestCase):
    def test_all_native_scenarios_valid_and_distinct_from_phase_one(self):
        native = load_suite(SCEN)
        self.assertEqual(len(native), 20)
        old = {s["scenario_id"] for s in load_suite(OLD)}
        self.assertFalse(old & {s["scenario_id"] for s in native})
        for s in native:
            self.assertEqual(s["requires"]["environments"], ["native"], s["scenario_id"])
            self.assertEqual(s["requires"]["config"]["AiPlayerbot.Companion.Telemetry.Enable"], "1")
            self.assertFalse(s["safety"]["production_access"])

    def test_fourteen_suites_and_six_regressions_reference_real_scenarios(self):
        doc = json.loads((NATIVE / "suites.json").read_text())
        ids = {s["scenario_id"] for s in load_suite(SCEN)}
        self.assertEqual(len(doc["suites"]), 14)
        self.assertEqual({r["issue"] for r in doc["regressions"]}, {"35", "39", "43", "29", "28", "44"})
        for s in doc["suites"]:
            self.assertTrue(set(s["scenarios"]) <= ids, s["id"])
        for r in doc["regressions"]:
            self.assertIn(r["scenario"], ids)

    def test_readiness_is_honest_about_missing_hooks(self):
        got = {s["scenario_id"]: readiness(s) for s in load_suite(SCEN)}
        blocked = {k for k, v in got.items() if not v["runnable"]}
        self.assertEqual(blocked, {"native-melee-combat", "native-ranged-combat", "native-hunter-pet", "native-tank-threat",
                                   "native-multi-target-tanking", "native-healer-triage",
                                   "native-regress-29-lease-lifecycle", "native-regress-28-neutral-lease-outcome"})
        self.assertIn("counter:lease_outcomes", got["native-regress-29-lease-lifecycle"]["missing_hooks"])
        self.assertTrue(got["native-regress-44-wipe-definition"]["runnable"])

    def test_cli_suites_lists_blocked_suites(self):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = cli(["suites"])
        out = json.loads(buf.getvalue())
        self.assertEqual(rc, 0)
        self.assertEqual(out["runnable"] + out["blocked"], 20)
        self.assertGreater(out["blocked"], 0)


class ExecutorTests(unittest.TestCase):
    def test_no_capture_is_unsupported_not_success(self):
        r = run_scenario(sc("native-regress-44-wipe-definition"), NativeExecutor(None))
        self.assertEqual(r["classification"], "unsupported_environment")
        self.assertTrue(any("capture" in x for x in r["reasons"]))

    def test_synthetic_executor_refuses_native_scenarios(self):
        from hearthcore.crucible.executors import SyntheticExecutor
        r = run_scenario(sc("native-regress-44-wipe-definition"), SyntheticExecutor())
        self.assertEqual(r["classification"], "unsupported_environment")

    def test_capture_for_other_scenario_rejected(self):
        with tempfile.TemporaryDirectory() as t:
            cap = make_capture("native-solo-leveling", [])
            r = run_capture(sc("native-regress-44-wipe-definition"), cap, t)
        self.assertEqual(r["classification"], "unsupported_environment")


def good_44():
    return [ev(5, "bot_death", 11), ev(6, "bot_death", 12), mark(10, "town_deaths"), mark(12, "town_deaths_end"),
            mark(60, "real_wipe"), ev(70, "party_wipe", 11, grp=9, inst=901, mp=36, a=5, det="all_members_dead"),
            mark(80, "real_wipe_end")]


class Regression44Tests(unittest.TestCase):
    def go(self, events, **kw):
        with tempfile.TemporaryDirectory() as t:
            return run_capture(sc("native-regress-44-wipe-definition"), make_capture("native-regress-44-wipe-definition", events, **kw), t)

    def test_real_wipe_only_passes(self):
        r = self.go(good_44())
        self.assertEqual(r["classification"], "success", r["reasons"])
        self.assertIn("ACTUAL CAPTURE", r["banner"])
        self.assertFalse(r["synthetic"])

    def test_wipe_counted_in_town_is_caught(self):
        bad = good_44()
        bad.insert(2, ev(8, "party_wipe", 11, grp=0, inst=0))
        r = self.go(bad)
        self.assertEqual(r["classification"], "legitimate_gameplay_failure")
        self.assertTrue(any("no_wipe_in_town" in x or "wipe_has_ids" in x or "single_wipe" in x for x in r["reasons"]))

    def test_missing_mark_means_procedure_not_followed(self):
        bad = [e for e in good_44() if e[8] != "real_wipe"]
        r = self.go(bad)
        self.assertEqual(r["classification"], "missing_telemetry")
        self.assertTrue(any("procedure not followed" in x for x in r["reasons"]))

    def test_real_wipe_absent_is_gameplay_failure_not_success(self):
        r = self.go([e for e in good_44() if e[1] != "party_wipe"])
        self.assertEqual(r["classification"], "legitimate_gameplay_failure")


class Regression35And39And43Tests(unittest.TestCase):
    def go(self, name, events, **kw):
        with tempfile.TemporaryDirectory() as t:
            return run_capture(sc(name), make_capture(name, events, **kw), t)

    def test_35_ready_healer_then_pull_passes(self):
        n = "native-regress-35-healer-readiness"
        r = self.go(n, [mark(10, "healer_drained"), ev(12, "healer_not_ready", 2), mark(70, "healer_restored"),
                        ev(75, "healer_ready", 2), ev(80, "tank_pull", 1, a=3000, b=1)])
        self.assertEqual(r["classification"], "success", r["reasons"])

    def test_35_pull_with_drained_healer_is_caught(self):
        n = "native-regress-35-healer-readiness"
        r = self.go(n, [mark(10, "healer_drained"), ev(12, "healer_not_ready", 2), ev(30, "tank_pull", 1, a=3000, b=0),
                        mark(70, "healer_restored"), ev(75, "healer_ready", 2), ev(80, "tank_pull", 1, a=3000, b=1)])
        self.assertEqual(r["classification"], "legitimate_gameplay_failure")
        self.assertTrue(any("no_blind_pull" in x for x in r["reasons"]))
        self.assertTrue(any("no_pull_while_drained" in x for x in r["reasons"]))

    def test_35_unknown_readiness_is_not_called_a_blind_pull(self):
        events = derive_events(normalize_rows(make_capture("x", [ev(1, "tank_pull", 1, b=-1)])["rows"]))
        self.assertFalse(any(e["type"] == "pull_without_healer" for e in events))

    def test_39_pull_while_member_offline_is_caught(self):
        n = "native-regress-39-roster-instance"
        base = [ev(1, "dungeon_entered", 1, grp=9, inst=901, mp=36), mark(10, "member_offline"), ev(11, "bot_logout", 3),
                mark(70, "member_back"), ev(71, "bot_login", 3)]
        self.assertEqual(self.go(n, base)["classification"], "success")
        bad = base[:3] + [ev(40, "tank_pull", 1, b=1)] + base[3:]
        r = self.go(n, bad)
        self.assertEqual(r["classification"], "legitimate_gameplay_failure")
        self.assertTrue(any("no_pull_incomplete" in x for x in r["reasons"]))

    def test_43_false_unstick_in_long_fight_is_caught_and_real_stuck_must_be_rescued(self):
        n = "native-regress-43-unstuck-progress"
        good = [mark(10, "long_fight"), ev(300, "combat_ended"), mark(310, "long_fight_end"), mark(320, "real_stuck"),
                ev(400, "stuck_detected", 4, det="idle"), mark(410, "real_stuck_end")]
        self.assertEqual(self.go(n, good)["classification"], "success")
        bad = [good[0], ev(120, "stuck_detected", 4, det="combat")] + good[1:]
        r = self.go(n, bad)
        self.assertEqual(r["classification"], "legitimate_gameplay_failure")
        self.assertTrue(any("no_false_unstick" in x for x in r["reasons"]))
        nobody = [e for e in good if e[1] != "stuck_detected"]
        r2 = self.go(n, nobody)
        self.assertTrue(any("real_stuck_rescued" in x for x in r2["reasons"]))


class IntegrityTests(unittest.TestCase):
    N = "native-regress-44-wipe-definition"

    def go(self, **kw):
        with tempfile.TemporaryDirectory() as t:
            return run_capture(sc(self.N), make_capture(self.N, good_44(), **kw), t)

    def test_dropped_events_block_a_verdict(self):
        r = self.go(drop=3)
        self.assertEqual(r["classification"], "missing_telemetry")
        self.assertTrue(any("dropped" in x for x in r["reasons"]))

    def test_seq_gap_blocks_a_verdict(self):
        r = self.go(skip_seq=3, emitted_delta=1)
        self.assertEqual(r["classification"], "missing_telemetry")
        self.assertTrue(any("seq gap" in x for x in r["reasons"]))

    def test_unclosed_run_blocks_a_verdict(self):
        r = self.go(close=False)
        self.assertEqual(r["classification"], "missing_telemetry")

    def test_emitted_mismatch_blocks_a_verdict(self):
        r = self.go(emitted_delta=2)
        self.assertEqual(r["classification"], "missing_telemetry")

    def test_unsupported_capability_is_unsupported_environment(self):
        n = "native-melee-combat"
        with tempfile.TemporaryDirectory() as t:
            r = run_capture(sc(n), make_capture(n, [ev(1, "combat_engaged"), ev(2, "combat_ended")] * 3), t)
        self.assertEqual(r["classification"], "unsupported_environment")
        self.assertTrue(any("counter:abilities" in x for x in r["reasons"]))

    def test_validate_stream_flags_ambiguous_wipe_and_schema(self):
        cap = make_capture("native-regress-44-wipe-definition", [ev(1, "party_wipe", 1, grp=0, inst=0)])
        rep = validate_stream(cap["rows"], {(c["guid"], c["counter_key"]): c["value"] for c in cap["counters"]})
        self.assertTrue(rep.warnings)
        cap["rows"][0]["val_a"] = 99
        rep = validate_stream(cap["rows"], {(c["guid"], c["counter_key"]): c["value"] for c in cap["counters"]})
        self.assertTrue(any("schema" in p for p in rep.problems))

    def test_empty_stream_has_a_problem(self):
        self.assertTrue(validate_stream([], {}).problems)


class MetricsAndCountersTests(unittest.TestCase):
    def test_metrics_have_no_basis_not_zero(self):
        m = derive_metrics([])
        self.assertTrue(all(v is None for v in m.values()))
        ev_ = derive_events(normalize_rows(make_capture("x", [ev(1, "bot_death")])["rows"]))
        m = derive_metrics(ev_, {})
        self.assertEqual(m["deaths"], 1)
        self.assertIsNone(m["damage_done"])
        self.assertIsNone(m["activity_success_rate"])

    def test_counter_metrics_and_prefix_expected_counters(self):
        ctr = {(7, "nav_yards"): 120, (8, "nav_yards"): 30, (0, "_emitted"): 99, (7, "activity:quest"): 2}
        self.assertEqual(derive_metrics([{"type": "run_end", "t": 5.0}], ctr)["nav_distance_yd"], 150.0)
        r = evaluate_counters([{"id": "a", "key": "activity:*", "min_total": 2}, {"id": "b", "key": "_emitted", "min_total": 1}], ctr)
        self.assertTrue(r[0]["met"])
        self.assertFalse(r[1]["met"])  # guid 0 is integrity data, never gameplay evidence

    def test_nav_yards_scenario_with_counters_succeeds(self):
        n = "native-dungeon-navigation"
        evs = [ev(1, "dungeon_entered", 1, grp=9, inst=901, mp=36), ev(30, "nav_failure", 2)]
        cap = make_capture(n, evs, counters=[{"guid": 1, "counter_key": "nav_yards", "value": 400}])
        with tempfile.TemporaryDirectory() as t:
            r = run_capture(sc(n), cap, t)
        self.assertEqual(r["classification"], "success", r["reasons"])
        cap2 = make_capture(n, evs)
        with tempfile.TemporaryDirectory() as t:
            r2 = run_capture(sc(n), cap2, t)
        self.assertEqual(r2["classification"], "legitimate_gameplay_failure")  # walked nothing: counter expectation unmet


class GuardTests(unittest.TestCase):
    @staticmethod
    def res(rows, regression=False):
        return {"metrics": rows, "correctness_regression": regression}

    def test_blocks_cost_win_with_gameplay_loss(self):
        g = tradeoff_guard(self.res([{"metric": "tick_p99_ms", "point": None, "kind": "cost", "verdict": "candidate_better"},
                                     {"metric": "deaths", "point": None, "kind": "gameplay", "verdict": "candidate_worse"}]))
        self.assertEqual(g["status"], "block")

    def test_blocks_cost_win_with_success_drop(self):
        g = tradeoff_guard(self.res([{"metric": "tick_p99_ms", "point": None, "kind": "cost", "verdict": "candidate_better"}], True))
        self.assertEqual(g["status"], "block")

    def test_inconclusive_when_gameplay_unmeasured(self):
        g = tradeoff_guard(self.res([{"metric": "tick_p99_ms", "point": None, "kind": "cost", "verdict": "candidate_better"},
                                     {"metric": "deaths", "point": None, "kind": "gameplay", "verdict": "insufficient_data"}]))
        self.assertEqual(g["status"], "inconclusive")

    def test_ok_when_gameplay_shown_non_inferior(self):
        # CHANGED (adversarial audit, defect "non-significance read as non-inferiority"): this test used to feed the verdict
        # "no_detectable_difference" and expect "ok". Failing to detect a difference is also what a small noisy experiment
        # shows for a candidate that is much worse, so it cannot clear a cost win. "ok" needs a non-inferiority proof
        # against a predeclared margin (verdict "non_inferior", see compare.noninferiority).
        g = tradeoff_guard(self.res([{"metric": "tick_p99_ms", "point": None, "kind": "cost", "verdict": "candidate_better"},
                                     {"metric": "deaths", "point": None, "kind": "gameplay", "verdict": "non_inferior"}]))
        self.assertEqual(g["status"], "ok")

    def test_no_detectable_difference_never_clears_a_cost_win(self):
        g = tradeoff_guard(self.res([{"metric": "tick_p99_ms", "point": None, "kind": "cost", "verdict": "candidate_better"},
                                     {"metric": "deaths", "point": None, "kind": "gameplay", "verdict": "no_detectable_difference"}]))
        self.assertEqual(g["status"], "inconclusive")
        self.assertIn("NOT shown non-inferior", g["findings"][0])

    def test_underpowered_degradation_beyond_margin_blocks_a_cost_win(self):
        g = tradeoff_guard(self.res([{"metric": "tick_p99_ms", "point": None, "kind": "cost", "verdict": "candidate_better"},
                                     {"metric": "deaths", "point": None, "kind": "gameplay", "verdict": "insufficient_data",
                                      "observed_degradation_beyond_margin": True}]))
        self.assertEqual(g["status"], "block")

    def test_warn_on_gameplay_loss_alone(self):
        g = tradeoff_guard(self.res([{"metric": "deaths", "point": None, "kind": "gameplay", "verdict": "candidate_worse"}]))
        self.assertEqual(g["status"], "warn")


class ExportTests(unittest.TestCase):
    def test_fetch_builds_two_fixed_selects_and_round_trips(self):
        seen = []

        def fake(sql):
            seen.append(sql)
            if "companion_telemetry_events" in sql:
                return [["scn-test", "2", "1", "1000", "run_start", "0", "0", "0", "0", "1", str(MASK), "",
                         "-16.4", "-383.1", "61.8"]]
            return [["0", "_emitted", "1"]]

        cap = fetch_telemetry("scn-test", 2, fake)
        self.assertEqual(len(seen), 2)
        self.assertTrue(all(s.startswith("SELECT") for s in seen))
        self.assertIn("x, y, z", seen[0])
        self.assertEqual(cap["rows"][0]["event_type"], "run_start")
        self.assertEqual((cap["rows"][0]["x"], cap["rows"][0]["y"], cap["rows"][0]["z"]), ("-16.4", "-383.1", "61.8"))
        with tempfile.TemporaryDirectory() as t:
            dump_capture(cap, t)
            back = load_capture(t)
        self.assertEqual(back["rows"], cap["rows"])
        self.assertEqual(back["counters"], cap["counters"])

    def test_fetch_rejects_injection_and_bad_ids(self):
        for bad in ("x'; DROP TABLE t;--", "A B", "ab", "../x"):
            with self.assertRaises(ValueError):
                fetch_telemetry(bad, 1, lambda q: [])
        with self.assertRaises(ValueError):
            fetch_telemetry("scn-test", -1, lambda q: [])


class CliTests(unittest.TestCase):
    def test_run_and_suite_with_capture_dir(self):
        n = "native-regress-44-wipe-definition"
        with tempfile.TemporaryDirectory() as t:
            dump_capture(make_capture(n, good_44()), Path(t) / n)
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli(["run", str(SCEN / f"{n}.json"), "--executor", "native", "--capture-dir", str(Path(t) / n)])
            self.assertEqual(rc, 0, buf.getvalue())
            self.assertEqual(json.loads(buf.getvalue())["classification"], "success")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli(["suite", str(SCEN), "--executor", "native", "--capture-dir", t])
            out = json.loads(buf.getvalue())
            self.assertEqual(rc, 2)
            self.assertEqual(out["counts"]["success"], 1)
            self.assertEqual(out["counts"]["unsupported_environment"], 19)

    def test_compare_captures_is_inconclusive_with_few_attempts(self):
        n = "native-regress-44-wipe-definition"
        with tempfile.TemporaryDirectory() as t:
            dirs = []
            for i in range(2):
                dump_capture(make_capture(n, good_44(), attempt=i + 1), Path(t) / f"a{i}")
                dirs.append(str(Path(t) / f"a{i}"))
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = cli(["compare-captures", str(SCEN / f"{n}.json"), "--baseline", dirs[0], "--candidate", dirs[1]])
            out = json.loads(buf.getvalue())
        self.assertEqual(rc, 0)
        self.assertTrue(all(m["verdict"] == "insufficient_data" for m in out["metrics"]))
        self.assertEqual(out["guard"]["status"], "ok")


if __name__ == "__main__":
    unittest.main()
