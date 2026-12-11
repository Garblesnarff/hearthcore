"""Regression tests for skinning catch-up, corpse skinning with active craft needs,
gather/craft travel stall prevention, and bounded profession caution TTL.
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
    CHECK(PROFESSION_CAUTION_TTL_SEC == 1800u);
    CHECK(PROFESSION_CAUTION_TTL_SEC < DEFAULT_CAUTION_TTL_SEC);

    // 3 failures on a gather/craft destination apply 30m bounded caution, not 4h lockout.
    DestRecord dest;
    dest.activity = "gather";
    uint32_t t = 10000;
    for (int i = 0; i < 3; ++i)
    {
        RecordDestOutcome(dest, OutcomeKind::Failure, "stall", 900, 3, PROFESSION_CAUTION_TTL_SEC, false, t, 30);
        t += 100;
    }
    CHECK(dest.fails == 3);
    CHECK(!PeekMayTry(dest, 3, t + 1000, 30).allowed);
    // After 30m (1800s), gather/craft destination is eligible again without waiting 4h or a server restart.
    CHECK(EvaluateMayTry(dest, 3, t + PROFESSION_CAUTION_TTL_SEC, 30).allowed);
    CHECK(dest.fails == 0);
    return 0;
}
"""


class TestProfessionSkinningAndGatherStalls(unittest.TestCase):
    def test_cpp_profession_caution_ttl(self) -> None:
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

        # Skinners always skin corpses even when Leatherworking has gather needs
        self.assertNotIn("if (bot->HasSkill(SKILL_SKINNING) && !needAny)", gather_strat)
        self.assertIn("if (bot->HasSkill(SKILL_SKINNING))", gather_strat)
        # Skinning catch-up covers Thick (4304) and Rugged (8170) leather up to 300
        self.assertIn("if (curSkin < 300)", craft_cpp)
        self.assertIn("4304u", craft_cpp)
        self.assertIn("8170u", craft_cpp)
        # Travel movement keep-alive & skinning patrol ring
        self.assertIn("void NoteTravelMovement(Player* bot, uint32 low)", craft_strat)
        self.assertIn("kPatrolOffsets[4][2]", craft_strat)
        # Profession leases use bounded 30m caution TTL
        self.assertIn("PROFESSION_CAUTION_TTL_SEC", lease_cpp)


if __name__ == "__main__":
    unittest.main()
