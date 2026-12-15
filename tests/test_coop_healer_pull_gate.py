"""Compiled C++17 unit tests & wiring checks for #324 D2 (bot-only coop healer-distance pull gate)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCoopHealerPullGate(unittest.TestCase):
    def test_compiled_d2_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <cstring>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

static CoopHealerPullGateInput Base() {
    CoopHealerPullGateInput in;
    in.isGroupedWithOwner = false;
    in.inAuthorizedCoopGroup = true;
    in.inDungeon = true;
    in.hasHealer = true;
    in.healerAliveSameInstance = true;
    in.healerDist = 20.0f;
    in.healerInLos = true;
    in.releasedSameTarget = false;
    in.waitedMs = 0;
    return in;
}

int main() {
    // 1. Ready healer within 30 yd and in LOS -> allow
    {
        auto dec = EvaluateCoopHealerPullGate(Base());
        assert(dec.allowPull && !dec.recordTargetRelease && std::strcmp(dec.reason, "healer_ready") == 0);
    }
    // 2. Boundary: 30.0 yd allows, 30.1 yd holds
    {
        auto in = Base(); in.healerDist = 30.0f;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && std::strcmp(dec.reason, "healer_ready") == 0);
    }
    {
        auto in = Base(); in.healerDist = 30.1f; in.waitedMs = 0;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && !dec.recordTargetRelease && std::strcmp(dec.reason, "healer_too_far") == 0);
    }
    // 3. Hold progression at 4.9 s, 14.9 s -> still held; 15.0 s -> released with recordTargetRelease
    {
        auto in = Base(); in.healerDist = 56.9f; in.waitedMs = 4900;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && std::strcmp(dec.reason, "healer_too_far") == 0);
    }
    {
        auto in = Base(); in.healerDist = 56.9f; in.waitedMs = 14900;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && std::strcmp(dec.reason, "healer_too_far") == 0);
    }
    {
        auto in = Base(); in.healerDist = 51.1f; in.waitedMs = 15000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && dec.recordTargetRelease && std::strcmp(dec.reason, "wait_timeout") == 0);
    }
    // 4. Released stays released for the same target even when healer is still 57 yd away
    {
        auto in = Base(); in.healerDist = 57.0f; in.healerInLos = false; in.releasedSameTarget = true; in.waitedMs = 0;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && !dec.recordTargetRelease && std::strcmp(dec.reason, "target_released") == 0);
    }
    // 5. No-LOS at 10 yd: holds until 15.0 s, then releases
    {
        auto in = Base(); in.healerDist = 10.0f; in.healerInLos = false; in.waitedMs = 14900;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && std::strcmp(dec.reason, "healer_no_los") == 0);
    }
    {
        auto in = Base(); in.healerDist = 10.0f; in.healerInLos = false; in.waitedMs = 15000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && dec.recordTargetRelease && std::strcmp(dec.reason, "wait_timeout") == 0);
    }
    // 6. Healer dead / offline / other map: holds up to 59.9 s, releases at 60.0 s (healer_unavailable_timeout)
    {
        auto in = Base(); in.healerAliveSameInstance = false; in.waitedMs = 59900;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && !dec.recordTargetRelease && std::strcmp(dec.reason, "healer_unavailable") == 0);
    }
    {
        auto in = Base(); in.healerAliveSameInstance = false; in.waitedMs = 60000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && dec.recordTargetRelease && std::strcmp(dec.reason, "healer_unavailable_timeout") == 0);
    }
    // 7. No healer slot -> allow
    {
        auto in = Base(); in.hasHealer = false; in.healerAliveSameInstance = false;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && std::strcmp(dec.reason, "no_healer") == 0);
    }
    // 8. Owner-led group -> ZERO effect (always allow, even with healer 60 yd away & no LOS)
    {
        auto in = Base(); in.isGroupedWithOwner = true; in.healerDist = 60.0f; in.healerInLos = false;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && std::strcmp(dec.reason, "not_coop") == 0);
    }
    // 9. Not in dungeon / not authorized coop -> always allow
    {
        auto in = Base(); in.inDungeon = false; in.healerDist = 60.0f;
        assert(EvaluateCoopHealerPullGate(in).allowPull);
    }
    {
        auto in = Base(); in.inAuthorizedCoopGroup = false; in.healerDist = 60.0f;
        assert(EvaluateCoopHealerPullGate(in).allowPull);
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_d2.cpp"
            exe = Path(tmp) / "t_d2"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_d2_wiring(self) -> None:
        lead = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("EvaluateCoopHealerPullGate(gin)", lead)
        self.assertIn("sCompanionBotMgr.IsInAuthorizedCoopGroup(bot)", lead)
        self.assertIn("coop_pull_healer_gate phase=hold", lead)
        self.assertIn("coop_pull_healer_gate phase=release", lead)
        self.assertIn("gCoopHealerGate.erase(lowGuid)", lead)
        self.assertNotIn("coop_healer_regroup", lead)
        self.assertNotIn("std::min(maxRange, CompanionPullReadinessLogic::COOP_PULL_HEALER_MAX_YARDS)", lead)
        # Gate must execute BEFORE far_walk so the tank waits where it is before walking off
        self.assertLess(lead.index("EvaluateCoopHealerPullGate(gin)"), lead.index('NoteLeadBranch(bot, "far_walk"'))


if __name__ == "__main__":
    unittest.main()
