"""Producer-integrity checks the exporter must not trust blindly (adversarial audit of the native telemetry lifecycle).

Rows are SYNTHETIC. They prove validate_stream notices the failure modes the native code can produce.
"""
import unittest

from hearthcore.crucible.telemetry import EVENT_TYPES, IMPLEMENTED_EVENTS, TELEMETRY_SCHEMA_VERSION, validate_stream

MASK = sum(1 << i for i, n in enumerate(EVENT_TYPES) if n in IMPLEMENTED_EVENTS)


def row(seq, etype, guid=0, a=0, b=0):
    return {"scenario_id": "scn-test", "attempt_id": 1, "seq": seq, "ts_ms": 1000 + seq, "event_type": etype, "guid": guid,
            "group_id": 0, "instance_id": 0, "map_id": 0, "val_a": a, "val_b": b, "detail": ""}


def stream(extra=()):
    rows = [row(1, "run_start", 0, TELEMETRY_SCHEMA_VERSION, MASK), row(2, "bot_login", 5), row(3, "run_end")]
    return rows, {(0, "_emitted"): 3, (0, "_handed_to_db"): 3, (0, "_seq_max"): 3, **dict(extra)}


class IntegrityTests(unittest.TestCase):
    def test_clean_stream_is_ok(self):
        rows, c = stream()
        self.assertTrue(validate_stream(rows, c).ok)

    def test_rows_before_run_start_are_a_problem(self):
        rows = [row(1, "bot_login", 5), row(2, "run_start", 0, TELEMETRY_SCHEMA_VERSION, MASK), row(3, "run_end")]
        rep = validate_stream(rows, {(0, "_emitted"): 3})
        self.assertTrue(any("precede run_start" in p for p in rep.problems), rep.problems)

    def test_rows_after_run_end_are_a_problem(self):
        rows, c = stream()
        rows.append(row(4, "bot_death", 5))
        c[(0, "_emitted")] = 4
        rep = validate_stream(rows, c)
        self.assertTrue(any("follow run_end" in p for p in rep.problems), rep.problems)

    def test_accumulator_drops_make_totals_incomplete(self):
        rows, c = stream({(0, "_accum_dropped"): 7})
        self.assertTrue(any("accumulator" in p for p in validate_stream(rows, c).problems))

    def test_rate_limited_and_deduped_are_visible_warnings_not_silence(self):
        rows, c = stream({(0, "_rate_limited"): 4, (0, "_deduped"): 9})
        rep = validate_stream(rows, c)
        self.assertEqual(len(rep.warnings), 2)
        self.assertTrue(all("lower bounds" in w for w in rep.warnings))

    def test_unflushed_rows_are_a_problem(self):
        rows, c = stream({(0, "_handed_to_db"): 2})
        self.assertTrue(any("handed to the database" in p for p in validate_stream(rows, c).problems))

    def test_legacy_flushed_rows_counter_is_still_read(self):
        rows, c = stream()
        del c[(0, "_handed_to_db")]
        c[(0, "_flushed_rows")] = 2
        self.assertTrue(any("handed to the database" in p for p in validate_stream(rows, c).problems))

    def test_seq_max_beyond_stored_rows_is_a_problem(self):
        rows, c = stream({(0, "_seq_max"): 5})
        self.assertTrue(any("last seq" in p for p in validate_stream(rows, c).problems))


if __name__ == "__main__":
    unittest.main()
