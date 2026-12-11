"""Regression tests for PR #292: skinning catch-up, corpse skinning with active craft needs,
net-progress travel keep-alive, patrol safety, and danger-preserving profession caution TTL.
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMP_SRC = ROOT / "mod-playerbots-companions" / "src"

CPP_HARNESS = r"""
#include <iostream>
#include "Bot/CompanionLeaseLogic.h"

#define CHECK(cond) do { if (!(cond)) { std::cerr << "FAIL line " << __LINE__ << ": " #cond "\n"; return 1; } } while (0)

int main()
{
    using namespace CompanionLeaseLogic;
    // 1. CautionTtlFor: 30m for gather/craft stalls, 4h preserved for danger / pause-cap / non-profession
    CHECK(CautionTtlFor("gather", "stall") == PROFESSION_CAUTION_TTL_SEC);
    CHECK(CautionTtlFor("craft", "stall") == PROFESSION_CAUTION_TTL_SEC);
    CHECK(CautionTtlFor("gather", "danger") == DEFAULT_CAUTION_TTL_SEC);
    CHECK(CautionTtlFor("gather", "pause-cap") == DEFAULT_CAUTION_TTL_SEC);
    CHECK(CautionTtlFor("gather", "corpse-camp-escape") == DEFAULT_CAUTION_TTL_SEC);
    CHECK(CautionTtlFor("craft", "danger") == DEFAULT_CAUTION_TTL_SEC);
    CHECK(CautionTtlFor("craft", "pause-cap") == DEFAULT_CAUTION_TTL_SEC);
    CHECK(CautionTtlFor("craft", "corpse-camp-escape") == DEFAULT_CAUTION_TTL_SEC);
    CHECK(CautionTtlFor("quest", "stall") == DEFAULT_CAUTION_TTL_SEC);

    // 2. 3 stall failures on gather use 30m bounded caution and expire cleanly
    DestRecord dest;
    dest.activity = "gather";
    uint32_t t = 10000;
    for (int i = 0; i < 3; ++i)
    {
        RecordDestOutcome(dest, OutcomeKind::Failure, "stall", 900, 3, CautionTtlFor("gather", "stall"), false, t, 30);
        t += 100;
    }
    CHECK(dest.fails == 3);
    CHECK(!PeekMayTry(dest, 3, t + 1000, 30).allowed);
    CHECK(EvaluateMayTry(dest, 3, t + PROFESSION_CAUTION_TTL_SEC, 30).allowed);
    CHECK(dest.fails == 0);

    // 3. ShouldKeepTravelAlive: net progress resets detour hops; bounded detour keeps alive; oscillation stalls!
    TravelProgressState st;
    CHECK(!ShouldKeepTravelAlive(st, 0, 0.0f, 0.0f, 1000.0f));          // init
    CHECK(ShouldKeepTravelAlive(st, 0, 20.0f, 0.0f, 980.0f));           // net gain >= 15 yd
    // Sideways detour (3 hops of 30 yd without improving destDist): keeps alive up to TRAVEL_MAX_DETOUR_HOPS (3)
    CHECK(ShouldKeepTravelAlive(st, 0, 20.0f, 30.0f, 985.0f));          // hop 1
    CHECK(ShouldKeepTravelAlive(st, 0, 20.0f, 60.0f, 990.0f));          // hop 2
    CHECK(ShouldKeepTravelAlive(st, 0, 20.0f, 90.0f, 995.0f));          // hop 3
    // Oscillating back and forth >25 yd with NO net progress now returns false (still stalls!)
    CHECK(!ShouldKeepTravelAlive(st, 0, 20.0f, 60.0f, 990.0f));         // hop budget exhausted
    CHECK(!ShouldKeepTravelAlive(st, 0, 20.0f, 90.0f, 995.0f));         // still false
    // Once genuine net progress resumes (destDist <= 980 - 15 = 965), keeps alive and resets detour budget
    CHECK(ShouldKeepTravelAlive(st, 0, 50.0f, 90.0f, 960.0f));
    CHECK(st.detourHops == 0);
    return 0;
}
"""


class TestProfessionSkinningAndGatherStalls(unittest.TestCase):
    def test_cpp_caution_ttl_and_travel_progress(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src_path = Path(tmp) / "test_prof_lease.cpp"
            bin_path = Path(tmp) / "test_prof_lease"
            src_path.write_text(CPP_HARNESS, encoding="utf-8")
            res = subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", f"-I{COMP_SRC}", str(src_path), "-o", str(bin_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(res.returncode, 0, f"Compile failed:\n{res.stderr}")
            run = subprocess.run([str(bin_path)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, f"Harness failed:\n{run.stderr}")

    def test_native_source_wiring(self) -> None:
        gather_strat = (COMP_SRC / "Ai" / "Base" / "Strategy" / "CompanionGatherStrategy.cpp").read_text(encoding="utf-8")
        craft_cpp = (COMP_SRC / "Bot" / "CompanionCraft.cpp").read_text(encoding="utf-8")
        craft_strat = (COMP_SRC / "Ai" / "Base" / "Strategy" / "CompanionCraftStrategy.cpp").read_text(encoding="utf-8")
        lease_cpp = (COMP_SRC / "Bot" / "CompanionLease.cpp").read_text(encoding="utf-8")

        self.assertNotIn("if (bot->HasSkill(SKILL_SKINNING) && !needAny)", gather_strat)
        self.assertIn("if (bot->HasSkill(SKILL_SKINNING))", gather_strat)
        self.assertIn("if (curSkin < 300)", craft_cpp)
        self.assertIn("if (bot->GetLevel() < hs.minBotLvl)", craft_cpp)
        self.assertIn("CompanionLeaseLogic::ShouldKeepTravelAlive(", craft_strat)
        self.assertIn("cr->isElite()", craft_strat)
        self.assertIn("cr->hasLootRecipient() && !cr->isTappedBy(bot)", craft_strat)
        self.assertIn("bot->GetMap()->IsInWater(bot->GetPhaseMask(), px, py, pz, bot->GetCollisionHeight())", craft_strat)
        self.assertIn("CompanionLeaseLogic::CautionTtlFor(dest.activity, reason)", lease_cpp)


if __name__ == "__main__":
    unittest.main()
