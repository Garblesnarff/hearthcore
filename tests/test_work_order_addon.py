"""Tests for the 2-way HearthguardOrders WoW 3.3.5a addon and server-side HGOrders protocol."""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
SCRIPT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Script"
ADDON_DIR = ROOT / "addons" / "HearthguardOrders"

CPP_HARNESS = r"""
#include <cassert>
#include <iostream>
#include <string>

#include "CompanionWorkOrderLogic.h"

using namespace CompanionWorkOrderLogic;

int main()
{
    // 1. Non-addon language or wrong prefix -> not matched
    {
        auto r1 = ParseAddonRequest(0, "HGOrders\tLIST");
        assert(!r1.matchedPrefix && !r1.valid);
        auto r2 = ParseAddonRequest(LANG_ADDON_WIRE, "OtherAddon\tLIST");
        assert(!r2.matchedPrefix && !r2.valid);
    }

    // 2. Valid LIST, CLAIM, UNCLAIM, DONE
    {
        auto l = ParseAddonRequest(LANG_ADDON_WIRE, "HGOrders\tLIST");
        assert(l.matchedPrefix && l.valid && l.cmd == AddonCmd::List && l.orderId == 0);

        auto c = ParseAddonRequest(LANG_ADDON_WIRE, "HGOrders\tCLAIM|1814");
        assert(c.matchedPrefix && c.valid && c.cmd == AddonCmd::Claim && c.orderId == 1814);

        auto u = ParseAddonRequest(LANG_ADDON_WIRE, "HGOrders\tUNCLAIM|1814");
        assert(u.matchedPrefix && u.valid && u.cmd == AddonCmd::Unclaim && u.orderId == 1814);

        auto d = ParseAddonRequest(LANG_ADDON_WIRE, "HGOrders\tDONE|1814");
        assert(d.matchedPrefix && d.valid && d.cmd == AddonCmd::Done && d.orderId == 1814);
    }

    // 3. Malformed / injection / zero / negative IDs rejected cleanly
    {
        for (char const* bad : {
                 "HGOrders\tCLAIM|0",
                 "HGOrders\tCLAIM|-5",
                 "HGOrders\tCLAIM|12;DROP TABLE",
                 "HGOrders\tDONE|abc",
                 "HGOrders\tUNKNOWN|10",
                 "HGOrders\tCLAIM|",
             })
        {
            auto r = ParseAddonRequest(LANG_ADDON_WIRE, bad);
            assert(r.matchedPrefix && !r.valid);
        }
    }

    // 4. Wire formatting stays within 240-byte WoW 3.3.5a addon message budget and strips separators
    {
        WorkOrderWireRow row;
        row.id = 1814;
        row.status = "open";
        row.itemEntry = 41106;
        row.quantity = 1;
        row.requesterName = "Quis";
        row.crafterName = "";
        row.story = std::string(300, 'x') + "|bad\tstory\nline";
        std::string wire = FormatOrderRow(row);
        assert(wire.size() + std::string(ADDON_PREFIX).size() + 1 <= MAX_ADDON_WIRE_BYTES);
        assert(wire.find('\t') == std::string::npos);
        assert(wire.find('\n') == std::string::npos);
        assert(wire.rfind("ROW|1814|open|41106|1|Quis||", 0) == 0);
    }

    // 5. ACK formatting
    {
        std::string ack = FormatAddonAck("DONE", 1814, true, "delivered");
        assert(ack == "ACK|DONE|1814|ok|delivered");
    }

    // 6. The row after the UPDATE decides the answer
    {
        assert(JudgeAddonResult(AddonCmd::Claim, "claimed", 7, 7, "Wonky").ok);
        auto lost = JudgeAddonResult(AddonCmd::Claim, "claimed", 9, 7, "Kelda");
        assert(!lost.ok && lost.text == "already claimed by Kelda");
        assert(JudgeAddonResult(AddonCmd::Unclaim, "open", 0, 7, "").ok);
        assert(JudgeAddonResult(AddonCmd::Done, "delivered", 7, 7, "Wonky").ok);
        assert(!JudgeAddonResult(AddonCmd::Done, "claimed", 9, 7, "Kelda").ok);
        assert(!JudgeAddonResult(AddonCmd::Done, "delivered", 9, 7, "Kelda").ok);
        assert(!JudgeAddonResult(AddonCmd::Claim, "expired", 0, 7, "").ok);
    }

    std::cout << "WORK_ORDER_ADDON_OK\n";
    return 0;
}
"""


class TestWorkOrderAddon(unittest.TestCase):
    def test_cpp17_addon_protocol(self) -> None:
        gpp = shutil.which("g++")
        self.assertIsNotNone(gpp, "g++ required")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test_addon.cpp"
            exe = Path(tmp) / "test_addon"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            comp = subprocess.run(
                [gpp, "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(exe)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(comp.returncode, 0, f"Compile failed:\n{comp.stderr}")
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, f"Run failed:\n{run.stderr}")
            self.assertEqual(run.stdout.strip(), "WORK_ORDER_ADDON_OK")

    def test_server_wiring_and_addon_files(self) -> None:
        life_cpp = (BOT_DIR / "CompanionLife.cpp").read_text(encoding="utf-8")
        pb_cpp = (SCRIPT_DIR / "Playerbots.cpp").read_text(encoding="utf-8")
        self.assertIn("CompanionLife::HandleWorkOrderAddonMessage", life_cpp)
        self.assertIn("CompanionLife::HandleWorkOrderAddonMessage", pb_cpp)
        self.assertIn("sCompanionBotMgr.IsCompanion(player)", life_cpp)

        toc = (ADDON_DIR / "HearthguardOrders.toc").read_text(encoding="utf-8")
        lua = (ADDON_DIR / "HearthguardOrders.lua").read_text(encoding="utf-8")
        self.assertIn("## Interface: 30300", toc)
        self.assertIn("HearthguardOrders.lua", toc)
        mail_cpp = (BOT_DIR / "CompanionMail.cpp").read_text(encoding="utf-8")
        subject = re.search(r'WORK_ORDER_SUBJECT = "([^"]+)"', mail_cpp).group(1)
        self.assertIn(f'local MAIL_SUBJECT = "{subject}"', lua)
        self.assertIn("SendMailSubjectEditBox:SetText(MAIL_SUBJECT)", lua)
        self.assertIn("status = 'open' OR (status = 'claimed' AND crafter_guid = {})", life_cpp)
        for token in ('local PREFIX = "HGOrders"', "SendAddonMessage", '"LIST"', '"CLAIM|"', '"UNCLAIM|"', '"DONE|"'):
            self.assertIn(token, lua)


if __name__ == "__main__":
    unittest.main()
