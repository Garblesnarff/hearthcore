"""Issue #42: native CompanionSchedule::IsOnShift, compiled with g++ and compared with the Python mirror.

The C++ program turns each timestamp into local time with localtime_r (as IsScheduledOnline does) under a
configured TZ, so DST gaps and repeats are covered. Python's compute_schedule_remaining_minutes is the oracle.
"""
from __future__ import annotations

import itertools
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from hearthcore.dungeons import compute_schedule_remaining_minutes

BOT = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src" / "Bot"

HARNESS = r"""
#include <cstdio>
#include <ctime>
#include "CompanionScheduleLogic.h"
int main()
{
    unsigned start, end, mask; long long ts;
    while (std::scanf("%u %u %u %lld", &start, &end, &mask, &ts) == 4)
    {
        std::time_t t = static_cast<std::time_t>(ts);
        std::tm tmv{};
        localtime_r(&t, &tmv);
        std::printf("%d\n", CompanionSchedule::IsOnShift(static_cast<std::uint8_t>(start), static_cast<std::uint8_t>(end),
                                                         static_cast<std::uint8_t>(mask), tmv.tm_wday, tmv.tm_hour) ? 1 : 0);
    }
    return 0;
}
"""

SCHEDULES = [
    (22, 2, 1 << 5),            # Friday-only 22-02
    (22, 4, 1 << 0),            # Sunday-only, rolls into Monday
    (22, 4, 1 << 6),            # Saturday-only, rolls into Sunday (bit 0)
    (20, 6, 0b1010101),
    (9, 17, 1 << 1),            # daytime
    (0, 24, 1 << 3),            # full day
    (5, 5, 1 << 4),             # start == end
    (0, 5, 127),
    (19, 24, 0b0111110),
    (13, 21, 97),               # weekend raiders
]


class NativeScheduleTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_rule_matches_python_mirror_in_dst_timezones(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(
                ["g++", "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(exe)],
                capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            for zone, begin in (("America/New_York", datetime(2026, 3, 5)), ("America/New_York", datetime(2026, 10, 29)),
                                ("America/Chicago", datetime(2026, 3, 5)), ("UTC", datetime(2026, 1, 1)),
                                ("Australia/Lord_Howe", datetime(2026, 4, 1))):
                tz = ZoneInfo(zone)
                stamps = []
                t = begin.replace(tzinfo=ZoneInfo("UTC"))
                for i in range(24 * 12 * 4):  # 12 days, every 15 minutes
                    stamps.append(int((t + timedelta(minutes=15 * i)).timestamp()))
                lines, expected = [], []
                for (s, e, m), ts in itertools.product(SCHEDULES, stamps):
                    lines.append(f"{s} {e} {m} {ts}")
                    rem, _ = compute_schedule_remaining_minutes(
                        {"start_hour": s, "end_hour": e, "days_mask": m}, now_ts=ts, tz=tz)
                    expected.append(1 if rem and rem > 0 else 0)
                run = subprocess.run([str(exe)], input="\n".join(lines) + "\n", capture_output=True, text=True,
                                     env={**os.environ, "TZ": zone})
                self.assertEqual(run.returncode, 0, run.stderr)
                got = [int(x) for x in run.stdout.split()]
                self.assertEqual(len(got), len(expected))
                bad = [(lines[i], got[i], expected[i]) for i in range(len(got)) if got[i] != expected[i]]
                self.assertEqual(bad[:5], [], f"{zone}: {len(bad)} mismatches")

    def test_manager_uses_the_shared_rule(self):
        mgr = (BOT / "CompanionBotMgr.cpp").read_text()
        self.assertIn("CompanionSchedule::IsOnShift(", mgr)
        self.assertIn('#include "CompanionScheduleLogic.h"', mgr)


if __name__ == "__main__":
    unittest.main()
