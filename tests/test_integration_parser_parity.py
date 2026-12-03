"""integration-fix: Atlas and Crucible must agree on which Slow* lines count (VAL-C finding: Atlas accepted
un-timestamped lines that stall_report.parse, used by Crucible, drops)."""
import unittest

from hearthcore import stall_report
from hearthcore.atlas.slowlog import parse_slowlog

STAMPED = "2026-01-02 03:04:05 [SlowTickBot] Foo total=999ms lease=1ms combat=2ms duty=990ms quest=0ms"
BARE = "[SlowTickBot] Bar total=999ms lease=1ms combat=2ms duty=990ms quest=0ms"
DUTY_BARE = "[SlowDuty] Bar craft=1ms fish=2ms gather=3ms"


class ParserParity(unittest.TestCase):
    def test_strict_mode_matches_stall_report(self):
        lines = [STAMPED, BARE, DUTY_BARE]
        events, _ = stall_report.parse(lines)
        atlas = parse_slowlog(lines, require_timestamp=True)
        self.assertEqual([e["bot"] for e in events], [t.name for t in atlas.ticks])
        self.assertEqual(len(atlas.duties), 0)
        self.assertEqual(atlas.rejected, 2)

    def test_default_mode_unchanged(self):
        atlas = parse_slowlog([STAMPED, BARE])
        self.assertEqual([t.name for t in atlas.ticks], ["Foo", "Bar"])
        self.assertIsNone(atlas.ticks[1].ts)


if __name__ == "__main__":
    unittest.main()
