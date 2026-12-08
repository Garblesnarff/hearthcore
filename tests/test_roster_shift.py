"""Issue #228: a roster member's shift must cover the whole run before publish."""
from __future__ import annotations

import unittest
from datetime import datetime

from hearthcore.roster_shift import roster_shift_gaps, shift_covers_run


def ts(y: int, mo: int, d: int, h: int, mi: int = 0) -> int:
    return int(datetime(y, mo, d, h, mi).timestamp())


ALL_DAYS = 127


class ShiftCoverageTests(unittest.TestCase):
    def test_always_online_covers(self) -> None:
        row = {"start_hour": 0, "end_hour": 24, "days_mask": ALL_DAYS, "always_online": 1}
        self.assertTrue(shift_covers_run(row, ts(2026, 12, 4, 9), ts(2026, 12, 4, 12)))

    def test_window_ending_mid_run_does_not_cover(self) -> None:
        # early-birds 5-10: at 09:30 a 60 minute run crosses 10:00
        row = {"start_hour": 5, "end_hour": 10, "days_mask": ALL_DAYS, "always_online": 0}
        self.assertFalse(shift_covers_run(row, ts(2026, 12, 4, 9, 30), ts(2026, 12, 4, 10, 30)))
        self.assertTrue(shift_covers_run(row, ts(2026, 12, 4, 6), ts(2026, 12, 4, 9)))

    def test_wrong_weekday_does_not_cover(self) -> None:
        # Weekend raiders: days_mask 97 = Sun, Fri, Sat only (bit 0 Sunday).
        row = {"start_hour": 13, "end_hour": 21, "days_mask": 97, "always_online": 0}
        # 2026-12-02 is a Wednesday
        self.assertFalse(shift_covers_run(row, ts(2026, 12, 2, 14), ts(2026, 12, 2, 15)))

    def test_missing_schedule_is_not_covered(self) -> None:
        self.assertFalse(shift_covers_run(None, ts(2026, 12, 4, 9), ts(2026, 12, 4, 10)))

    def test_gaps_lists_only_uncovered_members(self) -> None:
        def fake_sql(sql: str):
            return [
                ["Korrath", "early-birds", 5, 10, ALL_DAYS, 0],
                ["Brannoc", "core-wonky", 0, 24, ALL_DAYS, 1],
            ]

        gaps = roster_shift_gaps({1660: "Korrath", 1637: "Brannoc"}, fake_sql, ts(2026, 12, 4, 9, 30), ts(2026, 12, 4, 10, 30))
        self.assertEqual(gaps, ["Korrath"])


class PublishGuardTests(unittest.TestCase):
    def test_publish_blocked_before_sql_when_gap_reported(self) -> None:
        from hearthcore.native_lfg_bridge import publish_confirmed_opportunity_to_mysql

        class FakeCoord:
            def get_opportunity(self, _):
                return {"id": 1}

        sent: list[str] = []
        res = publish_confirmed_opportunity_to_mysql(
            FakeCoord(), 1, sent.append, roster_gap_check=lambda: ["Korrath"]
        )
        self.assertEqual(res, {"ok": False, "reason": "roster_shift_gap:Korrath"})
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
