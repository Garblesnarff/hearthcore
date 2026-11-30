import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src"

HARNESS = r"""
#include <cassert>
#include <set>
#include "CompanionElixirLogic.h"
using namespace CompanionElixir;
int main()
{
    std::set<std::uint32_t> bags, bank{2454, 2457, 5997, 2458, 3382, 20745, 20744};
    auto carried = [&](std::uint32_t i) { return bags.count(i) > 0; };
    auto banked = [&](std::uint32_t i) { return bank.count(i) > 0; };
    // tank: strength battle elixir, defence guardian elixir, no oil without a weapon role
    assert(Pick(Slot::Battle, R(Role::Tank), 20, carried, banked) == 2454);
    assert(Pick(Slot::Guardian, R(Role::Tank), 20, carried, banked) == 5997);
    assert(Pick(Slot::Weapon, R(Role::Tank), 34, carried, banked) == 0);
    // agility user takes agility, falls back to fortitude as guardian
    assert(Pick(Slot::Battle, R(Role::Agility), 34, carried, banked) == 2457);
    assert(Pick(Slot::Guardian, R(Role::Agility), 34, carried, banked) == 2458);
    // healer: mana oil from level 20 only, never wizard oil
    assert(Pick(Slot::Weapon, R(Role::Healer), 34, carried, banked) == 20745);
    assert(Pick(Slot::Weapon, R(Role::Healer), 19, carried, banked) == 0);
    assert(Pick(Slot::Weapon, R(Role::Caster), 19, carried, banked) == 20744);
    // no battle elixir for casters
    assert(Pick(Slot::Battle, R(Role::Caster), 60, carried, banked) == 0);
    // a carried item beats a better banked one
    bank.insert(3391); bags.insert(2454);
    assert(Pick(Slot::Battle, R(Role::Strength), 34, carried, banked) == 2454);
    bags.clear();
    assert(Pick(Slot::Battle, R(Role::Strength), 34, carried, banked) == 3391);
    assert(WantedCount(Slot::Weapon) == 1 && WantedCount(Slot::Guardian) == 2);
    return 0;
}
"""


class ElixirChoiceTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_rules(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(["g++", "-std=c++17", "-Wall", "-Wextra", "-Werror", f"-I{SRC / 'Bot'}", str(src),
                                   "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            self.assertEqual(subprocess.run([str(exe)]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
