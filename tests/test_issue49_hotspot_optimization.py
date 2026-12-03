"""Native C++17 equivalence proof, call-count benchmark, and wiring tests for Issue #49:
Profile and optimize measured native C++ hotspots without reducing gameplay fidelity.
"""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Bot"

CPP_HARNESS = r"""
#include "CompanionHotspotOptLogic.h"

#include <cassert>
#include <cstddef>
#include <cstdint>
#include <iostream>
#include <limits>
#include <random>
#include <vector>

using namespace CompanionHotspotOpt;

struct DummySpawn
{
    uint32_t spawnId;
    bool safe;
};

static void TestExactEquivalenceAndCallReduction()
{
    std::mt19937 rng(494949);
    std::size_t totalLegacyCalls = 0;
    std::size_t totalOptCalls = 0;

    for (int trial = 0; trial < 200; ++trial)
    {
        int const n = 50 + static_cast<int>(rng() % 200);
        std::vector<DummySpawn> spawns;
        std::vector<float> scores;
        spawns.reserve(n);
        scores.reserve(n);
        for (int i = 0; i < n; ++i)
        {
            // Include deliberate score ties (quantized to integers) to verify deterministic tie-breaking.
            float const sc = static_cast<float>(rng() % 60);
            bool const safe = (rng() % 100) < 65;
            spawns.push_back({static_cast<uint32_t>(1000 + i), safe});
            scores.push_back(sc);
        }

        // Legacy linear improving scan: evaluates expensive predicate whenever score < bestScore.
        float bestScore = std::numeric_limits<float>::max();
        DummySpawn const* legacyWinner = nullptr;
        std::size_t legacyCalls = 0;
        for (int i = 0; i < n; ++i)
        {
            if (scores[i] >= bestScore)
                continue;
            ++legacyCalls;
            if (!spawns[i].safe)
                continue;
            bestScore = scores[i];
            legacyWinner = &spawns[i];
        }

        // Optimized sort-by-score-first + early-exit selection.
        std::vector<ScoredCandidate<DummySpawn const*>> cands;
        cands.reserve(n);
        for (int i = 0; i < n; ++i)
            cands.push_back({scores[i], static_cast<std::size_t>(i), &spawns[i]});

        std::size_t optCalls = 0;
        DummySpawn const* const* optWinnerPtr =
            SelectFirstPassingByScore(cands, [](DummySpawn const* sp) { return sp->safe; }, &optCalls);
        DummySpawn const* optWinner = optWinnerPtr ? *optWinnerPtr : nullptr;

        assert(optWinner == legacyWinner);
        totalLegacyCalls += legacyCalls;
        totalOptCalls += optCalls;
    }

    // Empty and all-failing edge cases.
    std::vector<ScoredCandidate<int>> empty;
    std::size_t calls = 99;
    assert(SelectFirstPassingByScore(empty, [](int) { return true; }, &calls) == nullptr);
    assert(calls == 0);

    std::vector<ScoredCandidate<int>> allFail = {{10.0f, 0, 1}, {5.0f, 1, 2}, {1.0f, 2, 3}};
    assert(SelectFirstPassingByScore(allFail, [](int) { return false; }, &calls) == nullptr);
    assert(calls == 3);

    double const ratio = static_cast<double>(totalLegacyCalls) / std::max<std::size_t>(1, totalOptCalls);
    std::cout << "HOTSPOT_PREDICATE_CALLS legacy=" << totalLegacyCalls << " opt=" << totalOptCalls
              << " reduction=" << ratio << "x\n";
    assert(ratio > 2.5);
}

int main()
{
    TestExactEquivalenceAndCallReduction();
    std::cout << "ISSUE49_TESTS_PASS\n";
    return 0;
}
"""


class TestIssue49HotspotOptimization(unittest.TestCase):
    def test_native_cpp17_equivalence_and_reduction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test_issue49.cpp"
            exe = Path(tmp) / "test_issue49"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            compile_res = subprocess.run(
                [
                    "g++",
                    "-std=c++17",
                    "-O2",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    f"-I{BOT_DIR}",
                    str(src),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(compile_res.returncode, 0, f"Compile failed:\n{compile_res.stderr}")
            run_res = subprocess.run([str(exe)], capture_output=True, text=True, check=False)
            self.assertEqual(run_res.returncode, 0, f"Test failed:\n{run_res.stdout}\n{run_res.stderr}")
            self.assertIn("ISSUE49_TESTS_PASS", run_res.stdout)
            self.assertIn("HOTSPOT_PREDICATE_CALLS", run_res.stdout)
            print(run_res.stdout.strip())

    def test_wiring_in_craft_and_duty(self) -> None:
        craft_cpp = (BOT_DIR / "CompanionCraft.cpp").read_text(encoding="utf-8")
        duty_cpp = (BOT_DIR / "CompanionDuty.cpp").read_text(encoding="utf-8")

        self.assertIn("CompanionHotspotOptLogic.h", craft_cpp)
        self.assertGreaterEqual(craft_cpp.count("SelectFirstPassingByScore"), 2)
        self.assertIn("Pre-cache fishing pool zoneId once at index build", craft_cpp)

        self.assertIn("struct EvalBankSnapshot", duty_cpp)
        self.assertIn("BankReady(bot, low, &evalBankSnap)", duty_cpp)
        self.assertIn("BankViewable(bot, &evalBankSnap)", duty_cpp)
        self.assertIn("BankNeedsClearing(bot, &evalBankSnap)", duty_cpp)


if __name__ == "__main__":
    unittest.main()
