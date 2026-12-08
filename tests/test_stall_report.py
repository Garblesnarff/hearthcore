"""Slow-tick report: parsing and summaries from sample log lines."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hearthcore.stall_report import near_start, parse, parse_mem_coverage, stall_report, summarize

LOG = """\
2026-11-30 10:00:00 [Companion] duty spawns: 1 vendors, 1 repairers
2026-11-30 10:01:00 [SlowTickBot] Early total=9000ms lease=9000ms combat=0ms duty=0ms quest=0ms
2026-11-30 11:00:00 [SlowTickBot] Kelda total=2000ms lease=1500ms combat=0ms duty=0ms quest=500ms
2026-11-30 11:00:01 [SlowTickBot] Wren total=1200ms lease=0ms combat=0ms duty=1200ms quest=0ms psi_cpu=40.0 psi_memory=10.0 psi_io=2.0
2026-11-30 11:30:00 [SlowDoNext] Aldric took 600ms (comp=1 map=1 zone=17 action='')
2026-11-30 11:31:00 [SlowDuty] Nyx craft=300ms fish=100ms gather=200ms
2026-11-30 11:32:00 [Companion] Wren: craft made spell=1 item=2
not a log line \x00
"""


class StallReportTests(unittest.TestCase):
    def test_parse_and_summary_leave_out_server_starts(self) -> None:
        events, starts = parse(LOG.splitlines())
        self.assertEqual((len(events), len(starts)), (5, 1))
        steady = [e for e in events if not near_start(e["time"], starts)]
        summary = summarize(steady)
        self.assertEqual(summary["tags"]["SlowTickBot"]["events"], 2)
        self.assertEqual(summary["tags"]["SlowDuty"]["max"], 600)
        self.assertEqual((summary["long_ticks"], summary["long_ticks_shared"]), (2, 2))
        self.assertEqual(summary["phases"]["lease"]["largest_in"], 1)
        self.assertEqual(summary["phases"]["duty"]["max"], 1200)
        self.assertEqual((summary["pressure_samples"], summary["pressure"]["cpu"]), (1, 40.0))

    def test_report_compares_windows(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "Playerbots.log"
            log.write_text(LOG, encoding="utf-8")
            text = stall_report(log, windows=["build,2026-11-30 11:00,2026-11-30 11:10"])
            self.assertIn("| build | 2026-11-30 11:00 | 2026-11-30 11:10 | 2 | 0.20 | 2 | 2000 | 0 |", text)
            self.assertIn("No slow events", stall_report(log, since="2026-12-01"))
            with self.assertRaises(ValueError):
                stall_report(log, windows=["bad"])


BREAKDOWN_LOG = """\
2026-12-05 09:00:00 [SlowDutyBreakdown] Mira total=500ms eval=300ms exec=150ms gate=1ms bank_snapshot=199ms fish=100ms decide=150ms other=50ms active=fish
2026-12-05 09:05:00 [SlowDutyBreakdown] Ren total=1200ms eval=1000ms exec=0ms sell=1000ms other=200ms active=-
"""


class DutyBreakdownTests(unittest.TestCase):
    def test_parse_keeps_steps_and_drops_group_sums(self) -> None:
        events, _ = parse(BREAKDOWN_LOG.splitlines())
        self.assertEqual([(e["tag"], e["bot"], e["ms"], e["active"]) for e in events],
                         [("SlowDutyBreakdown", "Mira", 500, "fish"), ("SlowDutyBreakdown", "Ren", 1200, "-")])
        self.assertEqual(events[0]["steps"],
                         {"gate": 1, "bank_snapshot": 199, "fish": 100, "decide": 150, "other": 50})
        self.assertEqual(events[0]["phases"], {})

    def test_summary_shares_are_of_breakdown_total(self) -> None:
        events, _ = parse(BREAKDOWN_LOG.splitlines())
        duty = summarize(events)["duty_steps"]
        self.assertEqual((duty["lines"], duty["spent_ms"]), (2, 1700))
        self.assertEqual(duty["steps"]["sell"], {"sum_ms": 1000, "share": 58.8, "lines": 1})
        self.assertEqual(duty["steps"]["bank_snapshot"]["share"], 11.7)
        self.assertEqual(sum(row["sum_ms"] for row in duty["steps"].values()), 1700)
        self.assertEqual(duty["active"], [("fish", 1), ("-", 1)])
        self.assertEqual(summarize([e for e in events if e["tag"] != "SlowDutyBreakdown"])["duty_steps"], {})

    def test_report_has_breakdown_table_only_when_lines_exist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "Playerbots.log"
            log.write_text(BREAKDOWN_LOG, encoding="utf-8")
            text = stall_report(log)
            self.assertIn("| SlowDutyBreakdown step | share of 1700 ms duty time | lines with it |", text)
            self.assertIn("| sell | 58.8% | 1 |", text)
            log.write_text(LOG, encoding="utf-8")
            self.assertNotIn("SlowDutyBreakdown step", stall_report(log))


MEM_LOG = """\
2026-12-05 09:00:00 [Companion] Mira fish made
2026-12-05 09:05:00 [MemCoverage] online=12 m0_grids=310 m0_cells=2480 m1_grids=95 m1_cells=760 m530_grids=0 m530_cells=0 m571_grids=40 m571_cells=320 instances=3
2026-12-05 09:10:00 [MemCoverage] online=0 m0_grids=0 m0_cells=0 m1_grids=0 m1_cells=0 m530_grids=0 m530_cells=0 m571_grids=0 m571_cells=0 instances=0
"""


class MemCoverageTests(unittest.TestCase):
    def test_parse_reads_every_field_and_ignores_other_lines(self) -> None:
        rows = parse_mem_coverage(MEM_LOG.splitlines())
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["time"].isoformat(), "2026-12-05T09:05:00")
        self.assertEqual({k: v for k, v in rows[0].items() if k != "time"},
                         {"online": 12, "m0_grids": 310, "m0_cells": 2480, "m1_grids": 95, "m1_cells": 760,
                          "m530_grids": 0, "m530_cells": 0, "m571_grids": 40, "m571_cells": 320, "instances": 3})
        self.assertEqual(parse(MEM_LOG.splitlines())[0], [])  # not a Slow* event

    def test_report_adds_coverage_table_only_when_lines_exist(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "Playerbots.log"
            log.write_text(MEM_LOG, encoding="utf-8")
            text = stall_report(log)
            self.assertIn("| Time | online | instances | Kalimdor grids (cells) |", text)
            self.assertIn("| 2026-12-05 09:05:00 | 12 | 3 | 95 (760) | 310 (2480) | 0 (0) | 40 (320) |", text)
            self.assertNotIn("Kalimdor", stall_report(log, since="2026-12-06"))
            log.write_text(LOG, encoding="utf-8")
            self.assertNotIn("Kalimdor", stall_report(log))


if __name__ == "__main__":
    unittest.main()
