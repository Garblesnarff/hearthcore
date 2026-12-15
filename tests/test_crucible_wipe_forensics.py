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
        def entries(d):
            return {1: {"ts_ms": 10_000, "lower_bound": False}, 2: {"ts_ms": 10_000 - d, "lower_bound": False}}
        self.assertEqual(WF.pre_tank_engage(entries(5000), 1)["seconds"], 5.0)
        ok = {"status": "not_fired", "reason": ""}
        self.assertEqual(WF.classify(WF.pre_tank_engage(entries(5000), 1), ok, {"fired": False, "reason": ""})["labels"], ["pre_tank_engage"])
        self.assertEqual(WF.classify(WF.pre_tank_engage(entries(4900), 1), ok, {"fired": False, "reason": ""})["labels"], ["unknown"])
        self.assertEqual(WF.pre_tank_engage(entries(-3000), 1)["seconds"], -3.0)   # a non-tank AFTER the tank: negative

    def test_labels_are_ordered_and_boss_is_suppressed(self):
        pre = {"seconds": 12.0, "who": [2], "reason": None}
        far = {"status": "fired", "reason": "x"}
        boss = {"fired": True, "reason": "boss"}
        self.assertEqual(WF.classify(pre, far, boss)["labels"], ["pre_tank_engage", "healer_far_pull"])
        self.assertEqual(WF.classify({"seconds": 0.0, "who": [], "reason": None}, {"status": "not_fired", "reason": ""}, boss)["labels"], ["boss_fight"])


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
        without = self.js(d)["runs"][0]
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

    def test_already_in_combat_at_window_start_is_a_lower_bound(self):
        b = build_wipe({TANK: -60, HEAL: -58}, extra=[lambda b: b.ev(WIPE_AT - 200, "combat_engaged", D1, 5, 0)])
        e = self.js(self.dump("a", b), "--window-seconds", 90)["runs"][0]["events"][0]
        order = {c["guid"]: c for c in e["combat_entry_order"]}
        self.assertTrue(order[D1]["entry_is_lower_bound"])
        self.assertEqual(e["pre_tank_engage_seconds"], 30.0)    # tank -60, D1 at least from the window start -90
        self.assertEqual(e["labels"], ["pre_tank_engage"])

    def test_window_seconds_limits_the_report(self):
        d = self.dump("a", build_wipe(PRE_TANK))
        e = self.js(d, "--window-seconds", 60)["runs"][0]["events"][0]
        self.assertNotIn(D1, [c["guid"] for c in e["combat_entry_order"] if not c["entry_is_lower_bound"]])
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
        self.assertEqual(cnt["labels_all_events"], {"pre_tank_engage": 1, "healer_far_pull": 3, "boss_fight": 0, "unknown": 0})
        rep2 = self.js("--set", a, b, c)
        self.assertEqual(rep2["label_counts"]["labels_all_events"], {"pre_tank_engage": 1, "healer_far_pull": 0, "boss_fight": 1, "unknown": 1})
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
