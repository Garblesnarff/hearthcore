"""Collective experiential learning prototype (offline, SYNTHETIC simulator + pure C++ header)."""

import math
import random
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.experience import experiment, extract, failures, runtime_view, sim, topo
from hearthcore.experience.export import export_priors
from hearthcore.experience.ledger import CANDIDATE, PROMOTED, QUARANTINED, Ledger, Policy

BOT_DIR = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src" / "Bot"
DAY = 86400.0


class LedgerTests(unittest.TestCase):
    def test_positive_control_promotes_with_enough_independent_sources(self):
        led = Ledger()
        for i in range(6):
            led.observe(("k",), supports=True, source=f"a{i}", ts=100.0 + i)
        self.assertEqual(led.records[("k",)].status, PROMOTED)
        self.assertIsNotNone(led.usable(("k",), 200.0))

    def test_one_source_cannot_promote_however_often_it_repeats(self):
        led = Ledger()
        for i in range(500):
            led.observe(("k",), supports=True, source="same-attempt", ts=100.0 + i)
        rec = led.records[("k",)]
        self.assertEqual(rec.support["same-attempt"][0], 1.0)  # capped
        self.assertEqual(rec.status, CANDIDATE)
        self.assertIsNone(led.usable(("k",), 1000.0))

    def test_five_clean_sources_are_not_enough(self):
        led = Ledger()
        for i in range(5):
            led.observe(("k",), supports=True, source=f"a{i}", ts=100.0)
        self.assertIsNone(led.usable(("k",), 100.0))

    def test_old_unrefreshed_claim_keeps_confidence_until_expiry(self):
        led = Ledger()
        for i in range(6):
            led.observe(("k",), supports=True, source=f"a{i}", ts=0.0)
        self.assertIsNotNone(led.usable(("k",), 59 * DAY))  # rare dungeons are not forgotten early

    def test_new_contradiction_outweighs_old_support(self):
        led = Ledger()
        for i in range(6):
            led.observe(("k",), supports=True, source=f"a{i}", ts=0.0)
        led.observe(("k",), supports=False, source="b1", ts=40 * DAY)
        s, a = led.records[("k",)].counts(40 * DAY, led.policy)
        self.assertAlmostEqual(s + a, 7.0)
        self.assertGreater(a, 1.0)  # one recent observation weighs more than one old one
        self.assertIsNone(led.usable(("k",), 40 * DAY))

    def test_unobserved_claim_expires_to_unknown(self):
        led = Ledger()
        for i in range(6):
            led.observe(("k",), supports=True, source=f"a{i}", ts=0.0)
        self.assertIsNotNone(led.usable(("k",), 10 * DAY))
        self.assertIsNone(led.usable(("k",), 61 * DAY))
        self.assertIsNone(led.rate(("k",), 61 * DAY))

    def test_recent_contradiction_from_two_sources_quarantines(self):
        led = Ledger()
        for i in range(6):
            led.observe(("k",), supports=True, source=f"a{i}", ts=0.0)
        led.observe(("k",), supports=False, source="b1", ts=30 * DAY)
        led.observe(("k",), supports=False, source="b2", ts=30 * DAY + 1)
        self.assertEqual(led.records[("k",)].status, QUARANTINED)
        self.assertIsNone(led.usable(("k",), 30 * DAY + 2))
        self.assertIsNone(led.rate(("k",), 30 * DAY + 2))
        # one fresh supporter is not enough to leave quarantine
        led.observe(("k",), supports=True, source="c1", ts=30 * DAY + 3)
        self.assertEqual(led.records[("k",)].status, QUARANTINED)

    def test_rate_needs_min_sources_and_bounds_contain_truth(self):
        led = Ledger()
        self.assertIsNone(led.rate(("r",), 0.0))
        rng = random.Random(3)
        for i in range(200):
            led.observe(("r",), supports=rng.random() < 0.3, source=f"s{i}", ts=0.0)
        lo, hi, n = led.rate(("r",), 0.0)
        self.assertTrue(lo < 0.3 < hi)
        self.assertEqual(n, 200)

    def test_rejects_bad_observations(self):
        led = Ledger()
        with self.assertRaises(ValueError):
            led.observe(("k",), supports=True, source="", ts=0.0)
        with self.assertRaises(ValueError):
            led.observe(("k",), supports=True, source="a", ts=math.nan)
        with self.assertRaises(ValueError):
            led.observe("k", supports=True, source="a", ts=0.0)

    def test_json_round_trip_preserves_decisions(self):
        led = Ledger()
        for i in range(6):
            led.observe(("landmark", 1, "boss_kill", 7, (1, 2, 3)), supports=True, source=f"a{i}", ts=0.0,
                        payload={"x": 1.0, "y": 2.0, "z": 3.0, "rank": 0.0})
        back = Ledger.from_json(led.to_json())
        self.assertEqual(back.stats(), led.stats())
        self.assertIsNotNone(back.usable(("landmark", 1, "boss_kill", 7, (1, 2, 3)), 1.0))


class TopoTests(unittest.TestCase):
    def test_large_jumps_are_not_edges(self):
        samples = [[0, 0, 0, 0], [3, 20, 0, 0], [6, 300, 300, 0]]  # release/graveyard jump
        self.assertEqual(len(topo.edges_of(samples)), 1)

    def test_floors_are_separate_cells(self):
        self.assertNotEqual(topo.cell(-215, -595, 36), topo.cell(-215, -595, 19))

    def test_moved_landmark_is_contradiction_not_average(self):
        led = Ledger()
        for i in range(6):
            topo.observe_trace(led, {"attempt": f"a{i}", "map": 9, "samples": [],
                                     "events": [{"t": 1, "type": "boss_kill", "entry": 5, "x": 0, "y": 0, "z": 0}]},
                               ts=0.0)
        self.assertEqual(len(topo.learned_route(led, 9, 1.0)), 1)
        recs = led.usable_prefix(("landmark", 9), 1.0)
        self.assertEqual(len(recs), 1)
        for i in range(3):
            topo.observe_trace(led, {"attempt": f"b{i}", "map": 9, "samples": [],
                                     "events": [{"t": 1, "type": "boss_kill", "entry": 5, "x": 200, "y": 0, "z": 0}]},
                               ts=1.0)
        old = led.records[recs[0].key]
        self.assertEqual(old.payload["x"], 0)  # never averaged with the new place
        self.assertIsNone(led.usable(old.key, 2.0))

    def test_shortest_path_avoids_unknown_cells(self):
        g = {(0, 0, 0): {(1, 0, 0)}, (1, 0, 0): {(0, 0, 0), (2, 0, 0)}, (2, 0, 0): {(1, 0, 0)}}
        self.assertEqual(topo.shortest_path(g, (0, 0, 0), (2, 0, 0)), [(0, 0, 0), (1, 0, 0), (2, 0, 0)])
        self.assertIsNone(topo.shortest_path(g, (0, 0, 0), (9, 0, 0)))


class PoisoningRegressionTests(unittest.TestCase):
    """Review findings P1-1 / P1-2: one source must not move a promoted route."""

    @staticmethod
    def _honest(led, n):
        for i in range(n):
            topo.observe_trace(led, {"attempt": f"h{i}", "map": 9, "samples": [], "events": [
                {"t": 1, "type": "boss_kill", "entry": 1, "x": 0, "y": 0, "z": 0},
                {"t": 2, "type": "boss_kill", "entry": 2, "x": 100, "y": 0, "z": 0}]}, ts=0.0)

    def test_duplicate_flood_cannot_reorder_route(self):
        led = Ledger()
        self._honest(led, 6)
        before = [w["entry"] for w in topo.learned_route(led, 9, 1.0)]
        self.assertEqual(before, [1, 2])  # positive control
        evil = [{"t": 0, "type": "boss_kill", "entry": 2, "x": 100, "y": 0, "z": 0}]
        evil += [{"t": 1 + i * 1e-4, "type": "lever", "entry": 77, "x": 50, "y": 50, "z": 0} for i in range(2000)]
        evil += [{"t": 5, "type": "boss_kill", "entry": 1, "x": 0, "y": 0, "z": 0}]
        topo.observe_trace(led, {"attempt": "evil", "map": 9, "samples": [], "events": evil}, ts=0.5)
        self.assertEqual([w["entry"] for w in topo.learned_route(led, 9, 1.0)], [1, 2])

    def test_same_source_replay_cannot_move_payload(self):
        led = Ledger()
        self._honest(led, 6)
        key = next(k for k in led.records if k[:4] == ("landmark", 9, "boss_kill", 1))
        for _ in range(100):
            led.observe(key, supports=True, source="replayer", ts=0.5, payload={"x": 0, "y": 0, "z": 0, "rank": 50.0})
        self.assertEqual(led.records[key].payload["rank"], 0.0)  # median over 7 sources

    def test_collusion_boundary_is_measured_not_hidden(self):
        r3 = experiment.poison(Ledger(), [5], ["e1", "e2", "e3"], 0.0)
        r6 = experiment.poison(Ledger(), [5], [f"e{i}" for i in range(6)], 0.0)
        self.assertEqual(experiment._count_fake(r3), 0)
        self.assertGreater(experiment._count_fake(r6), 0)  # 6 agreeing sources defeat the ledger by design


class ExportTests(unittest.TestCase):
    def test_out_of_range_records_are_skipped_not_fatal(self):
        led = Ledger()
        for i in range(6):
            topo.observe_trace(led, {"attempt": f"a{i}", "map": 7, "samples": [], "events": [
                {"t": 1, "type": "boss_kill", "entry": 1, "x": 0, "y": 0, "z": 0},
                {"t": 2, "type": "boss_kill", "entry": 2, "x": 100, "y": 0, "z": 0},
                {"t": 3, "type": "boss_kill", "entry": 3, "x": 25000, "y": 0, "z": 0}]}, ts=0.0)
        text = export_priors(led, [7, 200001], 1.0)
        self.assertNotIn("25000", text)
        self.assertEqual(sum(1 for line in text.splitlines() if line.startswith("W 7 ")), 2)
        self.assertNotIn("M 200001", text)


class FailureTests(unittest.TestCase):
    def test_classification(self):
        self.assertEqual(failures.classify({"type": "unreachable"}), failures.UNREACHABLE)
        self.assertEqual(failures.classify({"type": "unreachable_target"}), failures.UNREACHABLE)
        self.assertEqual(failures.classify({"type": "wipe", "boss": True}), failures.WIPE_BOSS)
        self.assertEqual(failures.classify({"type": "wipe", "attackers": 6}), failures.WIPE_PACK)
        self.assertEqual(failures.classify({"type": "outcome", "reason": "run_stalled"}), failures.STALL)
        self.assertEqual(failures.classify({"type": "outcome", "reason": "boss_killed:e639:b6:l67"}),
                         failures.UNKNOWN)

    def test_budget_is_bounded_and_backs_off(self):
        b = failures.RecoveryBudget()
        self.assertTrue(b.allow(failures.WIPE_PACK, 0))
        self.assertFalse(b.allow(failures.WIPE_PACK, 10))  # backoff 30 s
        self.assertTrue(b.allow(failures.WIPE_PACK, 31))
        self.assertFalse(b.allow(failures.WIPE_PACK, 1000))  # budget of 2 spent
        self.assertFalse(b.allow(failures.ENTRY, 0))
        for cls, rec in failures.RECOVERY.items():
            self.assertNotIn("teleport", rec.primitive, cls)


class ExtractTests(unittest.TestCase):
    LOG = [
        "2026-12-07 00:20:00 [Companion] Proofwarden lead decision: target=Defias Miner targetDist=26.0 lead=true "
        "ownerGrouped=false peek=true wp=(-192.9,-448.2,54.4) pos=(-16.4,-383.1,61.8) combat=false",
        "2026-12-07 00:20:15 [Companion] Proofwarden lead decision: target=none targetDist=0.0 lead=true "
        "ownerGrouped=false peek=true wp=(-192.9,-448.2,54.4) pos=(-40.0,-390.0,60.0) combat=false",
        "2026-12-07 00:20:16 [Companion] Proofhex lead decision: target=none targetDist=0.0 lead=false "
        "ownerGrouped=false peek=false wp=(0.0,0.0,0.0) pos=(999.0,999.0,0.0) combat=false",
        "2026-12-07 00:21:00 [Companion] Proofwarden opened unlocked dungeon door/lever 'Door Lever' (entry 101831)",
        "2026-12-07 00:22:00 [Companion] Proofwarden pull target Defias Miner unreachable, set aside for 120 s",
        "2026-12-07 00:23:00 [Companion] wipe in instance 77 (last death: Proofmend)",
        "2026-12-07 01:10:00 [CompanionCoop] Group 5 defeated final boss Edwin VanCleef (entry 639) on map 36 "
        "— starting loot grace",
        "2026-12-07 01:11:02 [CompanionCoop] Opportunity #58 finalized as 'completed' (boss_killed:e639:b6:l67)",
    ]

    def test_parses_master_format_strings_for_one_tank(self):
        tr = extract.parse_log(self.LOG, "Proofwarden")
        self.assertEqual(len(tr["samples"]), 2)  # Proofhex line ignored
        types = [e["type"] for e in tr["events"]]
        self.assertEqual(types, ["lever", "unreachable_target", "wipe", "boss_kill", "outcome"])
        self.assertEqual(tr["events"][0]["entry"], 101831)
        self.assertEqual(tr["events"][2]["instance"], 77)
        self.assertEqual(tr["attribution"], "time_window")

    def test_log_positions_are_too_sparse_for_topology(self):
        # 15 s lead-decision cadence at ~7 yd/s is ~100 yd between samples: no edges. The 3 s sampler is needed.
        samples = [[i * 15.0, i * 100.0, 0.0, 0.0] for i in range(6)]
        self.assertEqual(topo.edges_of(samples), [])

    def test_positions_jsonl_skips_malformed_rows(self):
        rows = ['{"t": 1, "bots": [{"g": 7, "m": 36, "x": 1, "y": 2, "z": 3}]}', "not json",
                '{"t": 2, "bots": [{"g": 7, "m": 36, "x": "bad"}]}', '{"t": 3, "bots": [{"g": 7, "m": 0, "x": 1, '
                '"y": 1, "z": 1}]}', "[1, 2]", '{"t": 4, "bots": "x"}',
                '{"t": 5, "bots": [{"g": 7, "m": 36, "x": NaN, "y": 1, "z": 1}]}']
        self.assertEqual(extract.parse_positions(rows, 7, 36), [[1.0, 1.0, 2.0, 3.0]])


class ExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = experiment.run_all(quick=True)

    def test_deterministic(self):
        d = sim.generate(101, 1)
        a = experiment.run_case(d, "std", sim.Policy("naive"), 5, "x")
        b = experiment.run_case(d, "std", sim.Policy("naive"), 5, "x")
        self.assertEqual((a["time_s"], a["outcome"], a["room_path"]), (b["time_s"], b["outcome"], b["room_path"]))

    def test_learning_reduces_unreachable_attempts_on_seen_maps(self):
        arms = self.res["E1_cross_party_seen_maps"]["arms"]
        self.assertLess(arms["site_only"]["unreachable"], arms["naive"]["unreachable"])
        self.assertLess(arms["experienced"]["vs_naive"]["time_s"]["hi95"], 0)

    def test_memorizer_fails_to_generalize_but_learner_does_not(self):
        n2 = self.res["N2_memorizer"]
        self.assertLess(n2["heldout"]["memorizer"]["completion"], n2["heldout"]["naive"]["completion"])
        self.assertGreaterEqual(n2["heldout"]["experienced"]["completion"], n2["heldout"]["naive"]["completion"])

    def test_heldout_maps_get_no_site_priors(self):
        arms = self.res["E2_cross_dungeon_heldout_maps"]["arms"]
        self.assertEqual(arms["experienced"], {**arms["general_only"], "vs_naive": arms["experienced"]["vs_naive"]})
        self.assertEqual(arms["experienced"]["prior_failures"], 0)

    def test_shuffled_control_gives_no_time_benefit_and_is_bounded(self):
        arms = self.res["N1_shuffled_evidence"]["arms"]
        self.assertGreater(arms["shuffled"]["vs_naive"]["time_s"]["mean"], 0)  # worse, not better
        self.assertLessEqual(arms["shuffled"]["prior_failures"], 2)  # circuit breaker

    def test_poisoning_does_not_promote_fake_landmarks(self):
        self.assertEqual(self.res["A1_poison_one_source"]["fake_landmarks_promoted"], 0)
        self.assertEqual(self.res["A1b_poison_three_sources"]["fake_landmarks_promoted"], 0)
        # Six colluders promote fakes. The circuit breaker bounds the harm; it does not remove it. With the
        # runtime-view consumer (F5) the harm is measurable (about -0.02 completion in the full run), so the
        # bound asserted is: at most maxPriorFailures contradictions and at most 0.10 below naive.
        c = self.res["A1c_poison_six_sources"]
        self.assertGreater(c["fake_landmarks_promoted"], 0)
        self.assertLessEqual(c["result"]["arms"]["poisoned6"]["prior_failures"], 2)
        self.assertGreaterEqual(c["result"]["arms"]["poisoned6"]["completion"],
                                c["result"]["arms"]["naive"]["completion"] - 0.10)
        a = self.res["A1_poison_one_source"]["result"]["arms"]
        self.assertEqual(a["poisoned"]["completion"], a["experienced"]["completion"])

    def test_review_finding_experiments(self):
        f2 = self.res["F2_correlated_defect"]["false_blocks_promoted"]
        self.assertGreater(f2["attempt_counting"], 0)
        self.assertEqual(f2["cluster_counting"], 0)
        cost = self.res["F2_party_diversity_cost"]
        self.assertEqual(cost["1"]["promoted"], 0)  # one party alone learns nothing it can share
        self.assertEqual(cost["2"]["promoted"], 0)
        self.assertEqual(cost["3"]["maps_with_route"], len(experiment.TRAIN_MAPS))
        p1 = self.res["P1_procedure_temporal_vs_causal"]
        self.assertEqual(p1["causal"]["false_promoted"], 0)
        self.assertGreater(p1["temporal"]["false_promoted"], 0)  # the decoy lever fools the first draft
        self.assertGreater(self.res["F3_directed_vs_undirected"]["undirected_edges_promoted"],
                           self.res["F3_directed_vs_undirected"]["directed_edges_promoted"])

    def test_one_lucky_run_promotes_nothing(self):
        self.assertEqual(self.res["A3_one_lucky_run"]["promoted"], 0)
        self.assertEqual(self.res["A3_one_lucky_run"]["route_after_one_run"], 0)

    def test_stale_priors_are_dropped_within_one_attempt(self):
        s = self.res["A2_stale_after_change"]["series"]
        self.assertLessEqual(s[0]["prior_failures"], 2)
        self.assertEqual(s[0]["landmarks_usable"], 0)
        self.assertTrue(all(x["exp_ok"] or not x["naive_ok"] for x in s))

    def test_results_are_labelled_synthetic(self):
        self.assertIn("SYNTHETIC", self.res["manifest"]["label"])


def _trace(attempt, events, samples=(), m=9):
    return {"attempt": attempt, "map": m, "samples": [list(x) for x in samples], "events": events}


class EvidenceIndependenceTests(unittest.TestCase):
    """Review finding F2: distinct attempt ids are not independent evidence."""

    KEY = ("landmark", 9, "boss_kill", 1, (0, 0, 0))

    def test_one_party_repeating_cannot_promote(self):
        led = Ledger()
        for i in range(20):
            led.observe(self.KEY, supports=True, source=f"a{i}", ts=0.0, cluster="partyA|r1")
        self.assertNotEqual(led.records[self.KEY].status, PROMOTED)
        led2 = Ledger()
        for i in range(20):  # the same evidence without cluster labels: the first draft promoted it
            led2.observe(self.KEY, supports=True, source=f"a{i}", ts=0.0)
        self.assertEqual(led2.records[self.KEY].status, PROMOTED)

    def test_three_parties_with_two_runs_each_promote(self):
        led = Ledger()
        for p in "ABC":
            for i in range(2):
                led.observe(self.KEY, supports=True, source=f"{p}{i}", ts=0.0, cluster=f"{p}|r1")
        self.assertEqual(led.records[self.KEY].status, PROMOTED)

    def test_rate_design_effect(self):
        agree, odd = Ledger(), Ledger()
        for p in "ABCD":
            for i in range(10):
                agree.observe(("r",), supports=i % 5 == 0, source=f"{p}{i}", ts=0.0, cluster=p)
                # cluster D always "fails": a party-specific defect
                odd.observe(("r",), supports=(p == "D") or i % 5 == 0, source=f"{p}{i}", ts=0.0, cluster=p)
        _, _, icc_agree = agree.records[("r",)].rate_counts(0.0, agree.policy)
        _, _, icc_odd = odd.records[("r",)].rate_counts(0.0, odd.policy)
        self.assertEqual(icc_agree, agree.policy.icc_floor)  # agreement does not prove independence
        self.assertGreater(icc_odd, 0.3)
        lo, hi, _ = odd.rate(("r",), 0.0)
        lo_blind, hi_blind, _ = Ledger.rate(_relabel(odd), ("r",), 0.0)
        self.assertGreater(hi - lo, hi_blind - lo_blind)  # correlated evidence -> wider interval

    def test_single_cluster_rate_is_one_effective_observation(self):
        led = Ledger()
        for i in range(30):
            led.observe(("r",), supports=True, source=f"a{i}", ts=0.0, cluster="A")
        s, a, icc = led.records[("r",)].rate_counts(0.0, led.policy)
        self.assertEqual(icc, 1.0)
        self.assertAlmostEqual(s + a, 1.0)

    def test_one_extra_party_does_not_collapse_the_interval(self):
        # Review cycle 2, P2-2: 40 clean runs by party A and one by party B gave an upper bound of 0.062.
        led = Ledger()
        for i in range(40):
            led.observe(("r",), supports=False, source=f"a{i}", ts=0.0, cluster="A", statistic=True)
        led.observe(("r",), supports=False, source="b0", ts=0.0, cluster="B", statistic=True)
        self.assertGreater(led.rate(("r",), 0.0)[1], 0.3)

    def test_effective_size_never_exceeds_raw_evidence(self):
        led = Ledger()
        led.observe(("r",), supports=True, source="a", ts=0.0, cluster="A", weight=0.5, statistic=True)
        s, a, _ = led.records[("r",)].rate_counts(0.0, led.policy)
        self.assertLessEqual(s + a, 0.5 + 1e-12)

    def test_statistics_are_never_promoted_or_quarantined(self):
        # Review cycle 2, P2-5: 8 wipes then 10 clean runs quarantined the rate and rate() forgot it.
        led = Ledger()
        for i in range(8):
            led.observe(("w",), supports=True, source=f"a{i}", ts=0.0, statistic=True)
        for i in range(10):
            led.observe(("w",), supports=False, source=f"b{i}", ts=1.0, statistic=True)
        self.assertEqual(led.records[("w",)].status, CANDIDATE)
        self.assertIsNotNone(led.rate(("w",), 2.0))
        self.assertTrue(Ledger.from_json(led.to_json()).records[("w",)].statistic)

    def test_clusters_survive_json(self):
        led = Ledger()
        led.observe(self.KEY, supports=True, source="a", ts=0.0, cluster="A|r1")
        back = Ledger.from_json(led.to_json())
        self.assertEqual(back.records[self.KEY].cluster_of("a"), "c:A|r1")

    def test_trace_cluster_is_party_and_revision(self):
        self.assertEqual(topo.trace_cluster({"party": "p1", "revision": "abc"}), "p1|abc")
        self.assertIsNone(topo.trace_cluster({}))


def _relabel(led):
    out = Ledger.from_json(led.to_json(), led.policy)
    for r in out.records.values():
        r.source_cluster = {}
    return out


class DirectedEdgeTests(unittest.TestCase):
    """Review finding F3: directed, time-validated, conditional edges."""

    def test_edges_are_directed(self):
        self.assertEqual(topo.edges_of([[0, 0, 0, 0], [3, 16, 0, 0]]), [((0, 0, 0), (2, 0, 0))])
        led = Ledger()
        for i in range(8):
            topo.observe_trace(led, _trace(f"a{i}", [], [[0, 0, 0, 0], [3, 16, 0, 0]]), ts=0.0)
        self.assertIsNotNone(led.usable(("edge", 9, (0, 0, 0), (2, 0, 0)), 1.0))
        self.assertNotIn(("edge", 9, (2, 0, 0), (0, 0, 0)), led.records)  # never learned as the way back

    def test_time_validation(self):
        ok = [[0, 0, 0, 0], [3, 16, 0, 0]]
        self.assertEqual(len(topo.edges_of(ok)), 1)
        self.assertEqual(topo.edges_of([[0, 0, 0, 0], [60, 16, 0, 0]]), [])  # sampling gap: path unknown
        self.assertEqual(topo.edges_of([[0, 0, 0, 0], [0.5, 20, 0, 0]]), [])  # 40 yd/s: charge or blink
        self.assertEqual(topo.edges_of([[3, 0, 0, 0], [3, 16, 0, 0]]), [])  # dt = 0
        self.assertEqual(topo.edges_of([[3, 0, 0, 0], [1, 16, 0, 0]]), [])  # time runs backwards
        self.assertEqual(topo.edges_of([[0, 0, 0, 0], [float("nan"), 16, 0, 0]]), [])

    def test_undirected_ablation_records_both_directions(self):
        led = Ledger()
        topo.observe_trace(led, dict(_trace("a", [], [[0, 0, 0, 0], [3, 16, 0, 0]]), directed=False), ts=0.0)
        self.assertIn(("edge", 9, (2, 0, 0), (0, 0, 0)), led.records)

    def test_gated_edge_is_unusable_until_its_door(self):
        led = Ledger()
        for i in range(8):
            ev = [{"t": 0.0, "type": "door", "entry": 77, "x": 0.0, "y": 0.0, "z": 0.0}]
            topo.observe_trace(led, _trace(f"a{i}", ev, [[1, 0, 0, 0], [4, 16, 0, 0]]), ts=0.0)
        self.assertIsNotNone(led.usable(("gated", 9, (0, 0, 0), (2, 0, 0), 77), 1.0))
        self.assertNotIn((0, 0, 0), topo.known_graph(led, 9, 1.0))
        self.assertIn((2, 0, 0), topo.known_graph(led, 9, 1.0, open_doors={77})[(0, 0, 0)])


class GateContradictionTests(unittest.TestCase):
    def test_crossing_without_the_door_refutes_the_gate(self):
        led = Ledger()
        door = [{"t": 0.0, "type": "door", "entry": 77, "x": 0.0, "y": 0.0, "z": 0.0}]
        for i in range(6):
            topo.observe_trace(led, _trace(f"a{i}", door, [[1, 0, 0, 0], [4, 16, 0, 0]]), ts=0.0)
        self.assertIsNotNone(led.usable(("gated", 9, (0, 0, 0), (2, 0, 0), 77), 1.0))
        for i in range(4):
            topo.observe_trace(led, _trace(f"b{i}", [], [[1, 0, 0, 0], [4, 16, 0, 0]]), ts=3600.0)
        self.assertIsNone(led.usable(("gated", 9, (0, 0, 0), (2, 0, 0), 77), 3601.0))
        self.assertIn((2, 0, 0), topo.known_graph(led, 9, 3601.0)[(0, 0, 0)])


class ProcedureEvidenceTests(unittest.TestCase):
    """Review finding F4: order is association; a requirement needs a within-attempt contrast."""

    LEVER = {"type": "lever", "entry": 5, "x": 0.0, "y": 0.0, "z": 0.0}
    DOOR = {"type": "door", "entry": 7, "x": 40.0, "y": 0.0, "z": 0.0}

    def _ev(self, *items):
        return [dict(e, t=float(t)) for t, e in items]

    def test_order_alone_never_promotes_a_requirement(self):
        led = Ledger()
        for i in range(12):
            topo.observe_trace(led, _trace(f"a{i}", self._ev((1, self.LEVER), (2, self.DOOR))), ts=0.0)
        self.assertIsNotNone(led.usable(("lever_precedes", 9, 7, 5), 1.0))
        self.assertNotIn(("requires", 9, 7, 5), led.records)
        self.assertEqual(topo.required_levers(led, 9, 1.0), {})

    def test_blocked_then_lever_then_pass_supports_and_pass_without_refutes(self):
        led = Ledger()
        blocked = {"type": "door_blocked", "entry": 7}
        for i in range(6):
            topo.observe_trace(led, _trace(f"a{i}", self._ev((1, blocked), (2, self.LEVER), (3, self.DOOR))), ts=0.0)
        self.assertEqual(topo.required_levers(led, 9, 1.0), {7: {5}})
        for i in range(3):  # the door opens without the lever: necessity is falsified
            topo.observe_trace(led, _trace(f"b{i}", self._ev((1, self.DOOR))), ts=3600.0)
        self.assertEqual(topo.required_levers(led, 9, 3601.0), {})

    def test_two_candidate_levers_split_the_credit(self):
        led = Ledger()
        other = dict(self.LEVER, entry=6)
        blocked = {"type": "door_blocked", "entry": 7}
        for i in range(6):
            topo.observe_trace(led, _trace(f"a{i}", self._ev((1, blocked), (2, self.LEVER), (2.5, other),
                                                              (3, self.DOOR))), ts=0.0)
        # Six attempts that cannot tell the levers apart are not enough to promote either.
        self.assertEqual(topo.required_levers(led, 9, 1.0), {})

    def test_temporal_ablation_reproduces_first_draft(self):
        led = Ledger()
        for i in range(8):
            topo.observe_trace(led, dict(_trace(f"a{i}", self._ev((1, self.LEVER), (2, self.DOOR))),
                                         temporal_procedures=True), ts=0.0)
        self.assertEqual(topo.required_levers(led, 9, 1.0), {7: {5}})


class ExpiryTests(unittest.TestCase):
    """Review finding F6: the file expires with the earliest record it asserts."""

    def _ledger(self, blocked_ts, landmark_ts=50 * 86400.0):
        led = Ledger()
        for i in range(8):
            for e, (x, y) in ((1, (0.0, 0.0)), (2, (16.0, 0.0))):
                led.observe(("landmark", 9, "boss_kill", e, topo.cell(x, y, 0.0)), supports=True,
                            source=f"s{i}", ts=landmark_ts, payload={"x": x, "y": y, "z": 0.0, "rank": float(e)})
            led.observe(("blocked", 9, (5, 5, 0), (6, 5, 0)), supports=True, source=f"s{i}", ts=blocked_ts)
        return led

    def _expires(self, text):
        return int([ln for ln in text.splitlines() if ln.startswith("M ")][0].split()[2])

    def test_blocked_edge_expiry_bounds_the_file(self):
        now = 51 * 86400.0
        led = self._ledger(blocked_ts=1 * 86400.0)
        text = export_priors(led, [9], now)
        self.assertIn("B 9 5 5 0 6 5 0", text)
        self.assertEqual(self._expires(text), int(1 * 86400.0 + led.policy.expire_after_s))
        # After the blocked edge expires it is no longer exported, and the file then lasts as long as the landmarks.
        later = export_priors(led, [9], 1 * 86400.0 + led.policy.expire_after_s + 1)
        self.assertNotIn("B 9", later)
        self.assertEqual(self._expires(later), int(50 * 86400.0 + led.policy.expire_after_s))

    def test_corridor_edges_bound_the_file(self):
        led = Ledger()
        pts = [(0.0, 0.0), (16.0, 0.0), (32.0, 0.0), (48.0, 0.0), (64.0, 0.0), (80.0, 0.0)]
        for i in range(8):
            for e, (x, y) in ((1, pts[0]), (2, pts[-1])):
                led.observe(("landmark", 9, "boss_kill", e, topo.cell(x, y, 0.0)), supports=True,
                            source=f"s{i}", ts=40 * 86400.0, payload={"x": x, "y": y, "z": 0.0, "rank": float(e)})
            topo.observe_trace(led, _trace(f"s{i}", [], [[3.0 * k, x, y, 0.0] for k, (x, y) in enumerate(pts)]),
                               ts=10 * 86400.0)
        text = export_priors(led, [9], 41 * 86400.0)
        self.assertIn("W 9 4 0", text)  # corridor waypoints exported (F5)
        self.assertEqual(self._expires(text), int(10 * 86400.0 + led.policy.expire_after_s))

    def test_omitted_lever_refutation_bounds_the_file(self):
        # A lever the route leaves out (its necessity was refuted) is an assertion too: the file must not
        # outlive the refuting records (review P3).
        led = self._ledger(blocked_ts=50 * 86400.0)
        for i in range(8):
            led.observe(("landmark", 9, "lever", 7, topo.cell(8.0, 0.0, 0.0)), supports=True, source=f"s{i}",
                        ts=50 * 86400.0, payload={"x": 8.0, "y": 0.0, "z": 0.0, "rank": 1.5})
            led.observe(("requires", 9, 3, 7), supports=False, source=f"s{i}", ts=5 * 86400.0)
        now = 51 * 86400.0
        self.assertEqual(topo.omission_keys(led, 9, now), [("requires", 9, 3, 7)])
        text = export_priors(led, [9], now)
        self.assertNotIn("W 9 2 7", text)  # the refuted lever is left out
        self.assertEqual(self._expires(text), int(5 * 86400.0 + led.policy.expire_after_s))

    def test_lower_bound_is_constant_after_the_last_observation(self):
        led = Ledger()
        for i in range(9):
            led.observe(("x",), supports=i % 4 != 0, source=f"s{i}", ts=i * 5 * 86400.0)
        rec = led.records[("x",)]
        t0 = 41 * 86400.0
        for later in (t0, t0 + 10 * 86400.0, t0 + 59 * 86400.0):
            self.assertAlmostEqual(rec.lower_bound(later, led.policy), rec.lower_bound(t0, led.policy), places=12)


class RuntimeViewTests(unittest.TestCase):
    """Review finding F5: the simulated runtime reads only what the header reads."""

    def test_export_round_trips_through_the_runtime_view(self):
        led, _, now = experiment.train(experiment.TRAIN_MAPS[:2], attempts_per_map=8)
        view = runtime_view.parse(export_priors(led, experiment.TRAIN_MAPS[:2], now))
        self.assertIsNotNone(view)
        mv = runtime_view.choose(view, 101, False, now)
        self.assertIsNotNone(mv)
        self.assertTrue(any(w[0] == "corridor" for w in mv.waypoints))
        self.assertIsNone(runtime_view.choose(view, 101, True, now))  # stock wins
        self.assertIsNone(runtime_view.choose(view, 101, False, mv.expires))  # expired

    def test_rejects_like_the_header(self):
        for bad in ("HCEXP 1\nEND\n", "HCEXP 2\nW 9 1 1 0 0 0 0.9\nEND\n", "HCEXP 2\nM 9 5 1\n",
                    "HCEXP 2\nM 9 5 1\nB 9 1 1 1 1 1 1\nEND\n", "HCEXP 2\nM 9 5 1\nW 9 5 1 0 0 0 0.9\nEND\n"):
            self.assertIsNone(runtime_view.parse(bad), bad)



PARITY_HARNESS = r"""
#include <cstdio>
#include <string>
#include <vector>
#include "CompanionExperienceLogic.h"
using namespace CompanionExperience;
static PriorsTable gT;
int main()
{
    std::size_t n = 0;
    while (std::scanf("%zu", &n) == 1)
    {
        std::getchar();
        std::vector<char> buf(n ? n : 1);
        std::size_t got = n ? std::fread(buf.data(), 1, n, stdin) : 0;
        if (got != n) return 2;
        std::printf("%d\n", ParsePriors(buf.data(), n, gT).error == ParseError::None ? 1 : 0);
    }
    return 0;
}
"""


@unittest.skipUnless(shutil.which("g++"), "g++ not installed")
class ParserParityTests(unittest.TestCase):
    """Review cycle 2, P2-3: the Python runtime view must accept and reject exactly what the header does."""

    def test_differential_fuzz(self):
        led, _, now = experiment.train(experiment.TRAIN_MAPS[:2], attempts_per_map=8)
        good = export_priors(led, experiment.TRAIN_MAPS[:2], now).encode()
        rng = random.Random(20261208)
        tokens = [b" ", b"  ", b"-", b"+", b".", b"e", b"0", b"9", b"\n", b"\r", b"\0", b"_", b"END\n",
                  b"M 1 5 1\n", b"W 9 4 0 1.5 2 3 0.7\n", b"B 101 1 2 3 1 2 3\n", b"\xd9\xa1", b"2147483648",
                  b"18446744073709551616", b"1.1234567", b"0.000"]
        cases = [good, good.replace(b"HCEXP 2", b"HCEXP 02"), good + b"\n\n", good.rstrip(b"\n")]
        for _ in range(1500):
            b = bytearray(good)
            for _ in range(rng.randint(1, 3)):
                pos = rng.randrange(len(b))
                op = rng.random()
                if op < 0.4:
                    b[pos:pos + 1] = rng.choice(tokens)
                elif op < 0.7:
                    b[pos:pos] = rng.choice(tokens)
                else:
                    del b[pos:pos + rng.randint(1, 4)]
            cases.append(bytes(b))
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "p.cpp"
            src.write_text(PARITY_HARNESS)
            exe = Path(tmp) / "p"
            b = subprocess.run(["g++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", f"-I{BOT_DIR}", str(src),
                                "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(b.returncode, 0, b.stderr)
            stdin = b"".join(str(len(c)).encode() + b"\n" + c for c in cases)
            r = subprocess.run([str(exe)], input=stdin, capture_output=True, timeout=120)
        cpp = r.stdout.decode().split()
        self.assertEqual(len(cpp), len(cases))
        accepted = 0
        for c, verdict in zip(cases, cpp):
            py = runtime_view.parse(c) is not None
            accepted += py
            self.assertEqual(py, verdict == "1", c[:200])
        self.assertGreater(accepted, 20)  # the fuzz is not all-reject


HARNESS = r"""
#include <cassert>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <sstream>
#include <string>
#include <random>
#include "CompanionExperienceLogic.h"
using namespace CompanionExperience;

#define LIT(x) std::string(x, sizeof(x) - 1)
static PriorsTable gT;  // ~110 KB: static, as the header asks

static ParseError P(std::string const& s) { return ParsePriors(s.data(), s.size(), gT).error; }

int main(int argc, char** argv)
{
    if (argc < 4) return 2;
    std::ifstream f(argv[1]);
    std::stringstream ss; ss << f.rdbuf();
    std::string const good = ss.str();
    std::uint64_t const now = std::strtoull(argv[2], nullptr, 10);
    std::uint32_t const map = std::strtoul(argv[3], nullptr, 10);
    assert(P(good) == ParseError::None);
    assert(gT.valid && gT.Find(map) != nullptr);
    MapPriors const* m = gT.Find(map);
    assert(m->waypointCount >= 2);
    Config cfg;
    // default OFF and stock-route equivalence
    assert(ChooseRoute(map, false, gT, now, cfg).source == RouteSource::None);
    assert(ChooseRoute(36, true, gT, now, cfg).source == RouteSource::Stock);
    cfg.enable = true;
    assert(ChooseRoute(map, false, gT, now, cfg).source == RouteSource::Learned);
    assert(ChooseRoute(map, true, gT, now, cfg).source == RouteSource::Stock);  // hand-authored wins
    assert(ChooseRoute(map, false, gT, m->expiresUnix, cfg).source == RouteSource::None);  // expired
    assert(ChooseRoute(999, false, gT, now, cfg).source == RouteSource::None);
    Config strict = cfg; strict.minConfidence = 1.01f;
    assert(ChooseRoute(map, false, gT, now, strict).source == RouteSource::None);
    Config manySources = cfg; manySources.minSources = 100000;
    assert(ChooseRoute(map, false, gT, now, manySources).source == RouteSource::None);
    // circuit breaker
    AttemptGuard g; assert(g.Allows()); g.NoteFailure(cfg); assert(g.Allows()); g.NoteFailure(cfg); assert(!g.Allows());
    // blocked legs are directed (schema 2) and exact
    if (m->blockedCount > 0) {
        BlockedEdge const& e = m->blocked[0];
        float ax = (e.a.cx + 0.5f) * kCellXY, ay = (e.a.cy + 0.5f) * kCellXY, az = (e.a.cz + 0.5f) * kCellZ;
        float bx = (e.b.cx + 0.5f) * kCellXY, by = (e.b.cy + 0.5f) * kCellXY, bz = (e.b.cz + 0.5f) * kCellZ;
        bool reverseListed = false;
        for (std::uint32_t i = 0; i < m->blockedCount; ++i)
            reverseListed = reverseListed || (m->blocked[i].a == e.b && m->blocked[i].b == e.a);
        assert(IsBlockedLeg(m, ax, ay, az, bx, by, bz));
        assert(IsBlockedLeg(m, bx, by, bz, ax, ay, az) == reverseListed);
        assert(!IsBlockedLeg(m, ax, ay, az, ax, ay, az));
    }
    assert(!IsBlockedLeg(nullptr, 0, 0, 0, 1, 1, 1));
    assert(!IsBlockedLeg(m, NAN, 0, 0, 1, 1, 1) && !IsBlockedLeg(m, 3.75e9f, 0, 0, 1, 1, 1));
    // store: empty -> no priors; a bad reload keeps the last good snapshot; a good one publishes
    static PriorsStore store;
    assert(store.Snapshot() == nullptr && Decide(store, map, false, now, cfg).choice.source == RouteSource::None);
    assert(Decide(store, 36, true, now, cfg).choice.source == RouteSource::Stock);
    assert(store.Reload(good.data(), good.size()).error == ParseError::None && store.Generation() == 1);
    RouteDecision held = Decide(store, map, false, now, cfg);
    assert(held.choice.source == RouteSource::Learned);
    assert(store.Reload("garbage", 7).error != ParseError::None && store.Generation() == 1);
    for (int i = 0; i < 5; ++i) assert(store.Reload(good.data(), good.size()).error == ParseError::None);
    assert(held.choice.learned->waypointCount >= 2);  // still alive after 5 reloads (owned snapshot)

    // adversarial files: every one must fail closed and leave the table invalid
    std::string const hdr = "HCEXP 2\nM 5 9999999999 6\n";
    struct { char const* name; std::string text; ParseError want; } bad[] = {
        {"empty", "", ParseError::Empty},
        {"no header", "M 5 1 1\nEND\n", ParseError::BadHeader},
        {"version", "HCEXP 1\nEND\n", ParseError::BadVersion},
        {"truncated", hdr + "W 5 1 7 1.0 2.0 3.0 0.9\n", ParseError::MissingEnd},
        {"nan", hdr + "W 5 1 7 nan 2.0 3.0 0.9\nEND\n", ParseError::BadNumber},
        {"inf", hdr + "W 5 1 7 inf 2.0 3.0 0.9\nEND\n", ParseError::BadNumber},
        {"exponent", hdr + "W 5 1 7 1e9 2.0 3.0 0.9\nEND\n", ParseError::BadNumber},
        {"far", hdr + "W 5 1 7 99999.0 2.0 3.0 0.9\nEND\n", ParseError::OutOfRange},
        {"conf", hdr + "W 5 1 7 1.0 2.0 3.0 1.5\nEND\n", ParseError::OutOfRange},
        {"kind", hdr + "W 5 9 7 1.0 2.0 3.0 0.9\nEND\n", ParseError::OutOfRange},
        {"unknown map", hdr + "W 6 1 7 1.0 2.0 3.0 0.9\nEND\n", ParseError::UnknownMap},
        {"dup map", hdr + "M 5 1 1\nEND\n", ParseError::DuplicateMap},
        {"zero sources", "HCEXP 2\nM 5 1 0\nEND\n", ParseError::OutOfRange},
        {"tag", hdr + "X 5 1\nEND\n", ParseError::UnknownRecord},
        {"after end", hdr + "END\nW 5 1 7 1.0 2.0 3.0 0.9\n", ParseError::UnknownRecord},
        {"trailing", hdr + "W 5 1 7 1.0 2.0 3.0 0.9 junk\nEND\n", ParseError::BadNumber},
        {"crlf", "HCEXP 2\r\nEND\r\n", ParseError::BadHeader},
        {"long", hdr + std::string(400, 'W') + "\nEND\n", ParseError::LineTooLong},
        {"neg map", "HCEXP 2\nM -5 1 1\nEND\n", ParseError::BadNumber},
        {"huge int", "HCEXP 2\nM 5 99999999999999999999999 1\nEND\n", ParseError::BadNumber},
        {"minus space", hdr + "B 5 - 5 1 1 2 2 2\nEND\n", ParseError::BadNumber},
        {"self edge", hdr + "B 5 1 1 1 1 1 1\nEND\n", ParseError::OutOfRange},
        {"nul", hdr + LIT("W 5 1 7 1.0 2.0 3.0 0.9\0GARBAGE\nEND\n"), ParseError::BadNumber},
        {"nul end", hdr + LIT("END\0XYZ\n"), ParseError::BadNumber},
    };
    for (auto const& b : bad) {
        ParseError e = P(b.text);
        if (e != b.want || gT.valid) { std::printf("FAIL %s got %d\n", b.name, (int)e); return 1; }
    }
    std::string many = "HCEXP 2\nM 5 9999999999 6\n";
    for (int i = 0; i < 33; ++i) many += "W 5 1 7 1.0 2.0 3.0 0.9\n";
    assert(P(many + "END\n") == ParseError::TooManyWaypoints && !gT.valid);

    // byte-mutation fuzz: never crash; success implies invariants
    std::mt19937_64 rng(20261208);
    int ok = 0;
    for (int i = 0; i < 20000; ++i) {
        std::string s = good;
        int edits = 1 + (int)(rng() % 4);
        for (int k = 0; k < edits && !s.empty(); ++k) {
            std::size_t at = rng() % s.size();
            switch (rng() % 3) {
                case 0: s[at] = (char)(rng() % 256); break;
                case 1: s.erase(at, 1 + rng() % 8); break;
                default: s.insert(at, 1, " -.0123456789\nWMBE"[rng() % 18]);
            }
        }
        if (P(s) == ParseError::None) {
            ++ok;
            assert(gT.valid && gT.mapCount <= kMaxMaps);
            for (std::uint32_t j = 0; j < gT.mapCount; ++j) {
                assert(gT.maps[j].waypointCount <= kMaxWaypoints && gT.maps[j].blockedCount <= kMaxBlocked);
                for (std::uint32_t w = 0; w < gT.maps[j].waypointCount; ++w) {
                    PriorWaypoint const& p = gT.maps[j].waypoints[w];
                    assert(std::isfinite(p.x) && std::isfinite(p.y) && std::isfinite(p.z));
                    assert(p.confidence >= 0.0f && p.confidence <= 1.0f);
                }
            }
        } else {
            assert(!gT.valid);
        }
    }

    // held-out route-recovery grading against hand-authored stock points
    MapPriors lp; lp.mapId = 36; lp.waypointCount = 2;
    lp.waypoints[0] = PriorWaypoint{-190.0f, -450.0f, 54.0f, WaypointKind::BossKill, 644, 0.8f};
    lp.waypoints[1] = PriorWaypoint{-80.0f, -820.0f, 39.0f, WaypointKind::BossKill, 639, 0.8f};
    StockPoint st[] = {{-192.915f, -448.211f, 54.4339f, 644}, {-243.0f, -578.6f, 51.1f, 0},
                       {-289.453f, -513.009f, 49.6785f, 643}, {-87.369f, -819.895f, 39.3004f, 639}};
    float d[4];
    std::uint32_t n = RouteDisagreement(st, 4, lp, d, 4);
    assert(n == 3 && d[0] > 0.0f && d[0] < 5.0f && d[1] < 0.0f && d[2] > 7.0f && d[2] < 8.0f);
    std::printf("ALL_EXPERIENCE_CPP_TESTS_PASSED fuzz_ok=%d\n", ok);
    return 0;
}
"""


CONCURRENCY_HARNESS = r"""
#include <atomic>
#include <cstdio>
#include <string>
#include <thread>
#include <vector>
#include "CompanionExperienceLogic.h"
using namespace CompanionExperience;

// NEGATIVE CONTROL: the first draft's two-slot double buffer, kept here verbatim so the test proves the
// checker can see the race it is meant to exclude.
struct OldDoubleBuffer
{
    PriorsTable tables[2];
    std::atomic<std::uint32_t> active{0};
    PriorsTable const& Active() const { return tables[active.load(std::memory_order_acquire) & 1u]; }
    void Reload(char const* t, std::size_t n)
    {
        std::uint32_t const next = (active.load(std::memory_order_relaxed) + 1u) & 1u;
        if (ParsePriors(t, n, tables[next]).error == ParseError::None)
            active.store(next, std::memory_order_release);
    }
};
static OldDoubleBuffer gOld;
static PriorsStore gStore;

static std::string File(int v)
{
    std::string s = "HCEXP 2\nM 5 9999999999 6\n";
    for (int i = 0; i < 8; ++i)
        s += "W 5 1 " + std::to_string(i) + " " + std::to_string(v) + ".0 2.0 3.0 0.9\n";
    return s + "END\n";
}

int main(int argc, char** argv)
{
    bool const old = argc > 1 && std::string(argv[1]) == "old";
    std::string const a = File(1), b = File(2);
    std::atomic<bool> stop{false};
    std::atomic<long> torn{0}, reads{0};
    if (old) gOld.Reload(a.data(), a.size()); else gStore.Reload(a.data(), a.size());
    std::vector<std::thread> readers;
    for (int k = 0; k < 3; ++k)
        readers.emplace_back([&] {
            Config c; c.enable = true;
            while (!stop)
            {
                MapPriors const* m = nullptr;
                RouteDecision d;
                if (old) m = gOld.Active().Find(5);
                else { d = Decide(gStore, 5, false, 1, c); m = d.choice.learned; }
                if (m == nullptr) { ++torn; continue; }
                for (int spin = 0; spin < 50; ++spin)  // hold the table across reloads on purpose
                    for (std::uint32_t i = 1; i < m->waypointCount; ++i)
                        if (m->waypoints[i].x != m->waypoints[0].x) ++torn;
                ++reads;
            }
        });
    std::thread second([&] {
        if (old) return;  // the old design only ever supported one loader
        for (int i = 0; i < 800; ++i) { auto const& f = (i & 1) ? b : a; gStore.Reload(f.data(), f.size()); }
    });
    for (int i = 0; i < 1600; ++i)
    {
        auto const& f = (i & 1) ? a : b;
        if (old) gOld.Reload(f.data(), f.size()); else gStore.Reload(f.data(), f.size());
        if (!old && i % 100 == 0) gStore.Reload("bad", 3);
    }
    second.join();
    stop = true;
    for (auto& t : readers) t.join();
    std::printf("CONCURRENCY torn=%ld reads=%ld\n", torn.load(), reads.load());
    return torn.load() == 0 ? 0 : 3;
}
"""


@unittest.skipUnless(shutil.which("g++"), "g++ not installed")
class PublicationConcurrencyTests(unittest.TestCase):
    """Review finding F1: reader lifetime across reloads, checked by ThreadSanitizer and by content."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        src = Path(cls.tmp.name) / "c.cpp"
        src.write_text(CONCURRENCY_HARNESS)
        cls.exe = Path(cls.tmp.name) / "c"
        b = subprocess.run(["g++", "-std=c++17", "-O1", "-g", "-pthread", "-fsanitize=thread", "-Wall", "-Wextra",
                            "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(cls.exe)], capture_output=True, text=True)
        cls.build = b

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _run(self, *args):
        if self.build.returncode != 0:
            self.skipTest("ThreadSanitizer runtime unavailable: " + self.build.stderr[-300:])
        return subprocess.run([str(self.exe), *args], capture_output=True, text=True, timeout=600,
                              env={"TSAN_OPTIONS": "halt_on_error=0 exitcode=66"})

    def test_negative_control_old_double_buffer_races(self):
        r = self._run("old")
        self.assertIn("ThreadSanitizer: data race", r.stderr)

    def test_snapshot_store_is_race_free_and_never_torn(self):
        r = self._run()
        self.assertNotIn("ThreadSanitizer", r.stderr, r.stderr[-2000:])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr[-2000:])
        self.assertIn("CONCURRENCY torn=0", r.stdout)


@unittest.skipUnless(shutil.which("g++"), "g++ not installed")
class NativeHeaderTests(unittest.TestCase):
    def test_exported_priors_round_trip_and_adversarial_inputs(self):
        led, _curve, now = experiment.train(experiment.TRAIN_MAPS, attempts_per_map=6)
        text = export_priors(led, experiment.TRAIN_MAPS, now)
        self.assertTrue(text.startswith("HCEXP 2\n") and text.endswith("END\n"))
        mapped = [int(line.split()[1]) for line in text.splitlines() if line.startswith("M ")]
        self.assertTrue(mapped, "positive control: training must yield at least one exportable map")
        self.assertTrue(set(mapped) <= set(experiment.TRAIN_MAPS))
        # held-out maps never appear: no knowledge was learned there
        self.assertEqual(export_priors(led, experiment.HELD_MAPS, now), "HCEXP 2\nEND\n")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "h.cpp"
            exe = Path(tmp) / "h"
            pri = Path(tmp) / "priors.txt"
            src.write_text(HARNESS)
            pri.write_text(text)
            flags = ["-std=c++17", "-O1", "-g", "-Wall", "-Wextra", "-Werror", f"-I{BOT_DIR}"]
            san = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"]
            build = subprocess.run(["g++", *flags, *san, str(src), "-o", str(exe)], capture_output=True, text=True)
            if build.returncode != 0:  # sanitizer runtime missing: still compile strictly
                build = subprocess.run(["g++", *flags, str(src), "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            run = subprocess.run([str(exe), str(pri), str(int(now) + 3600), str(mapped[0])], capture_output=True,
                                 text=True, timeout=300)
            self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
            self.assertIn("ALL_EXPERIENCE_CPP_TESTS_PASSED", run.stdout)


class KnowledgeGapTests(unittest.TestCase):
    def test_suggestions_are_bounded_expiring_shadow_and_only_for_eligible_maps(self):
        from hearthcore.experience import gaps
        led = Ledger()
        for i in range(2):  # one party, twice: candidate, not promoted, clusters missing
            led.observe(("landmark", 43, "boss_kill", 3654, (0, 0, 0)), supports=True, source=f"a{i}", ts=0.0,
                        cluster="p1|r1", payload={"x": 0.0, "y": 0.0, "z": 0.0, "rank": 0.0})
        s = gaps.suggest(led, [43, 48], 10.0, recent_parties={43: {"p1|r1"}})
        maps = [x["map"] for x in s]
        self.assertEqual(set(maps), {43, 48})  # 48 never seen
        self.assertNotIn(36, maps)  # not eligible -> never suggested
        for x in s:
            self.assertTrue(1.0 <= x["multiplier"] <= gaps.MAX_MULT)
            self.assertTrue(x["shadow"])
            self.assertEqual(x["expires_at"], int(10.0 + gaps.SUGGESTION_TTL_S))
        wc = [x for x in s if x["map"] == 43][0]
        self.assertIn("needs_new_party", wc["reasons"])
        self.assertEqual(wc["prefer_party_not_in"], ["p1|r1"])

    def test_no_gap_no_suggestion(self):
        from hearthcore.experience import gaps
        led, _, now = experiment.train([101], attempts_per_map=8, parties=4)
        self.assertEqual([x for x in gaps.suggest(led, [101], now) if "no_knowledge" in x["reasons"]], [])


if __name__ == "__main__":
    unittest.main()
