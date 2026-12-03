"""Persona lifecycle: schedule realization, session reconciliation, shared vs character knowledge (synthetic)."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from hearthcore.persona_ambition import Ambition, CharacterView, PlayerModel, propose_alt
from hearthcore.persona_lifecycle import (
    GAP_HOURS, Block, alt_reasons, choose_main, is_on_shift, overlap_violations, plan_persona_day,
    reconcile_sessions, record_experience, scheduled_online, select_with_main, verify_updates,
)

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"
LEATHER, TAILOR, MINING = 165, 197, 186


def model(core=False, active=None, prefs=None):
    chars = (
        CharacterView("mira", 301, 3, 40, professions={LEATHER: 150}, session_active=(active == "mira")),
        CharacterView("tessa", 302, 8, 22, professions={TAILOR: 90}, session_active=(active == "tessa")),
        CharacterView("bram", 303, 1, 12, professions={MINING: 40}, session_active=(active == "bram")),
    )
    return PlayerModel("per_synth", "guild", core, prefs or {}, frozenset(), chars)


def rows(**over):
    base = {s: {"shift_group": "evening-crew", "start_hour": 18, "end_hour": 22, "days_mask": 127, "always_online": 0}
            for s in ("mira", "tessa", "bram")}
    for k, v in over.items():
        base[k] = {**base[k], **v}
    return base


LEATHER_AMB = Ambition("craft_leather", "Leather", needs_skill=LEATHER, min_skill=100)
TAILOR_AMB = Ambition("craft_cloth", "Cloth", needs_skill=TAILOR, min_skill=50)


class ShiftRuleMatchesNative(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_python_mirror_equals_cpp_header_on_full_matrix(self):
        harness = r'''
#include "CompanionScheduleLogic.h"
#include <iostream>
int main(){
  for (int s=0;s<=24;s+=1) for (int e=0;e<=24;e+=1) for (int m : {0,1,2,64,65,97,127})
    for (int d=0; d<7; ++d) for (int h=0; h<24; ++h)
      std::cout << s << ' ' << e << ' ' << m << ' ' << d << ' ' << h << ' '
                << CompanionSchedule::IsOnShift((std::uint8_t)s,(std::uint8_t)e,(std::uint8_t)m,d,h) << "\n";
}'''
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(harness)
            c = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(exe)],
                               capture_output=True, text=True)
            self.assertEqual(c.returncode, 0, c.stderr)
            out = subprocess.run([str(exe)], capture_output=True, text=True).stdout.splitlines()
        self.assertGreater(len(out), 100000)
        for ln in out:
            s, e, m, d, h, want = map(int, ln.split())
            self.assertEqual(int(is_on_shift(s, e, m, d, h)), want, ln)


class Realization(unittest.TestCase):
    def test_two_characters_get_non_overlapping_windows_with_gap(self):
        r = plan_persona_day(model(), [Block(18, 21, LEATHER_AMB), Block(21, 23, TAILOR_AMB)], rows())
        self.assertTrue(r.ok, r.blockers)
        self.assertEqual(r.assignments, (("mira", 18, 21 - GAP_HOURS), ("tessa", 21, 23)))
        self.assertEqual(verify_updates(model(), rows(), r), [])
        by = {u.name: u for u in r.updates}
        self.assertEqual((by["mira"].start_hour, by["mira"].end_hour), (18, 20))   # then a gap hour 20-21

    def test_realization_needs_min_window(self):
        r = plan_persona_day(model(), [Block(18, 19, LEATHER_AMB), Block(19, 23, TAILOR_AMB)], rows())
        self.assertFalse(r.ok)
        self.assertIn("window_too_short:mira", r.blockers)

    def test_non_contiguous_window_is_refused_not_faked(self):
        r = plan_persona_day(model(), [Block(8, 11, LEATHER_AMB), Block(11, 14, TAILOR_AMB), Block(14, 17, LEATHER_AMB)], rows())
        self.assertFalse(r.ok)
        self.assertIn("non_contiguous_window:mira", r.blockers)

    def test_unused_characters_are_switched_off_and_stale_overlap_is_removed(self):
        stale = rows(bram={"always_online": 1})          # an old plan left bram on all day
        before = overlap_violations(model(), stale)
        self.assertTrue(before)
        r = plan_persona_day(model(), [Block(18, 22, LEATHER_AMB)], stale)
        self.assertTrue(r.ok)
        off = [u for u in r.updates if u.name == "bram"][0]
        self.assertEqual((off.days_mask, off.always_online), (0, 0))
        self.assertEqual(verify_updates(model(), stale, r), [])

    def test_core_persona_never_realized(self):
        r = plan_persona_day(model(core=True), [Block(18, 22, LEATHER_AMB)], rows())
        self.assertFalse(r.ok)
        self.assertEqual(r.blockers, ("core_protected_persona",))
        self.assertEqual(r.updates, ())

    def test_core_shift_group_row_is_refused_even_for_unprotected_persona(self):
        r = plan_persona_day(model(), [Block(18, 22, LEATHER_AMB)], rows(mira={"shift_group": "core-kaleb"}))
        self.assertFalse(r.ok)
        self.assertEqual(r.blockers, ("core_schedule_row:mira",))
        r2 = plan_persona_day(model(), [Block(18, 22, LEATHER_AMB)], rows(bram={"shift_group": "core-logan", "always_online": 1}))
        self.assertFalse(r2.ok)

    def test_missing_row_and_no_character(self):
        self.assertEqual(plan_persona_day(model(), [Block(18, 22, LEATHER_AMB)], {}).blockers, ("no_schedule_row:mira",))
        none = Ambition("enchant", "Enchant", needs_skill=333, min_skill=1)
        self.assertIn("no_character_for:enchant", plan_persona_day(model(), [Block(18, 22, none)], rows()).blockers)

    def test_overnight_window_and_overlap_detection(self):
        # mira 22->02 overnight, tessa 02->06 : adjacent with no gap overlaps nowhere because 02 is the boundary
        two = {"mira": {"start_hour": 22, "end_hour": 2, "days_mask": 127, "always_online": 0},
               "tessa": {"start_hour": 1, "end_hour": 6, "days_mask": 127, "always_online": 0}}
        v = overlap_violations(model(), two)
        self.assertEqual({(x["wday"], x["hour"]) for x in v}, {(d, 1) for d in range(7)})


class SessionReconcile(unittest.TestCase):
    def test_registry_flag_is_not_a_native_login(self):
        m = model(active="tessa")
        rep = reconcile_sessions(m, native_online=[], schedule_rows={"tessa": {"start_hour": 0, "end_hour": 24, "days_mask": 127}}, wday=2, hour=10)
        self.assertEqual(rep[0].status, "db_ahead_of_native")
        self.assertIn("login due", rep[0].detail)

    def test_dual_native_online_is_flagged(self):
        rep = reconcile_sessions(model(active="mira"), ["mira", "tessa"], rows(), wday=2, hour=19)
        self.assertIn("dual_native_online", {r.status for r in rep})

    def test_native_ahead_of_db_and_consistent(self):
        rep = reconcile_sessions(model(), ["mira"], {"mira": {"start_hour": 0, "end_hour": 24, "days_mask": 127}}, wday=1, hour=5)
        self.assertEqual(rep[0].status, "native_ahead_of_db")
        ok = reconcile_sessions(model(active="mira"), ["mira"], {"mira": {"start_hour": 0, "end_hour": 24, "days_mask": 127}}, wday=1, hour=5)
        self.assertEqual(ok[0].status, "consistent")

    def test_unknown_native_names_are_ignored(self):
        rep = reconcile_sessions(model(), ["someone-else"], {}, wday=1, hour=5)
        self.assertEqual(rep[0].status, "consistent")


class Knowledge(unittest.TestCase):
    def test_shared_vs_character_facts(self):
        m = record_experience(model(), "mira", "route", "barrens:safe_road")
        m = record_experience(m, "mira", "gear", "wearing:boots")
        self.assertIn("route:barrens:safe_road", m.shared_knowledge)
        self.assertIn("gear:wearing:boots", [k for c in m.characters if c.slug == "mira" for k in c.knowledge])
        self.assertNotIn("gear:wearing:boots", [k for c in m.characters if c.slug == "tessa" for k in c.knowledge])
        from hearthcore.persona_ambition import knowledge_for
        self.assertIn("route:barrens:safe_road", knowledge_for(m, "tessa"))
        self.assertNotIn("gear:wearing:boots", knowledge_for(m, "tessa"))

    def test_unknown_kind_and_unknown_character_refused(self):
        with self.assertRaises(ValueError):
            record_experience(model(), "mira", "mystery", "x")
        with self.assertRaises(ValueError):
            record_experience(model(), "ghost", "gear", "x")


class Main(unittest.TestCase):
    def test_choose_main(self):
        self.assertEqual(choose_main(model()), "mira")                      # highest level
        self.assertEqual(choose_main(model(prefs={"main": "bram"})), "bram")
        self.assertEqual(choose_main(model(prefs={"main": "ghost"})), "mira")

    def test_main_wins_near_tie_but_not_clear_fit(self):
        any_amb = Ambition("explore", "Explore", min_level=10)
        tie = select_with_main(model(prefs={"main": "mira"}), any_amb)          # all fit equally; slug order alone would say bram
        self.assertEqual(tie.slug, "mira")
        online = select_with_main(model(prefs={"main": "mira"}, active="tessa"), any_amb)   # +15 for the online character beats the +5 bonus
        self.assertEqual(online.slug, "tessa")
        clear = select_with_main(model(prefs={"main": "bram"}), TAILOR_AMB)   # only tessa qualifies
        self.assertEqual(clear.slug, "tessa")


class AltReasons(unittest.TestCase):
    def test_role_shortage_without_existing_healer_gives_reason_with_evidence(self):
        rs = alt_reasons(model(), {"role_shortages": [{"role": "healer", "evidence": ["event:wipe:41"]}]})
        self.assertEqual([(r.kind, r.class_id) for r in rs], [("role_gap", 5)])
        p, why = propose_alt(model(), class_id=rs[0].class_id, reason=rs[0].reason, evidence=rs[0].evidence)
        self.assertEqual((why, p.executed), ("proposed", False))

    def test_existing_role_or_missing_evidence_gives_no_reason(self):
        healer = PlayerModel("p", "guild", False, {}, frozenset(), (CharacterView("h", 1, 5, 30),))
        self.assertEqual(alt_reasons(healer, {"role_shortages": [{"role": "healer", "evidence": ["e"]}]}), [])
        self.assertEqual(alt_reasons(model(), {"role_shortages": [{"role": "healer"}]}), [])

    def test_profession_gap_needs_orders_and_no_existing_skill(self):
        sig = {"profession_gaps": [{"skill": 333, "evidence": ["order:12"], "open_orders": 2}]}
        self.assertEqual(len(alt_reasons(model(), sig)), 1)
        have = {"profession_gaps": [{"skill": LEATHER, "evidence": ["order:12"], "open_orders": 2}]}
        self.assertEqual(alt_reasons(model(), have), [])
        self.assertEqual(alt_reasons(model(), {"profession_gaps": [{"skill": 333, "evidence": ["o"], "open_orders": 0}]}), [])


class Source(unittest.TestCase):
    def test_module_has_no_executor_or_db_writes(self):
        src = (ROOT / "hearthcore" / "persona_lifecycle.py").read_text()
        for bad in ("sqlite3", "subprocess", "run_sql", "INSERT", "UPDATE ", "create_character", "requests"):
            self.assertNotIn(bad, src)


if __name__ == "__main__":
    unittest.main()
