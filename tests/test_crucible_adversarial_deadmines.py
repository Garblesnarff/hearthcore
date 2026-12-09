"""Adversarial regression tests for the Deadmines analysis (PR #214 / #213 audit).

Every case here is an accident or a mistake that must NEVER produce ``success``. The captures are SYNTHETIC
(``hearthcore.crucible.deadmines_fixture``); the tests prove the evidence rules, not any gameplay.
"""
import json
import tempfile
import unittest
from pathlib import Path

import crucible_adv_helpers as H

from hearthcore.crucible.deadmines import analyze_capture
from hearthcore.crucible.deadmines_fixture import write_capture

MANDATORY = ["build_revision", "config_hash", "attempt_id", "participants", "group_id", "map_id", "instance_id",
             "start_wall", "end_wall", "log_utc_offset_minutes", "gm_intervention", "human_intervention", "channels"]


class Base(unittest.TestCase):
    def make(self, variant="completed", seed=0, name="c"):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        d = Path(t.name) / name
        write_capture(d, seed=seed, variant=variant)
        return d

    def assertNotSuccess(self, res, msg=""):
        self.assertNotEqual(res["outcome_class"], "success", msg)
        self.assertNotEqual(res["completion_state"], "completed", msg)

    def control(self, variant="completed"):
        return analyze_capture(self.make(variant, name="control"))


class ControlTests(Base):
    def test_unmodified_synthetic_capture_is_complete_but_never_evidence(self):
        r = self.control()
        self.assertEqual((r["completion_state"], r["outcome_class"]), ("completed", "success"))
        self.assertEqual(r["validity"], "valid")
        self.assertTrue(r["final_boss_completion"]["confirmed"])
        self.assertTrue(r["full_autonomous_success"])
        self.assertTrue(r["synthetic"])
        self.assertFalse(r["counts_as_evidence"])


class ScopeTests(Base):
    def test_unrelated_party_final_boss_kill_is_ignored(self):
        d = self.make("partial")

        def fn(ev, ct):
            H.add_event(ev, "boss_killed", guid=H.FOREIGN_GUID, group_id=8, instance_id=99, a=639)
        H.edit_rows(d, fn)
        H.append_log(d, "Playerbots.log", [
            f"{H.log_time(d, 200)} [CompanionCoop] Group 8 defeated final boss Edwin VanCleef (entry 639) on map 36 — starting loot grace"])
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["metrics"]["final_boss_killed"], 0)

    def test_previous_attempt_boss_kill_left_in_log_is_ignored(self):
        d = self.make("partial")
        H.append_log(d, "Playerbots.log", [
            "2025-12-31 20:09:00 [CompanionCoop] Group 7 defeated final boss Edwin VanCleef (entry 639) on map 36 — starting loot grace"])
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["metrics"]["final_boss_kill_logged"], 0)

    def test_correct_map_wrong_instance_is_ignored(self):
        d = self.make("partial")
        H.edit_rows(d, lambda ev, ct: H.add_event(ev, "boss_killed", guid=H.TANK, instance_id=56, a=639))
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["metrics"]["final_boss_killed"], 0)

    def test_participant_in_wrong_group_after_disband_is_ignored(self):
        d = self.make("partial")

        def fn(ev, ct):
            H.add_event(ev, "party_disbanded", guid=H.TANK, group_id=7)
            H.add_event(ev, "boss_killed", guid=H.TANK, group_id=9, a=639)   # an unrelated re-formed group
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["metrics"]["final_boss_killed"], 0)

    def test_foreign_counters_do_not_change_metrics(self):
        base = self.control()
        d = self.make(name="x")

        def fn(ev, ct):
            ct.append({"scenario_id": "deadmines-autonomous", "attempt_id": 1, "guid": 900,
                       "counter_key": "damage_done", "value": 10 ** 9})
        H.edit_rows(d, fn)
        self.assertEqual(analyze_capture(d)["metrics"]["damage_done"], base["metrics"]["damage_done"])

    def test_foreign_unit_in_live_positions_does_not_change_cohesion(self):
        base = self.control()
        d = self.make(name="x")
        p = d / "live_positions.jsonl"
        snaps = [json.loads(x) for x in p.read_text().splitlines()]
        for s in snaps:
            s["units"].append({"g": 900, "m": 36, "x": 4000.0, "y": 4000.0, "hp": 100, "d": False})
        p.write_text("\n".join(json.dumps(s) for s in snaps) + "\n")
        H.reseal(d)
        r = analyze_capture(d)
        self.assertEqual(r["metrics"]["spread_p95_yd"], base["metrics"]["spread_p95_yd"])
        self.assertEqual(r["metrics"]["straggler_sample_share"], base["metrics"]["straggler_sample_share"])

    def test_historical_server_log_lines_are_outside_the_window(self):
        base = self.control()
        d = self.make(name="x")
        H.append_log(d, "Server.log", ["2025-12-31 10:00:00 Update time diff: 9999"])
        H.append_log(d, "Playerbots.log", [
            "2025-12-31 10:00:00 [SlowTickBot] Tankbot total=4000ms lease=1ms combat=5ms duty=0ms quest=0ms"])
        r = analyze_capture(d)
        self.assertEqual(r["metrics"]["tick_diff_max_ms"], base["metrics"]["tick_diff_max_ms"])
        self.assertEqual(r["metrics"]["slow_tick_count"], base["metrics"]["slow_tick_count"])

    def test_other_bots_log_lines_are_not_counted(self):
        base = self.control()
        d = self.make(name="x")
        H.append_log(d, "Playerbots.log", [
            f"{H.log_time(d, 30)} [CompanionCoop] Otherbot accepted native LFG proposal 9 for opp #3 (lfgId=6)"])
        self.assertEqual(analyze_capture(d)["metrics"]["lfg_accepts"], base["metrics"]["lfg_accepts"])

    def test_substituted_party_member_is_invalid(self):
        d = self.make()

        def fn(ev, ct):
            for r in ev:
                if r["guid"] == 105:
                    r["guid"] = 106
            for c in ct:
                if c["guid"] == 105:
                    c["guid"] = 106
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["outcome_class"], "invalid_evidence")

    def test_missing_party_member_fails_the_lifecycle_not_just_a_metric(self):
        d = self.make()

        def fn(ev, ct):
            ev[:] = [r for r in ev if not (r["guid"] == 105 and r["event_type"] in ("dungeon_entered", "dungeon_exited"))]
            for i, r in enumerate(sorted(ev, key=lambda r: r["seq"]), 1):
                r["seq"] = i
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["metrics"]["members_entered"], 4)
        self.assertFalse(r["full_autonomous_success"])


class IdentityTests(Base):
    def test_missing_capture_metadata_is_never_success(self):
        d = self.make()
        (d / "capture.json").unlink()
        self.assertNotSuccess(analyze_capture(d))

    def test_each_mandatory_identity_field_is_required(self):
        for field in MANDATORY:
            with self.subTest(field=field):
                d = self.make(name=f"c-{field}")
                H.edit_capture_json(d, lambda m, f=field: m.get("identity", {}).pop(f, None))
                r = analyze_capture(d)
                self.assertNotSuccess(r, field)
                self.assertIn(r["validity"], {"invalid", "inconclusive"}, field)

    def test_participant_set_must_match_the_declared_party(self):
        d = self.make()
        H.edit_capture_json(d, lambda m: m["identity"]["participants"].pop())
        self.assertNotSuccess(analyze_capture(d))

    def test_naive_wall_clock_in_identity_is_rejected(self):
        d = self.make()
        H.edit_capture_json(d, lambda m: m["identity"].__setitem__("start_wall", "2026-01-01T19:59:00"))
        self.assertNotSuccess(analyze_capture(d))

    def test_end_before_start_is_rejected(self):
        d = self.make()
        H.edit_capture_json(d, lambda m: m["identity"].update(start_wall="2026-01-01T21:00:00+00:00"))
        self.assertNotSuccess(analyze_capture(d))

    def test_tampered_channel_file_is_invalid(self):
        d = self.make()
        with open(d / "telemetry.jsonl", "a", encoding="utf-8") as f:   # no reseal: hash no longer matches
            f.write("\n")
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["outcome_class"], "invalid_evidence")

    def test_gm_or_human_intervention_voids_autonomy(self):
        for key in ("gm_intervention", "human_intervention"):
            with self.subTest(key=key):
                d = self.make(name=key)
                H.edit_capture_json(d, lambda m, k=key: m["identity"].__setitem__(k, True), seal=True)
                r = analyze_capture(d)
                self.assertNotSuccess(r, key)
                self.assertFalse(r["full_autonomous_success"])

    def test_wrong_scenario_or_attempt_inside_rows_is_invalid(self):
        d = self.make()
        H.edit_rows(d, lambda ev, ct: ev[3].__setitem__("attempt_id", 2))
        self.assertNotSuccess(analyze_capture(d))


class IntegrityTests(Base):
    def test_dropped_row_makes_the_stream_untrustworthy(self):
        d = self.make()
        H.edit_rows(d, lambda ev, ct: ev.pop(10), fix_emitted=False)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        # Lane C: lost rows are INVALID evidence (was missing_telemetry / inconclusive before integrity.py was wired in)
        self.assertEqual((r["validity"], r["outcome_class"]), ("invalid", "invalid_evidence"))

    def test_missing_run_end_is_not_success(self):
        d = self.make()
        H.edit_rows(d, lambda ev, ct: ev.__delitem__(slice(len(ev) - 1, len(ev))))
        self.assertNotSuccess(analyze_capture(d))

    def test_producer_reported_drops_are_not_success(self):
        d = self.make()

        def fn(ev, ct):
            ct.append({"scenario_id": "deadmines-autonomous", "attempt_id": 1, "guid": 0,
                       "counter_key": "_dropped_ring", "value": 5})
        H.edit_rows(d, fn)
        self.assertNotSuccess(analyze_capture(d))

    def test_truncated_file_does_not_crash_and_is_not_success(self):
        d = self.make()
        p = d / "telemetry.jsonl"
        raw = p.read_bytes()
        p.write_bytes(raw[: len(raw) // 2])        # cut in the middle of a JSON line
        H.reseal(d)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertIn(r["outcome_class"], {"missing_telemetry", "infrastructure_failure", "invalid_evidence"})

    def test_clock_far_from_declared_window_is_not_success(self):
        d = self.make()

        def fn(ev, ct):
            for r in ev:
                r["ts_ms"] += 3 * 3600 * 1000
        H.edit_rows(d, fn)
        self.assertNotSuccess(analyze_capture(d))

    def test_non_monotonic_timestamps_are_not_success(self):
        d = self.make()

        def fn(ev, ct):
            ev[12]["ts_ms"] -= 10 * 60 * 1000      # a later row claims to be 10 minutes earlier
        H.edit_rows(d, fn)
        self.assertNotSuccess(analyze_capture(d))

    def test_zero_events_on_a_healthy_channel_is_not_success_and_not_a_failed_channel(self):
        d = self.make()

        def fn(ev, ct):
            ev[:] = [r for r in ev if r["event_type"] in ("run_start", "run_end")]
            for i, r in enumerate(ev, 1):
                r["seq"] = i
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertNotEqual(r["outcome_class"], "infrastructure_failure")

    def test_failed_collection_channel_is_infrastructure_failure_not_missing_events(self):
        d = self.make()
        (d / "telemetry.jsonl").unlink()
        H.edit_capture_json(d, lambda m: m["identity"]["channels"]["telemetry"].update(status="failed"))
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["outcome_class"], "infrastructure_failure")
        self.assertIsNone(r["metrics"]["deaths"])     # unknown, never zero

    def test_log_only_capture_cannot_claim_completion(self):
        d = self.make()
        (d / "telemetry.jsonl").unlink()
        H.reseal(d)
        r = analyze_capture(d)
        self.assertNotSuccess(r)                       # a log line alone is not a completed run
        self.assertEqual(r["metrics"]["final_boss_kill_logged"], 1)


class SyntheticTaintTests(Base):
    def test_a_false_synthetic_claim_does_not_launder_a_synthetic_channel(self):
        d = self.make()
        H.edit_capture_json(d, lambda m: (m.__setitem__("synthetic", False), m["identity"].__setitem__("synthetic", False)),
                            seal=True)
        r = analyze_capture(d)
        self.assertTrue(r["synthetic"])
        self.assertIn("SYNTHETIC", r["evidence_level"])
        self.assertFalse(r["counts_as_evidence"])

    def test_mixed_channel_origin_taints_the_whole_capture(self):
        d = self.make()

        def fn(m):
            m["identity"]["synthetic"] = False
            m["identity"]["channels"]["server_log"]["origin"] = "worldserver"
            m["identity"]["channels"]["playerbots_log"]["origin"] = "worldserver"
        H.edit_capture_json(d, fn, seal=True)
        r = analyze_capture(d)                          # telemetry and positions still say synthetic_fixture
        self.assertTrue(r["synthetic"])
        self.assertFalse(r["counts_as_evidence"])


class LifecycleTests(Base):
    def test_skipping_required_bosses_is_not_full_success(self):
        d = self.make()

        def fn(ev, ct):
            keep = {644, 643, 1763, 646, 647}
            ev[:] = [r for r in ev if not (r["event_type"] in ("boss_killed", "boss_engaged", "tank_pull")
                                          and r["val_a"] in keep)]
            for i, r in enumerate(sorted(ev, key=lambda r: r["seq"]), 1):
                r["seq"] = i
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["metrics"]["distinct_route_bosses_killed"], 1)
        self.assertTrue(r["final_boss_completion"]["confirmed"])     # VanCleef is dead ...
        self.assertFalse(r["full_autonomous_success"])               # ... but the run is not the experiment
        self.assertEqual(r["completion_state"], "final_boss_only")

    def test_vancleef_dead_but_no_loot_grace_is_not_full_success(self):
        d = self.make()
        p = d / "Playerbots.log"
        p.write_text(p.read_text().replace(" — starting loot grace", ""), encoding="utf-8")
        H.reseal(d)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertFalse(r["full_autonomous_success"])

    def test_party_never_leaves_the_dungeon_is_not_full_success(self):
        d = self.make()

        def fn(ev, ct):
            ev[:] = [r for r in ev if r["event_type"] != "dungeon_exited"]
            for i, r in enumerate(sorted(ev, key=lambda r: r["seq"]), 1):
                r["seq"] = i
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertFalse(r["full_autonomous_success"])

    def test_no_return_to_individual_activity_is_not_full_success(self):
        d = self.make()

        def fn(ev, ct):
            ev[:] = [r for r in ev if r["event_type"] != "activity_selected"]
            for i, r in enumerate(sorted(ev, key=lambda r: r["seq"]), 1):
                r["seq"] = i
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertFalse(r["full_autonomous_success"])

    def test_final_boss_completion_is_a_separate_field_from_full_success(self):
        d = self.make()
        H.edit_capture_json(d, lambda m: m["identity"].__setitem__("gm_intervention", True), seal=True)
        r = analyze_capture(d)
        self.assertTrue(r["final_boss_completion"]["confirmed"])
        self.assertFalse(r["full_autonomous_success"])
        self.assertEqual(r["completion_state"], "final_boss_only")


class BoundaryTests(Base):
    def test_disband_before_the_final_boss_blocks_full_success(self):
        d = self.make()

        def fn(ev, ct):
            kill = next(r for r in ev if r["event_type"] == "boss_killed" and r["val_a"] == 639)
            at = kill["seq"]
            for r in ev:
                if r["seq"] >= at:
                    r["seq"] += 1
            ev.append({**kill, "seq": at, "event_type": "party_disbanded", "guid": H.TANK, "val_a": 0})
        H.edit_rows(d, fn)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertFalse(r["final_boss_completion"]["confirmed"])
        self.assertIn("no_disband_before_final_boss", r["lifecycle"]["failed"])

    def test_server_log_with_the_wrong_clock_offset_is_inconclusive(self):
        d = self.make()
        H.edit_capture_json(d, lambda m: m["identity"].__setitem__("log_utc_offset_minutes", 180), seal=True)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["validity"], "inconclusive")
        self.assertTrue(any("Server.log" in p for p in r["problems"]), r["problems"])

    def test_truncated_live_positions_are_inconclusive(self):
        d = self.make()
        p = d / "live_positions.jsonl"
        raw = p.read_bytes()
        p.write_bytes(raw[:-15])
        H.reseal(d)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertEqual(r["validity"], "inconclusive")

    def test_accumulator_drops_make_the_totals_untrustworthy(self):
        d = self.make()
        H.edit_rows(d, lambda ev, ct: ct.append({"scenario_id": "deadmines-autonomous", "attempt_id": 1001, "guid": 0,
                                                 "counter_key": "_accum_dropped", "value": 3}))
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        # Lane C: an incomplete accumulator makes every damage/healing total untrustworthy: INVALID, not merely missing
        self.assertEqual((r["validity"], r["outcome_class"]), ("invalid", "invalid_evidence"))

    def test_rate_limited_events_are_reported_as_caveat(self):
        d = self.make()
        H.edit_rows(d, lambda ev, ct: ct.append({"scenario_id": "deadmines-autonomous", "attempt_id": 1001, "guid": 0,
                                                 "counter_key": "_rate_limited", "value": 12}))
        r = analyze_capture(d)
        self.assertEqual(r["validity"], "valid")
        self.assertTrue(any("lower bounds" in w for w in r["telemetry_warnings"]))

    def test_a_row_after_run_end_is_not_success(self):
        d = self.make()
        H.edit_rows(d, lambda ev, ct: H.add_event(ev, "bot_death", guid=H.TANK))
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertTrue(any("follow run_end" in p for p in r["problems"]))

    def test_telemetry_channel_recorded_empty_is_not_success(self):
        d = self.make()
        (d / "telemetry.jsonl").write_text("", encoding="utf-8")
        H.edit_capture_json(d, lambda m: m["identity"]["channels"]["telemetry"].update(status="empty"), seal=True)
        r = analyze_capture(d)
        self.assertNotSuccess(r)
        self.assertIn(r["outcome_class"], {"missing_telemetry"})


if __name__ == "__main__":
    unittest.main()
