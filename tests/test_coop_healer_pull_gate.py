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
    in.waitedMs = 0;
    return in;
}

int main() {
    // 1. Ready healer within 30 yd and in LOS -> allow
    {
        auto dec = EvaluateCoopHealerPullGate(Base());
        assert(dec.allowPull && !dec.shouldRegroup && std::strcmp(dec.reason, "healer_ready") == 0);
    }
    // 2. Boundary: exactly 30.0 yd and in LOS -> allow
    {
        auto in = Base(); in.healerDist = 30.0f;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && std::strcmp(dec.reason, "healer_ready") == 0);
    }
    // 3. Healer > 30 yd (e.g. 31 yd / 56.9 yd Mast room wipe): hold first 5s, regroup 5..15s, release at 15s
    {
        auto in = Base(); in.healerDist = 56.9f; in.waitedMs = 0;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && !dec.shouldRegroup && std::strcmp(dec.reason, "healer_too_far") == 0);
    }
    {
        auto in = Base(); in.healerDist = 31.0f; in.waitedMs = 5000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && dec.shouldRegroup && std::strcmp(dec.reason, "healer_too_far") == 0);
    }
    {
        auto in = Base(); in.healerDist = 51.1f; in.waitedMs = 15000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && !dec.shouldRegroup && std::strcmp(dec.reason, "wait_timeout") == 0);
    }
    // 4. Healer <= 30 yd but out of LOS: hold -> regroup -> bounded timeout release
    {
        auto in = Base(); in.healerDist = 18.0f; in.healerInLos = false; in.waitedMs = 1000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && !dec.shouldRegroup && std::strcmp(dec.reason, "healer_no_los") == 0);
    }
    {
        auto in = Base(); in.healerDist = 18.0f; in.healerInLos = false; in.waitedMs = 6000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && dec.shouldRegroup && std::strcmp(dec.reason, "healer_no_los") == 0);
    }
    {
        auto in = Base(); in.healerDist = 18.0f; in.healerInLos = false; in.waitedMs = 15000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && std::strcmp(dec.reason, "wait_timeout") == 0);
    }
    // 5. Healer dead / not in same instance -> blocked (never timeout-bypass a dead healer)
    {
        auto in = Base(); in.healerAliveSameInstance = false; in.waitedMs = 60000;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(!dec.allowPull && !dec.shouldRegroup && std::strcmp(dec.reason, "healer_unavailable") == 0);
    }
    // 6. No healer slot -> allow
    {
        auto in = Base(); in.hasHealer = false; in.healerAliveSameInstance = false;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && std::strcmp(dec.reason, "no_healer") == 0);
    }
    // 7. Owner-led group -> ZERO effect (always allow, even with healer 60 yd away & no LOS)
    {
        auto in = Base(); in.isGroupedWithOwner = true; in.healerDist = 60.0f; in.healerInLos = false;
        auto dec = EvaluateCoopHealerPullGate(in);
        assert(dec.allowPull && std::strcmp(dec.reason, "not_coop") == 0);
    }
    // 8. Not in dungeon / not authorized coop -> always allow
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
        self.assertIn("COOP_PULL_HEALER_MAX_YARDS", lead)
        self.assertIn("coop_pull_healer_gate reason=", lead)
        self.assertIn("gCoopHealerGateWaitMs.erase(lowGuid)", lead)
        self.assertIn("gCoopHealerGateLogAt.erase(lowGuid)", lead)


if __name__ == "__main__":
    unittest.main()
