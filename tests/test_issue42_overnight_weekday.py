"""Issue #42: overnight schedules use daysMask as the shift START day.

Mirrors CompanionBotMgr::IsScheduledOnline. Before midnight uses today's bit;
after midnight uses the previous weekday's bit.
"""
from __future__ import annotations

import unittest
from datetime import datetime
from zoneinfo import ZoneInfo

from hearthcore.dungeons import compute_schedule_remaining_minutes

NY = ZoneInfo("America/New_York")
UTC = ZoneInfo("UTC")
FRI, SAT, SUN, MON = 1 << 5, 1 << 6, 1 << 0, 1 << 1  # Sunday=0 .. Saturday=6


def _rem(sched, y, m, d, hh, mm=0, tz=UTC):
    ts = int(datetime(y, m, d, hh, mm, tzinfo=tz).timestamp())
    return compute_schedule_remaining_minutes(sched, now_ts=ts, tz=tz)


class OvernightWeekdayTests(unittest.TestCase):
    # 2026-01-02 is a Friday, 2026-01-03 Saturday, 2026-01-04 Sunday, 2026-01-05 Monday
    FRI_ONLY = {"start_hour": 22, "end_hour": 2, "days_mask": FRI}

    def test_friday_only_before_midnight_is_on(self):
        self.assertEqual(_rem(self.FRI_ONLY, 2026, 1, 2, 23), (180, "in_overnight_shift"))

    def test_saturday_after_midnight_belongs_to_friday_shift(self):
        self.assertEqual(_rem(self.FRI_ONLY, 2026, 1, 3, 1), (60, "in_overnight_shift"))

    def test_friday_early_morning_is_not_part_of_friday_shift(self):
        self.assertEqual(_rem(self.FRI_ONLY, 2026, 1, 2, 1)[0], 0)

    def test_saturday_evening_is_off_when_saturday_not_enabled(self):
        self.assertEqual(_rem(self.FRI_ONLY, 2026, 1, 3, 23)[0], 0)

    def test_end_boundary_is_exclusive_and_start_is_inclusive(self):
        self.assertEqual(_rem(self.FRI_ONLY, 2026, 1, 3, 2)[0], 0)
        self.assertEqual(_rem(self.FRI_ONLY, 2026, 1, 3, 1, 59)[0], 1)
        self.assertEqual(_rem(self.FRI_ONLY, 2026, 1, 2, 22)[0], 240)
        self.assertEqual(_rem(self.FRI_ONLY, 2026, 1, 2, 21, 59)[0], 0)

    def test_weekend_and_week_rollover(self):
        sat = {"start_hour": 22, "end_hour": 2, "days_mask": SAT}
        sun = {"start_hour": 22, "end_hour": 2, "days_mask": SUN}
        self.assertEqual(_rem(sat, 2026, 1, 4, 1)[0], 60)   # Sunday 01:00 <- Saturday shift
        self.assertEqual(_rem(sun, 2026, 1, 5, 1)[0], 60)   # Monday 01:00 <- Sunday shift
        self.assertEqual(_rem(sun, 2026, 1, 4, 1)[0], 0)    # Sunday 01:00, Saturday off
        # Sunday bit is bit 0; previous day of Sunday is Saturday (bit 6)
        self.assertEqual(_rem({"start_hour": 22, "end_hour": 2, "days_mask": SAT}, 2026, 1, 4, 0, 30)[0], 90)

    def test_daytime_and_full_day_unchanged(self):
        day = {"start_hour": 9, "end_hour": 17, "days_mask": MON}
        self.assertEqual(_rem(day, 2026, 1, 5, 10)[0], 420)
        self.assertEqual(_rem(day, 2026, 1, 6, 10)[0], 0)
        full = {"start_hour": 0, "end_hour": 24, "days_mask": FRI}
        self.assertEqual(_rem(full, 2026, 1, 2, 12)[0], 720)
        self.assertEqual(_rem(full, 2026, 1, 3, 12)[0], 0)

    def test_configured_timezone_decides_the_weekday(self):
        # 2026-01-03 03:30 UTC is Friday 22:30 in New York.
        ts = int(datetime(2026, 1, 3, 3, 30, tzinfo=UTC).timestamp())
        ny = compute_schedule_remaining_minutes(self.FRI_ONLY, now_ts=ts, tz=NY)
        utc = compute_schedule_remaining_minutes(self.FRI_ONLY, now_ts=ts, tz=UTC)
        self.assertEqual(ny, (210, "in_overnight_shift"))
        self.assertEqual(utc[0], 0)

    def test_dst_spring_forward_night(self):
        # 2026-03-08 02:00 -> 03:00 gap in New York (Sunday). Saturday-only 22-04 shift.
        sat = {"start_hour": 22, "end_hour": 4, "days_mask": SAT}
        self.assertEqual(_rem(sat, 2026, 3, 8, 1, tz=NY)[0], 180)   # 01:00 EST, 3h to 04:00 wall clock
        self.assertEqual(_rem(sat, 2026, 3, 8, 3, tz=NY)[1], "in_overnight_shift")
        self.assertEqual(_rem(sat, 2026, 3, 8, 4, tz=NY)[0], 0)

    def test_dst_fall_back_repeated_hour(self):
        # 2026-11-01 01:00-02:00 repeats in New York. Saturday-only 22-03 shift.
        sat = {"start_hour": 22, "end_hour": 3, "days_mask": SAT}
        first = int(datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=0).timestamp())
        second = int(datetime(2026, 11, 1, 1, 30, tzinfo=NY, fold=1).timestamp())
        self.assertNotEqual(first, second)
        for ts in (first, second):
            self.assertEqual(
                compute_schedule_remaining_minutes(sat, now_ts=ts, tz=NY)[1], "in_overnight_shift")


if __name__ == "__main__":
    unittest.main()
