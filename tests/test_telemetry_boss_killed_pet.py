"""Compiled C++17 unit tests & wiring checks for pet/party boss_killed telemetry credit (#308)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestTelemetryBossKilledPet(unittest.TestCase):
    def test_compiled_boss_kill_credit_selection(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <vector>
#include "CompanionTelemetryLogic.h"
using namespace CompanionTelemetryLogic;

int main() {
    // 1. Companion killer (or companion pet owner) gets direct credit
    assert(SelectBossKillCreditGuid(1672, true, {1670, 1671, 1672}) == 1672);
    // 2. Non-companion killer in a party with companions credits lowest companion GUID
    assert(SelectBossKillCreditGuid(42, false, {1674, 1670, 1672}) == 1670);
    // 3. Non-companion killer with no companions in party falls back to killerGuid
    assert(SelectBossKillCreditGuid(42, false, {}) == 42);
    // 4. Zero entries ignored
    assert(SelectBossKillCreditGuid(42, false, {0, 1673, 0}) == 1673);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_boss.cpp"
            exe = Path(tmp) / "t_boss"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_pet_kill_and_party_credit_wiring(self) -> None:
        pb = (MIRROR / "src" / "Script" / "Playerbots.cpp").read_text(encoding="utf-8")
        fn = pb[pb.index("OnPlayerCreatureKilledByPet") : pb.index("OnPlayerCreatureKilledByPet") + 300]
        self.assertIn("CompanionLead::NoteBossKill(petOwner, killed);", fn)
        tel = (MIRROR / "src" / "Bot" / "CompanionTelemetry.cpp").read_text(encoding="utf-8")
        self.assertIn("CT::SelectBossKillCreditGuid(", tel)


if __name__ == "__main__":
    unittest.main()
