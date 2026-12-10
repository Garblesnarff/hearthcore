"""Versioned data contract and the adapters to hearthcore.experience / hearthcore.atlas (Lane C)."""
import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "experiments" / "crucible_integrity"))
import make_fixtures as mf  # noqa: E402
from hearthcore.atlas import quality as atlas_quality  # noqa: E402
from hearthcore.crucible import adapters, contract  # noqa: E402
from hearthcore.experience import extract  # noqa: E402

FIX = ROOT / "tests" / "fixtures" / "crucible_integrity"
LEGACY_KEYS = [f.name for f in contract.ROW_FIELDS if f.required]
BOSS_X = {"x": -100.5 + 644 % 7}


def clean():
    return mf.parse((FIX / "clean.tsv").read_text(encoding="utf-8"))


def legacy(rows):
    """What native migration 004 exports TODAY: only the original columns, no x/y/z, no party, no boot id."""
    return [{k: r[k] for k in LEGACY_KEYS} for r in rows]


class Validator(unittest.TestCase):
    def test_current_native_rows_without_any_new_column_still_validate(self):
        fx = clean()
        self.assertEqual(contract.validate_capture(legacy(fx["rows"]), fx["counters"], provenance="live"), [])

    def test_new_optional_columns_validate_and_none_means_absent_not_zero(self):
        fx = clean()
        self.assertEqual(contract.validate_capture(fx["rows"], fx["counters"]), [])
        doc = contract.export_capture(legacy(fx["rows"]), fx["counters"], provenance="live")
        r = doc["rows"][0]
        self.assertTrue(all(r[k] is None for k in contract.OPTIONAL_ROW_FIELDS))
        self.assertTrue(all(r[k] == 0 or r[k] == "" or isinstance(r[k], (int, str)) for k in contract.REQUIRED_ROW_FIELDS))

    def test_typed_problems_for_each_kind_of_violation(self):
        fx = clean()
        cases = {
            "missing_field": lambda r: r.pop("ts_ms"),
            "bad_value": lambda r: r.__setitem__("seq", "3"),
            "unknown_event_type": lambda r: r.__setitem__("event_type", "boss_exploded"),
            "partial_position": lambda r: r.__setitem__("x", 1.0),
        }
        for code, mutate in cases.items():
            with self.subTest(code):
                rows = copy.deepcopy(fx["rows"])
                if code == "partial_position":
                    mutate(rows[1])
                else:
                    mutate(rows[1])
                probs = contract.validate_capture(rows, fx["counters"])
                self.assertIn(code, {p.code for p in probs})
                self.assertTrue(all(isinstance(p, contract.Problem) for p in probs))

    def test_value_rules(self):
        base = legacy(clean()["rows"])[1]
        for label, patch in {"bool as int": {"guid": True}, "negative guid": {"guid": -1}, "nan position": {"x": float("nan"), "y": 1.0, "z": 1.0},
                             "detail too long": {"detail": "x" * 97}, "position out of range": {"x": 2e7, "y": 1.0, "z": 1.0}, "half a position": {"x": 1.0},
                             "bad tank_pull detail": {"event_type": "tank_pull", "detail": "sideways"},
                             "bad scenario": {"scenario_id": "Dead Mines"}}.items():
            with self.subTest(label):
                self.assertTrue(contract.validate_row({**base, **patch}), label)

    def test_zero_position_is_a_place_but_none_is_absence(self):
        base = legacy(clean()["rows"])[1]
        self.assertEqual(contract.validate_row({**base, "x": 0.0, "y": 0.0, "z": 0.0}), [])
        self.assertEqual(contract.validate_row({**base, "x": None, "y": None, "z": None}), [])

    def test_empty_capture_is_inconclusive_not_valid_and_not_a_crash(self):
        probs = contract.validate_capture([], [])
        self.assertEqual([(p.code, p.severity) for p in probs], [("no_rows", "inconclusive")])

    def test_contract_version_and_provenance_are_enforced(self):
        self.assertIn("unsupported_contract_version", {p.code for p in contract.validate_capture(legacy(clean()["rows"]), [], contract_version=contract.CONTRACT_VERSION + 1)})
        with self.assertRaises(contract.ContractError):
            contract.export_capture(legacy(clean()["rows"]), [], provenance="maybe")
        with self.assertRaises(TypeError):
            contract.export_capture(legacy(clean()["rows"]), [])  # provenance is mandatory, never inferred

    def test_export_refuses_an_invalid_capture_and_round_trips_a_valid_one(self):
        fx = clean()
        bad = copy.deepcopy(fx["rows"])
        bad[3]["guid"] = "x"
        with self.assertRaises(contract.ContractError) as cm:
            contract.export_capture(bad, fx["counters"], provenance="live")
        self.assertTrue(cm.exception.problems)
        doc = contract.export_capture(fx["rows"], fx["counters"], provenance="synthetic", meta={"build": "x"})
        rows, counters, probs = contract.read_export(doc)
        self.assertEqual(probs, [])
        self.assertEqual(len(rows), len(fx["rows"]))
        self.assertEqual((doc["contract"], doc["contract_version"]), (contract.CONTRACT_ID, contract.CONTRACT_VERSION))
        tampered = dict(doc, contract="crucible-telemetry-contract/9")
        self.assertIn("unsupported_contract_version", {p.code for p in contract.read_export(tampered)[2]})

    def test_event_vocabulary_is_native_plus_declared_reserved_only(self):
        from hearthcore.crucible.telemetry import EVENT_TYPES
        self.assertEqual(contract.ALL_EVENT_TYPES, tuple(EVENT_TYPES) + contract.RESERVED_EVENT_TYPES)
        self.assertFalse(set(EVENT_TYPES) & set(contract.RESERVED_EVENT_TYPES))

    def test_data_contract_doc_lists_every_field_and_the_version(self):
        text = (ROOT / "docs" / "crucible" / "DATA_CONTRACT.md").read_text(encoding="utf-8")
        self.assertIn(contract.CONTRACT_ID, text)
        for f in contract.ROW_FIELDS:
            self.assertIn(f"`{f.name}`", text, f.name)
        for e in contract.RESERVED_EVENT_TYPES:
            self.assertIn(f"`{e}`", text, e)
            self.assertIn("NOT AVAILABLE", text)
        for c in contract.INTEGRITY_COUNTERS + (contract.REWARD_COUNTER,):
            self.assertIn(f"`{c}`", text, c)


class ExperienceAdapter(unittest.TestCase):
    """Feeds a contract-valid synthetic capture to the EXISTING hearthcore.experience.extract entry points."""

    def setUp(self):
        fx = clean()
        self.doc = contract.export_capture(fx["rows"], fx["counters"], provenance="synthetic")

    def test_positions_and_log_lines_are_parsed_by_the_existing_extractor(self):
        out = adapters.to_experience(self.doc, tank_guid=101, tank_name="Tankbot", instance_id=55)
        pos = extract.parse_positions(out["position_lines"], 101, 36)
        self.assertEqual(len(pos), 7)                       # six boss_killed rows plus the tank_pull row: all carry x, y, z
        self.assertEqual(pos[1][1:][0], -100.5 + 644 % 7)   # the first boss kill follows the pull
        trace = extract.parse_log(out["log_lines"], "Tankbot")
        self.assertEqual(len(trace["samples"]), 7)
        self.assertEqual(trace["unparsed_related_lines"], 0)
        kills = [e for e in trace["events"] if e["type"] == "boss_kill"]
        self.assertEqual({e["entry"] for e in kills}, {644, 643, 1763, 646, 647, 639})
        self.assertTrue(all(e["final"] for e in kills))       # MISMATCH, documented: the log line has no 'non-final' form
        self.assertEqual(trace["attribution"], "time_window")  # MISMATCH: the extractor cannot use instance ids
        self.assertIn("synthetic", out["note"])

    def test_instance_scoping_happens_before_rendering(self):
        fx = clean()
        rows = copy.deepcopy(fx["rows"])
        foreign = next(r for r in rows if r["event_type"] == "boss_killed")
        foreign["instance_id"] = 98
        doc = contract.export_capture(rows, fx["counters"], provenance="synthetic")
        scoped = adapters.to_experience(doc, tank_guid=101, tank_name="Tankbot", instance_id=55)
        unscoped = adapters.to_experience(doc, tank_guid=101, tank_name="Tankbot")
        self.assertEqual(len(unscoped["position_lines"]) - len(scoped["position_lines"]), 1)

    def test_rows_without_position_are_reported_not_invented(self):
        fx = clean()
        doc = contract.export_capture(legacy(fx["rows"]), fx["counters"], provenance="live")
        out = adapters.to_experience(doc, tank_guid=101, tank_name="Tankbot", instance_id=55)
        self.assertEqual(out["position_lines"], [])
        self.assertEqual(extract.parse_positions(out["position_lines"], 101, 36), [])
        self.assertEqual(out["skipped"]["rows_without_position"], 6)

    def test_invalid_export_is_refused(self):
        doc = dict(self.doc, contract="other/1")
        with self.assertRaises(adapters.AdapterError):
            adapters.to_experience(doc, tank_guid=101, tank_name="Tankbot")


class AtlasAdapter(unittest.TestCase):
    def test_events_tsv_passes_atlas_strict_parser(self):
        fx = clean()
        doc = contract.export_capture(fx["rows"], fx["counters"], provenance="synthetic")
        out = adapters.to_atlas_events(doc)
        counts = atlas_quality.parse_events_tsv(out["tsv"].splitlines(), strict=True)
        self.assertEqual(counts["boss_kill"], 6)
        self.assertEqual(counts["death"], 0)       # supported by the mask and observed zero times: a real zero
        self.assertEqual(counts["wipe"], 0)
        self.assertEqual(set(out["no_contract_source"]), {"level_up", "skill_up"})
        self.assertIn("level_up", out["atlas_reads_absent_as_zero"])

    def test_unsupported_events_are_omitted_not_written_as_zero(self):
        from hearthcore.crucible.telemetry import EVENT_TYPES
        fx = clean()
        rows = copy.deepcopy(fx["rows"])
        rows[0]["val_b"] &= ~(1 << EVENT_TYPES.index("bot_death"))
        out = adapters.to_atlas_events(contract.export_capture(rows, fx["counters"], provenance="synthetic"))
        self.assertNotIn("death\t", out["tsv"])
        self.assertIn("death", out["unsupported_by_build"])
        counts = atlas_quality.parse_events_tsv(out["tsv"].splitlines(), strict=True)
        q = atlas_quality.quality_metrics(counts, 0, 5, 1800.0)
        # the documented mismatch: atlas turns the absent type into 0 deaths per bot hour
        self.assertEqual(q["deaths_per_bot_hour"], 0.0)
        self.assertIn("death", out["atlas_reads_absent_as_zero"])


if __name__ == "__main__":
    unittest.main()
