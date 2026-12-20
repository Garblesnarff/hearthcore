"""#356: a bot-only tank that rejects a far pull target for its path must block that target for the set-aside window.

Source-level wiring check: the block must sit inside the far-pull rejection branch, be gated on bot-only coop
(authCoop), and go through the same gUnreachable table that PullBlocked() reads for every pull list.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEAD = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy" / "CompanionLeadStrategy.cpp"


class TestCoopNoPathBlock356(unittest.TestCase):
    def setUp(self) -> None:
        self.src = LEAD.read_text(encoding="utf-8")

    def _reject_branch(self) -> str:
        start = self.src.index("CompanionPullReadinessLogic::ShouldRejectFarPullPath(ownerGrouped, authCoop,")
        end = self.src.index("Movement::PointsArray const& points = path.GetPath();", start)
        return self.src[start:end]

    def test_rejected_far_target_is_blocked_for_bot_only_coop(self) -> None:
        branch = self._reject_branch()
        self.assertRegex(branch, r"if \(authCoop\)\s*\{")
        self.assertIn("gUnreachable.Block(bot->GetGUID().GetCounter(), candidate->GetGUID().GetRawValue(),", branch)
        self.assertIn("std::lock_guard<std::mutex> lock(gUnreachableMutex);", branch)
        self.assertIn("coop_nopath_block", branch)
        # The block must come before the continue that skips this candidate.
        self.assertLess(branch.index("gUnreachable.Block("), branch.rindex("continue;"))

    def test_pull_lists_still_consult_the_same_table(self) -> None:
        # The fix relies on PullBlocked() reading gUnreachable; keep that link.
        m = re.search(r"bool PullBlocked\(Player\* bot, Unit\* unit\)\s*\{(.*?)\n\}", self.src, re.S)
        self.assertIsNotNone(m)
        self.assertIn("gUnreachable.Blocked(", m.group(1))


if __name__ == "__main__":
    unittest.main()
