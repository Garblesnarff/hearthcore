"""Independent oracle tests for the party tactical blackboard (CompanionPartyBlackboardLogic.h).

The oracles live in tests/blackboard_oracle.py and share no code with hearthcore/intel/party_blackboard.py.
They run the real C++ header through tests/native/blackboard_oracle_driver.cpp (needs g++ or clang++).
Evidence level: unit-test oracles on synthetic situations. This is NOT gameplay evidence.
"""
from __future__ import annotations

import collections
import math
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
import blackboard_oracle as O  # noqa: E402

CXX = shutil.which("g++") or shutil.which("clang++")
SRC = ROOT / "tests" / "native" / "blackboard_oracle_driver.cpp"
INC = ROOT / "mod-playerbots-companions" / "src" / "Bot"
SEED = int(os.environ.get("BLACKBOARD_ORACLE_SEED", "20260101"))
PER_SIZE = int(os.environ.get("BLACKBOARD_ORACLE_CASES", "2000"))
SIZES = (5, 10, 25, 40)
EXE = None
REPORT = []


def build_driver(src=SRC, inc=INC, out=None, strict=True):
    out = out or Path(tempfile.mkdtemp(prefix="bbdrv_")) / "driver"
    flags = ["-Wall", "-Wextra", "-Werror"] if strict else []
    r = subprocess.run([CXX, "-std=c++17", *flags, "-O1", f"-I{inc}", str(src), "-o", str(out)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[:2000])
    return out


def setUpModule():
    global EXE
    if not CXX:
        raise unittest.SkipTest("no C++ compiler")
    EXE = build_driver()


def tearDownModule():
    for line in REPORT:
        print(line, file=sys.stderr)


def run(cases):
    return O.run_driver(EXE, cases)


def run1(c):
    return run([c])[0]


def codes(c, o=None):
    o = o if o is not None else run1(c)
    return sorted({code for code, _ in O.check(c, o)})


M, E = O.member, O.enemy


class GeneratedInvariants(unittest.TestCase):
    def test_invariants_hold_on_thousands_of_generated_situations(self):
        t0 = time.time()
        total, failures = 0, collections.Counter()
        first = {}
        per = {}
        for n in SIZES:
            for flavor in ("mixed", "rules", "hazard"):
                cnt = PER_SIZE if flavor == "mixed" else PER_SIZE // 2
                cs = O.gen_cases(SEED, n, cnt, flavor)
                outs = run(cs)
                for i, (c, o) in enumerate(zip(cs, outs)):
                    total += 1
                    for code, msg in O.check(c, o):
                        failures[code] += 1
                        first.setdefault(code, (n, flavor, i, msg))
            per[n] = True
        REPORT.append(f"[oracle] seed={SEED} sizes={SIZES} cases={total} violations={sum(failures.values())} "
                      f"runtime={time.time() - t0:.1f}s")
        self.assertEqual(dict(failures), {}, msg=str(first))
        self.assertGreaterEqual(total, 4 * PER_SIZE)


class Metamorphic(unittest.TestCase):
    def cases(self, n, count=400):
        return O.gen_cases(SEED + 1, n, count)

    def test_input_order_does_not_change_output(self):
        rng = random.Random(SEED)
        for n in SIZES:
            cs = self.cases(n)
            a = run(cs)
            b = run([O.permute(c, rng) for c in cs])
            for i, (x, y) in enumerate(zip(a, b)):
                self.assertEqual(O.canon(x), O.canon(y), f"size {n} case {i}")

    def test_time_translation_including_32bit_wrap(self):
        for n in (5, 25):
            cs = self.cases(n, 300)
            a = run(cs)
            for k in (0x7FFF0000, 0xFFFFFFFF - 1000):   # large shift and a shift that wraps `now` through zero
                kk = (k - 0) & O.U32
                b = run([O.translate(c, kk) for c in cs])
                for i, (x, y) in enumerate(zip(a, b)):
                    self.assertEqual(O.canon(O.shift_out(x, kk)), O.canon(y), f"size {n} shift {k:#x} case {i}")
        # shift that places `now` just below the wrap and deadlines beyond it
        cs = self.cases(10, 300)
        a = run(cs)
        shifts = [((1 << 32) - c["now"] - 100) & O.U32 for c in cs]
        b = run([O.translate(c, k) for c, k in zip(cs, shifts)])
        for i, (x, y, k) in enumerate(zip(a, b, shifts)):
            self.assertEqual(O.canon(O.shift_out(x, k)), O.canon(y), f"wrap case {i}")

    def test_dead_units_never_influence_the_decision(self):
        for n in SIZES:
            cs = self.cases(n, 300)
            a = run(cs)
            b = run([O.strip_dead(c) for c in cs])
            for i, (x, y) in enumerate(zip(a, b)):
                for k in ("kill", "nodmg", "ints", "threats", "cc", "haz"):
                    self.assertEqual(x[k], y[k], f"size {n} case {i} field {k}")

    def test_non_finite_coordinates_cannot_be_chosen(self):
        rng = random.Random(SEED)
        bad = collections.Counter()
        for n in (5, 10, 25, 40):
            cs = self.cases(n, 300)
            mutated = []
            for c in cs:
                c = dict(c)
                c["members"] = [dict(m) for m in c["members"]]
                c["enemies"] = [dict(e) for e in c["enemies"]]
                for m in c["members"]:
                    if rng.random() < 0.3:
                        m["x"] = rng.choice((float("nan"), float("inf"), -float("inf")))
                    if rng.random() < 0.1:
                        m["intrange"] = float("nan")
                for e in c["enemies"]:
                    if rng.random() < 0.2:
                        e["y"] = rng.choice((float("nan"), float("inf")))
                mutated.append(c)
            for c, o in zip(mutated, run(mutated)):
                for code, _ in O.check(c, o):
                    bad[code] += 1
        self.assertEqual(dict(bad), {})


class Scenarios(unittest.TestCase):
    """One test per situation that the owner listed, plus the defects found by the oracles."""

    def tank_group(self, extra=()):
        return [M(1, O.TANK), M(2, O.HEALER, maxmana=10000, mana=80, heal=1000), M(3, O.MELEE, hasint=1),
                M(4, O.RANGED)] + list(extra)

    def test_dead_tank_gets_no_reserved_healer(self):                                 # D4
        ms = self.tank_group()
        ms[0]["alive"] = 0
        o = run1(O.case(ms, [E(10)], tank=1))
        self.assertEqual(o["tankhealer"], 0)
        o = run1(O.case(ms, [E(10)], tank=99))        # tank id not in the group at all
        self.assertEqual(o["tankhealer"], 0)

    def test_living_tank_gets_the_best_healer(self):
        ms = self.tank_group([M(5, O.HEALER, maxmana=10000, mana=80, heal=3000)])
        o = run1(O.case(ms, [E(10)], tank=1))
        self.assertEqual(o["tankhealer"], 5)

    def test_expired_rules_are_inert(self):                                           # D3
        ms = self.tank_group()
        now = 100000
        rules = [O.rule(O.R_STOP, until=now - 1), O.rule(O.R_SWITCH, a=11, until=now - 5),
                 O.rule(O.R_PROTECT, a=3, until=now), O.rule(O.R_AVOID, a=10, x=0.0, y=0.0, until=now - 1)]
        o = run1(O.case(ms, [E(10), E(11, hp=100)], rules=rules, now=now))
        self.assertEqual(o["stopall"], 0)
        self.assertEqual(o["hazards"], 0)
        self.assertEqual(o["dirs"], [])
        o = run1(O.case(ms, [E(10), E(11)], rules=[O.rule(O.R_STOP, until=now + 1)], now=now))
        self.assertEqual((o["stopall"], o["stopuntil"]), (1, now + 1))

    def test_open_ended_rule_with_until_zero_stays_active(self):
        o = run1(O.case(self.tank_group(), [E(10)], rules=[O.rule(O.R_STOP)]))
        self.assertEqual(o["stopall"], 1)

    def test_switch_target_that_is_crowd_controlled_gets_no_focus(self):             # D1
        ms = self.tank_group()
        now = 100000
        e = [E(10), E(11, ccuntil=now + 5000, ccbreak=1, ccmask=1)]
        o = run1(O.case(ms, e, rules=[O.rule(O.R_SWITCH, a=11)], now=now))
        self.assertEqual(o["nodmg"], [11])
        self.assertEqual([d for d in o["dirs"] if d[0] == O.D_FOCUS], [])
        self.assertEqual(codes(O.case(ms, e, rules=[O.rule(O.R_SWITCH, a=11)], now=now)), [])

    def test_switch_target_moves_to_front(self):
        e = [E(10, cls=2), E(11, hp=100), E(12)]
        o = run1(O.case(self.tank_group(), e, rules=[O.rule(O.R_SWITCH, a=12)]))
        self.assertEqual(o["kill"][0], 12)
        self.assertIn((O.D_FOCUS, 0, 12, 0.0, 0.0, 0), o["dirs"])

    def test_protect_dead_or_absent_member_gives_no_directive(self):                  # D8
        ms = self.tank_group()
        ms[3]["alive"] = 0
        for pid in (4, 777):
            o = run1(O.case(ms, [E(10)], rules=[O.rule(O.R_PROTECT, a=pid)]))
            self.assertEqual([d for d in o["dirs"] if d[0] == O.D_PROTECT], [], pid)

    def test_one_movement_directive_per_member_and_never_into_a_hazard(self):        # D5 D6 D7
        ms = [M(1, O.TANK)] + [M(i, O.MELEE, x=float(i), y=0.0) for i in range(2, 12)]
        rules = [O.rule(O.R_STACK, x=3.0, y=4.0), O.rule(O.R_SPREAD, a=6, x=20.0, y=20.0),
                 O.rule(O.R_COVER)]
        o = run1(O.case(ms, [E(10)], rules=rules, cover=[(5.0, 5.0)]))
        moves = collections.Counter(d[1] for d in o["dirs"] if d[0] in (O.D_MOVE, O.D_SAFE))
        self.assertTrue(moves and max(moves.values()) == 1, moves)
        # a stack point inside a hazard is refused
        o = run1(O.case(ms, [E(10)], rules=[O.rule(O.R_STACK, x=3.0, y=4.0)], hazards=[O.hazard(1, 3.0, 4.0, 5.0)]))
        self.assertEqual([d for d in o["dirs"] if d[0] == O.D_MOVE], [])
        # a member standing in a hazard gets a safe point and no rule move
        ms2 = [M(1, O.TANK), M(2, O.MELEE, x=0.0, y=0.0)]
        o = run1(O.case(ms2, [E(10)], rules=[O.rule(O.R_STACK, x=40.0, y=0.0)], hazards=[O.hazard(1, 0.0, 0.0, 6.0)]))
        self.assertEqual([d[0] for d in o["dirs"] if d[1] == 2], [O.D_SAFE])

    def test_directive_list_is_never_truncated_at_maximum_input(self):               # D5
        ms = [M(1, O.TANK)] + [M(i, O.MELEE, x=float(i), y=0.0) for i in range(2, 41)]
        rules = [O.rule(O.R_STACK, x=1.0, y=1.0), O.rule(O.R_STACK, x=2.0, y=2.0, b=0),
                 O.rule(O.R_SPREAD, a=6, x=20.0, y=20.0), O.rule(O.R_SPREAD, a=9, x=-20.0, y=20.0),
                 O.rule(O.R_COVER), O.rule(O.R_COVER, a=1)]
        o = run1(O.case(ms, [E(10)], rules=rules, cover=[(5.0, 5.0)]))
        self.assertEqual(o["trunc"], 0)
        self.assertLessEqual(len(o["dirs"]), 96)

    def test_directives_do_not_depend_on_member_input_order(self):                    # D5
        ms = [M(1, O.TANK)] + [M(i, O.MELEE, x=float(i), y=0.0) for i in range(2, 41)]
        rules = [O.rule(O.R_STACK, x=1.0, y=1.0), O.rule(O.R_COVER), O.rule(O.R_SPREAD, a=6, x=20.0, y=20.0)]
        c = O.case(ms, [E(10)], rules=rules, cover=[(5.0, 5.0)])
        a = run1(c)
        rev = dict(c, members=list(reversed(c["members"])))
        self.assertEqual(O.canon(a), O.canon(run1(rev)))

    def test_interrupt_assignment_is_exclusive_and_in_range(self):
        ms = [M(1, O.TANK), M(2, O.MELEE, hasint=1, x=3.0), M(3, O.RANGED, hasint=1, x=50.0, intrange=10.0),
              M(4, O.MELEE, hasint=1, x=1.0, intready=100000 + 9000)]
        now = 100000
        casts = [O.cast(10, 2001, now + 3000, O.IMP_LETHAL), O.cast(10, 2002, now + 3500, O.IMP_NORMAL)]
        o = run1(O.case(ms, [E(10, x=0.0)], casts=casts, now=now))
        self.assertEqual(codes(O.case(ms, [E(10, x=0.0)], casts=casts, now=now), o), [])
        users = [x for t in o["ints"] for x in t[2:4] if x]
        self.assertEqual(len(users), len(set(users)))
        self.assertNotIn(3, users)    # out of range
        self.assertNotIn(4, users)    # on cooldown

    def test_cast_too_late_to_react_is_dropped(self):
        ms = [M(1, O.TANK), M(2, O.MELEE, hasint=1, x=3.0)]
        now = 100000
        o = run1(O.case(ms, [E(10, x=0.0)], casts=[O.cast(10, 2001, now + 400)], now=now))
        self.assertEqual(o["ints"], [])
        o = run1(O.case(ms, [E(10, x=0.0)], casts=[O.cast(10, 2001, now + 401)], now=now))
        self.assertEqual(len(o["ints"]), 1)

    def test_no_healer_and_all_healers_dead(self):
        ms = [M(1, O.TANK, hp=20), M(2, O.MELEE, hp=40)]
        o = run1(O.case(ms, [E(10)]))
        self.assertEqual((o["heals"], o["tankhealer"]), ([], 0))
        self.assertEqual(len(o["triage"]), 2)
        ms = [M(1, O.TANK, hp=20), M(2, O.HEALER, alive=0, maxmana=1000, mana=50)]
        o = run1(O.case(ms, [E(10)]))
        self.assertEqual((o["heals"], o["tankhealer"]), ([], 0))

    def test_out_of_mana_healer_is_not_assigned(self):
        ms = [M(1, O.TANK, hp=30), M(2, O.HEALER, maxmana=1000, mana=0), M(3, O.HEALER, maxmana=1000, mana=50, heal=10)]
        o = run1(O.case(ms, [E(10)]))
        self.assertEqual([h for h, t in o["heals"]], [3])
        self.assertEqual(o["tankhealer"], 3)

    def test_threat_alerts(self):
        ms = [M(1, O.TANK), M(2, O.MELEE), M(3, O.RANGED), M(4, O.HEALER, maxmana=100, mana=50)]
        th = [O.threat(10, 1, 1000, 2, 940), O.threat(11, 1, 1000, 3, 1100), O.threat(12, 1, 1000, 4, 1500),
              O.threat(13, 1, 0, 2, 5)]
        e = [E(10), E(11), E(12), E(13)]
        o = run1(O.case(ms, e, threats=th))
        got = {t[0]: t[3] for t in o["threats"]}
        self.assertEqual(got, {10: 1, 11: 2, 12: 2, 13: 3})   # ranged 1100 < 1105: taunt only; healer never told to stop

    def test_crowd_control_is_not_given_to_tanks_or_in_range_only(self):
        now = 100000
        ms = [M(1, O.TANK, cckinds=1, x=0.0), M(2, O.RANGED, cckinds=1, x=5.0), M(3, O.RANGED, cckinds=1, x=90.0)]
        e = [E(10, ccmask=1, wantcc=1, x=0.0), E(11, ccmask=1, wantcc=1, x=1.0)]
        o = run1(O.case(ms, e, now=now))
        self.assertEqual(len(o["cc"]), 1)
        self.assertEqual(o["cc"][0][1], 2)

    def test_boss_kill_order_prefers_healer_then_caster_then_add(self):
        e = [E(10, hp=100), E(11, hp=100, caster=1), E(12, hp=100, healer=1), E(13, hp=100, add=1)]
        o = run1(O.case(self.tank_group(), e))
        self.assertEqual(o["kill"], [12, 11, 13, 10])

    def test_tank_dead_and_healer_low_mana_counts(self):
        ms = [M(1, O.TANK, alive=0), M(2, O.HEALER, maxmana=100, mana=10), M(3, O.HEALER, maxmana=100, mana=19),
              M(4, O.HEALER, maxmana=100, mana=20)]
        o = run1(O.case(ms, [E(10)]))
        self.assertEqual(o["lowmana"], 2)

    def test_group_of_forty_with_thirty_two_enemies_is_bounded(self):
        rng = random.Random(7)
        c = O.gen_case(rng, 40)
        while len(c["enemies"]) < 20:
            c = O.gen_case(rng, 40)
        o = run1(c)
        self.assertEqual(codes(c, o), [])

    def test_oversized_input_is_clamped_and_flagged(self):
        ms = [M(i, O.MELEE) for i in range(1, 60)]
        o = run1(O.case(ms, [E(1000 + i) for i in range(40)]))
        self.assertEqual(o["trunc"], 1)
        self.assertLessEqual(len(o["kill"]), 32)

    def test_empty_observation_is_valid_and_empty(self):
        o = run1(O.case([], [], tank=0))
        self.assertEqual((o["valid"], o["kill"], o["dirs"], o["heals"]), (1, [], [], []))

    def test_every_listed_situation_is_distinct_from_silence_stun_and_los(self):
        """Documents design gaps (see docs/validation/BLACKBOARD_FINDINGS.md): silence, stun, LOS and healer range
        are not representable in the observation, so no test can pass or fail on them. This test pins the schema."""
        keys = set(O.M_K)
        for absent in ("silenced", "stunned", "los", "healrange"):
            self.assertNotIn(absent, keys)


class ShadowComparator(unittest.TestCase):
    """C++ unit test of CompanionPartyBlackboardShadowLogic.h and of clock-wrap behaviour of the lookups."""

    def test_shadow_comparator_native_checks(self):
        exe = Path(tempfile.mkdtemp(prefix="bbshadow_")) / "t"
        build_driver(ROOT / "tests" / "native" / "blackboard_shadow_test.cpp", INC, exe)
        r = subprocess.run([str(exe)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("ALL PASS", r.stdout)
        self.assertGreaterEqual(r.stdout.count("PASS "), 19)


if __name__ == "__main__":
    unittest.main()
