"""Issue #29 (including consolidated #67): Correct lease retry, danger history, hearth guard,
and per-character state lifecycle.
"""

from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
LEASE_CPP = BOT_DIR / "CompanionLease.cpp"
LEASE_H = BOT_DIR / "CompanionLease.h"
PLAYERBOTS_CPP = ROOT / "mod-playerbots-companions" / "src" / "Script" / "Playerbots.cpp"

CXX = shutil.which("g++") or shutil.which("clang++")

CPP_HARNESS = r"""
#include "CompanionLeaseLogic.h"

#include <cassert>
#include <iostream>
#include <string>
#include <unordered_map>

using namespace CompanionLeaseLogic;

static void TestThreeFailuresCooldownCautionAndLevelUp()
{
    DestRecord d;
    d.activity = "train";
    std::uint32_t const budget = 3;
    std::uint32_t const cd = 900;        // 15m
    std::uint32_t const caution = 14400; // 4h

    // Failure 1 at t=1000, level 12 -> short cooldown only.
    RecordDestOutcome(d, OutcomeKind::Failure, "stall", cd, budget, caution, false, 1000, 12);
    assert(d.fails == 1);
    assert(!EvaluateMayTry(d, budget, 1100, 12).allowed);
    assert(EvaluateMayTry(d, budget, 1100, 12).reason == "cooldown");
    assert(EvaluateMayTry(d, budget, 1900, 12).allowed);

    // Failure 2 at t=2000 -> still below budget.
    RecordDestOutcome(d, OutcomeKind::Failure, "stall", cd, budget, caution, false, 2000, 12);
    assert(d.fails == 2);
    assert(EvaluateMayTry(d, budget, 2900, 12).allowed);

    // Failure 3 at t=3000 -> retry budget exhausted, durable caution set until 3000 + 14400 = 17400.
    RecordDestOutcome(d, OutcomeKind::Failure, "stall", cd, budget, caution, false, 3000, 12);
    assert(d.fails == 3 && d.failedAtLevel == 12 && d.cautionUntilSec == 17400);

    // Even during short cooldown (t=3100), exhausted destination at same level reports 'budget' (4h caution).
    auto decSameLvl = EvaluateMayTry(d, budget, 3100, 12);
    assert(!decSameLvl.allowed && decSameLvl.reason == "budget");

    // After short cooldown (t=4000), still blocked by durable caution at level 12.
    auto dec = EvaluateMayTry(d, budget, 4000, 12);
    assert(!dec.allowed && dec.reason == "budget");

    // Material level-up to level 13 while still inside short cooldown (t=3100) must NOT cause retry storm!
    DestRecord dLevel = d;
    auto decStorm = EvaluateMayTry(dLevel, budget, 3100, 13);
    assert(!decStorm.allowed && decStorm.reason == "cooldown");

    // After short cooldown at level 13 (t=4000), level improvement reconsiders destination!
    auto decLvUp = EvaluateMayTry(dLevel, budget, 4000, 13);
    assert(decLvUp.allowed && dLevel.fails == 0 && dLevel.cautionUntilSec == 0);

    // Without level-up, durable caution TTL expiry (t=17400) allows fresh reconsideration.
    auto decTtl = EvaluateMayTry(d, budget, 17400, 12);
    assert(decTtl.allowed && d.fails == 0 && d.cautionUntilSec == 0);
}

static void TestSuccessBetweenFailuresResetsCount()
{
    DestRecord d;
    RecordDestOutcome(d, OutcomeKind::Failure, "stall", 900, 3, 14400, false, 1000, 10);
    RecordDestOutcome(d, OutcomeKind::Failure, "stall", 900, 3, 14400, false, 2000, 10);
    assert(d.fails == 2);

    // Success resets fails to 0 and clears caution!
    RecordDestOutcome(d, OutcomeKind::Success, "done", 900, 3, 14400, false, 3000, 10);
    assert(d.fails == 0 && d.cautionUntilSec == 0 && d.cooldownUntilSec == 0);

    // Another failure starts fresh at fails=1 (not 3!).
    RecordDestOutcome(d, OutcomeKind::Failure, "stall", 900, 3, 14400, false, 4000, 10);
    assert(d.fails == 1);
    assert(EvaluateMayTry(d, 3, 4900, 10).allowed);
}

static void TestLogoutPreservesDurableCautionAndAreaDangerSurvivesLeaseChanges()
{
    std::unordered_map<std::string, DestRecord> dests;
    // Transient 1-failure dest -> cleared on logout.
    RecordDestOutcome(dests["npc:1"], OutcomeKind::Failure, "stall", 900, 3, 14400, false, 1000, 10);
    // Durable 3-failure cautioned dest -> preserved across logout!
    for (int i = 0; i < 3; ++i)
        RecordDestOutcome(dests["npc:2"], OutcomeKind::Failure, "danger", 900, 3, 14400, false, 1000 + i * 1000, 10);

    OnSessionLogout(dests, 4000, 3);
    assert(dests.count("npc:1") == 0);
    assert(dests.count("npc:2") == 1);
    assert(dests["npc:2"].cautionUntilSec == 17400);

    // Area+time DangerHistory survives lease changes and relog, separated by area.
    DangerHistory dh;
    dh.RecordDangerFight(/*mapId=*/0, /*zoneId=*/10, /*nowSec=*/1000);
    dh.RecordDeath(/*mapId=*/0, /*zoneId=*/10, /*nowSec=*/1050);
    // Different zone (zone 12) has 0 danger/deaths.
    assert(dh.DangerCount(0, 12, 1100) == 0);
    assert(dh.DeathCount(0, 12, 1100) == 0);
    // Same zone (zone 10) still has 1 danger fight and 1 death after a new lease starts at t=1100.
    assert(dh.DangerCount(0, 10, 1100) == 1);
    assert(dh.DeathCount(0, 10, 1100) == 1);
    // Second death in same area within 10m triggers count == 2.
    dh.RecordDeath(0, 10, 1200);
    assert(dh.DeathCount(0, 10, 1200) == 2);
    // Rolling window prunes after 600s.
    assert(dh.DangerCount(0, 10, 1700) == 0);
    assert(dh.DeathCount(0, 10, 1900) == 0);
    assert(dh.Empty());
}

static void TestMultiDaySoakBoundedEviction()
{
    std::unordered_map<std::string, DestRecord> dests;
    std::unordered_map<std::string, std::uint32_t> logs;
    DangerHistory dh;

    for (std::uint32_t i = 0; i < 200; ++i)
    {
        std::string key = "npc:" + std::to_string(i);
        dests[key].lastAttemptSec = 1000 + i * 10;
        logs[key] = 1000 + i * 10;
        dh.RecordDangerFight(0, i, 1000 + i);
    }
    PruneDests(dests, 5000);
    PruneLogMap(logs, 5000);
    assert(dests.size() <= MAX_DESTS_PER_BOT);
    assert(logs.size() <= MAX_LOGS_PER_BOT);

    // Multi-day advance evicts all stale entries cleanly.
    PruneDests(dests, 100000);
    PruneLogMap(logs, 100000);
    dh.PruneAll(100000);
    assert(dests.empty());
    assert(logs.empty());
    assert(dh.Empty());
}

static void TestHearthEscapeGuard()
{
    HearthEscapeInput in;
    in.hasStone = true;
    in.stoneSpellId = 8690;
    assert(EvaluateHearthEscape(in).canCast);
    assert(std::string(EvaluateHearthEscape(in).action) == "hearth");

    in.isCasting = true;
    assert(!EvaluateHearthEscape(in).canCast);
    assert(std::string(EvaluateHearthEscape(in).action) == "end-casting");
    in.isCasting = false;

    in.onItemCooldown = true;
    assert(!EvaluateHearthEscape(in).canCast);
    assert(std::string(EvaluateHearthEscape(in).action) == "end-cooldown");
    in.onItemCooldown = false;

    in.suspended = true;
    assert(!EvaluateHearthEscape(in).canCast);
    assert(std::string(EvaluateHearthEscape(in).action) == "end-suspended");
}

int main()
{
    TestThreeFailuresCooldownCautionAndLevelUp();
    TestSuccessBetweenFailuresResetsCount();
    TestLogoutPreservesDurableCautionAndAreaDangerSurvivesLeaseChanges();
    TestMultiDaySoakBoundedEviction();
    TestHearthEscapeGuard();
    std::cout << "ALL_ISSUE29_TESTS_PASSED\n";
    return 0;
}
"""


class TestIssue29LeaseLifecycle(unittest.TestCase):
    @unittest.skipUnless(CXX, "No C++ compiler available")
    def test_cpp17_lease_lifecycle_logic(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            src = pathlib.Path(td) / "test_issue29.cpp"
            exe = pathlib.Path(td) / "test_issue29"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            compile_cmd = [
                CXX,
                "-std=c++17",
                "-Wall",
                "-Wextra",
                "-Werror",
                f"-I{BOT_DIR}",
                str(src),
                "-o",
                str(exe),
            ]
            res = subprocess.run(compile_cmd, capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, msg=f"Compile failed:\n{res.stderr}")
            run = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, msg=f"Test binary failed:\n{run.stderr}\n{run.stdout}")
            self.assertIn("ALL_ISSUE29_TESTS_PASSED", run.stdout)

    def test_wiring_in_lease_and_playerbots(self) -> None:
        lease_h = LEASE_H.read_text(encoding="utf-8")
        lease_cpp = LEASE_CPP.read_text(encoding="utf-8")
        pb_cpp = PLAYERBOTS_CPP.read_text(encoding="utf-8")

        self.assertIn("static void OnLogout(uint32 lowGuid);", lease_h)
        self.assertIn("static void OnLevelUp(uint32 lowGuid, uint32 newLevel);", lease_h)
        self.assertIn("static LastEnd LastEnded(uint32 lowGuid);", lease_h)
        self.assertIn("static bool HoldsGeneration(", lease_h)
        self.assertIn('#include "CompanionLeaseLogic.h"', lease_cpp)
        self.assertIn("CompanionLeaseLogic::RecordDestOutcome(", lease_cpp)
        self.assertIn("CompanionLeaseLogic::EvaluateHearthEscape(", lease_cpp)
        self.assertIn("bot->IsNonMeleeSpellCast(false)", lease_cpp)
        self.assertIn("st.inFight = bot->IsInCombat();", lease_cpp)
        self.assertIn("st.wasDead = !bot->IsAlive();", lease_cpp)
        self.assertIn("std::max(earliest, st.info.startSec)", lease_cpp)
        self.assertIn("gNextLeaseGeneration.fetch_add(", lease_cpp)
        self.assertIn("bot->StopMoving();", lease_cpp)
        self.assertIn('"hearth-failed"', lease_cpp)
        self.assertIn("CompanionLease::OnLogout(", pb_cpp)
        self.assertIn("CompanionLease::OnLevelUp(", pb_cpp)


if __name__ == "__main__":
    unittest.main()
