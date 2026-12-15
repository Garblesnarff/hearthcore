"""Compiled C++17 tests for two-tier Hunter ammo restock (PR #303)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestHunterUrgentAmmoRestock(unittest.TestCase):
    def test_compiled_hunter_ammo_need_logic(self) -> None:
        header_dir = MIRROR / "src" / "Bot"
        cpp = r"""
#include <cassert>
#include <cmath>
#include "CompanionHunterAmmoLogic.h"
using namespace CompanionHunterAmmo;

static AmmoNeedInput BaseHunter() {
    AmmoNeedInput in;
    in.isHunter = true;
    in.inDungeonOrCoop = false;
    in.moneyCopper = 5000;
    in.haveAmmo = 50;
    in.hasMatchingWeapon = true;
    in.hasRoomForStack = true;
    in.nowSec = 10000;
    in.lastBuyFailSec = 0;
    return in;
}

int main() {
    // 1. < 100 ammo: urgent (160, no travel penalty)
    {
        auto d = EvaluateAmmoNeed(BaseHunter());
        assert(d.needsAmmo && d.urgent && d.ignoreTravelPenalty);
        assert(std::fabs(d.need - kUrgentNeed) < 0.01f);
    }
    // 2. 100..249 ammo: non-urgent (90, normal travel penalty)
    {
        auto in = BaseHunter();
        in.haveAmmo = 150;
        auto d = EvaluateAmmoNeed(in);
        assert(d.needsAmmo && !d.urgent && !d.ignoreTravelPenalty);
        assert(std::fabs(d.need - kNormalNeed) < 0.01f);
    }
    // 3. >= 250 ammo: no need
    {
        auto in = BaseHunter();
        in.haveAmmo = 250;
        auto d = EvaluateAmmoNeed(in);
        assert(!d.needsAmmo && d.need == 0.0f);
    }
    // 4. Recent buy failure (< 1800s): falls back to non-urgent 75 with travel penalty
    {
        auto in = BaseHunter();
        in.haveAmmo = 0;
        in.lastBuyFailSec = in.nowSec - 600;
        auto d = EvaluateAmmoNeed(in);
        assert(d.needsAmmo && !d.urgent && !d.ignoreTravelPenalty);
        assert(std::fabs(d.need - kFallbackNeed) < 0.01f);
    }
    // 5. After 1800s cooldown expires: urgent resumes
    {
        auto in = BaseHunter();
        in.haveAmmo = 0;
        in.lastBuyFailSec = in.nowSec - kFailCooldownSec;
        auto d = EvaluateAmmoNeed(in);
        assert(d.needsAmmo && d.urgent && d.ignoreTravelPenalty);
    }
    // 6. No room for stack: no need (prevents 200/200 full-bag loop)
    {
        auto in = BaseHunter();
        in.haveAmmo = 200;
        in.hasRoomForStack = false;
        auto d = EvaluateAmmoNeed(in);
        assert(!d.needsAmmo);
    }
    // 7. Insufficient copper (< 20): no need
    {
        auto in = BaseHunter();
        in.moneyCopper = 10;
        auto d = EvaluateAmmoNeed(in);
        assert(!d.needsAmmo);
    }
    // 8. In dungeon or bot-only coop group: never leave run for ammo
    {
        auto in = BaseHunter();
        in.inDungeonOrCoop = true;
        auto d = EvaluateAmmoNeed(in);
        assert(!d.needsAmmo);
    }
    // 9. DidAmmoPurchaseFail: only true when wantedAmmo && vendorSellsMatchingAmmo && ammoBought == 0
    {
        assert(DidAmmoPurchaseFail(true, true, 0));
        assert(!DidAmmoPurchaseFail(true, false, 0));   // non-ammo vendor must NOT fail or cool down
        assert(!DidAmmoPurchaseFail(true, true, 200));  // bought ammo -> success
        assert(!DidAmmoPurchaseFail(false, true, 0));   // did not want ammo
    }
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "t_ammo.cpp"
            exe = Path(tmp) / "t_ammo"
            src.write_text(cpp, encoding="utf-8")
            subprocess.run(["g++", "-std=c++17", f"-I{header_dir}", str(src), "-o", str(exe)], check=True)
            subprocess.run([str(exe)], check=True)

    def test_duty_cpp_wiring(self) -> None:
        src = (MIRROR / "src" / "Bot" / "CompanionDuty.cpp").read_text(encoding="utf-8")
        self.assertIn("CompanionHunterAmmo::EvaluateAmmoNeed(ain)", src)
        self.assertIn("CompanionHunterAmmo::DidAmmoPurchaseFail(wantedAmmo, vendorSellsAmmo, ammoBought)", src)
        self.assertIn("if (!chosenVendor && ammoDec.urgent)", src)
        self.assertIn("HasRoomForMoreAmmo(bot, wantAmmoSub)", src)
        self.assertIn("ammoBuyFailedAt", src)
        self.assertIn("return unsold == 0 && !ammoFailed;", src)


if __name__ == "__main__":
    unittest.main()
