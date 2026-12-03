"""Issue #85: short per-node claims for gather farming, and score before the costly danger checks."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

BOT = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src" / "Bot"

HARNESS = r"""
#include <cstdio>
#include "CompanionNodeClaimLogic.h"
#define CHECK(e) if (!(e)) { std::printf("FAIL line %d: %s\n", __LINE__, #e); return 1; }
using namespace CompanionNodeClaim;
int main()
{
    Table t;
    CHECK(!t.ClaimedByOther(10, 1, 100));
    CHECK(t.Claim(10, 1, 100));                       // companion 1 claims node 10
    CHECK(t.ClaimedByOther(10, 2, 150));              // visible to companion 2
    CHECK(!t.ClaimedByOther(10, 1, 150));             // not to its owner
    CHECK(!t.Claim(10, 2, 150));                      // companion 2 cannot take it
    CHECK(t.Claim(11, 2, 150));                       // so it takes a different node
    // one claim per companion: moving to node 12 frees node 10
    CHECK(t.Claim(12, 1, 160) && !t.ClaimedByOther(10, 2, 160) && t.ClaimedByOther(12, 2, 160));
    // a claim expires by itself: a dead or lost companion does not block the node
    CHECK(t.ClaimedByOther(12, 2, 160 + CLAIM_SECONDS - 1));
    CHECK(!t.ClaimedByOther(12, 2, 160 + CLAIM_SECONDS));
    CHECK(t.Claim(12, 2, 160 + CLAIM_SECONDS));      // and another companion may take it over
    // pruning drops expired claims and keeps live ones; owners can claim again after
    t.Prune(160 + CLAIM_SECONDS);
    CHECK(t.Size() >= 1);
    t.Prune(100000);
    CHECK(t.Size() == 0 && t.Claim(10, 1, 100000));
    // releasing frees the node, and releasing a stale owner does not remove a newer claim
    t.Release(1);
    CHECK(!t.ClaimedByOther(10, 2, 100001) && t.Size() == 0);
    CHECK(t.Claim(20, 3, 5) && t.Claim(20, 4, 5 + CLAIM_SECONDS));
    t.Release(3);
    CHECK(t.ClaimedByOther(20, 3, 5 + CLAIM_SECONDS + 1));
    // many companions, same need, same cluster: each ends on a different node
    Table cluster;
    unsigned picked[5] = {0, 0, 0, 0, 0};
    for (unsigned c = 0; c < 5; ++c)
        for (unsigned node = 1; node <= 5; ++node)
            if (cluster.Claim(node, 100 + c, 50)) { picked[c] = node; break; }
    for (unsigned a = 0; a < 5; ++a)
        for (unsigned b = a + 1; b < 5; ++b)
            CHECK(picked[a] != 0 && picked[a] != picked[b]);
    return 0;
}
"""


class NodeClaimTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(
                ["g++", "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(exe)],
                capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout)

    def test_gather_scan_uses_claims_and_scores_first(self):
        craft = (BOT / "CompanionCraft.cpp").read_text()
        self.assertIn('#include "CompanionNodeClaimLogic.h"', craft)
        scan = craft[craft.index("CompanionCraft::Place CompanionCraft::NextGatherSpot"):
                     craft.index("CompanionCraft::Offer CompanionCraft::EvaluateGatherFarm")]
        # the score is computed and sorted before any costly check (Issue #49 sort-by-score-first + early-exit)
        score = scan.index("SelectFirstPassingByScore")
        for costly in ("gNodeClaims.ClaimedByOther(", "CompanionLease::MayTry(", "IsZoneTooDangerous(",
                       "NeedsLegs(", "IsPathTooDangerous("):
            self.assertLess(score, scan.index(costly), costly)
        # the chosen node is claimed under the claim lock
        self.assertIn("gNodeClaims.Claim(best.spawnId, low, nowSec)", scan)
        self.assertEqual(scan.count("std::lock_guard<std::mutex> lock(gClaimMutex);"), 2)
        # all three guards still apply to every candidate that reaches selection
        for guard in ("IsZoneTooDangerous(bot, cand.zone)", "NeedsLegs(bot, mapId, sp->x, sp->y, sp->z, cand.zone)",
                      "IsPathTooDangerous(bot, mapId, sp->x, sp->y, sp->z)"):
            self.assertIn(guard, scan)

    def test_fishing_guards_apply_to_every_spot(self):
        # issue item 1 was fixed in #100; guard against regression
        craft = (BOT / "CompanionCraft.cpp").read_text()
        fish = craft[craft.index("CompanionCraft::Offer CompanionCraft::EvaluateFish"):
                     craft.index("CompanionCraft::Place CompanionCraft::NextGatherSpot")]
        guard = fish.index("IsZoneTooDangerous(bot, hz)")
        self.assertLess(fish.index("SelectFirstPassingByScore"), guard)
        before = fish[:guard]
        self.assertNotIn("if (isSagePool)\n        {\n            uint32 const hz", before)
        for g in ("NeedsLegs(", "IsPathTooDangerous("):
            self.assertIn(g, fish[guard:guard + 400])

    def test_batch_clamp_has_ordered_bounds(self):
        # issue item 4 was fixed in #100; guard against regression
        craft = (BOT / "CompanionCraft.cpp").read_text()
        self.assertNotIn("std::clamp(x, cfgBatch, 80u)", craft)
        self.assertNotRegex(craft, r"std::clamp\([^;]*cfgBatch, 80u\)")


if __name__ == "__main__":
    unittest.main()
