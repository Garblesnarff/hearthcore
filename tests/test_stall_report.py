"""Slow-tick report: parsing and summaries from sample log lines."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hearthcore.stall_report import near_start, parse, stall_report, summarize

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


if __name__ == "__main__":
    unittest.main()
