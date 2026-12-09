"""Verification tests for lazy, lock-free FarSpawns in CompanionDuty.cpp (P3 #256)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DUTY_CPP = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionDuty.cpp"

CPP_EQUIV = r"""
#include <algorithm>
#include <cassert>
#include <iostream>
#include <vector>

struct Spot {
    int id;
    float dist;
    bool hostile;
    bool pathDangerous;
    bool canTeach;
    bool isClassTrainer;
};

static int eagerPick(std::vector<Spot> const& all, bool checkFurtherClass, int maxChecks, int& pathCalls) {
    std::vector<Spot const*> allowed;
    for (auto const& s : all) {
        if (s.hostile) continue;
        ++pathCalls;
        if (s.pathDangerous) continue;
        allowed.push_back(&s);
    }
    std::sort(allowed.begin(), allowed.end(), [](Spot const* a, Spot const* b) { return a->dist < b->dist; });
    for (size_t i = 0; i < allowed.size() && static_cast<int>(i) < maxChecks; ++i)
        if (allowed[i]->canTeach) return allowed[i]->id;
    if (checkFurtherClass)
        for (size_t i = maxChecks; i < allowed.size(); ++i)
            if (allowed[i]->isClassTrainer && allowed[i]->canTeach) return allowed[i]->id;
    return -1;
}

static int lazyPick(std::vector<Spot> const& all, bool checkFurtherClass, int maxChecks, int& pathCalls) {
    std::vector<Spot const*> cheap;
    for (auto const& s : all)
        if (!s.hostile) cheap.push_back(&s);
    std::sort(cheap.begin(), cheap.end(), [](Spot const* a, Spot const* b) { return a->dist < b->dist; });
    int allowedChecked = 0;
    for (Spot const* s : cheap) {
        if (allowedChecked < maxChecks) {
            ++pathCalls;
            if (s->pathDangerous) continue;
            ++allowedChecked;
            if (s->canTeach) return s->id;
        } else if (checkFurtherClass) {
            if (s->isClassTrainer && s->canTeach) {
                ++pathCalls;
                if (!s->pathDangerous) return s->id;
            }
        } else {
            break;
        }
    }
    return -1;
}

int main() {
    std::vector<Spot> spots;
    for (int i = 0; i < 500; ++i) {
        Spot s;
        s.id = i;
        s.dist = static_cast<float>((i * 73) % 5000 + 100);
        s.hostile = (i % 5 == 0);
        s.pathDangerous = (i % 7 == 0);
        s.isClassTrainer = (i % 40 == 1);
        s.canTeach = (i == 241); // far class trainer (non-hostile, safe path)
        spots.push_back(s);
    }
    int eagerCalls = 0, lazyCalls = 0;
    int e = eagerPick(spots, true, 8, eagerCalls);
    int l = lazyPick(spots, true, 8, lazyCalls);
    assert(e == l && e == 241);
    assert(lazyCalls * 20 < eagerCalls); // >95% reduction in IsPathTooDangerous calls
    std::cout << "LAZY_FAR_SPAWNS_PASS eager=" << eagerCalls << " lazy=" << lazyCalls << "\n";
    return 0;
}
"""


class LazyFarSpawnsTests(unittest.TestCase):
    def test_wiring_and_no_mutex_around_path_danger(self) -> None:
        text = DUTY_CPP.read_text(encoding="utf-8")
        self.assertIn("FarSpawnsCheap(", text)
        self.assertIn("FarSpawnAllowed(", text)
        self.assertNotIn("FarSpawns(Player* bot", text)
        # Ensure IsPathTooDangerous is inside FarSpawnAllowed, not inside FarSpawnsCheap
        cheap_start = text.index("FarSpawnsCheap(Player* bot")
        allowed_start = text.index("bool FarSpawnAllowed(Player* bot")
        cheap_body = text[cheap_start:allowed_start]
        self.assertNotIn("IsPathTooDangerous", cheap_body)
        self.assertNotIn("CompanionLease::MayTry", cheap_body)

    def test_cpp17_equivalence_and_predicate_reduction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t.cpp"
            exe = Path(tmp) / "t"
            src.write_text(CPP_EQUIV, encoding="utf-8")
            res = subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", str(src), "-o", str(exe)],
                capture_output=True, text=True,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertIn("LAZY_FAR_SPAWNS_PASS", run.stdout)


if __name__ == "__main__":
    unittest.main()
