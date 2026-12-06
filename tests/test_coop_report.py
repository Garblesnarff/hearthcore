"""Issue #228: coop run report parsing with a fake MySQL executor and a fixture log."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hearthcore.coop_report import coop_report

LOG = """\
2026-12-04 08:39:59 [CompanionCoop] Ashwick sent native RDF join for opp #20 (lfgId=6, map=36, roleMask=8)
2026-12-04 08:40:30 [CompanionCoop] Bound opportunity #20 (rev 3) to native LFG group 2 (5 members)
2026-12-04 08:41:02 [Companion] Bramblepaw lead: attack X -> Y reason=skull
2026-12-04 08:41:10 [Companion] Flintlock chain pull Defias Miner (engaged 2, owner mana 80%)
2026-12-04 08:42:00 [Companion] wipe in instance 36 (last death: Flintlock)
2026-12-04 08:30:00 [Companion] chain pull before bind (ignored)
"""


def fake_sql(sql: str):
    if "FROM acore_characters.companion_opportunities" in sql:
        return [["aborted", "run_stalled", 36, 6, 2]]
    if "companion_opportunity_interests" in sql:
        return [[1637], [1638], [1639], [1640], [1660]]
    if "companion_events" in sql:
        assert "created_at >=" in sql, sql
        return [["death", "Fell to X"], ["boss_kill", "Defeated Rhahk'Zor"], ["boss_kill", "Defeated Rhahk'Zor"]]
    return []


class CoopReportTests(unittest.TestCase):
    def test_report_counts_only_lines_after_bind(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "Playerbots.log"
            log.write_text(LOG)
            text = coop_report(20, fake_sql, log)
        self.assertIn("state: aborted  outcome_reason: run_stalled", text)
        self.assertIn("bound: 2026-12-04 08:40:30  native_group: 2", text)
        self.assertIn("members: 5", text)
        self.assertIn("deaths: 1", text)
        self.assertIn("bosses: Rhahk'Zor", text)
        self.assertIn("chain_pulls_since_bind: 1", text)
        self.assertIn("wipe_lines_since_bind: 1", text)

    def test_never_bound_run_does_not_count_history(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "Playerbots.log"
            log.write_text(LOG)
            text = coop_report(24, fake_sql, log)
        self.assertIn("deaths: n/a (never bound)", text)
        self.assertIn("bosses: n/a (never bound)", text)

    def test_unknown_opportunity(self) -> None:
        text = coop_report(99, lambda sql: [], Path("/nonexistent"))
        self.assertEqual(text, "opportunity #99: not found in MySQL")

    def test_rebound_and_end_bounded_window(self) -> None:
        log_text = (
            "2026-12-05 09:00:00 [CompanionCoop] Rebound opportunity #20 (rev 4) to native group 7 (5 members)\n"
            "2026-12-05 09:05:00 [Companion] wipe in instance 36 (last death: A)\n"
            "2026-12-05 09:10:00 [CompanionCoop] Opportunity #20 finalized as 'aborted' (wipe_limit_exceeded)\n"
            "2026-12-05 09:20:00 [Companion] wipe in instance 36 (last death: B)\n"
        )
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "Playerbots.log"
            log.write_text(log_text)
            text = coop_report(20, fake_sql, log)
        self.assertIn("bound: 2026-12-05 09:00:00  native_group: 7", text)
        self.assertIn("wipe_lines_since_bind: 1", text)


if __name__ == "__main__":
    unittest.main()
