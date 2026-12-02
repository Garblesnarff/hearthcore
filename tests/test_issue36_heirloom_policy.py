#!/usr/bin/env python3
"""Compiled C++17 unit tests for Issue #36: slot-aware heirloom preservation & reevaluation policy."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BOT_DIR = REPO_ROOT / "mod-playerbots-companions" / "src" / "Bot"
MGR_CPP = BOT_DIR / "CompanionBotMgr.cpp"
EQUIP_CPP = REPO_ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Actions" / "EquipAction.cpp"

CPP_TEST = r"""
#include <cassert>
#include <iostream>
#include "CompanionHeirloomPolicy.h"

using namespace CompanionHeirloomPolicy;

int main()
{
    PolicyConfig defCfg; // reevalLevel=60, allowUpgradeAtThreshold=false, upgradeMarginPct=15

    // 1. Alternate free slot: Dread Pirate Ring (heirloom) in FINGER1, FINGER2 empty -> ALLOWED into FINGER2!
    {
        std::vector<SlotState> rings = {
            {10, true, true, false, 60.0f},
            {11, false, false, false, 0.0f},
        };
        auto d = EvaluateTransition(rings, nullptr, 15, 20.0f, false, true, defCfg);
        assert(d.allowed);
        assert(d.chosenSlot == 11);
        assert(!d.replacesHeirloom);
    }

    // 2. Alternate non-heirloom slot: FINGER1 heirloom (score 60), FINGER2 green ring (score 20), new ring score 35
    //    -> ALLOWED into FINGER2, FINGER1 heirloom untouched!
    {
        std::vector<SlotState> rings = {
            {10, true, true, false, 60.0f},
            {11, true, false, false, 20.0f},
        };
        auto d = EvaluateTransition(rings, nullptr, 25, 35.0f, false, true, defCfg);
        assert(d.allowed);
        assert(d.chosenSlot == 11);
        assert(!d.replacesHeirloom);
    }

    // 3. Both slots hold protected heirlooms below threshold -> REJECTED!
    {
        std::vector<SlotState> trinkets = {
            {12, true, true, false, 50.0f},
            {13, true, true, false, 45.0f},
        };
        auto d = EvaluateTransition(trinkets, nullptr, 40, 200.0f, false, true, defCfg);
        assert(!d.allowed);
    }

    // 4. Indirect displacement: non-TG 2H weapon into non-heirloom MAINHAND while OFFHAND holds protected heirloom -> BLOCKED!
    {
        std::vector<SlotState> mh = {
            {15, true, false, true, 30.0f},
        };
        SlotState offhandHeirloom{16, true, true, true, 50.0f};
        auto d = EvaluateTransition(mh, &offhandHeirloom, 35, 90.0f, false, true, defCfg);
        assert(!d.allowed);
        assert(d.blockedByIndirectDisplacement);
    }

    // 5. Tank shield exception: shield replaces heirloom weapon in OFFHAND even below threshold!
    {
        std::vector<SlotState> off = {
            {16, true, true, true, 50.0f},
        };
        auto d = EvaluateTransition(off, nullptr, 20, 25.0f, /*tankShieldOffhandException=*/true, false, defCfg);
        assert(d.allowed);
        assert(d.chosenSlot == 16);
        assert(d.replacesHeirloom);
    }

    // 6. Threshold reevaluation OFF by default at Lv 65 -> heirloom still preserved!
    {
        std::vector<SlotState> chest = {
            {4, true, true, false, 100.0f},
        };
        auto d = EvaluateTransition(chest, nullptr, 65, 180.0f, false, true, defCfg);
        assert(!d.allowed);
    }

    // 7. Threshold reevaluation ENABLED at Lv 60+:
    //    - marginal +10% upgrade (below 15% margin) -> REJECTED (protects enchanted heirloom!)
    //    - genuine +25% upgrade at Lv 60 -> ALLOWED!
    //    - genuine +25% upgrade at Lv 59 (below threshold) -> REJECTED!
    {
        PolicyConfig optIn;
        optIn.reevalLevel = 60;
        optIn.allowUpgradeAtThreshold = true;
        optIn.upgradeMarginPct = 15.0f;

        std::vector<SlotState> chest = {
            {4, true, true, false, 100.0f},
        };
        assert(!EvaluateTransition(chest, nullptr, 60, 110.0f, false, true, optIn).allowed);
        assert(!EvaluateTransition(chest, nullptr, 59, 130.0f, false, true, optIn).allowed);
        auto d = EvaluateTransition(chest, nullptr, 60, 125.0f, false, true, optIn);
        assert(d.allowed);
        assert(d.chosenSlot == 4);
        assert(d.replacesHeirloom);
    }

    // 8. Dual-wield: MAINHAND heirloom, OFFHAND non-heirloom -> equips into OFFHAND without touching MAINHAND!
    {
        std::vector<SlotState> dw = {
            {15, true, true, true, 80.0f},
            {16, true, false, true, 30.0f},
        };
        auto d = EvaluateTransition(dw, nullptr, 30, 55.0f, false, true, defCfg);
        assert(d.allowed);
        assert(d.chosenSlot == 16);
        assert(!d.replacesHeirloom);
    }

    std::cout << "HEIRLOOM_POLICY_OK\n";
    return 0;
}
"""


class Issue36HeirloomPolicyTests(unittest.TestCase):
    def test_cpp17_heirloom_policy(self) -> None:
        gpp = shutil.which("g++")
        self.assertIsNotNone(gpp, "g++ required to compile CompanionHeirloomPolicy.h")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test_heirloom.cpp"
            exe = Path(tmp) / "test_heirloom"
            src.write_text(CPP_TEST, encoding="utf-8")
            comp = subprocess.run(
                [gpp, "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(exe)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(comp.returncode, 0, f"Compile failed:\n{comp.stderr}")
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, f"Run failed:\n{run.stderr}")
            self.assertEqual(run.stdout.strip(), "HEIRLOOM_POLICY_OK")

    def test_wiring_in_mgr_and_equip_action(self) -> None:
        mgr = MGR_CPP.read_text(encoding="utf-8")
        eq = EQUIP_CPP.read_text(encoding="utf-8")
        self.assertIn("CompanionHeirloomPolicy::EvaluateTransition", mgr)
        self.assertIn("AiPlayerbot.Companion.HeirloomReevalLevel", mgr)
        self.assertIn("AiPlayerbot.Companion.HeirloomAllowUpgrade", mgr)
        self.assertIn("CanReplaceSlot", eq)


if __name__ == "__main__":
    unittest.main()
