"""wipe-forensics: the window before each wipe. Dumps and logs are SYNTHETIC but use the real formats: the dump columns of
``dumpfile.EVENT_COLUMNS`` with the emitters of CompanionTelemetry.cpp, and the log lines of CompanionLeadStrategy.cpp
(`branch=coop_engage ...`, `branch=coop_hold_far ...`, `lead decision: ...`) and CompanionBotMgr.cpp (`braked stale pull path ...`).
They prove the parsing, the rules and the formatting, not any real run."""
import contextlib
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from hearthcore.crucible import wipe_forensics as WF  # noqa: E402
from hearthcore.crucible.__main__ import main  # noqa: E402
from test_crucible_dumpfile import write_dump  # noqa: E402
from test_crucible_runsummary import T0, Builder  # noqa: E402

TANK, HEAL, D1, D2, PET_OWNER, WORLD = 101, 102, 103, 104, 105, 900
PARTY = "101,102,103,104,105"
WIPE_AT = 1000          # seconds after T0
TZ = -360               # the log clock is UTC-6 (T0 = 2026-05-28 20:26:40 UTC = 14:26:40 on the log clock)
WIPE_POS = (-20.5, -375.0, 52.0)


def logline(t_sec, text, offset=TZ):
    """A Playerbots.log line ``t_sec`` seconds after the wipe: whole seconds, local clock = UTC + offset."""
    utc = dt.datetime.fromtimestamp((T0 + int((WIPE_AT + t_sec) * 1000)) / 1000.0, dt.timezone.utc).replace(tzinfo=None)
    return f"{(utc + dt.timedelta(minutes=offset)).strftime('%Y-%m-%d %H:%M:%S')} {text}"


def build_wipe(entries, *, pull_at=-65, boss=None, extra=None, deaths=((TANK, -48), (HEAL, -30), (D1, -20), (D2, -12), (PET_OWNER, -3)),
               tank_rows=True, attempt=1):
    """``entries``: {guid: seconds relative to the wipe} for combat_engaged. A wipe at WIPE_AT."""
    b = Builder(attempt)
    for g, t in entries.items():
        b.ev(WIPE_AT + t, "combat_engaged", g, 5, 0)
    if tank_rows:
        b.ev(WIPE_AT + pull_at, "tank_pull", TANK, 4416, 1, "normal", (-30.0, -340.0, 50.0))
    if boss is not None:
        b.ev(WIPE_AT + boss[1], "boss_engaged", boss[2] if len(boss) > 2 else D1, boss[0], 0)
    for fn in extra or ():
        fn(b)
    for g, t in deaths:
        b.ev(WIPE_AT + t, "bot_death", g, 0, 0, "", (-25.0 + t / 10, -370.0, 52.0))
    b.ev(WIPE_AT, "party_wipe", PET_OWNER, 5, 0, "evidence_wipe", WIPE_POS)
    return b


PRE_TANK = {D1: -89, D2: -89, HEAL: -87, PET_OWNER: -81, TANK: -73}
TANK_FIRST = {TANK: -80, HEAL: -78, D1: -75, D2: -74, PET_OWNER: -70}


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)

    def dump(self, name, builder):
        rows, counters = builder.finish(WIPE_AT + 100)
        return write_dump(self.tmp / name, rows, counters)

    def log(self, name, lines):
        p = self.tmp / name
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return p

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main(["wipe-forensics", *map(str, args)])
        return rc, out.getvalue(), err.getvalue()

    def js(self, *args):
        rc, out, err = self.cli(*args, "--format", "json")
        self.assertEqual(rc, 0, err)
        return json.loads(out)


class PureFunctions(unittest.TestCase):
    def test_parse_real_log_formats(self):
        lines = [
            "2026-05-28 14:43:15 [Companion] Proofwarden branch=coop_hold_far dist=34.2 healerDist=28.8 los=1 reason=pack_on_path",
            "2026-05-28 14:43:16 [Companion] Proofwarden branch=coop_engage dist=12.0 healerDist=44.2 los=0 reason=within_20yd",
            "2026-05-28 14:43:08 [Companion] Proofwarden braked stale pull path on combat entry (attackers=15)",
            "2026-05-28 14:43:00 [Companion] Proofwarden lead decision: target=Defias Pillager targetDist=31.9 lead=true ownerGrouped=false peek=true "
            "wp=(1.0,2.0,3.0) pos=(4.0,5.0,6.0) combat=false engine=noncombat form=0 branch=coop_engage@3s waived=-",
            "2026-05-28 14:43:20 [Companion] wipe in instance 9 (last death: Proofblade)",
            "2026-05-28 14:43:21 something else entirely",
        ]
        ev = WF.parse_forensics_log(lines)
        self.assertEqual([e["kind"] for e in ev], ["coop_hold_far", "coop_engage", "braked", "lead_decision", "wipe_line"])
        self.assertEqual((ev[0]["dist"], ev[0]["healer_dist"], ev[0]["los"], ev[0]["reason"]), (34.2, 28.8, True, "pack_on_path"))
        self.assertEqual(ev[2]["attackers"], 15)
        self.assertEqual((ev[3]["target"], ev[3]["target_dist"], ev[3]["lead"], ev[3]["branch"]), ("Defias Pillager", 31.9, "true", "coop_engage"))
        self.assertEqual(ev[4]["last_death"], "Proofblade")

    def test_log_time_to_utc(self):
        naive = dt.datetime(2026, 5, 28, 14, 43, 20)
        self.assertEqual(WF.log_to_utc_ms(naive, -360), T0 + WIPE_AT * 1000)   # local = UTC - 6 h
        self.assertEqual(WF.log_to_utc_ms(naive, 0), T0 + WIPE_AT * 1000 - 6 * 3600 * 1000)

    def test_determine_tank(self):
        rows = [{"event_type": "tank_pull", "guid": 7}, {"event_type": "nav_failure", "guid": 7}, {"event_type": "bot_death", "guid": 8}]
        self.assertEqual(WF.determine_tank(rows, None)[0], 7)
        self.assertEqual(WF.determine_tank(rows, 9), (9, "--tank"))
        with self.assertRaises(WF.TankError):
            WF.determine_tank([{"event_type": "bot_death", "guid": 8}], None)
        with self.assertRaises(WF.TankError):
            WF.determine_tank(rows + [{"event_type": "tank_pull", "guid": 6}], None)

    def test_pre_tank_threshold_is_five_seconds(self):
        def sel(d):
            return {"tank": {"start_ms": 10_000, "end_ms": None}, "members": {2: {"start_ms": 10_000 - d, "end_ms": None}}, "reason": None}
        self.assertEqual(WF.pre_tank_engage(sel(5000), 0)["seconds"], 5.0)
        nf = {"status": "not_fired", "reason": ""}
        nb = {"fired": False, "reason": ""}
        self.assertEqual(WF.classify(WF.pre_tank_engage(sel(5000), 0), nf, nb)["labels"], ["pre_tank_engage"])
        self.assertEqual(WF.classify(WF.pre_tank_engage(sel(4900), 0), nf, nb)["labels"], ["unknown"])
        self.assertEqual(WF.pre_tank_engage(sel(-3000), 0)["seconds"], -3.0)   # a non-tank AFTER the tank: negative

    def test_episodes_from_edges(self):
        def r(t, et, g=2):
            return {"event_type": et, "guid": g, "ts_ms": t, "seq": t}
        eps = WF.build_episodes([r(1, "combat_ended"), r(5, "combat_engaged"), r(6, "combat_engaged"), r(9, "combat_ended"), r(20, "combat_engaged")])
        self.assertEqual(eps[2], [{"start_ms": None, "end_ms": 1}, {"start_ms": 5, "end_ms": 9}, {"start_ms": 20, "end_ms": None}])

    def test_labels_are_ordered_and_boss_is_suppressed(self):
        pre = {"seconds": 12.0, "who": [2], "reason": None, "lower_bounds": {}, "chained": {}}
        far = {"status": "fired", "reason": "x"}
        boss = {"fired": True, "reason": "boss"}
        self.assertEqual(WF.classify(pre, far, boss)["labels"], ["pre_tank_engage", "healer_far_pull"])
        zero = {**pre, "seconds": 0.0, "who": []}
        self.assertEqual(WF.classify(zero, {"status": "not_fired", "reason": ""}, boss)["labels"], ["boss_fight"])


class Reports(Base):
    def test_pre_tank_engage_wipe_dump_only(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        rep = self.js(d, "--participants", PARTY)
        e = rep["runs"][0]["events"][0]
        self.assertEqual(rep["runs"][0]["tank"], {"guid": TANK, "source": "tank_pull/nav_failure rows (guid = the tank)"})
        self.assertEqual(e["kind"], "wipe")
        self.assertEqual(e["labels"], ["pre_tank_engage"])
        self.assertEqual(e["rules"]["pre_tank_engage"]["status"], "fired")
        self.assertEqual(e["pre_tank_engage_seconds"], 16.0)         # tank at -73, earliest non-tank at -89
        self.assertEqual(e["pre_tank_engage_who"], [D1, D2, HEAL, PET_OWNER])
        self.assertEqual([c["guid"] for c in e["combat_entry_order"]], [D1, D2, HEAL, PET_OWNER, TANK])
        self.assertEqual([c["delta_to_tank_s"] for c in e["combat_entry_order"]], [-16.0, -16.0, -14.0, -8.0, 0.0])
        self.assertEqual(e["place"], list(WIPE_POS))
        self.assertEqual((e["first_death"]["guid"], e["first_death"]["seconds_before_anchor"]), (TANK, 48.0))
        self.assertEqual([x["guid"] for x in e["deaths"]], [TANK, HEAL, D1, D2, PET_OWNER])
        self.assertEqual(e["pulls"][0]["target_entry"], 4416)
        self.assertEqual(e["pulls"][0]["t"], -65.0)
        self.assertEqual(e["pulls"][0]["gate_readiness"], "ready")
        self.assertEqual(rep["heuristics"][:15], "The labels are ")

    def test_no_log_marks_log_only_fields(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        rep = self.js(d)
        e = rep["runs"][0]["events"][0]
        self.assertEqual(e["max_attackers"], {"value": None, "status": "needs --log"})
        self.assertEqual(e["holds"]["status"], "needs --log")
        self.assertEqual(e["rules"]["healer_far_pull"]["status"], "not_evaluable")
        self.assertEqual(e["engage_decisions"], "needs --log")
        self.assertEqual(rep["summary_table"][0]["max_attackers"], "needs --log")
        rc, out, _ = self.cli(d)
        self.assertEqual(rc, 0)
        self.assertIn("needs --log", out)
        self.assertIn("The labels are heuristics", out)

    def test_log_adds_holds_attackers_and_timeline(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        lg = self.log("pb.log", [
            logline(-65, "[Companion] Proofwarden branch=coop_hold_far dist=40.1 healerDist=28.8 los=1 reason=pack_on_path"),
            logline(-52, "[Companion] Proofwarden braked stale pull path on combat entry (attackers=15)"),
            logline(-40, "[Companion] Proofwarden braked stale pull path on combat entry (attackers=9)"),
            logline(-200, "[Companion] Proofwarden braked stale pull path on combat entry (attackers=99)"),   # outside the window
            logline(0, "[Companion] wipe in instance 9 (last death: Proofblade)"),
        ])
        e = self.js(d, "--log", lg, "--log-utc-offset-minutes", TZ)["runs"][0]["events"][0]
        self.assertEqual(e["max_attackers"], {"value": 15, "status": "ok"})
        self.assertEqual(e["holds"]["by_reason"], {"pack_on_path": {"lines": 1, "max_healer_dist": 28.8}})
        texts = [(x["t"], x["src"]) for x in e["timeline"]]
        self.assertEqual(texts, sorted(texts, key=lambda p: p[0]))
        self.assertIn((-52.0, "log"), texts)
        self.assertIn((-89.0, "dump"), texts)
        self.assertNotIn(99, [e["max_attackers"]["value"]])
        self.assertEqual(e["rules"]["healer_far_pull"]["status"], "not_fired")

    def test_healer_far_pull_wipe(self):
        d = self.dump("a", build_wipe(TANK_FIRST))
        lg = self.log("pb.log", [logline(-62, "[Companion] Proofwarden branch=coop_engage dist=18.0 healerDist=44.2 los=1 reason=within_20yd")])
        e = self.js(d, "--log", lg, "--log-utc-offset-minutes", TZ)["runs"][0]["events"][0]
        self.assertEqual(e["labels"], ["healer_far_pull"])
        self.assertLess(e["pre_tank_engage_seconds"], 5.0)
        self.assertEqual(e["rules"]["healer_far_pull"]["status"], "fired")
        self.assertIn("44.2", e["rules"]["healer_far_pull"]["reason"])

    def test_healer_exactly_40_does_not_fire_and_hold_lines_do_not_fire(self):
        d = self.dump("a", build_wipe(TANK_FIRST))
        lg = self.log("pb.log", [logline(-62, "[Companion] Proofwarden branch=coop_engage dist=18.0 healerDist=40.0 los=1 reason=within_20yd"),
                                 logline(-60, "[Companion] Proofwarden branch=coop_hold_far dist=33.0 healerDist=55.0 los=1 reason=healer_too_far")])
        e = self.js(d, "--log", lg, "--log-utc-offset-minutes", TZ)["runs"][0]["events"][0]
        self.assertEqual(e["labels"], ["unknown"])
        self.assertEqual(e["holds"]["by_reason"]["healer_too_far"]["max_healer_dist"], 55.0)

    def test_boss_fight_wipe(self):
        d = self.dump("a", build_wipe(TANK_FIRST, boss=(643, -20)))
        e = self.js(d)["runs"][0]["events"][0]
        self.assertEqual(e["labels"], ["boss_fight"])
        self.assertIn("Sneed", e["rules"]["boss_fight"]["reason"])
        self.assertEqual(e["rules"]["healer_far_pull"]["status"], "not_evaluable")   # stated, not hidden
        lg = self.log("pb.log", [logline(-30, "[Companion] Proofwarden branch=coop_engage dist=18.0 healerDist=20.0 los=1 reason=within_20yd")])
        self.assertEqual(self.js(d, "--log", lg, "--log-utc-offset-minutes", TZ)["runs"][0]["events"][0]["labels"], ["boss_fight"])

    def test_boss_does_not_hide_pre_tank_engage(self):
        d = self.dump("a", build_wipe(PRE_TANK, boss=(643, -20)))
        self.assertEqual(self.js(d)["runs"][0]["events"][0]["labels"], ["pre_tank_engage"])

    def test_unknown_says_what_is_missing(self):
        d = self.dump("a", build_wipe(TANK_FIRST))
        e = self.js(d)["runs"][0]["events"][0]
        self.assertEqual(e["labels"], ["unknown"])
        self.assertIn("needs --log", e["unknown_reason"])
        b = build_wipe({D1: -60, D2: -59}, tank_rows=True)       # the tank has no combat_engaged row
        e2 = self.js(self.dump("b", b))["runs"][0]["events"][0]
        self.assertEqual(e2["labels"], ["unknown"])
        self.assertIn("the tank has no combat_engaged row", e2["unknown_reason"])
        self.assertIsNone(e2["pre_tank_engage_seconds"])

    def test_both_labels_in_order(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        lg = self.log("pb.log", [logline(-70, "[Companion] Proofwarden branch=coop_engage dist=18.0 healerDist=41.0 los=1 reason=within_20yd")])
        self.assertEqual(self.js(d, "--log", lg, "--log-utc-offset-minutes", TZ)["runs"][0]["events"][0]["labels"], ["pre_tank_engage", "healer_far_pull"])

    def test_world_companion_excluded_by_participants(self):
        entries = dict(TANK_FIRST)
        entries[WORLD] = -85                    # an open-world companion fighting something else, 5+ s before the tank
        d = self.dump("a", build_wipe(entries, extra=[lambda b: b.ev(WIPE_AT - 40, "bot_death", WORLD, 0, 0, "", (900.0, 900.0, 9.0))]))
        rc, _, err = self.cli(d)                 # 6 actors and no --participants: refused, not labelled
        self.assertEqual(rc, 2)
        self.assertIn("--participants", err)
        without = self.js(d, "--all-actors")["runs"][0]
        self.assertEqual(without["events"][0]["labels"], ["pre_tank_engage"])     # wrong, and the output warns
        self.assertIn("distinct actors", without["participants"]["warning"])
        filt = self.js(d, "--participants", PARTY)["runs"][0]
        self.assertNotIn(WORLD, [c["guid"] for c in filt["events"][0]["combat_entry_order"]])
        self.assertNotIn(WORLD, [x["guid"] for x in filt["events"][0]["deaths"]])
        self.assertEqual(filt["events"][0]["labels"], ["unknown"])
        self.assertIn("rows excluded", filt["filter_line"])

    def test_participants_malformed_exits_2(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        rc, _, err = self.cli(d, "--participants", "1,,2")
        self.assertEqual(rc, 2)
        self.assertIn("--participants", err)

    def test_no_wipes(self):
        b = Builder(1)
        b.ev(10, "combat_engaged", TANK, 5, 0)
        rows, counters = b.finish(100)
        d = write_dump(self.tmp / "q", rows, counters)
        rc, out, _ = self.cli(d)
        self.assertEqual(rc, 0)
        self.assertIn("no wipes", out)
        rep = json.loads(self.cli(d, "--format", "json")[1])
        self.assertEqual((rep["runs"][0]["events"], rep["summary_table"]), ([], []))

    def test_missing_tank_exits_2_and_tank_flag_fixes_it(self):
        d = self.dump("a", build_wipe(PRE_TANK, tank_rows=False))
        rc, out, err = self.cli(d)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("--tank", err)
        rep = self.js(d, "--tank", TANK)
        self.assertEqual(rep["runs"][0]["tank"], {"guid": TANK, "source": "--tank"})
        self.assertEqual(rep["runs"][0]["events"][0]["labels"], ["pre_tank_engage"])

    def test_two_tank_guids_in_data_exit_2(self):
        d = self.dump("a", build_wipe(PRE_TANK, extra=[lambda b: b.ev(WIPE_AT - 60, "tank_pull", HEAL, 1, 1, "chain", (0.0, 0.0, 0.0))]))
        rc, _, err = self.cli(d)
        self.assertEqual(rc, 2)
        self.assertIn("several guids", err)

    def test_tank_outside_participants_exits_2(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        self.assertEqual(self.cli(d, "--participants", "102,103,104,105")[0], 2)

    def test_timezone_offset_concrete_case(self):
        # The wipe is at 2026-05-28 20:43:20 UTC. The log clock is UTC-6, so the log says 14:43:20 for the wipe.
        d = self.dump("a", build_wipe(PRE_TANK))
        lines = ["2026-05-28 14:42:28 [Companion] Proofwarden braked stale pull path on combat entry (attackers=15)"]     # = -52 s
        lg = self.log("pb.log", lines)
        e = self.js(d, "--log", lg, "--log-utc-offset-minutes", -360)["runs"][0]["events"][0]
        self.assertEqual(e["max_attackers"]["value"], 15)
        self.assertEqual([x["t"] for x in e["timeline"] if x["src"] == "log"], [-52.0])
        # the wrong offset (UTC) puts the same line 6 h away from the wipe: outside the window
        e0 = self.js(d, "--log", lg, "--log-utc-offset-minutes", 0)["runs"][0]["events"][0]
        self.assertIsNone(e0["max_attackers"]["value"])
        self.assertIn("no 'braked", e0["max_attackers"]["status"])
        # an offset of +60 (UTC+1) moves it 7 h away
        self.assertIsNone(self.js(d, "--log", lg, "--log-utc-offset-minutes", 60)["runs"][0]["events"][0]["max_attackers"]["value"])

    def test_log_without_offset_is_not_guessed(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        lg = self.log("pb.log", ["2026-05-28 14:42:28 [Companion] Proofwarden braked stale pull path on combat entry (attackers=15)"])
        e = self.js(d, "--log", lg)["runs"][0]["events"][0]
        self.assertEqual(e["max_attackers"]["status"], "needs --log-utc-offset-minutes")
        self.assertEqual(e["labels"], ["pre_tank_engage"])      # the dump-only rule still works

    def test_near_wipe_is_reported(self):
        b = Builder(1)
        for g, t in TANK_FIRST.items():
            b.ev(500 + t + 80, "combat_engaged", g, 5, 0)
        b.ev(520, "tank_pull", TANK, 4416, 1, "normal", (0.0, 0.0, 0.0))
        b.ev(560, "bot_death", D1, 0, 0, "", (1.0, 2.0, 3.0))
        b.ev(575, "bot_death", D2, 0, 0, "", (1.5, 2.0, 3.0))
        rows, counters = b.finish(700)
        d = write_dump(self.tmp / "n", rows, counters)
        rep = self.js(d)
        e = rep["runs"][0]["events"][0]
        self.assertEqual((e["kind"], len(rep["runs"][0]["events"])), ("near_wipe", 1))
        self.assertEqual(e["place"], [1.0, 2.0, 3.0])
        self.assertEqual([x["guid"] for x in e["deaths"]], [D1, D2])    # the whole fight, after the anchor too
        self.assertEqual(rep["summary_table"][0]["kind"], "near_wipe")

    def test_fight_older_than_the_window_uses_the_true_start(self):
        # 103 engaged 200 s before the wipe (outside the 90 s window), the tank 60 s before: the lead is 140 s, not a clamped 30 s
        b = build_wipe({TANK: -60, HEAL: -58}, extra=[lambda b: b.ev(WIPE_AT - 200, "combat_engaged", D1, 5, 0)])
        e = self.js(self.dump("a", b), "--window-seconds", 90)["runs"][0]["events"][0]
        order = {c["guid"]: c for c in e["combat_entry_order"]}
        self.assertEqual((order[D1]["t"], order[D1]["delta_to_tank_s"]), (-200.0, -140.0))
        self.assertEqual(e["pre_tank_engage_seconds"], 140.0)
        self.assertEqual(e["labels"], ["chained_fight"])       # > 60 s: a continuous fight, not a pre-pull
        self.assertEqual(e["rules"]["pre_tank_engage"]["status"], "not_fired")
        self.assertEqual(e["chained_who"], [D1])
        self.assertTrue(any("chained fight" in n and f"member {D1}" in n for n in e["chained_fight_notes"]))

    def test_member_without_start_row_gives_lower_bound(self):
        # open member episode with no start: its combat_ended comes AFTER the tank's entry, so it overlaps and began before the dump
        b = build_wipe({TANK: -73}, extra=[lambda b: b.ev(WIPE_AT - 30, "combat_ended", D1, 0, 0)])
        e = self.js(self.dump("a", b))["runs"][0]["events"][0]
        self.assertNotIn("pre_tank_engage", e["labels"])
        self.assertEqual(e["rules"]["pre_tank_engage"]["status"], "not_evaluable")
        self.assertIn(">= ", e["rules"]["pre_tank_engage"]["reason"])
        self.assertIn("lower bound", e["rules"]["pre_tank_engage"]["reason"])
        self.assertEqual(list(e["pre_tank_engage_lower_bounds"]), [str(D1)])      # JSON keys; value = tank entry - first dump row
        self.assertEqual(e["pre_tank_engage_lower_bounds"][str(D1)], 927.0)
        self.assertEqual(e["labels"], ["unknown"])
        # a measured lead of another member still fires
        b2 = build_wipe({TANK: -73, D2: -89}, extra=[lambda b: b.ev(WIPE_AT - 30, "combat_ended", D1, 0, 0)])
        self.assertEqual(self.js(self.dump("b", b2))["runs"][0]["events"][0]["labels"], ["pre_tank_engage"])

    def test_boundary_60_is_pre_tank_engage_and_60_1_is_chained_fight(self):
        self.assertEqual(WF.CHAINED_FIGHT_S, 60.0)
        at60 = self.js(self.dump("a", build_wipe({TANK: -60, D1: -120}, pull_at=-55)))["runs"][0]["events"][0]
        self.assertEqual((at60["pre_tank_engage_seconds"], at60["labels"]), (60.0, ["pre_tank_engage"]))
        over = self.js(self.dump("b", build_wipe({TANK: -60, D1: -120.1}, pull_at=-55)))["runs"][0]["events"][0]
        self.assertEqual((over["pre_tank_engage_seconds"], over["labels"]), (60.1, ["chained_fight"]))
        low = self.js(self.dump("c", build_wipe({TANK: -60, D1: -64.9}, pull_at=-55)))["runs"][0]["events"][0]
        self.assertEqual(low["labels"], ["unknown"])
        five = self.js(self.dump("d", build_wipe({TANK: -60, D1: -65}, pull_at=-55)))["runs"][0]["events"][0]
        self.assertEqual(five["labels"], ["pre_tank_engage"])

    def test_both_labels_for_different_members(self):
        e = self.js(self.dump("a", build_wipe({TANK: -60, D1: -200, D2: -80}, pull_at=-55)))["runs"][0]["events"][0]
        self.assertEqual(e["labels"], ["pre_tank_engage", "chained_fight"])
        self.assertEqual((e["pre_tank_engage_who"], e["chained_who"]), ([D2], [D1]))

    def test_previous_combat_ended_context(self):
        def extra(b):
            b.ev(WIPE_AT - 150, "combat_engaged", D1, 5, 0)
            b.ev(WIPE_AT - 140, "combat_ended", D1, 1, 0)
            b.ev(WIPE_AT - 130, "combat_engaged", TANK, 5, 0)
            b.ev(WIPE_AT - 125, "combat_ended", TANK, 1, 0)
        e = self.js(self.dump("a", build_wipe({TANK: -60, D1: -80}, pull_at=-55, extra=[extra])))["runs"][0]["events"][0]
        self.assertEqual(e["labels"], ["pre_tank_engage"])
        self.assertEqual(e["earliest_member_context"], {"member": D1, "member_previous_combat_ended_t": -140.0, "tank_previous_combat_ended_t": -125.0})
        self.assertIn("Previous combat_ended", self.cli(self.dump("b", build_wipe({TANK: -60, D1: -80}, pull_at=-55, extra=[extra])))[1])
        none = self.js(self.dump("c", build_wipe(PRE_TANK)))["runs"][0]["events"][0]["earliest_member_context"]
        self.assertEqual((none["member_previous_combat_ended_t"], none["tank_previous_combat_ended_t"]), ("none in dump", "none in dump"))

    def test_closed_earlier_episode_is_ignored(self):
        # 102 fought at -85..-80 (a finished fight), then entered at -20; the tank entered at -22: 102 is 2 s AFTER the tank
        def extra(b):
            b.ev(WIPE_AT - 85, "combat_engaged", HEAL, 5, 0)
            b.ev(WIPE_AT - 80, "combat_ended", HEAL, 1, 0)
            b.ev(WIPE_AT - 20, "combat_engaged", HEAL, 5, 0)
        e = self.js(self.dump("a", build_wipe({TANK: -22}, pull_at=-30, extra=[extra])))["runs"][0]["events"][0]
        self.assertEqual(e["pre_tank_engage_seconds"], -2.0)
        self.assertNotIn("pre_tank_engage", e["labels"])
        heal = [c for c in e["combat_entry_order"] if c["guid"] == HEAL][0]
        self.assertEqual((heal["t"], heal["delta_to_tank_s"]), (-20.0, 2.0))

    def test_closed_earlier_tank_episode_is_ignored_too(self):
        def extra(b):
            b.ev(WIPE_AT - 85, "combat_engaged", TANK, 5, 0)
            b.ev(WIPE_AT - 80, "combat_ended", TANK, 1, 0)
            b.ev(WIPE_AT - 85, "combat_engaged", D1, 5, 0)
            b.ev(WIPE_AT - 80, "combat_ended", D1, 1, 0)
        e = self.js(self.dump("a", build_wipe({TANK: -22, D1: -21}, pull_at=-30, extra=[extra])))["runs"][0]["events"][0]
        self.assertEqual(e["pre_tank_engage_seconds"], -1.0)

    def test_chained_fight_note_is_printed_in_markdown(self):
        b = build_wipe({TANK: -60}, extra=[lambda b: b.ev(WIPE_AT - 300, "combat_engaged", D1, 5, 0)])
        rc, out, _ = self.cli(self.dump("a", b))
        self.assertEqual(rc, 0)
        self.assertIn("may be a chained fight, not a pre-pull", out)
        self.assertIn("Combat episode used per participant", out)

    def test_second_wipe_window_is_clipped_at_the_first(self):
        def second(b):
            for g, t in ((TANK, 10), (HEAL, 20), (D1, 30), (D2, 35), (PET_OWNER, 38)):
                b.ev(WIPE_AT + t, "bot_death", g, 0, 0, "", (1.0, 2.0, 3.0))
            b.ev(WIPE_AT + 40, "party_wipe", PET_OWNER, 5, 0, "evidence_wipe", (1.0, 2.0, 3.0))
        ev = self.js(self.dump("a", build_wipe(TANK_FIRST, extra=[second])))["runs"][0]["events"]
        self.assertEqual(len(ev), 2)
        self.assertEqual([d["t"] for d in ev[1]["deaths"]], [-30.0, -20.0, -10.0, -5.0, -2.0])
        self.assertEqual((ev[1]["first_death"]["guid"], ev[1]["first_death"]["t"]), (TANK, -30.0))
        self.assertTrue(ev[1]["window_clipped_at_previous_event"])
        self.assertFalse(ev[0]["window_clipped_at_previous_event"])
        self.assertTrue(all(x["t"] > -40 for x in ev[1]["timeline"]))
        self.assertEqual(len(ev[0]["deaths"]), 5)

    def test_log_is_streamed_not_read_whole(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        lg = self.log("pb.log", [logline(-200, "[Companion] Proofwarden braked stale pull path on combat entry (attackers=99)")] * 50
                      + [logline(-52, "[Companion] Proofwarden braked stale pull path on combat entry (attackers=15)")])
        real_text, real_bytes = Path.read_text, Path.read_bytes

        def guard(orig):
            def f(self_, *a, **k):
                if self_.suffix == ".log":
                    raise AssertionError("the log was read whole")
                return orig(self_, *a, **k)
            return f
        with mock.patch.object(Path, "read_text", guard(real_text)), mock.patch.object(Path, "read_bytes", guard(real_bytes)):
            e = self.js(d, "--log", lg, "--log-utc-offset-minutes", TZ)["runs"][0]["events"][0]
        self.assertEqual(e["max_attackers"]["value"], 15)

    def test_log_iterator_is_consumed_lazily_and_only_window_lines_kept(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        pulled = []

        class Lazy:                      # no __len__, no __getitem__: only iteration
            def __iter__(self_):
                for i in range(5000):
                    pulled.append(i)
                    yield logline(-5000 - i, "[Companion] Proofwarden braked stale pull path on combat entry (attackers=99)")
                yield logline(-52, "[Companion] Proofwarden braked stale pull path on combat entry (attackers=15)")
        rep = WF.analyse_dump(d, log_lines=Lazy(), log_utc_offset_minutes=TZ)
        self.assertEqual(rep["events"][0]["max_attackers"]["value"], 15)
        self.assertEqual(len(pulled), 5000)
        kept = WF.stream_log_windows(Lazy(), [(T0 + WIPE_AT * 1000 - 91_000, T0 + WIPE_AT * 1000)], TZ)
        self.assertEqual([x["attackers"] for x in kept], [15])

    def test_many_actors_without_participants_exit_2(self):
        def extra(b):
            for g in (900, 901, 902):
                b.ev(WIPE_AT - 40, "combat_engaged", g, 5, 0)
        d = self.dump("a", build_wipe(PRE_TANK, extra=[extra]))
        rc, out, err = self.cli(d)
        self.assertEqual((rc, out), (2, ""))
        self.assertIn("--participants", err)
        self.assertEqual(self.cli(d, "--all-actors")[0], 0)
        self.assertEqual(self.cli(d, "--participants", PARTY)[0], 0)

    def test_tank_guid_without_rows_exits_2(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        rc, _, err = self.cli(d, "--tank", 777)
        self.assertEqual(rc, 2)
        self.assertIn("no row in the dump", err)

    def test_binary_log_exits_2(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        nul = self.tmp / "bin.log"
        nul.write_bytes(b"\x00\x01\x02 binary")
        self.assertEqual(self.cli(d, "--log", nul, "--log-utc-offset-minutes", TZ)[0], 2)
        bad = self.tmp / "bad.log"
        bad.write_bytes(logline(-52, "[Companion] x").encode() + b"\n" + b"\xff\xfe\xfa invalid utf8\n")
        rc, _, err = self.cli(d, "--log", bad, "--log-utc-offset-minutes", TZ)
        self.assertEqual(rc, 2)
        self.assertIn("UTF-8", err)

    def test_window_seconds_limits_the_report(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        e = self.js(d, "--window-seconds", 60)["runs"][0]["events"][0]
        self.assertEqual(e["pre_tank_engage_seconds"], 16.0)     # entry times are not limited to the window
        self.assertTrue(all(x["t"] >= -60 for x in e["timeline"]))

    def test_markdown_ends_with_summary_table(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        rc, out, _ = self.cli(d)
        self.assertEqual(rc, 0)
        tail = out.split("## Summary table")[1]
        self.assertIn("| 1 | wipe |", tail)
        self.assertIn("-20.5,-375,52", tail)
        self.assertIn("pre_tank_engage", tail)
        self.assertIn("guid 101 at -48.0s", tail)

    def test_set_counts_labels(self):
        a = self.dump("a", build_wipe(PRE_TANK, attempt=1))
        b = self.dump("b", build_wipe(TANK_FIRST, attempt=2))
        c = self.dump("c", build_wipe(TANK_FIRST, boss=(643, -20), attempt=3))
        lg = self.log("pb.log", [logline(-62, "[Companion] Proofwarden branch=coop_engage dist=18.0 healerDist=44.2 los=1 reason=within_20yd")])
        rep = self.js("--set", a, b, c, "--log", lg, "--log-utc-offset-minutes", TZ)
        # the same log is applied to all three dumps (same clock), so b gets healer_far_pull, c too (it fires before boss_fight)
        cnt = rep["label_counts"]
        self.assertEqual((cnt["runs"], cnt["events"], cnt["wipes"]), (3, 3, 3))
        self.assertEqual(cnt["labels_all_events"], {"pre_tank_engage": 1, "chained_fight": 0, "healer_far_pull": 3, "boss_fight": 0, "unknown": 0})
        rep2 = self.js("--set", a, b, c)
        self.assertEqual(rep2["label_counts"]["labels_all_events"], {"pre_tank_engage": 1, "chained_fight": 0, "healer_far_pull": 0, "boss_fight": 1, "unknown": 1})
        rc, out, _ = self.cli("--set", a, b, c)
        self.assertIn("## Label counts over 3 run(s)", out)
        self.assertEqual(len(rep2["summary_table"]), 3)

    def test_several_dumps_without_set_exit_2(self):
        a = self.dump("a", build_wipe(PRE_TANK, attempt=1))
        b = self.dump("b", build_wipe(PRE_TANK, attempt=2))
        self.assertEqual(self.cli(a, b)[0], 2)

    def test_unusable_input_exits_2(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        self.assertEqual(self.cli(d, "--window-seconds", 0)[0], 2)
        self.assertEqual(self.cli(d, "--log", self.tmp / "nope.log")[0], 2)
        self.assertEqual(self.cli(d, "--log-utc-offset-minutes", 0)[0], 2)      # an offset without a log
        self.assertEqual(self.cli(self.tmp / "nodump")[0], 2)
        rows, counters = build_wipe(PRE_TANK).finish(WIPE_AT + 100)
        broken = write_dump(self.tmp / "broken", rows, counters, sidecar=False)
        rc, _, err = self.cli(broken)
        self.assertEqual(rc, 2)
        self.assertIn("dump.json", err)

    def test_json_and_markdown_carry_the_same_events(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        rep = self.js(d)
        _, md, _ = self.cli(d)
        self.assertEqual(len(rep["runs"][0]["events"]), md.count("### wipe at"))
        self.assertIn(rep["runs"][0]["events"][0]["anchor_utc"], md)


if __name__ == "__main__":
    unittest.main()
