"""Compiled C++17 tests for #284 ship-ramp vertical split (waypoints, follower rejoin, tank retreat)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopShipRampVerticalSplit(unittest.TestCase):
    def test_compiled_ship_ramp_waypoints_rejoin_and_retreat(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <cmath>
#include "CompanionCoopLifecycleLogic.h"
using namespace CompanionCoopLifecycle;

int main() {
    auto const* dm = LookupDungeonRoute(36);
    assert(dm != nullptr);

    // (c) Verify Ship Ramp Lower (-104.0, -801.3, 21.0) and Ship Ramp Upper (-113.0, -812.0, 30.2)
    // sit between Cookie (-67.6, -853.7, 17.1) and Captain Greenskin (-59.62, -820.132, 41.6134).
    int cookieIdx = -1, rampLoIdx = -1, rampHiIdx = -1, greenskinIdx = -1;
    for (int i = 0; i < static_cast<int>(dm->waypoints.size()); ++i) {
        auto const& wp = dm->waypoints[static_cast<std::size_t>(i)];
        if (wp.bossEntry == 645) cookieIdx = i;
        if (std::fabs(wp.x - (-104.0f)) < 0.5f && std::fabs(wp.z - 21.0f) < 0.5f) rampLoIdx = i;
        if (std::fabs(wp.x - (-113.0f)) < 0.5f && std::fabs(wp.z - 30.2f) < 0.5f) rampHiIdx = i;
        if (wp.bossEntry == 647) greenskinIdx = i;
    }
    assert(cookieIdx >= 0 && rampLoIdx == cookieIdx + 1 && rampHiIdx == rampLoIdx + 1 && greenskinIdx == rampHiIdx + 1);

    // (a) Graveyard-return follower at mine entrance (-16, -383, 62) with tank on Ship Ramp Upper (-113, -812, 30.2):
    // must walk to Rhahk'Zor first (not straight line to ship).
    float wx = 0, wy = 0, wz = 0;
    assert(SelectRejoinWaypointTowardsTank(*dm, -16.0f, -383.0f, 62.0f, -113.0f, -812.0f, 30.2f, wx, wy, wz));
    assert(std::fabs(wx - (-192.915f)) < 1.0f);

    // Follower near Cookie (-67.6, -853.7, 17.1) with tank on Ship Ramp Upper (-113, -812, 30.2) (|dz|=13.1 > 8):
    // advances to Ship Ramp Lower (-104.0, -801.3, 21.0).
    assert(SelectRejoinWaypointTowardsTank(*dm, -67.6f, -853.7f, 17.1f, -113.0f, -812.0f, 30.2f, wx, wy, wz));
    assert(std::fabs(wx - (-104.0f)) < 1.0f);

    // Follower already within 35 yd AND |dz| <= 8 yd of tank: no waypoint override needed
    assert(!SelectRejoinWaypointTowardsTank(*dm, -110.0f, -810.0f, 29.0f, -113.0f, -812.0f, 30.2f, wx, wy, wz));

    // (b) SelectPreviousSafeWaypoint when tank is parked at Ship Ramp Upper (-113, -812, 30.2):
    // returns Ship Ramp Lower (-104.0, -801.3, 21.0).
    assert(SelectPreviousSafeWaypoint(*dm, -113.0f, -812.0f, 30.2f, wx, wy, wz));
    assert(std::fabs(wx - (-104.0f)) < 1.0f);

    // (b) CoopParkDeathTracker: 1 death does not arm retreat; 2nd death at same spot arms retreat.
    CoopParkDeathTracker tr;
    tr.RecordMemberDeath(-113.0f, -812.0f, 30.2f, 1000);
    assert(!tr.retreatActive && tr.deathsAtSpot == 1);
    tr.RecordMemberDeath(-113.3f, -813.3f, 30.2f, 1025);
    assert(tr.retreatActive && tr.deathsAtSpot == 2);
    tr.ClearRetreat();
    assert(!tr.retreatActive && tr.deathsAtSpot == 0);

    // Death far from previous spot resets counter instead of arming retreat.
    tr.RecordMemberDeath(-113.0f, -812.0f, 30.2f, 2000);
    tr.RecordMemberDeath(-200.0f, -595.0f, 36.0f, 2030);
    assert(!tr.retreatActive && tr.deathsAtSpot == 1);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_ship.cpp"
            exe = Path(tmp) / "t_ship"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_wiring_present(self) -> None:
        lead = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("gParkDeathTrackers", lead)
        self.assertIn("TankNeedsSafeRetreat", lead)
        self.assertIn("FindCoopRejoinWaypointForFollower", lead)
        self.assertIn('NoteLeadBranch(bot, "retreat_regroup")', lead)


if __name__ == "__main__":
    unittest.main()
