"""Dungeon table (hearthcore/crucible/routes.py): agreement with the C++ route table, how a dump tells its map, and check-run /
summarize-run / wipe-forensics on Stockade (map 34) and Deadmines (map 36). The dumps are SYNTHETIC."""
import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
from hearthcore.crucible import routes as R  # noqa: E402
from hearthcore.crucible import runcheck as RC  # noqa: E402
from hearthcore.crucible import runsummary as RS  # noqa: E402
from hearthcore.crucible.__main__ import main  # noqa: E402
from test_crucible_dumpfile import write_dump  # noqa: E402
from test_crucible_runcheck import BOSSES as DM_BOSSES, build  # noqa: E402

HEADER = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionCoopLifecycleLogic.h"
STOCKADE = (1696, 1663, 1666, 1716)


def parse_cpp_routes_by_slug(text: str) -> dict[tuple[int, str], dict]:
    """Parse every ``static DungeonRouteSpec const kX`` in ``LookupDungeonRoute`` -> {(map, slug): {final, entries, names}}."""
    body = text[text.index("LookupDungeonRoute(std::uint32_t mapId"):]
    body = body[:body.index("return nullptr;")]
    out = {}
    for m in re.finditer(r"static DungeonRouteSpec const k\w+ = \{\s*(\d+),\s*(\d+),[^\n]*\n\s*\"([\w]+)\",\s*\{(.*?)\n\s*\},\s*\};", body, re.S):
        rows = re.findall(r"\{\s*-?[\d.]+f,\s*-?[\d.]+f,\s*-?[\d.]+f,\s*(\d+),\s*\"([^\"]*)\"\s*\}", m.group(4))
        out[(int(m.group(1)), m.group(3))] = {
            "final": int(m.group(2)),
            "entries": {int(e) for e, _ in rows if int(e) != 0},
            "names": {int(e): n for e, n in rows if int(e) != 0},
        }
    return out


def parse_cpp_routes(text: str) -> dict[int, dict]:
    """Single-wing map summary (keeps first spec per map for backward-compatible map-id checks)."""
    out: dict[int, dict] = {}
    for (m, _slug), spec in parse_cpp_routes_by_slug(text).items():
        out.setdefault(m, spec)
    return out


class CppAgreement(unittest.TestCase):
    def test_parser_finds_all_maps(self):
        cpp = parse_cpp_routes(HEADER.read_text(encoding="utf-8"))
        self.assertEqual(set(cpp), {33, 34, 36, 47, 90, 129, 189})
        self.assertEqual(cpp[33]["final"], 4275)
        self.assertEqual(cpp[34]["entries"], set(STOCKADE))
        self.assertIn(645, cpp[36]["entries"])
        self.assertEqual(cpp[47]["final"], 4421)
        self.assertEqual(cpp[90]["final"], 7800)
        self.assertEqual(cpp[129]["final"], 7358)
        self.assertEqual(cpp[189]["entries"], {3983, 4543})
        self.assertEqual(cpp[189]["final"], 4543)

    def test_all_sm_wings_match_wing_routes(self):
        by_slug = parse_cpp_routes_by_slug(HEADER.read_text(encoding="utf-8"))
        cpp_wings = {k: v for k, v in by_slug.items() if k[0] == 189}
        self.assertEqual(set(cpp_wings), set(R.WING_ROUTES))
        for k, spec in cpp_wings.items():
            py = R.WING_ROUTES[k]
            with self.subTest(wing=k):
                self.assertEqual(py["final"], spec["final"])
                self.assertEqual(set(py["required"]) | set(py["optional"]), spec["entries"])
                for e, n in {**py["required"], **py["optional"]}.items():
                    self.assertEqual(n, spec["names"][e])

    def test_python_table_equals_cpp_table(self):
        cpp = parse_cpp_routes(HEADER.read_text(encoding="utf-8"))
        self.assertEqual(set(R.ROUTES), set(cpp), "a map is in one table only")
        for m, spec in cpp.items():
            with self.subTest(map=m):
                self.assertEqual(R.final_boss(m), spec["final"], "final boss differs from LookupDungeonRoute")
                self.assertEqual(set(R.all_entries(m)), spec["entries"], "required + optional boss entries differ from LookupDungeonRoute")
                self.assertIn(spec["final"], R.required_bosses(m), "the final boss must be required")
                self.assertFalse(set(R.required_bosses(m)) & set(R.ROUTES[m]["optional"]))
                for e, n in {**R.ROUTES[m]["required"], **R.ROUTES[m]["optional"]}.items():
                    self.assertEqual(n, spec["names"][e], f"name of {e}")

    def test_no_boss_entry_in_two_maps(self):
        maps = sorted(R.ROUTES)
        for i, m1 in enumerate(maps):
            for m2 in maps[i + 1:]:
                self.assertEqual(R.all_entries(m1) & R.all_entries(m2), frozenset())


class DeadminesEquivalence(unittest.TestCase):
    def test_required_set_is_the_old_list_and_stages_json(self):
        spec = json.loads((ROOT / "experiments" / "deadmines" / "stages.json").read_text(encoding="utf-8"))["route"]
        self.assertEqual(R.required_bosses(36), {int(b["entry"]): b["name"] for b in spec["bosses"]})
        self.assertEqual(set(R.required_bosses(36)), set(DM_BOSSES))
        self.assertEqual(R.final_boss(36), 639)
        self.assertEqual(R.ROUTES[36]["optional"], {645: "Cookie"})

    def test_cookie_is_not_required(self):
        self.assertNotIn(645, RS.boss_names(36))
        self.assertEqual(RS.boss_names(), RS.boss_names(36))


def with_map(rows, map_id):
    for r in rows:
        r["map_id"] = map_id
    return rows


class Base(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.n = 0

    def dump(self, bosses, map_id=None, **kw):
        """map_id None leaves the builder's 36 on every row; 0 = the dump has no map field."""
        self.n += 1
        rows, counters = build(self.n, bosses=bosses, **kw)
        if map_id is not None:
            with_map(rows, map_id)
        return write_dump(self.tmp / f"d{self.n}", rows, counters)

    def cli(self, cmd, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = main([cmd, *map(str, args)])
        return rc, out.getvalue(), err.getvalue()

    def crit5(self, r):
        return next(c for c in r["criteria"] if c["id"] == 5)


class Stockade(Base):
    def test_all_four_bosses_pass_criterion_5(self):
        r = RC.check_run(self.dump(STOCKADE, 34))
        self.assertEqual(self.crit5(r)["status"], "PASS")
        self.assertEqual(r["route"], "stockade")
        self.assertEqual((r["overall"], r["exit_code"]), ("PASS", 0))
        self.assertIn("killed 4 of 4", self.crit5(r)["evidence"])

    def test_missing_kam_fails(self):
        r = RC.check_run(self.dump((1696, 1663, 1716), 34))
        self.assertEqual(self.crit5(r)["status"], "FAIL")
        self.assertIn("Kam Deepfury (1666)", self.crit5(r)["evidence"])
        self.assertEqual(r["exit_code"], 1)

    def test_deadmines_boss_list_does_not_apply(self):
        r = RC.check_run(self.dump(STOCKADE, 34))
        self.assertNotIn("Edwin", json.dumps(r))

    def test_map_inferred_from_bosses_when_rows_have_no_map(self):
        r = RC.check_run(self.dump(STOCKADE, 0))
        self.assertEqual((r["route"], self.crit5(r)["status"]), ("stockade", "PASS"))
        r = RC.check_run(self.dump((1696, 1663), 0))  # two Stockade bosses are enough to tell the map
        self.assertEqual((r["route"], self.crit5(r)["status"]), ("stockade", "FAIL"))

    def test_map_from_row_map_id_without_bosses(self):
        r = RC.check_run(self.dump((), 34))  # no boss rows: the map_id column alone tells the dungeon
        self.assertEqual((r["route"], self.crit5(r)["status"]), ("stockade", "FAIL"))

    def test_map_option_when_the_dump_shows_nothing(self):
        d = self.dump((), 0)
        r = RC.check_run(d, map_id=34)
        self.assertEqual((r["route"], self.crit5(r)["status"]), ("stockade", "FAIL"))
        self.assertEqual(self.cli("check-run", d, "--map", 34)[0], 1)
        self.assertEqual(self.cli("check-run", d, "--route", "stockade")[0], 1)

    def test_nothing_tells_the_dungeon_exits_2(self):
        d = self.dump((), 0)
        rc, out, err = self.cli("check-run", d)
        self.assertEqual(rc, 2)
        self.assertIn("cannot tell the dungeon; give --map", err)
        with self.assertRaises(R.MapError):
            RC.check_run(d)

    def test_never_defaults_to_deadmines_for_stockade_bosses(self):
        d = self.dump(STOCKADE, 0)
        rc, out, err = self.cli("check-run", d, "--format", "json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["route"], "stockade")

    def test_conflicting_bosses_exit_2(self):
        d = self.dump((644, 643, 1696, 1663), 0)
        rc, out, err = self.cli("check-run", d)
        self.assertEqual(rc, 2)
        self.assertIn("more than one dungeon", err)
        self.assertEqual(out, "")
        d = self.dump(DM_BOSSES + STOCKADE)  # rows say 36, entries say both
        self.assertEqual(self.cli("check-run", d)[0], 2)

    def test_map_option_conflicting_with_the_dump_exits_2(self):
        rc, _, err = self.cli("check-run", self.dump(STOCKADE, 34), "--map", 36)
        self.assertEqual(rc, 2)
        self.assertIn("disagrees", err)
        self.assertEqual(self.cli("check-run", self.dump(DM_BOSSES, 0), "--route", "stockade")[0], 2)

    def test_conflict_inside_a_set_exits_2(self):
        rc, _, err = self.cli("check-run", "--set", self.dump(STOCKADE, 34), self.dump((644, 1696), 0))
        self.assertEqual(rc, 2)

    def test_lifecycle_final_boss_is_the_maps(self):
        d = self.dump((1696, 1663, 1716), 34)  # Kam row missing, final boss killed
        ok = "completed (boss_killed:e1716:b4:l3)"
        r = RC.check_run(d, lifecycle_state=ok)
        self.assertEqual((self.crit5(r)["status"], r["lifecycle_credited"]), ("PASS", True))
        r = RC.check_run(d, lifecycle_state="completed (boss_killed:e639:b4:l3)")
        self.assertEqual(self.crit5(r)["status"], "FAIL")
        self.assertIn("route's final boss is 1716", self.crit5(r)["note"])
        r = RC.check_run(self.dump((1696, 1663, 1666), 34), lifecycle_state=ok)  # final boss row missing: never credited
        self.assertIn("final boss (1716) has no boss_killed row", self.crit5(r)["note"])

    def test_summarize_run_names_and_final_state(self):
        s = RS.summarize_run(self.dump(STOCKADE, 34))
        self.assertEqual([b["name"] for b in s["bosses_killed"]["list"]],
                         ["Targorr the Dread", "Dextren Ward", "Kam Deepfury", "Bazil Thredd"])
        self.assertEqual(s["telemetry_state"], "completed")
        s = RS.summarize_run(self.dump((1696, 1663), 34))
        self.assertNotEqual(s["telemetry_state"], "completed")
        with self.assertRaises(RS.SummaryError):  # Edwin (Deadmines) in a map-34 dump: two dungeons
            RS.summarize_run(self.dump((639,), 34))

    def test_summarize_run_cli_and_conflict(self):
        d = self.dump(STOCKADE, 0)
        rc, out, err = self.cli("summarize-run", d, "--format", "json")
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(out)["runs"][0]["telemetry_state"], "completed") if "runs" in json.loads(out) else None
        self.assertEqual(self.cli("summarize-run", self.dump((644, 1696), 0))[0], 1)  # SummaryError path of this tool
        self.assertEqual(self.cli("summarize-run", d, "--map", 36)[0], 1)

    def test_wipe_forensics_accepts_map_and_conflict(self):
        d = self.dump(STOCKADE, 34)
        self.assertEqual(self.cli("wipe-forensics", d, "--map", 34)[0], 0)
        self.assertEqual(self.cli("wipe-forensics", self.dump((644, 1696), 0))[0], 2)  # two dungeons, even with no wipe
        self.assertEqual(self.cli("wipe-forensics", d, "--map", 36)[0], 2)


class DeadminesStillDeadmines(Base):
    def test_only_deadmines_bosses_and_no_map_field_is_deadmines(self):
        r = RC.check_run(self.dump(DM_BOSSES, 0))
        self.assertEqual((r["route"], r["overall"]), ("deadmines", "PASS"))

    def test_deadmines_with_map_field(self):
        r = RC.check_run(self.dump(DM_BOSSES))
        self.assertEqual((r["route"], r["overall"]), ("deadmines", "PASS"))

    def test_cookie_kill_is_neither_required_nor_harmful(self):
        r = RC.check_run(self.dump(DM_BOSSES + (645,)))
        self.assertEqual((self.crit5(r)["status"], r["overall"]), ("PASS", "PASS"))
        r = RC.check_run(self.dump(DM_BOSSES[:-1] + (645,)))
        self.assertEqual(self.crit5(r)["status"], "FAIL")  # Cookie never replaces a required boss

    def test_partial_deadmines_without_map_field_still_deadmines(self):
        r = RC.check_run(self.dump((644, 643), 0))
        self.assertEqual((r["route"], self.crit5(r)["status"]), ("deadmines", "FAIL"))

    def test_explicit_route_deadmines_still_works(self):
        r = RC.check_run(self.dump(DM_BOSSES), route="deadmines")
        self.assertEqual(r["overall"], "PASS")
        with self.assertRaises(ValueError):
            RC.check_run(self.dump(DM_BOSSES), route="nope")


if __name__ == "__main__":
    unittest.main()


class CheckSummaryWithoutMap(Base):
    """``RC.check_summary(s)`` (as compare-sets calls it) needs no map argument."""

    def summ(self, d):
        return RS.summarize_run(d)

    def test_deadmines_summary_same_as_with_map(self):
        s = self.summ(self.dump(DM_BOSSES, 0))
        self.assertEqual(RC.check_summary(s), RC.check_summary(s, map_id=36))
        self.assertEqual(RC.check_summary(s)["overall"], "PASS")
        s = self.summ(self.dump(DM_BOSSES[:-1], 0))
        self.assertEqual(self.crit5(RC.check_summary(s))["status"], "FAIL")

    def test_stockade_summary_inferred(self):
        r = RC.check_summary(self.summ(self.dump(STOCKADE, 0)))
        self.assertEqual((r["route"], self.crit5(r)["status"]), ("stockade", "PASS"))

    def test_no_evidence_is_unknown_without_exception(self):
        r = RC.check_summary(self.summ(self.dump((), 0)))
        self.assertEqual(self.crit5(r)["status"], "UNKNOWN")
        self.assertIn("cannot tell the dungeon; give --map", self.crit5(r)["evidence"])
        self.assertEqual(r["route"], "unknown")
        self.assertNotEqual(r["overall"], "PASS")

    def test_conflicting_bosses_unknown_without_exception(self):
        s = self.summ(self.dump((644, 643), 0))
        s["bosses_killed"]["list"].append({"entry": 1696, "name": "x", "t": ""})
        r = RC.check_summary(s)
        self.assertEqual(self.crit5(r)["status"], "UNKNOWN")
        self.assertIn("more than one dungeon", self.crit5(r)["evidence"])


class ParticipantsNarrowMapEvidence(Base):
    def rows_with_foreign_map(self):
        rows, counters = build(self.n, bosses=DM_BOSSES)
        base = len(rows)
        for i in range(5):  # non-participant actors seen on map 34 (another group's rows)
            rows.insert(-1, {**rows[1], "seq": 0, "guid": 900 + i, "event_type": "combat_engaged", "map_id": 34, "val_a": 5, "val_b": 0, "detail": ""})
        for i, r in enumerate(rows, 1):
            r["seq"] = i
        for c in counters:
            if c["counter_key"] in ("_emitted", "_seq_max"):
                c["value"] = len(rows)
        return rows, counters

    def test_without_filter_it_is_a_conflict_with_filter_deadmines(self):
        self.n += 1
        d = write_dump(self.tmp / "p", *self.rows_with_foreign_map())
        rc, out, err = self.cli("check-run", d)
        self.assertEqual(rc, 2)
        self.assertIn("more than one dungeon", err)
        rc, out, err = self.cli("check-run", d, "--participants", "101")
        self.assertEqual((rc, err), (0, ""))
        self.assertEqual(self.cli("summarize-run", d, "--participants", "101")[0], 0)
        self.assertEqual(self.cli("wipe-forensics", d, "--participants", "101")[0], 0)

    def test_boss_rows_count_whatever_the_actor(self):
        d = self.dump(STOCKADE, 34)
        r = RC.check_run(d, participants=[999])  # a list that names nobody: map still from the boss rows
        self.assertEqual(r["route"], "stockade")


class MultiWingScarletMonastery(Base):
    """Multi-wing map 189 (SM Graveyard/Library/Armory/Cathedral): check-run must judge each wing against its own bosses."""

    def test_sm_library_inferred_from_bosses_and_passes(self):
        r = RC.check_run(self.dump((3974, 6487), 189))
        self.assertEqual((r["route"], r["overall"], self.crit5(r)["status"]), ("sm_library", "PASS", "PASS"))
        self.assertIn("killed 2 of 2", self.crit5(r)["evidence"])
        self.assertNotIn("Vishas", json.dumps(r))

    def test_sm_library_missing_loksey_fails_with_library_boss_name(self):
        r = RC.check_run(self.dump((6487,), 189))
        self.assertEqual((r["route"], self.crit5(r)["status"]), ("sm_library", "FAIL"))
        self.assertIn("Houndmaster Loksey (3974)", self.crit5(r)["evidence"])

    def test_sm_armory_inferred_and_passes(self):
        r = RC.check_run(self.dump((3975,), 189))
        self.assertEqual((r["route"], r["overall"], self.crit5(r)["status"]), ("sm_armory", "PASS", "PASS"))
        self.assertIn("killed 1 of 1", self.crit5(r)["evidence"])

    def test_sm_cathedral_inferred_and_passes(self):
        r = RC.check_run(self.dump((3976, 3977), 189))
        self.assertEqual((r["route"], r["overall"], self.crit5(r)["status"]), ("sm_cathedral", "PASS", "PASS"))
        self.assertIn("killed 2 of 2", self.crit5(r)["evidence"])

    def test_sm_graveyard_still_works(self):
        r = RC.check_run(self.dump((3983, 4543), 189))
        self.assertEqual((r["route"], r["overall"], self.crit5(r)["status"]), ("sm_graveyard", "PASS", "PASS"))

    def test_sm_map_189_without_bosses_requires_explicit_route(self):
        d = self.dump((), 189)
        with self.assertRaises(R.MapError):
            RC.check_run(d)
        rc, _, err = self.cli("check-run", d)
        self.assertEqual(rc, 2)
        self.assertIn("multiple wings", err)
        # With explicit --route sm_library, it runs against Library bosses and FAILs (0 of 2)
        r = RC.check_run(d, route="sm_library")
        self.assertEqual((r["route"], self.crit5(r)["status"]), ("sm_library", "FAIL"))
        self.assertIn("Arcanist Doan (6487)", self.crit5(r)["evidence"])
        self.assertEqual(self.cli("check-run", d, "--route", "sm_library")[0], 1)

    def test_sm_conflicting_wings_or_wrong_explicit_route_exits_2(self):
        # Two different SM wings in one dump -> MapError / exit 2
        d = self.dump((3983, 6487), 189)
        with self.assertRaises(R.MapError):
            RC.check_run(d)
        self.assertEqual(self.cli("check-run", d)[0], 2)
        # Explicit --route sm_graveyard on an Armory dump -> MapError / exit 2
        d_arm = self.dump((3975,), 189)
        with self.assertRaises(R.MapError):
            RC.check_run(d_arm, route="sm_graveyard")
        self.assertEqual(self.cli("check-run", d_arm, "--route", "sm_graveyard")[0], 2)

    def test_check_summary_infers_sm_wing_without_map_arg(self):
        s = RS.summarize_run(self.dump((3974, 6487), 0))
        self.assertEqual(s["telemetry_state"], "completed")
        self.assertEqual([b["name"] for b in s["bosses_killed"]["list"]], ["Houndmaster Loksey", "Arcanist Doan"])
        r = RC.check_summary(s)
        self.assertEqual((r["route"], r["overall"], self.crit5(r)["status"]), ("sm_library", "PASS", "PASS"))
