"""summarize-run: per-run report from a file dump. The dumps are SYNTHETIC (built here in the exact format
``dumpfile.read_dump`` reads); these tests prove the parsing and the formatting, not any real run."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from hearthcore.crucible import runsummary as RS  # noqa: E402
from hearthcore.crucible.dumpfile import EVENT_COLUMNS  # noqa: E402
from hearthcore.crucible.telemetry import EVENT_TYPES, IMPLEMENTED_EVENTS  # noqa: E402
from hearthcore.crucible.__main__ import main  # noqa: E402
from test_crucible_dumpfile import resign, write_dump  # noqa: E402

T0 = 1_780_000_000_000
IDENT = "schema1|rev=abc123|core=d01b06014c12|realm=1|boot=1779999000"
TANK, HEAL, D1, D2, D3 = 101, 102, 103, 104, 105

def _signed(side):
    """A hand-edited sidecar that carries run keys must carry a valid sidecar_sha256 (read_sidecar refuses it otherwise)."""
    import hashlib as _h
    body = {k: v for k, v in side.items() if k != "sidecar_sha256"}
    return dict(body, sidecar_sha256=_h.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest())


class Builder:
    def __init__(self, attempt=1, scenario="deadmines-autonomous", mask=0):
        self.rows, self.attempt, self.scenario = [], attempt, scenario
        self.ev(0, "run_start", 0, 1, mask, IDENT)

    def ev(self, t_sec, etype, guid=0, a=0, b=0, detail="", pos=None):
        x, y, z = pos if pos else (None, None, None)
        self.rows.append({"scenario_id": self.scenario, "attempt_id": self.attempt, "seq": len(self.rows) + 1,
                          "ts_ms": T0 + int(t_sec * 1000), "event_type": etype, "guid": guid, "group_id": 7, "instance_id": 9,
                          "map_id": 36, "val_a": a, "val_b": b, "detail": detail, "x": x, "y": y, "z": z})

    def finish(self, t_sec, dropped=0, seq_max=None):
        self.ev(t_sec, "run_end", 0, len(self.rows) + 1, dropped, IDENT)
        n = len(self.rows)
        counters = [{"guid": 0, "counter_key": k, "value": v} for k, v in (
            ("_emitted", n), ("_dropped_total", dropped), ("_seq_max", n if seq_max is None else seq_max))]
        return self.rows, counters


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["summarize-run", *map(str, args)])
        return rc, out.getvalue(), err.getvalue()

    def completed(self, attempt=1) -> Builder:
        b = Builder(attempt)
        for i, (entry, t) in enumerate(((644, 300), (643, 600), (639, 1500))):
            b.ev(t, "boss_killed", TANK, entry, 0, "", (-100.0 + i, -500.0, 20.0))
        b.ev(900, "stuck_detected", TANK, 0, 0, "combat")
        b.ev(950, "nav_failure", TANK, 1234, 1, "-90.0,-480.0,26.5", (-100.0, -500.0, 20.0))
        return b


class PureFunctions(unittest.TestCase):
    def test_cluster_positions_groups_within_radius(self):
        pts = [(0.0, 0.0, 0.0), (10.0, 0.0, 0.0), (100.0, 0.0, 0.0), (14.9, 0.0, 0.0), (15.1, 0.0, 0.0)]
        self.assertEqual(RS.cluster_positions(pts), [[0, 1, 3], [2], [4]])

    def test_near_wipe_two_distinct_members_no_wipe(self):
        deaths = [{"ts_ms": 0, "guid": 1}, {"ts_ms": 30_000, "guid": 2}]
        self.assertEqual(len(RS.find_near_wipes(deaths, [])), 1)

    def test_near_wipe_same_member_twice_is_not(self):
        self.assertEqual(RS.find_near_wipes([{"ts_ms": 0, "guid": 1}, {"ts_ms": 1000, "guid": 1}], []), [])

    def test_near_wipe_window_is_configurable(self):
        deaths = [{"ts_ms": 0, "guid": 1}, {"ts_ms": 90_000, "guid": 2}]
        self.assertEqual(RS.find_near_wipes(deaths, []), [])
        self.assertEqual(len(RS.find_near_wipes(deaths, [], window_s=120)), 1)

    def test_healer_death_alone_counts_only_when_healer_known(self):
        deaths = [{"ts_ms": 0, "guid": HEAL}]
        self.assertEqual(RS.find_near_wipes(deaths, []), [])
        self.assertTrue(RS.find_near_wipes(deaths, [], healer_guids=[HEAL])[0]["healer_died"])

    def test_fight_with_a_wipe_is_not_a_near_wipe(self):
        deaths = [{"ts_ms": 0, "guid": 1}, {"ts_ms": 5000, "guid": 2}, {"ts_ms": 6000, "guid": 3}]
        self.assertEqual(RS.find_near_wipes(deaths, [7000]), [])

    def test_count_branches_is_generic(self):
        lines = ["2026-12-07 00:20:00 [Companion] Bot lead decision: target=none targetDist=0.0 lead=true ownerGrouped=false peek=true "
                 f"wp=(1,2,3) pos=(1,2,3) combat=false engine=noncombat form=0 branch={b}@4s waived=-"
                 for b in ("coop_engage", "dz_walk", "coop_engage", "brand_new_branch")]
        lines += ["noise", "2026-12-07 00:20:00 [Companion] Bot lead decision: target=none branch=@0s waived=-"]
        self.assertEqual(RS.count_branches(lines), {"coop_engage": 2, "(none)": 1, "brand_new_branch": 1, "dz_walk": 1})


class Summaries(Base):
    def test_completed_run(self):
        d = write_dump(self.tmp / "a", *self.completed().finish(2000))
        s = RS.summarize_run(d)
        self.assertEqual((s["scenario"], s["run_id"], s["build_rev"]), ("deadmines-autonomous", 1, "abc123"))
        self.assertEqual(s["start"], "2026-05-28T20:26:40Z")
        self.assertEqual(s["duration_min"], 33.3)
        self.assertEqual(s["final_state"], "completed")
        self.assertEqual(s["final_state_source"], "telemetry")
        self.assertEqual([x["name"] for x in s["bosses_killed"]["list"]][-1], "Edwin VanCleef")
        self.assertEqual(s["bosses_killed"]["count"], 3)
        self.assertEqual(s["stalls"], 1)
        n = s["nav_failures"]["list"][0]
        self.assertEqual((n["target_entry"], n["kind"], n["abs_dz"], n["tank_pos"]), (1234, "pull_unreachable", 6.5, [-100.0, -500.0, 20.0]))
        self.assertEqual(s["integrity"]["warnings"], [])
        self.assertIsNone(s["spirit_releases"])
        self.assertIsNone(s["branches"])

    def test_wipe_limit_run_uses_log_state_and_branches(self):
        b = Builder(2)
        b.ev(100, "boss_killed", TANK, 644)
        for k in range(3):
            for g in (TANK, D1, D2):
                b.ev(200 + 400 * k, "bot_death", g, 0, 0, "", (-50.0, -400.0, 18.0))
            b.ev(206 + 400 * k, "party_wipe", D2, 5, 0, "evidence_wipe", (-50.0, -400.0 - k, 18.0))
        d = write_dump(self.tmp / "w", *b.finish(1500))
        log = self.tmp / "Playerbots.log"
        log.write_text("2026-05-28 20:30:00 [CompanionCoop] Opportunity #20 finalized as 'aborted' (wipe_limit_exceeded)\n"
                       "2026-05-28 20:31:00 [Companion] Tank lead decision: target=none targetDist=0.0 lead=true ownerGrouped=true peek=true "
                       "wp=(1,2,3) pos=(1,2,3) combat=false engine=noncombat form=0 branch=near_pull@3s waived=-\n"
                       "2026-05-28 20:31:15 [Companion] Tank lead decision: target=none targetDist=0.0 lead=true ownerGrouped=true peek=true "
                       "wp=(1,2,3) pos=(1,2,3) combat=false engine=noncombat form=0 branch=near_pull@18s waived=-\n", encoding="utf-8")
        rc, out, _ = self.cli(d, "--log", log, "--format", "json")
        self.assertEqual(rc, 0)
        s = json.loads(out)["runs"][0]
        self.assertEqual(s["final_state"], "aborted (wipe_limit_exceeded)")
        self.assertEqual(s["final_state_source"], "log")
        self.assertEqual(s["wipes"]["count"], 3)
        self.assertEqual(s["wipes"]["list"][0]["pos"], [-50.0, -400.0, 18.0])
        self.assertEqual(s["branches"], {"near_pull": 2})
        self.assertEqual(s["near_wipes"]["count"], 0)  # every fight ended in a wipe
        self.assertEqual(s["deaths"]["clusters"][0]["deaths"], 9)

    def test_near_wipe_without_wipe(self):
        b = Builder(3)
        b.ev(100, "bot_death", D1)
        b.ev(130, "bot_death", D2)
        b.ev(1000, "bot_death", HEAL)
        d = write_dump(self.tmp / "n", *b.finish(1200))
        self.assertEqual(RS.summarize_run(d)["near_wipes"]["count"], 1)
        s = RS.summarize_run(d, healer_guids=[HEAL])
        self.assertEqual(s["near_wipes"]["count"], 2)
        self.assertEqual(RS.summarize_run(d, window_s=10)["near_wipes"]["count"], 0)
        self.assertEqual(s["final_state"], "stalled")

    def test_null_death_positions_are_skipped_and_counted(self):
        b = Builder(4)
        b.ev(10, "bot_death", D1, pos=(0.0, 0.0, 0.0))
        b.ev(500, "bot_death", D2, pos=(5.0, 5.0, 0.0))
        b.ev(900, "bot_death", D3)
        b.ev(901, "bot_death", D3)
        s = RS.summarize_run(write_dump(self.tmp / "p", *b.finish(1000)))
        self.assertEqual(s["deaths"]["null_position"], 2)
        self.assertEqual(s["deaths"]["total"], 4)
        self.assertEqual([c["deaths"] for c in s["deaths"]["clusters"]], [2])
        self.assertEqual(s["deaths"]["by_member"][str(D3)], 2)

    def test_dropped_events_warning(self):
        b = self.completed(5)
        s = RS.summarize_run(write_dump(self.tmp / "d", *b.finish(2000, dropped=12)))
        self.assertEqual(s["integrity"]["dropped_total"], 12)
        self.assertTrue(any("12 events were dropped" in w for w in s["integrity"]["warnings"]))
        rc, out, _ = self.cli(self.tmp / "d")
        self.assertIn("WARNING: 12 events were dropped", out)

    def test_seq_max_mismatch_warns(self):
        s = RS.summarize_run(write_dump(self.tmp / "m", *self.completed(6).finish(2000, seq_max=99)))
        self.assertTrue(any("_seq_max" in w for w in s["integrity"]["warnings"]))

    def test_two_runs_and_totals_row(self):
        a = write_dump(self.tmp / "a", *self.completed(1).finish(2000))
        w = Builder(2)
        w.ev(50, "party_wipe", D1, 5, 0, "evidence_wipe", (1.0, 2.0, 3.0))
        w = write_dump(self.tmp / "b", *w.finish(600))
        rc, out, _ = self.cli(a, w)
        self.assertEqual(rc, 0)
        table = [ln for ln in out.splitlines() if ln.startswith("|")]
        self.assertEqual(len(table), 5)  # header, rule, two runs, totals
        self.assertIn("total (2 runs)", table[-1])
        rc, out, _ = self.cli(a, w, "--format", "json")
        doc = json.loads(out)
        self.assertEqual((len(doc["runs"]), doc["totals"]["bosses_killed"], doc["totals"]["wipes"]), (2, 3, 1))
        self.assertEqual(doc["totals"]["duration_min"], round(33.3 + 10.0, 1))

    def test_read_only(self):
        d = write_dump(self.tmp / "r", *self.completed().finish(2000))
        before = {p.name: p.read_bytes() for p in d.iterdir()}
        self.cli(d)
        self.assertEqual(before, {p.name: p.read_bytes() for p in d.iterdir()})
        self.assertEqual(sorted(before), ["counters.tsv", "dump.json", "events.tsv"])


LEAD = ("2026-05-28 20:30:{s:02d} [Companion] Tank lead decision: target=none targetDist=0.0 lead=true ownerGrouped=true peek=true "
        "wp=(1,2,3) pos=(1,2,3) combat=false engine=noncombat form=0 branch={b}@3s waived=-")
NOTES = [
    "2026-05-28 20:31:00 [Companion] Tank branch=coop_engage dist=12.3 healerDist=8.0 los=1",
    "2026-05-28 20:31:05 [Companion] Tank branch=coop_hold_far reason=pack_on_path",
    "2026-05-28 20:31:10 [Companion] Tank branch=coop_hold_far reason=pack_on_path",
    "2026-05-28 20:31:15 [Companion] Tank branch=coop_hold_far reason=healer_far",
    "2026-05-28 20:31:20 [Companion] Tank branch=dz_skip target=Miner dz=7.5",
]


class Review(Base):
    def two_dumps(self):
        a = write_dump(self.tmp / "a", *self.completed(1).finish(2000))
        w = Builder(2)
        w.ev(50, "party_wipe", D1, 5, 0, "evidence_wipe", (1.0, 2.0, 3.0))
        return a, write_dump(self.tmp / "b", *w.finish(600))

    def test_unknown_counters_are_not_zero_in_totals(self):
        a = write_dump(self.tmp / "a", *self.completed(1).finish(2000))
        rows, counters = self.completed(2).finish(2000)
        b = write_dump(self.tmp / "b", rows, [c for c in counters if c["counter_key"] not in ("_dropped_total", "_seq_max")])
        t = RS.totals([RS.summarize_run(a), RS.summarize_run(b)])
        self.assertEqual(t["dropped_total"], "? (1 of 2 unknown)")
        self.assertEqual(t["bosses_killed"], 6)
        rc, out, _ = self.cli(a, b)
        total_row = [ln for ln in out.splitlines() if ln.startswith("| **total")][0]
        self.assertIn("? (1 of 2 unknown)", total_row)

    def test_two_dumps_one_log_without_offset(self):
        a, w = self.two_dumps()
        log = self.tmp / "p.log"
        log.write_text("2026-05-28 20:30:00 [CompanionCoop] Opportunity #20 finalized as 'completed' (ok)\n"
                       + "\n".join(LEAD.format(s=i, b="coop_engage") for i in range(3)) + "\n" + "\n".join(NOTES) + "\n")
        rc, out, _ = self.cli(a, w, "--log", log, "--format", "json")
        doc = json.loads(out)
        for r in doc["runs"]:
            self.assertIsNone(r["branches"])
            self.assertIsNone(r["log_state"])
        self.assertEqual(doc["runs"][1]["final_state"], "wiped")  # telemetry state kept
        self.assertIsNone(doc["totals"]["branches"])
        self.assertEqual(doc["whole_log"]["branches"], {"coop_engage": 3})
        rc, out, _ = self.cli(a, w, "--log", log)
        self.assertIn("whole log, not scoped to a run", out)
        self.assertEqual(out.count("Lead branches"), 1)

    def test_one_dump_without_offset_is_labelled(self):
        a, _ = self.two_dumps()
        log = self.tmp / "p.log"
        log.write_text(LEAD.format(s=1, b="near_pull") + "\n")
        rc, out, _ = self.cli(a, "--log", log)
        self.assertIn("log not scoped to this run (no --log-utc-offset-minutes)", out)
        self.assertIn("near_pull", out)

    def test_state_disagreement_is_printed(self):
        _, w = self.two_dumps()
        log = self.tmp / "p.log"
        log.write_text("2026-05-28 20:30:00 [CompanionCoop] Opportunity #20 finalized as 'completed' (ok)\n")
        s = RS.summarize_run(w, log_lines=log.read_text().splitlines())
        self.assertTrue(s["state_disagree"])
        self.assertIn("telemetry says wiped", s["final_state"])
        self.assertIn("log says completed (ok)", s["final_state"])
        rc, out, _ = self.cli(w, "--log", log)
        self.assertIn("States DISAGREE", out)

    def test_capability_mask_bit_cleared_prints_not_recorded(self):
        mask = sum(1 << i for i, n in enumerate(EVENT_TYPES) if n in IMPLEMENTED_EVENTS and n != "stuck_detected")
        b = Builder(1, mask=mask)
        b.ev(10, "boss_killed", TANK, 644)
        d = write_dump(self.tmp / "m", *b.finish(100))
        s = RS.summarize_run(d)
        self.assertIsNone(s["stalls"])
        self.assertEqual(s["not_recorded"], ["stalls"])
        self.assertEqual(s["bosses_killed"]["count"], 1)
        rc, out, _ = self.cli(d)
        self.assertIn("not recorded", out)
        self.assertNotIn("capability mask missing", out.lower())
        self.assertEqual(RS.totals([s])["stalls"], "? (1 of 1 unknown)")

    def test_capability_mask_missing_is_said_once_and_counts_kept(self):
        a, w = self.two_dumps()
        rc, out, _ = self.cli(a, w)
        self.assertEqual(out.lower().count("capability mask missing"), 1)
        self.assertIn("run(s) 1, 2", out)
        self.assertEqual(RS.summarize_run(a)["stalls"], 1)

    def test_branch_notes_are_a_separate_table_with_reason_split(self):
        lines = [LEAD.format(s=1, b="coop_engage")] + NOTES
        notes = RS.count_branch_notes(lines)
        self.assertEqual(notes["counts"], {"coop_hold_far": 3, "coop_engage": 1, "dz_skip": 1})
        self.assertEqual(notes["hold_far_reasons"], {"pack_on_path": 2, "healer_far": 1})
        self.assertEqual(RS.count_branches(lines), {"coop_engage": 1})  # lead-decision samples stay apart
        a, _ = self.two_dumps()
        log = self.tmp / "p.log"
        log.write_text("\n".join(lines) + "\n")
        rc, out, _ = self.cli(a, "--log", log)
        self.assertIn("Branch notes (rate-limited log lines)", out)
        self.assertIn("| pack_on_path | 2 |", out)
        self.assertEqual(out.count("samples, not occurrences"), 2)


class Refusals(Base):
    def test_missing_dir_and_missing_sidecar(self):
        rc, out, err = self.cli(self.tmp / "nope")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("error:", err)
        d = write_dump(self.tmp / "s", *self.completed().finish(2000))
        (d / "dump.json").unlink()
        rc, _, err = self.cli(d)
        self.assertEqual(rc, 1)
        self.assertIn("dump.json", err)

    def test_empty_dump_has_a_clear_error(self):
        d = write_dump(self.tmp / "e", *self.completed().finish(2000))
        (d / "events.tsv").write_text("\t".join(EVENT_COLUMNS) + "\n")
        resign(d)
        rc, out, err = self.cli(d)
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("holds no events", err)

    def test_malformed_dump_is_refused(self):
        d = write_dump(self.tmp / "x", *self.completed().finish(2000))
        (d / "events.tsv").write_text("garbage\n")
        rc, _, err = self.cli(d)
        self.assertEqual(rc, 1)
        self.assertIn("sha256", err)
        resign(d)
        rc, _, err = self.cli(d)
        self.assertEqual(rc, 1)
        self.assertIn("header", err)

    def test_dump_without_run_start(self):
        b = Builder(8)
        b.rows.pop(0)
        b.ev(5, "bot_death", D1)
        rows, counters = b.rows, []
        rc, _, err = self.cli(write_dump(self.tmp / "n", rows, counters))
        self.assertEqual(rc, 1)
        self.assertIn("no run_start", err)

    def test_one_bad_dump_fails_the_call_and_names_it(self):
        good = write_dump(self.tmp / "g", *self.completed().finish(2000))
        rc, out, err = self.cli(good, self.tmp / "bad")
        self.assertEqual((rc, out), (1, ""))
        self.assertIn("bad", err)

    def test_missing_log_file(self):
        d = write_dump(self.tmp / "g", *self.completed().finish(2000))
        rc, _, err = self.cli(d, "--log", self.tmp / "none.log")
        self.assertEqual(rc, 1)
        self.assertIn("--log file not found", err)


LAB = (1670, 1671, 1672, 1673, 1674)
LAB_ARG = ",".join(map(str, LAB))


def mixed(attempt=1, world_deaths=30, mask=0) -> Builder:
    """Lab bots 1670..1674 in the dungeon plus open-world companions 2001.. far away: the shape of the first real dump."""
    b = Builder(attempt, mask=mask)
    b.ev(100, "boss_killed", 1670, 644, 0, "", (-100.0, -500.0, 20.0))
    b.ev(200, "bot_death", 1671, 0, 0, "", (-90.0, -480.0, 20.0))
    for i in range(world_deaths):  # open world: pairs of deaths within a minute make "near-wipes"
        b.ev(300 + 20 * i, "bot_death", 2001 + i % 20, 0, 0, "", (1000.0 + 100 * (i % 20), 50.0, 5.0))
    for g in (2001, 2002, 2003):
        b.ev(900, "stuck_detected", g, 0, 0, "idle")
    b.ev(950, "party_wipe", 2004, 4, 0, "evidence_wipe", (1.0, 2.0, 3.0))
    b.ev(960, "nav_failure", 2005, 1234, 1, "1.0,2.0,3.0", (1.0, 2.0, 3.0))
    b.ev(970, "bot_login", 2006, 1, 0, "poll")
    return b


class ParticipantParsing(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(RS.parse_participants(" 1670, 1671 ,1672"), frozenset({1670, 1671, 1672}))

    def test_malformed(self):
        for bad in ("", " ", "1670,", ",1670", "1670,,1671", "abc", "1670;1671", "0", "-5", "1670,1670", "1.5", "1670 1671", "\u0661\u0662"):
            with self.assertRaises(RS.ParticipantsError, msg=bad):
                RS.parse_participants(bad)


class ParticipantFilter(Base):
    def run_(self, b, **kw):
        return RS.summarize_run(write_dump(self.tmp / f"m{len(list(self.tmp.iterdir()))}", *b.finish(3000)), **kw)

    def test_without_filter_everything_counts_and_warns(self):
        s = self.run_(mixed())
        self.assertEqual((s["deaths"]["total"], s["stalls"], s["wipes"]["count"]), (31, 3, 1))
        w = s["participants"]["warning"]
        self.assertEqual(w, "22 distinct actors in dump; verdict covers all of them; use --participants")
        self.assertEqual((s["participants"]["mode"], s["participants"]["rows_excluded"]), ("none", 0))

    def test_filter_counts_only_lab_bots(self):
        s = self.run_(mixed(), participants=LAB)
        self.assertEqual((s["deaths"]["total"], s["deaths"]["by_member"], s["stalls"], s["wipes"]["count"], s["nav_failures"]["count"]),
                         (1, {"1671": 1}, 0, 0, 0))
        self.assertEqual([b["entry"] for b in s["bosses_killed"]["list"]], [644])
        self.assertEqual(s["near_wipes"]["count"], 0)
        p = s["participants"]
        self.assertEqual((p["mode"], p["guids"], p["warning"]), ("given", list(LAB), None))
        self.assertEqual(p["rows_excluded"], 30 + 3 + 1 + 1 + 1)
        self.assertEqual(p["excluded_by_type"], {"bot_death": 30, "stuck_detected": 3, "bot_login": 1, "nav_failure": 1, "party_wipe": 1})
        self.assertNotIn("boss_killed", p["excluded_by_type"])
        self.assertEqual(s["integrity"]["events"], p["rows_total"])  # integrity covers the WHOLE dump

    def test_unfiltered_near_wipes_come_from_world_actors(self):
        self.assertGreater(self.run_(mixed())["near_wipes"]["count"], 0)

    def test_two_lab_deaths_still_a_near_wipe(self):
        b = mixed(world_deaths=0)
        b.ev(210, "bot_death", 1672, 0, 0, "", (-91.0, -480.0, 20.0))
        s = self.run_(b, participants=LAB)
        self.assertEqual((s["near_wipes"]["count"], s["near_wipes"]["list"][0]["guids"]), (1, [1671, 1672]))

    def test_zero_row_participant_gets_a_note(self):
        s = self.run_(mixed(), participants=LAB + (1699,))
        self.assertEqual(s["participants"]["zero_row_guids"], [1672, 1673, 1674, 1699])
        self.assertTrue(any("participant 1699 has no event rows" in n for n in s["participants"]["notes"]))

    def test_actor_event_without_actor_is_noted_and_counted(self):
        b = mixed(world_deaths=0)
        b.ev(400, "stuck_detected", 0, 0, 0, "combat")
        s = self.run_(b, participants=LAB)
        self.assertEqual(s["stalls"], 1)
        self.assertTrue(any("1 stuck_detected row(s) have guid 0" in n and "ARE counted" in n for n in s["participants"]["notes"]))

    def test_no_actor_events_are_kept(self):
        s = self.run_(mixed(), participants=(9999,))
        self.assertEqual((s["start"], s["end"] is not None, s["integrity"]["events"]), (s["start"], True, s["participants"]["rows_total"]))
        self.assertEqual((s["deaths"]["total"], s["bosses_killed"]["count"]), (0, 1))  # boss_killed is never filtered

    def test_counter_rows_are_filtered_and_reported(self):
        rows, counters = mixed().finish(3000)
        counters += [{"guid": 1670, "counter_key": "hp_samples", "value": 4}, {"guid": 2001, "counter_key": "hp_samples", "value": 9}]
        s = RS.summarize_run(write_dump(self.tmp / "c", rows, counters), participants=LAB)
        self.assertEqual(s["participants"]["counter_rows_excluded"], 1)

    def test_auto_with_recorded_members(self):
        d = write_dump(self.tmp / "a", *mixed().finish(3000))
        side = json.loads((d / "dump.json").read_text())
        side["participants"] = list(LAB)
        (d / "dump.json").write_text(json.dumps(_signed(side)))
        s = RS.summarize_run(d, participants="auto")
        self.assertEqual((s["participants"]["mode"], s["participants"]["guids"], s["deaths"]["total"]), ("auto", list(LAB), 1))

    def test_auto_without_recorded_members_is_refused(self):
        d = write_dump(self.tmp / "n", *mixed().finish(3000))
        with self.assertRaises(RS.ParticipantsError) as cm:
            RS.summarize_run(d, participants="auto")
        self.assertIn("does not record the party members", str(cm.exception))

    def test_auto_with_malformed_recorded_members_is_refused(self):
        for bad in ([], [1, 1], ["1670"], [True], "1670", [0]):
            d = write_dump(self.tmp / f"x{len(list(self.tmp.iterdir()))}", *mixed().finish(3000))
            side = json.loads((d / "dump.json").read_text())
            side["participants"] = bad
            (d / "dump.json").write_text(json.dumps(_signed(side)))
            with self.assertRaises(RS.ParticipantsError, msg=repr(bad)):
                RS.summarize_run(d, participants="auto")

    def test_cli_md_and_json(self):
        d = write_dump(self.tmp / "cli", *mixed().finish(3000))
        rc, out, _ = self.cli(d)
        self.assertEqual(rc, 0)
        self.assertIn("WARNING (run 1): 22 distinct actors in dump; verdict covers all of them; use --participants", out)
        self.assertIn("Participant filter: none (all actors); rows excluded: 0 of", out)
        rc, out, _ = self.cli(d, "--participants", LAB_ARG)
        self.assertIn("Participant filter: given 1670,1671,1672,1673,1674; rows excluded: 36 of", out)
        self.assertNotIn("distinct actors in dump", out)
        rc, out, _ = self.cli(d, "--participants", LAB_ARG, "--format", "json")
        p = json.loads(out)["runs"][0]["participants"]
        self.assertEqual((p["mode"], p["rows_excluded"], p["guids"]), ("given", 36, list(LAB)))

    def test_cli_exit_2(self):
        d = write_dump(self.tmp / "cli2", *mixed().finish(3000))
        for bad in ("1670,,1671", "x", "", "0"):
            rc, _, err = self.cli(d, "--participants", bad)
            self.assertEqual(rc, 2, bad)
            self.assertIn("--participants", err)
        rc, _, err = self.cli(d, "--participants", "auto")
        self.assertEqual(rc, 2)
        self.assertIn("does not record the party members", err)


class BossKillNeverFiltered(Base):
    def run_(self, b, **kw):
        return RS.summarize_run(write_dump(self.tmp / f"b{len(list(self.tmp.iterdir()))}", *b.finish(3000)), **kw)

    def test_foreign_killer_counted_with_note(self):
        b = mixed(world_deaths=0)
        b.ev(500, "boss_killed", 2050, 643, 0, "", (0.0, 0.0, 0.0))
        s = self.run_(b, participants=LAB)
        self.assertEqual([x["entry"] for x in s["bosses_killed"]["list"]], [644, 643])
        self.assertIn("boss 643 killed by non-participant guid 2050 (counted)", s["participants"]["notes"])
        self.assertNotIn("boss_killed", s["participants"]["excluded_by_type"])

    def test_guid_zero_killer_counted_without_foreign_note(self):
        b = mixed(world_deaths=0)
        b.ev(500, "boss_killed", 0, 643)
        s = self.run_(b, participants=LAB)
        self.assertEqual(s["bosses_killed"]["count"], 2)
        self.assertFalse(any("non-participant" in n for n in s["participants"]["notes"]))


class WrongList(Base):
    def test_summary_flags_list_with_no_rows(self):
        d = write_dump(self.tmp / "wl", *mixed().finish(3000))
        rc, out, _ = self.cli(d, "--participants", "1680,1681,1682,1683,1684")
        self.assertEqual(rc, 0)
        self.assertIn("WARNING (run 1): no listed participant appears in the dump: check the list", out)
        self.assertIn("participants with rows: 0 of 5", out)

    def test_partial_list_keeps_per_guid_note(self):
        s = RS.summarize_run(write_dump(self.tmp / "pl", *mixed().finish(3000)), participants=(1670, 1699))
        self.assertEqual((s["participants"]["with_rows"], s["participants"]["listed"], s["participants"]["problem"]), (1, 2, None))


if __name__ == "__main__":
    unittest.main()
