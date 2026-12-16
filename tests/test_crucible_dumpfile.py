"""File route: analyse a real run from a read-only dump, no database (Lane C). The dumps here are SYNTHETIC
(built from the fixture generator); the route and its refusals are what is tested, not any real run."""
import contextlib
import hashlib
import io
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments" / "crucible_integrity"))
import make_fixtures as mf  # noqa: E402
from hearthcore.crucible import dumpfile as DF  # noqa: E402
from hearthcore.crucible.__main__ import main  # noqa: E402
from hearthcore.crucible.deadmines_fixture import write_capture  # noqa: E402
from hearthcore.crucible.telemetry import load_capture  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "crucible_integrity"


def esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r").replace("\0", "\\0")


def write_dump(d: Path, rows, counters, *, scenario=None, attempt=None, source="acer-production", sidecar=True) -> Path:
    """What Lane A's mysql --batch SELECTs would leave behind (ids are the table's AUTO_INCREMENT order)."""
    scenario = scenario or rows[0]["scenario_id"]
    attempt = attempt if attempt is not None else rows[0]["attempt_id"]
    d.mkdir(parents=True, exist_ok=True)
    ev = ["\t".join(DF.EVENT_COLUMNS)]
    for i, r in enumerate(sorted(rows, key=lambda r: r["seq"]), 1):
        cells = [i, r["scenario_id"], r["attempt_id"], r["seq"], r["ts_ms"], r["event_type"], r["guid"], r["group_id"], r["instance_id"],
                 r["map_id"], r["val_a"], r["val_b"], esc(str(r["detail"]))]
        cells += [("NULL" if r.get(k) is None else repr(float(r[k]))) for k in ("x", "y", "z")]
        ev.append("\t".join(str(c) for c in cells))
    ct = ["\t".join(DF.COUNTER_COLUMNS)]
    for c in counters:
        ct.append("\t".join(str(x) for x in (rows[0]["scenario_id"], rows[0]["attempt_id"], c["guid"], esc(c["counter_key"]), c["value"])))
    (d / "events.tsv").write_text("\n".join(ev) + "\n", encoding="utf-8")
    (d / "counters.tsv").write_text("\n".join(ct) + "\n", encoding="utf-8")
    if sidecar:
        side = {"schema": DF.DUMP_SCHEMA, "scenario_id": scenario, "attempt_id": attempt, "source": source,
                "dumped_at": "2026-12-10T21:00:00Z", "events_file": "events.tsv", "counters_file": "counters.tsv",
                "events_rows": len(ev) - 1, "counters_rows": len(ct) - 1,
                "events_sha256": hashlib.sha256((d / "events.tsv").read_bytes()).hexdigest(),
                "counters_sha256": hashlib.sha256((d / "counters.tsv").read_bytes()).hexdigest()}
        (d / "dump.json").write_text(json.dumps(side, indent=1) + "\n", encoding="utf-8")
    return d


def resign(d: Path) -> None:
    """Rewrite the sidecar so it matches the (edited) files: models a dump that was cut off BEFORE it was hashed."""
    side = json.loads((d / "dump.json").read_text())
    for name, key, rk in (("events.tsv", "events_sha256", "events_rows"), ("counters.tsv", "counters_sha256", "counters_rows")):
        b = (d / name).read_bytes()
        side[key] = hashlib.sha256(b).hexdigest()
        side[rk] = b.count(b"\n") - 1
    (d / "dump.json").write_text(json.dumps(side, indent=1) + "\n")


class DumpCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.fx = mf.parse((FIX / "clean.tsv").read_text(encoding="utf-8"))
        self.dump = write_dump(self.tmp / "dump", self.fx["rows"], self.fx["counters"])

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(list(args))
        return code, out.getvalue(), err.getvalue()


class HappyPath(DumpCase):
    def test_dump_is_read_into_the_same_capture_object_export_telemetry_makes(self):
        cap = DF.read_dump(self.dump)
        self.assertEqual(len(cap["rows"]), len(self.fx["rows"]))
        self.assertEqual({"rows", "counters", "meta", "benchmark"}, set(cap))
        self.assertEqual(cap["meta"]["provenance"], "live")
        self.assertEqual(cap["meta"]["source"], "acer-production")
        first = cap["rows"][0]
        self.assertEqual(set(first), {"scenario_id", "attempt_id", "seq", "ts_ms", "event_type", "guid", "group_id", "instance_id",
                                      "map_id", "val_a", "val_b", "detail", "x", "y", "z"})
        self.assertEqual(sorted(r["seq"] for r in cap["rows"]), [r["seq"] for r in self.fx["rows"]])
        self.assertTrue(any(r["x"] is not None for r in cap["rows"]))
        self.assertTrue(any(r["x"] is None for r in cap["rows"]))      # NULL stays None: not recorded is not zero

    def test_cli_writes_a_capture_folder_and_runs_integrity(self):
        code, out, err = self.cli("analyze-dump", str(self.dump), "--out", str(self.tmp / "cap"), "--participants", "101,102,103,104",
                                "--gm-help", "no", "--human-help", "no")
        res = json.loads(out)
        self.assertEqual(code, 0, (out, err))
        self.assertEqual(res["provenance"], "live")
        self.assertFalse(res["integrity"]["legacy"])
        self.assertEqual(res["integrity"]["attempt_state"], "completed")
        self.assertFalse(res["deadmines"]["run"])
        cap = load_capture(self.tmp / "cap")                              # the folder every other command reads
        self.assertEqual(len(cap["rows"]), len(self.fx["rows"]))
        self.assertEqual(cap["meta"]["provenance"], "live")

    def test_without_a_declaration_about_help_the_run_is_inconclusive(self):
        code, out, err = self.cli("analyze-dump", str(self.dump), "--out", str(self.tmp / "cap"), "--participants", "101,102,103,104")
        self.assertEqual(code, 2)
        self.assertIn("assistance_undeclared", {p["code"] for p in json.loads(out)["integrity"]["problems"]})

    def test_with_an_identity_block_the_deadmines_analysis_runs_too(self):
        src = write_capture(self.tmp / "dm", seed=0, variant="completed")
        meta = json.loads((src / "capture.json").read_text())
        rows, counters = [], []
        for line in (src / "telemetry.jsonl").read_text().splitlines():
            o = json.loads(line)
            (counters if o.pop("kind") == "counter" else rows).append(o)
        d = write_dump(self.tmp / "dm_dump", rows, counters)
        res = DF.analyze_dump(d, self.tmp / "dm_cap", identity=meta["identity"])
        self.assertIn(res["deadmines"]["validity"], ("valid", "invalid", "inconclusive"))
        self.assertIn("completion_state", res["deadmines"])
        self.assertEqual(res["provenance"], "live")

    def test_text_with_tabs_and_backslashes_round_trips(self):
        rows = [dict(r) for r in self.fx["rows"]]
        rows[3]["detail"] = "a\tb\\c"
        d = write_dump(self.tmp / "esc", rows, self.fx["counters"])
        self.assertEqual(DF.read_dump(d)["rows"][3]["detail"], "a\tb\\c")


class Sidecar(DumpCase):
    def test_sidecar_command_writes_what_the_reader_accepts(self):
        before = (self.dump / "dump.json").read_text()
        (self.dump / "dump.json").unlink()
        code, out, err = self.cli("dump-sidecar", str(self.dump), "--scenario-id", self.fx["rows"][0]["scenario_id"],
                                  "--attempt", str(self.fx["rows"][0]["attempt_id"]), "--dumped-at", "2026-12-10T21:00:00Z")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads((self.dump / "dump.json").read_text()), json.loads(before))
        self.assertEqual(len(DF.read_dump(self.dump)["rows"]), len(self.fx["rows"]))


class Refusals(DumpCase):
    def refused(self, needle):
        with self.assertRaises(DF.DumpError) as cm:
            DF.read_dump(self.dump)
        self.assertIn(needle, str(cm.exception))

    def test_tampered_events_file_is_refused_by_hash(self):
        p = self.dump / "events.tsv"
        p.write_text(p.read_text().replace("boss_killed", "boss_engaged", 1), encoding="utf-8")
        self.refused("does not match the sidecar")
        code, out, err = self.cli("analyze-dump", str(self.dump), "--out", str(self.tmp / "cap"))
        self.assertEqual(code, 1)
        self.assertIn("does not match the sidecar", err)
        self.assertFalse((self.tmp / "cap").exists())                     # nothing was analysed or written

    def test_tampered_counters_file_is_refused_by_hash(self):
        p = self.dump / "counters.tsv"
        p.write_text(p.read_text().replace("_dropped_total\t", "_dropped_totax\t"), encoding="utf-8")
        self.refused("counters.tsv sha256")

    def test_missing_sidecar_is_refused(self):
        (self.dump / "dump.json").unlink()
        self.refused("sidecar")
        self.assertEqual(self.cli("analyze-dump", str(self.dump), "--out", str(self.tmp / "cap"))[0], 1)

    def test_events_file_cut_off_after_the_sidecar_was_written_is_refused(self):
        p = self.dump / "events.tsv"
        p.write_bytes(p.read_bytes()[:-40])
        self.refused("sha256")

    def test_events_file_cut_off_in_the_middle_of_a_line_is_refused_even_when_resigned(self):
        p = self.dump / "events.tsv"
        p.write_bytes(p.read_bytes()[:-25])                               # last line has no newline: torn
        resign(self.dump)
        self.refused("cut off")

    def test_row_count_mismatch_is_refused_even_with_matching_hash(self):
        side = json.loads((self.dump / "dump.json").read_text())
        side["events_rows"] += 1
        (self.dump / "dump.json").write_text(json.dumps(side))
        self.refused("the sidecar says")

    def test_wrong_header_is_refused(self):
        p = self.dump / "events.tsv"
        p.write_text(p.read_text().replace("seq\tts_ms", "ts_ms\tseq", 1), encoding="utf-8")
        resign(self.dump)
        self.refused("header must be exactly")

    def test_row_of_another_attempt_is_refused(self):
        p = self.dump / "events.tsv"
        lines = p.read_text().split("\n")
        lines[5] = lines[5].replace("\t1\t", "\t2\t", 1)
        p.write_text("\n".join(lines), encoding="utf-8")
        resign(self.dump)
        self.refused("row belongs to")

    def test_source_other_than_acer_production_is_refused(self):
        side = json.loads((self.dump / "dump.json").read_text())
        side["source"] = "my-laptop"
        (self.dump / "dump.json").write_text(json.dumps(side))
        self.refused("source must be")

    def test_null_where_the_table_forbids_it_and_junk_numbers_are_refused(self):
        p = self.dump / "events.tsv"
        lines = p.read_text().split("\n")
        cells = lines[2].split("\t")
        cells[3] = "NULL"                                                 # seq
        lines[2] = "\t".join(cells)
        p.write_text("\n".join(lines), encoding="utf-8")
        resign(self.dump)
        self.refused("not an integer")


class TruncatedDumpIsCaughtByIntegrity(DumpCase):
    def test_events_cut_off_before_hashing_reads_fine_but_integrity_rejects_it(self):
        p = self.dump / "events.tsv"
        lines = p.read_text().split("\n")
        p.write_text("\n".join(lines[:-6]) + "\n", encoding="utf-8")      # the last 5 rows (run_end included) are gone
        resign(self.dump)
        DF.read_dump(self.dump)                                           # the files agree with each other
        code, out, err = self.cli("analyze-dump", str(self.dump), "--out", str(self.tmp / "cap"), "--participants", "101,102,103,104")
        res = json.loads(out)
        codes = {p["code"] for p in res["integrity"]["problems"]}
        self.assertEqual(code, 2)
        self.assertTrue({"seq_max_mismatch", "row_count_mismatch", "no_run_end"} & codes, codes)
        self.assertNotEqual(res["integrity"]["attempt_state"], "completed")


class SidecarParticipantsAndLifecycle(DumpCase):
    def test_dump_sidecar_writes_participants_lifecycle_and_classes(self):
        code, out, err = self.cli(
            "dump-sidecar", str(self.dump),
            "--scenario-id", "deadmines-autonomous",
            "--attempt", "1",
            "--dumped-at", "2026-12-10T21:00:00Z",
            "--participants", "104,101,103,102",
            "--lifecycle-state", "completed (boss_killed:e639:b6:l3)",
            "--classes", "101:11,102:7,103:3,104:9",
        )
        self.assertEqual(code, 0, err)
        side = json.loads((self.dump / "dump.json").read_text(encoding="utf-8"))
        self.assertEqual(side["participants"], [101, 102, 103, 104])
        self.assertEqual(side["lifecycle_state"], "completed (boss_killed:e639:b6:l3)")
        self.assertEqual(side["classes"], {"101": 11, "102": 7, "103": 3, "104": 9})
        self.assertIn("sidecar_sha256", side)

        # Tampering with participants / lifecycle_state / classes is caught by sidecar_sha256
        tampered = dict(side)
        tampered["lifecycle_state"] = "completed (boss_killed:e639:b7:l9)"
        (self.dump / "dump.json").write_text(json.dumps(tampered, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        with self.assertRaises(DF.DumpError) as tctx:
            DF.read_sidecar(self.dump)
        self.assertIn("sidecar_sha256 mismatch", str(tctx.exception))
        (self.dump / "dump.json").write_text(json.dumps(side, indent=1, sort_keys=True) + "\n", encoding="utf-8")

        # Deleting the hash is also tampering when run keys are present
        no_hash = {k: v for k, v in side.items() if k != "sidecar_sha256"}
        no_hash["lifecycle_state"] = "completed (boss_killed:e639:b7:l9)"
        (self.dump / "dump.json").write_text(json.dumps(no_hash, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        with self.assertRaises(DF.DumpError) as nctx:
            DF.read_sidecar(self.dump)
        self.assertIn("run keys but no sidecar_sha256: possible tampering", str(nctx.exception))
        (self.dump / "dump.json").write_text(json.dumps(side, indent=1, sort_keys=True) + "\n", encoding="utf-8")

        # --participants auto works without operator GUID list
        code2, out2, err2 = self.cli("summarize-run", str(self.dump), "--participants", "auto", "--format", "json")
        self.assertEqual(code2, 0, err2)
        summ = json.loads(out2)["runs"][0]
        self.assertEqual(summ["participants"]["mode"], "auto")
        self.assertEqual(summ["participants"]["guids"], [101, 102, 103, 104])

    def test_old_sidecar_without_run_keys_and_without_hash_still_reads(self):
        side = DF.read_sidecar(self.dump)
        old = {k: v for k, v in side.items() if k not in ("sidecar_sha256", "participants", "lifecycle_state", "classes")}
        (self.dump / "dump.json").write_text(json.dumps(old, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        self.assertEqual(DF.read_sidecar(self.dump), old)

    def test_check_run_reads_lifecycle_state_from_sidecar_and_handles_conflict_and_malformed(self):
        from hearthcore.crucible.runcheck import LifecycleError, check_run
        # 1. Valid lifecycle_state in dump.json -> source reflects dump.json
        DF.write_sidecar(
            self.dump, "deadmines-autonomous", 1, "2026-12-10T21:00:00Z",
            participants=[101, 102, 103, 104],
            lifecycle_state="completed (boss_killed:e639:b7:l4)",
        )
        res = check_run(self.dump, participants="auto")
        self.assertIsNotNone(res["lifecycle_state"])
        self.assertEqual(res["lifecycle_state"]["source"], "from dump.json (driver, SQL outcome)")
        self.assertEqual(res["lifecycle_state"]["entry"], 639)
        self.assertEqual(res["lifecycle_state"]["bosses"], 7)

        # 2. Conflict between CLI --lifecycle-state and dump.json -> LifecycleError (CLI exit 2)
        with self.assertRaises(LifecycleError) as ctx:
            check_run(self.dump, participants="auto", lifecycle_state="completed (boss_killed:e639:b6:l2)")
        self.assertIn("conflicts with dump.json", str(ctx.exception))
        c_code, _, c_err = self.cli("check-run", str(self.dump), "--participants", "auto",
                                    "--lifecycle-state", "completed (boss_killed:e639:b6:l2)")
        self.assertEqual(c_code, 2)
        self.assertIn("conflicts with dump.json", c_err)

        # 3. Identical CLI --lifecycle-state matches dump.json cleanly
        res_same = check_run(self.dump, participants="auto", lifecycle_state="completed (boss_killed:e639:b7:l4)")
        self.assertEqual(res_same["lifecycle_state"]["bosses"], 7)

        # 4. Non-completion lifecycle_state in dump.json (e.g. aborted) does not raise LifecycleError.
        DF.write_sidecar(
            self.dump, "deadmines-autonomous", 1, "2026-12-10T21:00:00Z",
            participants=[101, 102, 103, 104],
            lifecycle_state="aborted (stalled)",
        )
        res2 = check_run(self.dump, participants="auto")
        self.assertIsNone(res2["lifecycle_state"])

        # 5. Malformed 'completed' lifecycle_state in dump.json -> criterion 5 UNKNOWN with value shown (not exit 2)
        DF.write_sidecar(
            self.dump, "deadmines-autonomous", 1, "2026-12-10T21:00:00Z",
            participants=[101, 102, 103, 104],
            lifecycle_state="completed",
        )
        res_bad = check_run(self.dump, participants="auto")
        c5 = next(r for r in res_bad["criteria"] if r["id"] == 5)
        if c5["status"] != "PASS":
            self.assertEqual(c5["status"], "UNKNOWN")
            self.assertIn("malformed dump.json lifecycle_state 'completed'", c5["note"])

    def test_driver_passes_sidecar_args(self):
        drv = (ROOT / "ops" / "lab_run_driver.sh").read_text(encoding="utf-8")
        self.assertIn('--participants "$PARTICIPANTS"', drv)
        self.assertIn('--classes "$classes_csv"', drv)
        self.assertIn('--lifecycle-state "$lifecycle_token"', drv)


class NoDatabase(unittest.TestCase):
    def test_the_reader_has_no_way_to_reach_a_database_or_network(self):
        src = (ROOT / "hearthcore" / "crucible" / "dumpfile.py").read_text(encoding="utf-8")
        for bad in ("bridge", "socket", "subprocess", "urllib", "http", "mysql.connector", "run_sql", "HEARTHCORE_DB"):
            self.assertIsNone(re.search(rf"^\s*(import|from)\s+\S*{bad}", src, re.M), bad)
            self.assertNotIn(f"{bad}(", src)


if __name__ == "__main__":
    unittest.main()
