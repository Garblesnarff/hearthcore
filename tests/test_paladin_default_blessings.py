"""Compiled C++17 unit tests & wiring checks for Paladin default blessing rule (Wisdom for mana, Kings else)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestPaladinDefaultBlessings(unittest.TestCase):
    def test_compiled_blessing_rule(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <cstring>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

int main() {
    // 1. Target has mana -> Blessing of Wisdom
    assert(std::strcmp(SelectDefaultPaladinBlessing(true, true, true, true), "blessing of wisdom") == 0);
    // Low-level Paladin without Wisdom -> fallback Kings -> Might
    assert(std::strcmp(SelectDefaultPaladinBlessing(true, false, true, true), "blessing of kings") == 0);
    assert(std::strcmp(SelectDefaultPaladinBlessing(true, false, false, true), "blessing of might") == 0);
    assert(std::strcmp(SelectDefaultPaladinBlessing(true, false, false, false), "") == 0);

    // 2. Target has NO mana (Warrior, Rogue, DK) -> Blessing of Kings (fallback Might if untalented)
    assert(std::strcmp(SelectDefaultPaladinBlessing(false, true, true, true), "blessing of kings") == 0);
    assert(std::strcmp(SelectDefaultPaladinBlessing(false, true, false, true), "blessing of might") == 0);
    assert(std::strcmp(SelectDefaultPaladinBlessing(false, true, false, false), "") == 0);
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_bless.cpp"
            exe = Path(tmp) / "t_bless"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_compiled_blessing_overlay_lifecycle(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <set>
#include <string>
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

static void apply_diff(std::set<std::string>& strats, PaladinBlessingOverlayDiff const& d) {
    for (auto const& r : d.remove) strats.erase(r);
    for (auto const& a : d.add) strats.insert(a);
}

int main() {
    // 1. Random Paladin enters dungeon with stock bmight + bdps (no companion class nc).
    {
        std::set<std::string> strats = {"tank", "bmight", "bdps", "baoe"};
        PaladinBlessingOverlayState st;
        auto has = [&](char const* s) { return strats.count(s) > 0; };

        auto d1 = StepPaladinBlessingOverlay(st, true, true, has);
        apply_diff(strats, d1);
        assert(st.active && st.addedCompanionNc);
        assert(strats.count("companion class nc") == 1);
        assert(strats.count("bmight") == 0);
        assert(strats.count("bdps") == 0);
        assert(strats.count("tank") == 1 && strats.count("baoe") == 1);

        // Idempotent while staying in dungeon: no strategy churn.
        auto d2 = StepPaladinBlessingOverlay(st, true, true, has);
        assert(d2.add.empty() && d2.remove.empty());

        // Leaving dungeon removes companion class nc and restores *exact* disabled stock strategies.
        auto d3 = StepPaladinBlessingOverlay(st, false, true, has);
        apply_diff(strats, d3);
        assert(!st.active && !st.addedCompanionNc && st.disabledStock.empty());
        assert(strats.count("companion class nc") == 0);
        assert(strats.count("bmight") == 1 && strats.count("bdps") == 1);
        assert(strats.count("bkings") == 0 && strats.count("bwisdom") == 0);
    }

    // 2. Random Paladin that already had "companion class nc" keeps it on exit.
    {
        std::set<std::string> strats = {"companion class nc", "bkings"};
        PaladinBlessingOverlayState st;
        auto has = [&](char const* s) { return strats.count(s) > 0; };

        apply_diff(strats, StepPaladinBlessingOverlay(st, true, true, has));
        assert(!st.addedCompanionNc);
        assert(strats.count("bkings") == 0);

        apply_diff(strats, StepPaladinBlessingOverlay(st, false, true, has));
        assert(strats.count("companion class nc") == 1);
        assert(strats.count("bkings") == 1);
    }

    // 3. Non-Aldric companion Paladin (manageCompanionNc=false): strips stock while grouped, restores on leave.
    {
        std::set<std::string> strats = {"companion class nc", "bwisdom", "bsanc"};
        PaladinBlessingOverlayState st;
        auto has = [&](char const* s) { return strats.count(s) > 0; };

        apply_diff(strats, StepPaladinBlessingOverlay(st, true, false, has));
        assert(strats.count("companion class nc") == 1);
        assert(strats.count("bwisdom") == 0 && strats.count("bsanc") == 0);

        apply_diff(strats, StepPaladinBlessingOverlay(st, false, false, has));
        assert(strats.count("companion class nc") == 1);
        assert(strats.count("bwisdom") == 1 && strats.count("bsanc") == 1);
        assert(strats.count("bmight") == 0);
    }

    // 4. Inactive exit is a no-op.
    {
        std::set<std::string> strats = {"bmight"};
        PaladinBlessingOverlayState st;
        auto has = [&](char const* s) { return strats.count(s) > 0; };
        auto d = StepPaladinBlessingOverlay(st, false, true, has);
        assert(d.add.empty() && d.remove.empty());
    }

    // 5. Manual chat strategy command (co/nc -> Save) while overlay is active:
    //    Suspend restores stock & removes companion class nc before Save; Resume re-applies cleanly.
    {
        std::set<std::string> strats = {"tank", "bmight", "baoe"};
        PaladinBlessingOverlayState st;
        auto has = [&](char const* s) { return strats.count(s) > 0; };

        // Enter dungeon overlay
        apply_diff(strats, StepPaladinBlessingOverlay(st, true, true, has));
        assert(strats.count("companion class nc") == 1 && strats.count("bmight") == 0);

        // Suspend before HandleCommand (co +threat -> PlayerbotRepository::Save)
        apply_diff(strats, StepPaladinBlessingOverlay(st, false, true, has));
        assert(strats.count("companion class nc") == 0 && strats.count("bmight") == 1);
        strats.insert("threat");  // manual command mutation
        std::set<std::string> const dbSnapshot = strats;
        assert(dbSnapshot.count("bmight") == 1 && dbSnapshot.count("companion class nc") == 0);

        // Resume after HandleCommand
        apply_diff(strats, StepPaladinBlessingOverlay(st, true, true, has));
        assert(strats.count("companion class nc") == 1 && strats.count("bmight") == 0 && strats.count("threat") == 1);

        // Leave dungeon -> exact restore including manual "threat"
        apply_diff(strats, StepPaladinBlessingOverlay(st, false, true, has));
        assert(strats == dbSnapshot);
    }

    // 6a. Stock off, no overlay entry, not grouped, empty list (wantActive=false) -> nothing changes (same as master).
    {
        std::set<std::string> strats = {"companion class nc", "baoe"};
        PaladinBlessingOverlayState st;  // inactive, no remembered state
        auto has = [&](char const* s) { return strats.count(s) > 0; };

        auto d = StepPaladinBlessingOverlay(st, false, false, has);
        assert(d.add.empty() && d.remove.empty());
        assert(strats.size() == 2 && strats.count("bkings") == 0 && strats.count("bmight") == 0);
    }

    // 6b. Aldric ungrouped (non-empty Blessings list -> wantActive=true, manageCompanionNc=false) ->
    //     removes stock blessings (matching master's set) without adding/removing companion class nc.
    {
        std::set<std::string> strats = {"companion class nc", "bmight", "bwisdom", "bkings", "bsanc", "baoe"};
        PaladinBlessingOverlayState st;
        auto has = [&](char const* s) { return strats.count(s) > 0; };

        apply_diff(strats, StepPaladinBlessingOverlay(st, true, false, has));
        assert(strats.count("companion class nc") == 1 && strats.count("baoe") == 1);
        assert(strats.count("bmight") == 0 && strats.count("bwisdom") == 0 &&
               strats.count("bkings") == 0 && strats.count("bsanc") == 0);
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_overlay.cpp"
            exe = Path(tmp) / "t_overlay"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(
                ["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{header_dir}", str(src), "-o", str(exe)],
                check=True,
            )
            subprocess.run([str(exe)], check=True)

    def test_blessing_wiring(self) -> None:
        cls = (MIRROR / "src" / "Ai" / "Base" / "Strategy" / "CompanionClassStrategy.cpp").read_text(encoding="utf-8")
        self.assertIn("SelectDefaultPaladinBlessing(", cls)
        self.assertIn("FindDefaultGroupBlessingWork(", cls)
        self.assertIn("HasFreshBlessingFromAnyone(", cls)
        self.assertIn("botAI->GetAura(spell, unit, false)", cls)
        self.assertIn('botAI->GetAura("greater " + spell, unit, false)', cls)
        self.assertIn("botAI->CanCastSpell(spell, member)", cls)
        self.assertIn("ApplyPaladinBlessingOverlay(", cls)
        self.assertIn("gPaladinBlessingOverlay.erase(lowGuid)", cls)
        self.assertIn("class BlessingTrigger : public ClassTrigger", cls)
        self.assertNotIn("SyncRandomPaladinDungeonBlessing", cls)
        # Aldric explicit list runs before default group fallback.
        idx_explicit = cls.index('PerCompanionOption(bot, "Blessings", DEFAULT_ALDRIC_BLESSINGS)')
        idx_fallback = cls.index("return FindDefaultGroupBlessingWork(botAI, bot, recastMs, seen);")
        self.assertLess(idx_explicit, idx_fallback)


if __name__ == "__main__":
    unittest.main()
