"""Evidence-integrity checks (Lane C). Each fixture is a small TSV under tests/fixtures/crucible_integrity/.

Rule behind every test: a check that is removed must make a test here fail. See docs/crucible/EVIDENCE_INTEGRITY.md."""
import contextlib
import io
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments" / "crucible_integrity"))
import make_fixtures as mf  # noqa: E402
from hearthcore.crucible import integrity as I  # noqa: E402
from hearthcore.crucible.contract import Problem  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "crucible_integrity"
BLOCKING = ("invalid", "inconclusive", "excluded")


def load(name):
    return mf.parse((FIX / f"{name}.tsv").read_text(encoding="utf-8"))


def context(d):
    c = dict(d)
    w = c.pop("window_ms", None)
    c["window_ms"] = tuple(w) if w else None
    c["participants"] = frozenset(c["participants"])
    c["route_entries"] = frozenset(c.get("route_entries", []))
    c.pop("_other_attempt", None)
    return I.RunContext(**c)


def run(name, provenance=None):
    """``provenance='live'`` relabels a fixture to exercise the live-evidence gate. The fixture data stay synthetic."""
    fx = load(name)
    ctx = context(fx["context"])
    if provenance:
        ctx.provenance = provenance
    return fx, I.check_run(fx["rows"], fx["counters"], ctx)


def codes(rep):
    return {p.code for p in rep.problems if p.severity in BLOCKING}


class Fixtures(unittest.TestCase):
    def test_committed_fixtures_match_the_generator(self):
        with tempfile.TemporaryDirectory() as d:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(mf.main(["x", d]), 0)
            names = sorted(p.name for p in Path(d).glob("*.tsv"))
            self.assertEqual(names, sorted(p.name for p in FIX.glob("*.tsv")), "fixture set differs: run the generator")
            for n in names:
                self.assertEqual((Path(d) / n).read_text(), (FIX / n).read_text(), f"{n} is stale: run the generator")

    def test_every_fixture_yields_exactly_its_declared_findings(self):
        for name in mf.MUTATIONS:
            with self.subTest(name):
                fx, rep = run(name)
                self.assertEqual(codes(rep), set(fx["expect"]) - {"overlapping_attempts"} if name == "overlap_marker" else set(fx["expect"]),
                                 f"{name}: {fx['description']}")

    def test_clean_run_is_the_only_one_that_certifies_a_completed_run(self):
        # overlap_marker is a SET-level fault (two attempts): check_attempt_overlap catches it, not check_run
        certifying = [n for n in mf.MUTATIONS if n != "overlap_marker" and run(n, "live")[1].certifies_completed_run]
        self.assertEqual(certifying, ["chain_pull", "clean"])   # a chain pull is a clean run with one pull that carries no gate verdict

    def test_synthetic_clean_run_never_certifies_anything(self):
        fx, rep = run("clean")
        self.assertEqual(rep.provenance, "synthetic")
        self.assertTrue(rep.conclusive)
        self.assertFalse(rep.counts_as_unattended_evidence)
        self.assertFalse(rep.certifies_completed_run)


class Problems(unittest.TestCase):
    """One named test per threat. The 'removal check' column of EVIDENCE_INTEGRITY.md refers to these."""

    def assert_blocks(self, name, code, severity="invalid"):
        fx, rep = run(name)
        hit = [p for p in rep.problems if p.code == code]
        self.assertTrue(hit, f"{name}: {code} not reported; got {[p.code for p in rep.problems]}")
        self.assertEqual(hit[0].severity, severity)
        self.assertIsInstance(hit[0], Problem)
        self.assertFalse(rep.counts_as_unattended_evidence)
        self.assertFalse(rep.certifies_completed_run)

    def test_overlapping_attempts(self):
        fx = load("overlap_marker")
        rows = fx["rows"]
        own = I.run_window(rows)
        probs = I.check_attempt_overlap({1: own, 2: tuple(fx["context"]["_other_attempt"])})
        self.assertEqual({p.code for p in probs}, {"overlapping_attempts"})
        apart = I.check_attempt_overlap({1: own, 2: (own[1] + 1000, own[1] + 2000)})
        self.assertEqual(apart, [])
        # a long attempt overlapping a NON-neighbour is caught too
        self.assertTrue(I.check_attempt_overlap({1: (0, 100), 2: (10, 20), 3: (50, 60)}))

    def test_second_run_start_in_one_stream(self):
        self.assert_blocks("restart_seq", "multiple_run_start")

    def test_foreign_attempt_rows(self):
        self.assert_blocks("foreign_attempt", "foreign_attempt_rows")

    def test_bot_rebinds_to_another_party(self):
        self.assert_blocks("rebind_party", "party_rebind")
        self.assert_blocks("rebind_sig", "party_rebind")

    def test_bot_rebinds_to_another_instance(self):
        self.assert_blocks("rebind_instance", "instance_rebind")

    def test_wrong_instance_rows_mixed_in(self):
        self.assert_blocks("wrong_instance", "wrong_scope_rows")

    def test_wrong_party_rows_mixed_in(self):
        self.assert_blocks("wrong_party", "undeclared_member")

    def test_missing_entry_event(self):
        self.assert_blocks("missing_entry", "missing_entry_event")

    def test_rows_before_the_begin_window(self):
        self.assert_blocks("row_before_begin", "rows_before_begin")

    def test_rows_after_the_end_window(self):
        self.assert_blocks("row_after_end", "rows_after_end")
        self.assert_blocks("row_after_end", "outside_declared_window")

    def test_server_restart_inside_the_window(self):
        self.assert_blocks("restart_boot", "server_restart")

    def test_clock_going_backwards(self):
        self.assert_blocks("clock_backwards", "clock_backwards")

    def test_stale_and_future_timestamps(self):
        self.assert_blocks("stale_clock", "stale_clock")
        self.assert_blocks("future_clock", "clock_in_future")

    def test_pruned_missing_and_duplicated_rows(self):
        self.assert_blocks("pruned_head", "head_pruned")
        self.assert_blocks("missing_rows", "missing_rows")
        self.assert_blocks("duplicate_rows", "duplicate_row")
        self.assert_blocks("conflicting", "conflicting_rows_same_seq")

    def test_revision_declared_vs_recorded(self):
        self.assert_blocks("expected_build", "revision_mismatch")

    def test_run_without_run_end_is_inconclusive_not_a_failure(self):
        self.assert_blocks("no_run_end", "no_run_end", "inconclusive")


class Assisted(unittest.TestCase):
    def test_declared_row_marked_and_gm_command_are_all_assisted_and_excluded(self):
        for name in ("assisted_declared", "assisted_humans", "assisted_gm"):
            with self.subTest(name):
                fx, rep = run(name)
                self.assertTrue(rep.assisted)
                self.assertTrue(rep.valid)   # the data are fine, the class is wrong
                self.assertFalse(rep.counts_as_unattended_evidence)
                self.assertFalse(rep.certifies_completed_run)
                self.assertIn("assisted_run", {p.code for p in rep.problems if p.severity == "excluded"})

    def test_undeclared_help_is_unknown_never_unattended(self):
        fx, rep = run("assistance_undeclared")
        self.assertIsNone(rep.assisted)
        self.assertFalse(rep.counts_as_unattended_evidence)

    def test_unattended_is_a_recorded_fact_for_a_current_producer_and_a_claim_for_a_legacy_one(self):
        fx, rep = run("clean")
        self.assertIs(rep.assisted, False)
        self.assertNotIn("assistance_unverified", {p.code for p in rep.problems})
        fx, rep = run("legacy_clean")
        self.assertIs(rep.assisted, False)
        self.assertIn("assistance_unverified", {p.code for p in rep.problems if p.severity == "warning"})

    def test_gm_help_is_never_observable_natively_and_the_report_says_so(self):
        fx, rep = run("clean")
        self.assertIn("gm_commands_unobservable", {p.code for p in rep.problems if p.severity == "warning"})


class Drops(unittest.TestCase):
    def test_ring_overflow_and_row_cap_drops_are_invalid_not_success(self):
        for name in ("dropped_ring", "dropped_rowcap"):
            with self.subTest(name):
                fx, rep = run(name)
                self.assertFalse(rep.valid)
                self.assertIn("telemetry_dropped", rep.codes("invalid"))
                self.assertFalse(rep.counts_as_unattended_evidence)

    def test_counters_that_disagree_with_run_end(self):
        self.assertIn("drop_counts_disagree", run("drop_disagree")[1].codes("invalid"))

    def test_row_count_reaching_the_cap_is_invalid_even_with_zero_reported_drops(self):
        fx, rep = run("row_cap")
        self.assertIn("row_cap_reached", rep.codes("invalid"))
        self.assertEqual(sum(c["value"] for c in fx["counters"] if c["counter_key"].startswith("_dropped")), 0)

    def test_unknown_drops_are_inconclusive_not_zero(self):
        fx, rep = run("drop_counters_missing")
        self.assertIn("drop_count_unknown", rep.codes("inconclusive"))
        self.assertFalse(rep.conclusive)

    def test_telemetry_that_dropped_cannot_become_a_completed_run(self):
        fx, rep = run("dropped_ring")
        self.assertTrue(rep.facts["completed_run"].value)  # the rows alone look complete ...
        self.assertFalse(rep.certifies_completed_run)      # ... which is exactly why integrity gates certification


class SeparateFacts(unittest.TestCase):
    def test_boss_kill_alone_does_not_certify_completion(self):
        fx, rep = run("boss_only")
        f = rep.facts
        self.assertTrue(f["boss_kill"].value)
        self.assertTrue(f["route_bosses"].value)
        self.assertIs(f["reward"].value, False)    # current producer, no loot_items counter: a recorded zero
        self.assertFalse(f["exit"].value)
        self.assertFalse(f["completed_run"].value)

    def test_a_run_that_kills_only_the_final_boss_is_not_a_completed_run(self):
        fx, rep = run("final_boss_only", "live")
        f = rep.facts
        self.assertTrue(f["boss_kill"].value)
        self.assertTrue(f["reward"].value and f["exit"].value)
        self.assertFalse(f["route_bosses"].value)
        self.assertIn("missing route bosses", f["route_bosses"].note)
        self.assertFalse(f["completed_run"].value)
        self.assertFalse(rep.certifies_completed_run)
        self.assertEqual(rep.attempt_state, "failed")          # a valid capture of an attempt that skipped the declared route

    def test_with_no_declared_route_only_the_final_boss_is_required(self):
        fx = load("final_boss_only")
        ctx = context(fx["context"])
        ctx.route_entries = frozenset()
        ctx.provenance = "live"
        rep = I.check_run(fx["rows"], fx["counters"], ctx)
        self.assertNotIn("route_bosses", rep.facts)
        self.assertTrue(rep.facts["completed_run"].value)

    def test_kill_without_recorded_reward_is_not_a_certified_completion(self):
        fx, rep = run("kill_without_reward", "live")
        self.assertTrue(rep.facts["boss_kill"].value)
        self.assertTrue(rep.facts["exit"].value)
        self.assertIs(rep.facts["reward"].value, False)
        self.assertIn("kill without recorded reward", rep.facts["reward"].note)
        self.assertFalse(rep.facts["completed_run"].value)
        self.assertFalse(rep.certifies_completed_run)
        self.assertEqual(rep.attempt_state, "unproven")   # not 'failed': the boss died and everybody left

    def test_loot_items_is_the_reward_evidence_and_counts_per_companion(self):
        fx, rep = run("clean", "live")
        self.assertEqual(rep.facts["reward"].n, 4)
        self.assertTrue(rep.certifies_completed_run)
        only_outsider = [c for c in fx["counters"] if c["counter_key"] != "loot_items"] + [{"guid": 999, "counter_key": "loot_items", "value": 9}]
        ctx = context(fx["context"])
        ctx.provenance = "live"
        rep2 = I.check_run(fx["rows"], only_outsider, ctx)
        self.assertIs(rep2.facts["reward"].value, False)   # loot of a non-participant is not the party's reward

    def test_legacy_producer_without_a_reward_channel_is_unknown_never_false_and_never_a_pass(self):
        fx, rep = run("legacy_no_reward_channel")
        self.assertIsNone(rep.facts["reward"].value)
        self.assertIsNone(rep.facts["completed_run"].value)
        self.assertFalse(rep.certifies_completed_run)
        self.assertEqual(rep.attempt_state, "unproven")

    def test_log_channel_can_supply_the_reward_fact_for_a_legacy_capture(self):
        fx = load("legacy_no_reward_channel")
        ctx = context(fx["context"])
        ctx.provenance = "live"
        rep = I.check_run(fx["rows"], fx["counters"], ctx, loot_logged=1)
        self.assertTrue(rep.facts["reward"].value)
        self.assertIn("log channel", rep.facts["reward"].note)
        self.assertFalse(rep.certifies_completed_run)       # legacy never certifies, whatever the log says
        self.assertFalse(I.check_run(fx["rows"], fx["counters"], ctx, loot_logged=0).facts["reward"].value)

    def test_wipe_without_recovery_is_not_a_completed_run_even_with_a_boss_kill(self):
        fx, rep = run("wipe_unrecovered")
        self.assertTrue(rep.facts["boss_kill"].value)
        self.assertFalse(rep.facts["wipe"].value)
        self.assertFalse(rep.facts["recovery"].value)
        self.assertFalse(rep.facts["completed_run"].value)

    def test_death_wipe_and_recovery_are_three_facts_and_clean_run_has_no_recovery_to_show(self):
        fx, rep = run("clean")
        self.assertTrue({"deaths", "wipe", "recovery"} <= set(rep.facts))
        self.assertIsNone(rep.facts["recovery"].value)   # not applicable: it is not a pass either
        self.assertTrue(rep.facts["completed_run"].value)


class Formats(unittest.TestCase):
    """Current (#283) producer versus legacy, and what a missing counter means in each."""

    def test_current_run_is_not_legacy_and_certifies_when_live(self):
        fx, rep = run("clean", "live")
        self.assertFalse(rep.legacy)
        self.assertEqual(rep.identity["run_start"]["boot"], "1780000000")
        self.assertTrue(rep.certifies_completed_run)
        self.assertEqual(rep.attempt_state, "completed")

    def test_legacy_run_is_valid_but_unproven_and_never_certifies(self):
        fx, rep = run("legacy_clean", "live")
        self.assertTrue(rep.valid and rep.conclusive)
        self.assertTrue(rep.legacy)
        self.assertIn("legacy_format_unproven", {p.code for p in rep.problems})
        self.assertFalse(rep.counts_as_unattended_evidence)
        self.assertFalse(rep.certifies_completed_run)

    def test_old_counter_name_is_still_read(self):
        fx, rep = run("legacy_clean")
        self.assertTrue(any(c["counter_key"] == "_flushed_rows" for c in fx["counters"]))
        self.assertNotIn("unflushed_rows", rep.codes())

    def test_current_run_with_the_old_name_for_handed_to_db_is_accepted_and_still_checked(self):
        fx = load("clean")
        ctx = context(fx["context"])
        renamed = [dict(c, counter_key="_flushed_rows") if c["counter_key"] == "_handed_to_db" else c for c in fx["counters"]]
        self.assertNotIn("integrity_counter_missing", {p.code for p in I.check_run(fx["rows"], renamed, ctx).problems})
        short = [dict(c, value=c["value"] - 1) if c["counter_key"] == "_flushed_rows" else c for c in renamed]
        self.assertIn("unflushed_rows", {p.code for p in I.check_run(fx["rows"], short, ctx).problems})

    def test_missing_integrity_counters_are_a_problem_only_for_a_current_producer(self):
        self.assert_code("integrity_counter_missing", "integrity_counter_missing")
        fx, rep = run("legacy_clean")
        self.assertNotIn("integrity_counter_missing", rep.codes())

    def assert_code(self, name, code):
        fx, rep = run(name)
        self.assertIn(code, rep.codes("invalid"))

    def test_seq_max_catches_a_lost_tail_that_row_gaps_cannot_see(self):
        fx, rep = run("tail_lost")
        self.assertNotIn("missing_rows", rep.codes())
        self.assertIn("seq_max_mismatch", rep.codes("invalid"))
        self.assertIn("seq_max_mismatch", run("seq_max_ahead")[1].codes("invalid"))

    def test_boot_and_realm_and_end_identity(self):
        for name, code in (("restart_boot", "server_restart"), ("realm_changed", "realm_changed"), ("realm_mismatch", "realm_mismatch"),
                           ("run_end_without_identity", "end_identity_missing")):
            with self.subTest(name):
                self.assert_code(name, code)

    def test_half_a_position_is_invalid_and_a_zero_position_is_a_place(self):
        self.assert_code("partial_position", "partial_position")
        fx = load("clean")
        for r in fx["rows"]:
            if r["event_type"] == "boss_killed":
                r["x"] = r["y"] = r["z"] = 0.0
        ctx = context(fx["context"])
        self.assertNotIn("partial_position", {p.code for p in I.check_run(fx["rows"], fx["counters"], ctx).problems})

    def test_chain_pull_with_minus_one_is_not_a_failed_readiness_gate(self):
        fx, rep = run("chain_pull")
        self.assertEqual(rep.codes("invalid"), set())
        self.assertFalse([c for c in rep.codes() if "gate" in c or "pull" in c])
        gates = I.pull_gates(fx["rows"])
        self.assertEqual([g["gate"] for g in gates], ["ready", "no_verdict"])
        m = I.safe_metrics(fx["rows"], fx["counters"])
        self.assertEqual((m["pulls_gate_not_ready"], m["chain_pulls"]), (0, 1))

    def test_legacy_chain_pull_with_a_stale_one_is_neither_a_pass_nor_a_failure(self):
        rows = [{"event_type": "tank_pull", "seq": 1, "val_b": 1, "detail": "chain"}, {"event_type": "tank_pull", "seq": 2, "val_b": 0, "detail": "normal"},
                {"event_type": "tank_pull", "seq": 3, "val_b": 0, "detail": "chain"}]
        g = I.pull_gates(rows)
        self.assertEqual([x["gate"] for x in g], ["no_verdict", "not_ready", "no_verdict"])
        self.assertTrue(g[0]["stale_chain_value"])


class RealShape(unittest.TestCase):
    """SYNTHETIC reduction of the Acer's first real run (dm-task3-277, issue #277). The real rows were not available."""

    def test_legacy_failed_attempt_is_classified_failed_not_invalid_and_not_completed(self):
        fx, rep = run("dm_task3_shape", "live")
        self.assertTrue(rep.valid, [p.message for p in rep.problems])
        self.assertTrue(rep.conclusive)
        self.assertTrue(rep.legacy)
        self.assertEqual(rep.attempt_state, "failed")
        self.assertFalse(rep.facts["completed_run"].value)
        self.assertFalse(rep.certifies_completed_run)

    def test_wipes_and_the_single_boss_kill_are_separate_facts(self):
        fx, rep = run("dm_task3_shape")
        f = rep.facts
        self.assertEqual(f["wipe"].n, 3)
        self.assertEqual(f["boss_kill"].n, 1)                 # one kill ...
        self.assertFalse(f["boss_kill"].value)                # ... which is not the final boss
        self.assertIn("644", f["boss_kill"].note)
        self.assertFalse(f["route_bosses"].value)
        self.assertEqual(f["deaths"].n, 15)
        self.assertFalse(f["recovery"].value)                 # no return after the third wipe
        self.assertIsNone(f["reward"].value)                  # legacy: no loot channel

    def test_old_counter_names_and_missing_zero_counters_do_not_invalidate_it(self):
        fx, rep = run("dm_task3_shape")
        self.assertEqual({c["counter_key"] for c in fx["counters"]}, {"_emitted", "_flushed_rows"})
        self.assertEqual(rep.codes("invalid"), set())
        self.assertIn("legacy_format_unproven", {p.code for p in rep.problems})


class MissingStaysMissing(unittest.TestCase):
    def rows_without(self, etype):
        fx = load("clean")
        return [r for r in fx["rows"] if r["event_type"] != etype], fx

    def test_event_the_build_cannot_emit_is_none_not_zero(self):
        fx = load("clean")
        start = next(r for r in fx["rows"] if r["event_type"] == "run_start")
        names = [n for n in ("stuck_detected", "nav_failure")]
        from hearthcore.crucible.telemetry import EVENT_TYPES
        start["val_b"] = start["val_b"] & ~sum(1 << EVENT_TYPES.index(n) for n in names)
        m = I.safe_metrics(fx["rows"], fx["counters"])
        self.assertIsNone(m["stuck_events"])
        self.assertIsNone(m["nav_failures"])
        self.assertEqual(m["deaths"], 0)          # supported and observed zero times: a real zero
        self.assertEqual(m["bosses_killed"], 6)

    def test_no_run_start_means_no_capability_basis_so_every_count_is_none(self):
        fx = load("pruned_head")
        m = I.safe_metrics(fx["rows"], fx["counters"])
        self.assertTrue(all(m[k] is None for k in ("deaths", "party_wipes", "bosses_killed", "stuck_events")))

    def test_counter_metrics_without_counters_are_none(self):
        fx = load("clean")
        m = I.safe_metrics(fx["rows"], fx["counters"])
        self.assertIsNone(m["damage_done"])
        self.assertIsNone(m["nav_distance_yd"])
        counters = fx["counters"] + [{"guid": 101, "counter_key": "damage_done", "value": 0}]
        self.assertEqual(I.safe_metrics(fx["rows"], counters)["damage_done"], 0.0)  # an explicit zero is a zero


if __name__ == "__main__":
    unittest.main()
