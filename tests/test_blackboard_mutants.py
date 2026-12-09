"""Mutation tests: each mutant breaks CompanionPartyBlackboardLogic.h in one place. The independent oracles
(tests/blackboard_oracle.py) must detect every one. The differential test against the Python reference is NOT used,
because the reference shares the structure of the implementation and would copy most of these defects.

Equivalent mutants (no observable change) are listed in EQUIVALENT and are not counted as survivors.
"""
from __future__ import annotations

import random
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import blackboard_oracle as O  # noqa: E402
import test_blackboard_oracle as T  # noqa: E402

HDR = ROOT / "mod-playerbots-companions" / "src" / "Bot" / "CompanionPartyBlackboardLogic.h"

MUTANTS = [
    ("kill-order-reversed", "if (a.score != b.score) return a.score > b.score;", "if (a.score != b.score) return a.score < b.score;"),
    ("interrupt-cooldown-ignored", "if (detail::After(m.interruptReadyMs, c.endMs - cfg.reactionMs))", "if (false)"),
    ("interrupter-double-booked", "intTaken[best] = true;", ""),
    ("interrupt-range-ignored", "!detail::InRange(m.x, m.y, en->x, en->y, m.interruptRange)", "false"),
    ("interrupt-reaction-window-off-by-one", "if (!detail::After(c.endMs, now + cfg.reactionMs))", "if (c.endMs < now + cfg.reactionMs)"),
    ("expired-rules-active-again (D3)", "if (r.untilMs != 0 && !detail::After(r.untilMs, now))", "if (false)"),
    ("tank-healer-for-dead-tank (D4)", "in.mainTankId != NO_ID && liveTank && liveTank->alive", "in.mainTankId != NO_ID"),
    ("protect-dead-member (D8)", "if (!pm || !pm->alive)", "if (false)"),
    ("rule-move-into-hazard (D7)", "if (nhz > 0 && PointInHazard(out, in, hz.data(), nhz, x, y, margin))", "if (false)"),
    ("two-moves-per-member (D6)", "if (hasMove[k] || !std::isfinite(x) || !std::isfinite(y))", "if (!std::isfinite(x) || !std::isfinite(y))"),
    ("nan-accepted-as-in-range (D2)", "return range >= 0.0 && Dist2(ax, ay, bx, by) <= range * range;", "return !(Dist2(ax, ay, bx, by) > range * range);"),
    ("threat-boundary-off-by-one", "if (ratio >= limit)", "if (ratio > limit)"),
    ("taunt-boundary-off-by-one", "if (ratio >= 1000 || t.tankThreat == 0)", "if (ratio > 1000 || t.tankThreat == 0)"),
    ("triage-floor-off-by-one", "if (deficit < static_cast<std::int64_t>(cfg.healFloorPermille) && !critical && !vulnerable)", "if (deficit <= static_cast<std::int64_t>(cfg.healFloorPermille) && !critical && !vulnerable)"),
    ("cc-on-tank-allowed", "if (!m.alive || ccTaken[i] || m.role == Role::Tank ||", "if (!m.alive || ccTaken[i] ||"),
    ("cc-cooldown-ignored", "if (detail::After(m.ccReadyMs, now))", "if (false)"),
    ("hazard-margin-dropped", "double const r = hz[i].radius + marginYards;", "double const r = hz[i].radius;"),
    ("clock-wrap-unsafe-after (D9)", "return static_cast<std::int32_t>(t - now) > 0;", "return t > now;"),
    ("out-of-mana-healer-usable", "if (m.maxMana > 0 && m.manaPct == 0)\n            continue;   // out of mana: cannot heal", ""),
    ("crowd-controlled-enemy-in-kill-order", "if (ccd && e.ccBreaksOnDamage)", "if (false)"),
]
EQUIVALENT = []   # none identified: every listed mutant changed observable behaviour on the corpus


def corpus():
    rng = random.Random(99)
    cases = []
    for n in (5, 10, 25, 40):
        cases += O.gen_cases(31337, n, 250)
    cases += O.boundary_cases()
    return cases, rng


class Mutants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not T.CXX:
            raise unittest.SkipTest("no C++ compiler")
        cls.cases, cls.rng = corpus()
        cls.nonfinite = O.nonfinite_variants(O.gen_cases(5, 10, 200) + O.gen_cases(6, 25, 200), random.Random(5))
        cls.base_exe = T.build_driver()
        cls.killed = []
        cls.t0 = time.time()

    @classmethod
    def tearDownClass(cls):
        print(f"[mutants] killed {len(cls.killed)}/{len(MUTANTS)} in {time.time() - cls.t0:.0f}s: {cls.killed}",
              file=sys.stderr)

    def detect(self, exe):
        """Return the name of the first oracle family that rejects this build, or None."""
        for tag, cs in (("invariant", self.cases), ("invariant-nonfinite", self.nonfinite)):
            for c, o in zip(cs, O.run_driver(exe, cs)):
                if O.check(c, o):
                    return tag
        if O.meta_mismatches(exe, self.cases, random.Random(1)):
            return "metamorphic"
        return None

    def test_baseline_is_clean(self):
        self.assertIsNone(self.detect(self.base_exe))

    def test_every_mutant_is_killed_by_an_oracle(self):
        survivors = []
        for name, old, new in MUTANTS:
            src = HDR.read_text()
            self.assertEqual(src.count(old), 1, f"mutation site for {name} not unique: {src.count(old)}")
            tmp = Path(tempfile.mkdtemp(prefix="bbmut_"))
            (tmp / HDR.name).write_text(src.replace(old, new))
            exe = T.build_driver(T.SRC, tmp, tmp / "drv", strict=False)
            how = self.detect(exe)
            shutil.rmtree(tmp, ignore_errors=True)
            if how is None:
                survivors.append(name)
            else:
                type(self).killed.append(f"{name}:{how}")
        self.assertEqual(survivors, [], "surviving mutants (oracle gap)")
        self.assertGreaterEqual(len(MUTANTS), 8)


if __name__ == "__main__":
    unittest.main()
