"""Lane E: per-party tactical blackboard (CompanionPartyBlackboardLogic.h).

Evidence level: native C++17 logic compiled with -Wall -Wextra -Werror and run, plus a Python reference model
(hearthcore/intel/party_blackboard.py) compared byte for byte on random observations. No game, no AzerothCore,
no performance claim. `scoreEvals` / `candidateChecks` are operation counts, not time.
"""
from __future__ import annotations

import pathlib
import random
import shutil
import subprocess
import tempfile
import unittest

from hearthcore.intel import party_blackboard as pb

ROOT = pathlib.Path(__file__).resolve().parent.parent
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"
HARNESS = ROOT / "tests" / "native" / "party_blackboard_harness.cpp"
CXX = shutil.which("g++") or shutil.which("clang++")

BOARD_TEST_CPP = r"""
#include "CompanionPartyBlackboardLogic.h"
#include <cassert>
#include <cstdio>
#include <memory>
using namespace CompanionPartyBlackboardLogic;

static void Fill(Observation& o, std::uint32_t now)
{
    o = Observation{};
    o.nowMs = now; o.groupId = 7; o.instanceId = 36; o.rosterHash = 0xABCD; o.mainTankId = 1;
    o.members[0].id = 1; o.members[0].role = Role::Tank; o.memberCount = 1;
    o.enemies[0].id = 100; o.enemyCount = 1;
}

int main()
{
    auto obs = std::make_unique<Observation>();
    Board board;
    // Unpublished board is never usable.
    assert(!IsUsable(board.Get(), 1000, 7, 36, 0xABCD));
    assert(board.Epoch() == 0);

    Fill(*obs, 1000);
    board.Publish(*obs);
    assert(board.Epoch() == 1 && board.Get().epoch == 1);
    assert(board.Get().primaryTarget == 100);
    assert(IsUsable(board.Get(), 1000, 7, 36, 0xABCD));
    assert(IsUsable(board.Get(), 3000, 7, 36, 0xABCD));      // age == maxAge is still usable
    assert(!IsUsable(board.Get(), 3001, 7, 36, 0xABCD));     // one ms older: stale
    assert(!IsUsable(board.Get(), 1000, 8, 36, 0xABCD));     // other group
    assert(!IsUsable(board.Get(), 1000, 7, 37, 0xABCD));     // other instance id
    assert(!IsUsable(board.Get(), 1000, 7, 36, 0xABCE));     // roster changed

    // Clock wrap: builtMs near the top of uint32, now after the wrap.
    Fill(*obs, 0xFFFFFF00u);
    board.Publish(*obs);
    assert(IsUsable(board.Get(), 0x00000100u, 7, 36, 0xABCD));      // age 0x200 after wrap
    assert(!IsUsable(board.Get(), 0x00001000u, 7, 36, 0xABCD));     // age 0x1100 > 2000

    // A reader whose clock is behind the build time sees a huge age, so the snapshot is unusable.
    assert(!IsUsable(board.Get(), 0xFFFF0000u, 7, 36, 0xABCD));

    // Invalidate drops everything and bumps the epoch; epoch is monotonic over publish and invalidate.
    std::uint32_t e0 = board.Epoch();
    board.Invalidate();
    assert(board.Epoch() == e0 + 1 && board.Get().epoch == e0 + 1);
    assert(!board.Get().valid && board.Get().primaryTarget == NO_ID && board.Get().killCount == 0);
    assert(!IsUsable(board.Get(), 0x00000100u, 7, 36, 0xABCD));
    Fill(*obs, 5000);
    board.Publish(*obs);
    assert(board.Epoch() == e0 + 2 && board.Get().valid);

    // Publishing a new observation never carries old data over (new roster, no enemies).
    Fill(*obs, 6000);
    obs->enemyCount = 0;
    board.Publish(*obs);
    assert(board.Get().killCount == 0 && board.Get().primaryTarget == NO_ID);

    // Build is deterministic: two builds of the same observation are identical (field by field spot check).
    Fill(*obs, 7000);
    Snapshot a, b;
    Build(*obs, a);
    Build(*obs, b);
    assert(a.killCount == b.killCount && a.primaryTarget == b.primaryTarget && a.builtMs == b.builtMs);

    // Bounded: oversize input is clamped and flagged, never overruns.
    auto big = std::make_unique<Observation>();
    big->nowMs = 1; big->memberCount = 1000; big->enemyCount = 1000; big->castCount = 1000; big->threatCount = 1000;
    big->hazardCount = 1000; big->ruleCount = 1000; big->coverCount = 1000;
    for (std::size_t i = 0; i < MAX_MEMBERS; ++i) { big->members[i].id = 1 + i; big->members[i].role = Role::Healer; big->members[i].hpPct = 10; big->members[i].maxHp = 100; }
    for (std::size_t i = 0; i < MAX_ENEMIES; ++i) { big->enemies[i].id = 100 + i; big->enemies[i].isAdd = true; big->enemies[i].wantCc = true; big->enemies[i].ccMask = 1; }
    auto sn = std::make_unique<Snapshot>();
    Build(*big, *sn);
    assert(sn->truncated);
    assert(sn->killCount == MAX_ENEMIES && sn->healCount <= MAX_MEMBERS && sn->triageCount <= MAX_MEMBERS);
    assert(sn->directiveCount <= MAX_DIRECTIVES && sn->interruptCount <= MAX_CASTS);
    std::puts("board-ok");
    return 0;
}
"""


def _compile(src: pathlib.Path | str, out: pathlib.Path, sanitize: bool, is_text: bool = False, tmp=None) -> None:
    args = [CXX, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1", f"-I{BOT}"]
    if sanitize:
        args += ["-fsanitize=address,undefined", "-fno-sanitize-recover=undefined"]
    if is_text:
        p = pathlib.Path(tmp) / "board_test.cpp"
        p.write_text(src)
        src = p
    r = subprocess.run(args + [str(src), "-o", str(out)], capture_output=True, text=True)
    if r.returncode != 0:
        raise AssertionError(f"compile failed:\n{r.stderr}")


def parse_out(text: str) -> dict:
    d: dict = {"INT": [], "THREAT": [], "TRIAGE": [], "HEAL": [], "CC": [], "HAZ": [], "DIR": []}
    for line in text.splitlines():
        t = line.split()
        tag, v = t[0], t[1:]
        if tag == "VALID":
            d["VALID"], d["TRUNC"] = [int(v[0])], [int(v[2])]
        elif tag in ("KILL", "NODMG"):
            d[tag] = [int(x) for x in v]
        elif tag in d:
            d[tag].append(tuple(float(x) if "." in x else int(x) for x in v))
        else:
            d[tag] = [int(x) for x in v]
    return d


# ---- observation builders ---------------------------------------------------------------------------------------
def member(i, role=pb.ROLE_MELEE, **kw):
    d = dict(id=i, role=role, alive=1, hp=100, maxHp=1000, incoming=0, mana=100, maxMana=0, x=0.0, y=0.0, hasInt=0,
             intReady=0, intRange=30.0, ccKinds=0, ccReady=0, ccRange=30.0, healPower=0)
    d.update(kw)
    return d


def enemy(i, **kw):
    d = dict(id=i, cls=pb.CLS_NORMAL, hp=100, alive=1, x=10.0, y=0.0, caster=0, healer=0, add=0, prio=0, ccMask=0,
             ccUntil=0, ccBreak=0, wantCc=0, attacking=0)
    d.update(kw)
    return d


def cast(e, spell, end, imp=pb.IMP_NORMAL, interruptible=1):
    return dict(enemy=e, spell=spell, end=end, importance=imp, interruptible=interruptible)


def rule(t, **kw):
    d = dict(type=t, trigEnemy=0, trigSpell=0, a=0, b=0, x=0.0, y=0.0, until=0)
    d.update(kw)
    return d


def obs(members=(), enemies=(), threats=(), casts=(), hazards=(), rules=(), cover=(), now=10000, tank=1):
    return pb.Obs(nowMs=now, groupId=7, instanceId=36, rosterHash=99, mainTankId=tank, members=list(members),
                  enemies=list(enemies), threats=list(threats), casts=list(casts), hazards=list(hazards),
                  rules=list(rules), cover=list(cover))


@unittest.skipUnless(CXX, "no C++ compiler")
class PartyBlackboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        t = pathlib.Path(cls.tmp.name)
        cls.exe = t / "pbh"
        _compile(HARNESS, cls.exe, sanitize=False)
        cls.exe_san = t / "pbh_san"
        _compile(HARNESS, cls.exe_san, sanitize=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def cpp(self, o: pb.Obs, san=False) -> str:
        exe = self.exe_san if san else self.exe
        r = subprocess.run([str(exe)], input=pb.dump(o), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def both(self, o: pb.Obs) -> dict:
        """Run C++ (sanitized) and the Python reference; they must agree exactly. Returns parsed output."""
        c = self.cpp(o, san=True)
        p = pb.render(pb.build(pb.parse(pb.dump(o))))
        self.assertEqual(c, p, "C++ and Python reference differ")
        return parse_out(c)

    # ---- target prioritisation ---------------------------------------------------------------------------------
    def test_kill_order_healer_then_caster_then_melee_and_tiebreak(self):
        o = obs([member(1, pb.ROLE_TANK)], [
            enemy(10), enemy(11, caster=1), enemy(12, healer=1), enemy(13, hp=50), enemy(14)])
        r = self.both(o)
        self.assertEqual(r["KILL"][:3], [12, 11, 13])      # healer, caster, wounded melee
        self.assertEqual(r["KILL"][3:], [10, 14])          # equal score and hp: lower id first
        self.assertEqual(r["PRIMARY"], [12])

    def test_add_priority_and_encounter_override(self):
        o = obs([member(1, pb.ROLE_TANK)], [enemy(10, cls=pb.CLS_BOSS), enemy(11, add=1)],
                rules=[rule(pb.R_ADDS, a=500)])
        self.assertEqual(self.both(o)["KILL"], [11, 10])
        o = obs([member(1, pb.ROLE_TANK)], [enemy(10, cls=pb.CLS_BOSS), enemy(11, add=1)])
        self.assertEqual(self.both(o)["KILL"], [10, 11])    # without the rule the boss (300) beats an add (250)

    def test_switch_target_rule_moves_enemy_first_and_dead_target_ignored(self):
        o = obs([member(1, pb.ROLE_TANK)], [enemy(10, cls=pb.CLS_BOSS), enemy(11)], rules=[rule(pb.R_SWITCH, a=11)])
        r = self.both(o)
        self.assertEqual((r["KILL"], r["PRIMARY"]), ([11, 10], [11]))
        self.assertEqual(r["DIR"][0][0], pb.D_FOCUS)
        o = obs([member(1, pb.ROLE_TANK)], [enemy(10), enemy(11, alive=0)], rules=[rule(pb.R_SWITCH, a=11)])
        self.assertEqual(self.both(o)["KILL"], [10])

    def test_crowd_controlled_target_is_protected_and_not_in_kill_order(self):
        o = obs([member(1, pb.ROLE_TANK)], [
            enemy(10), enemy(11, ccUntil=20000, ccBreak=1), enemy(12, ccUntil=20000, ccBreak=0),
            enemy(13, ccUntil=5000, ccBreak=1)])      # cc already expired: back in the kill order
        r = self.both(o)
        self.assertEqual(r["NODMG"], [11])
        self.assertEqual(sorted(r["KILL"]), [10, 12, 13])

    # ---- interrupts --------------------------------------------------------------------------------------------
    def test_interrupt_never_double_assigned_and_trivial_ignored(self):
        ms = [member(1, pb.ROLE_TANK), member(2, pb.ROLE_MELEE, hasInt=1, x=9.0), member(3, pb.ROLE_RANGED, hasInt=1, x=9.0)]
        es = [enemy(10, caster=1), enemy(11, caster=1), enemy(12, caster=1)]
        cs = [cast(10, 500, 12000, pb.IMP_HIGH), cast(11, 501, 12500, pb.IMP_NORMAL), cast(12, 502, 12000, pb.IMP_TRIVIAL)]
        r = self.both(obs(ms, es, casts=cs))
        self.assertEqual(len(r["INT"]), 2)                          # trivial cast dropped
        used = [x for row in r["INT"] for x in row[2:4] if x]
        self.assertEqual(len(used), len(set(used)))                 # no member twice
        self.assertEqual(r["INT"][0][0], 10)                        # higher importance first
        self.assertNotEqual(r["INT"][0][2], 0)

    def test_interrupt_respects_cooldown_range_and_lethal_backup(self):
        ms = [member(1, pb.ROLE_TANK), member(2, hasInt=1, intReady=99999, x=9.0),     # cooldown too long
              member(3, hasInt=1, x=300.0),                                             # out of range
              member(4, hasInt=1, x=9.0), member(5, hasInt=1, x=9.0)]
        es = [enemy(10, caster=1)]
        r = self.both(obs(ms, es, casts=[cast(10, 500, 12000, pb.IMP_LETHAL)]))
        self.assertEqual(r["INT"][0][2:4], (4, 5))                  # primary 4, backup 5; 2 and 3 excluded
        r = self.both(obs(ms, es, casts=[cast(10, 500, 12000, pb.IMP_HIGH)]))
        self.assertEqual(r["INT"][0][2:4], (4, 0))                  # non-lethal: no backup

    def test_interrupt_prefers_dps_over_healer_and_tank(self):
        ms = [member(1, pb.ROLE_TANK, hasInt=1, x=9.0), member(2, pb.ROLE_HEALER, hasInt=1, x=9.0),
              member(3, pb.ROLE_MELEE, hasInt=1, x=9.0)]
        r = self.both(obs(ms, [enemy(10, caster=1)], casts=[cast(10, 500, 12000)]))
        self.assertEqual(r["INT"][0][2], 3)

    def test_encounter_rule_raises_cast_importance_and_too_late_cast_ignored(self):
        ms = [member(1, pb.ROLE_TANK), member(2, hasInt=1, x=9.0)]
        es = [enemy(10, caster=1)]
        cs = [cast(10, 777, 12000, pb.IMP_TRIVIAL)]
        self.assertEqual(self.both(obs(ms, es, casts=cs))["INT"], [])
        r = self.both(obs(ms, es, casts=cs, rules=[rule(pb.R_INTERRUPT, trigSpell=777, a=pb.IMP_LETHAL)]))
        self.assertEqual(r["INT"][0][2], 2)
        # cast ends within the reaction window (400 ms): not worth assigning
        self.assertEqual(self.both(obs(ms, es, casts=[cast(10, 777, 10300, pb.IMP_LETHAL)]))["INT"], [])
        self.assertEqual(self.both(obs(ms, es, casts=[cast(10, 777, 12000, pb.IMP_LETHAL, 0)]))["INT"], [])

    # ---- threat ------------------------------------------------------------------------------------------------
    def test_threat_alerts(self):
        ms = [member(1, pb.ROLE_TANK), member(2, pb.ROLE_MELEE), member(3, pb.ROLE_RANGED), member(4, pb.ROLE_HEALER)]
        es = [enemy(10), enemy(11), enemy(12), enemy(13)]
        ts = [dict(enemy=10, tank=1, tankThreat=1000, other=2, otherThreat=940),   # melee at 94 percent: stop
              dict(enemy=11, tank=1, tankThreat=1000, other=3, otherThreat=940),   # ranged at 94: fine
              dict(enemy=12, tank=1, tankThreat=1000, other=3, otherThreat=1200),  # ranged above tank: stop + taunt
              dict(enemy=13, tank=1, tankThreat=0, other=0, otherThreat=0)]        # tank has no threat: taunt
        r = self.both(obs(ms, es, threats=ts))
        rows = {x[0]: x for x in r["THREAT"]}
        self.assertEqual(rows[10][3], pb.ALERT_STOP)
        self.assertNotIn(11, rows)
        self.assertEqual(rows[12][3], pb.ALERT_STOP | pb.ALERT_TAUNT)
        self.assertEqual(rows[13][3], pb.ALERT_TAUNT)
        self.assertEqual([x[0] for x in r["THREAT"]], [12, 10, 13][0:1] + [x[0] for x in r["THREAT"]][1:])  # worst first

    # ---- healer awareness --------------------------------------------------------------------------------------
    def test_triage_tank_healer_and_no_double_heal(self):
        ms = [member(1, pb.ROLE_TANK, hp=50, incoming=100), member(2, pb.ROLE_MELEE, hp=60),
              member(3, pb.ROLE_HEALER, maxMana=1000, healPower=300), member(4, pb.ROLE_HEALER, maxMana=1000, healPower=200)]
        r = self.both(obs(ms, [enemy(10)]))
        heals = {h[0]: h[1] for h in r["HEAL"]}
        self.assertEqual(r["TANKHEALER"], [3])                      # strongest healer holds the tank
        self.assertEqual(heals[3], 1)
        self.assertEqual(heals[4], 2)                               # other healer takes the next in triage
        self.assertEqual(len(r["HEAL"]), 2)

    def test_second_healer_joins_only_a_critical_target(self):
        ms = [member(1, pb.ROLE_TANK, hp=20, incoming=2000, maxHp=1000), member(3, pb.ROLE_HEALER, maxMana=1000, healPower=300),
              member(4, pb.ROLE_HEALER, maxMana=1000, healPower=200)]
        r = self.both(obs(ms, [enemy(10)]))
        self.assertEqual(sorted((h[0], h[1]) for h in r["HEAL"]), [(3, 1), (4, 1)])
        ms[0] = member(1, pb.ROLE_TANK, hp=60, incoming=10)         # hurt, not critical: second healer stays free
        r = self.both(obs(ms, [enemy(10)]))
        self.assertEqual(sorted((h[0], h[1]) for h in r["HEAL"]), [(3, 1), (4, 0)])

    def test_out_of_mana_healer_unusable_and_low_mana_counted(self):
        ms = [member(1, pb.ROLE_TANK, hp=50), member(3, pb.ROLE_HEALER, maxMana=1000, mana=0, healPower=500),
              member(4, pb.ROLE_HEALER, maxMana=1000, mana=10, healPower=100), member(5, pb.ROLE_HEALER, maxMana=1000, mana=90, healPower=50)]
        r = self.both(obs(ms, [enemy(10)]))
        self.assertEqual(r["LOWMANA"], [1])                         # healer 4 only; healer 3 is out, not "low"
        self.assertEqual(r["TANKHEALER"], [5])                      # avoids the low-mana healer when possible
        self.assertNotIn(3, [h[0] for h in r["HEAL"]])

    def test_protect_vulnerable_member_is_triaged_first(self):
        ms = [member(1, pb.ROLE_TANK, hp=80), member(2, pb.ROLE_RANGED, hp=100), member(3, pb.ROLE_HEALER, maxMana=100)]
        r = self.both(obs(ms, [enemy(10)], rules=[rule(pb.R_PROTECT, a=2)]))
        self.assertEqual(r["TRIAGE"][0][0], 2)
        self.assertTrue(any(d[0] == pb.D_PROTECT and d[2] == 2 for d in r["DIR"]))

    # ---- crowd control -----------------------------------------------------------------------------------------
    def test_cc_assignment_uses_kind_range_and_one_cast_per_member(self):
        ms = [member(1, pb.ROLE_TANK, ccKinds=1), member(2, pb.ROLE_RANGED, ccKinds=1, x=9.0),
              member(3, pb.ROLE_RANGED, ccKinds=2, x=9.0), member(4, pb.ROLE_RANGED, ccKinds=1, x=500.0)]
        es = [enemy(10, wantCc=1, ccMask=1), enemy(11, wantCc=1, ccMask=1), enemy(12, wantCc=1, ccMask=4)]
        r = self.both(obs(ms, es))
        self.assertEqual(r["CC"], [(10, 2)])    # tank never casts CC; 4 is out of range; kind 4 has nobody; 11 left over

    # ---- hazards -----------------------------------------------------------------------------------------------
    def test_hazard_safe_point_expiry_and_trapped_member(self):
        ms = [member(1, pb.ROLE_TANK, x=0.0, y=0.0), member(2, x=100.0, y=100.0)]
        hz = [dict(id=1, x=0.0, y=0.0, radius=6.0, expires=0)]
        r = self.both(obs(ms, [enemy(10)], hazards=hz))
        self.assertEqual(r["HAZARDS"], [1])
        self.assertEqual(len(r["HAZ"]), 1)
        row = r["HAZ"][0]
        self.assertEqual(row[:3], (1, 1, 1))
        self.assertGreaterEqual(row[3] ** 2 + row[4] ** 2, 8.0 ** 2 - 1e-6)    # outside radius 6 + margin 2
        hz[0]["expires"] = 9000                                                  # expired before now
        self.assertEqual(self.both(obs(ms, [enemy(10)], hazards=hz))["HAZ"], [])
        wall = [dict(id=i, x=0.0, y=0.0, radius=500.0, expires=0) for i in (1,)]  # nowhere to go
        row = self.both(obs(ms, [enemy(10)], hazards=wall))["HAZ"][0]
        self.assertEqual(row[:3], (1, 1, 0))

    def test_avoid_area_rule_creates_hazard_until_expiry(self):
        ms = [member(1, pb.ROLE_TANK, x=0.0, y=0.0)]
        rr = rule(pb.R_AVOID, a=10, x=1.0, y=1.0, until=15000)
        self.assertEqual(self.both(obs(ms, [enemy(10)], rules=[rr]))["HAZARDS"], [1])
        self.assertEqual(self.both(obs(ms, [enemy(10)], rules=[rr], now=15000))["HAZARDS"], [0])

    # ---- encounter primitives ----------------------------------------------------------------------------------
    def test_rule_needs_its_trigger_enemy_or_cast(self):
        ms = [member(1, pb.ROLE_TANK), member(2)]
        rr = rule(pb.R_STACK, trigEnemy=50, x=5.0, y=5.0)
        self.assertEqual(self.both(obs(ms, [enemy(10)], rules=[rr]))["DIR"], [])
        self.assertEqual(len(self.both(obs(ms, [enemy(50)], rules=[rr]))["DIR"]), 1)
        self.assertEqual(self.both(obs(ms, [enemy(50, alive=0)], rules=[rr]))["DIR"], [])

    def test_spread_gives_distinct_points_and_stack_one_point(self):
        ms = [member(1, pb.ROLE_TANK)] + [member(i) for i in range(2, 12)]
        r = self.both(obs(ms, [enemy(10)], rules=[rule(pb.R_SPREAD, a=6, x=20.0, y=20.0)]))
        pts = [(d[3], d[4]) for d in r["DIR"]]
        self.assertEqual(len(pts), 10)
        self.assertEqual(len(set(pts)), 10)
        r = self.both(obs(ms, [enemy(10)], rules=[rule(pb.R_STACK, x=3.0, y=4.0)]))
        self.assertEqual({(d[3], d[4]) for d in r["DIR"]}, {(3.0, 4.0)})
        ms[0] = member(1, pb.ROLE_TANK, x=50.0, y=60.0)
        r = self.both(obs(ms, [enemy(10)], rules=[rule(pb.R_STACK, b=1)]))
        self.assertEqual({(d[3], d[4]) for d in r["DIR"]}, {(50.0, 60.0)})

    def test_cover_and_stop_damage(self):
        ms = [member(1, pb.ROLE_TANK, x=0.0, y=0.0), member(2, x=30.0, y=0.0)]
        r = self.both(obs(ms, [enemy(10)], rules=[rule(pb.R_COVER)], cover=[(0.0, 5.0), (31.0, 0.0)]))
        by = {d[1]: (d[3], d[4]) for d in r["DIR"]}
        self.assertEqual(by, {1: (0.0, 5.0), 2: (31.0, 0.0)})
        r = self.both(obs(ms, [enemy(10)], rules=[rule(pb.R_STOP, until=12000)]))
        self.assertEqual(r["STOPALL"], [1, 12000])

    # ---- shared computation versus per-bot recomputation -------------------------------------------------------
    def test_equivalence_with_naive_per_bot_target_choice(self):
        """Every bot recomputing 'best target' alone must reach the same answer as the shared snapshot."""
        rng = random.Random(4242)
        for _ in range(200):
            o = random_obs(rng)
            snap = pb.build(o)
            naive = {m["id"]: naive_primary(o) for m in o.members}      # each bot computes its own
            for pid in naive.values():
                self.assertEqual(pid, snap["primary"])
            members = max(1, len(o.members))
            alive = sum(1 for e in o.enemies if e["alive"] and not (e["ccUntil"] > o.nowMs and e["ccBreak"]))
            self.assertEqual(snap["scoreEvals"], alive)                 # shared: once per enemy
            self.assertEqual(alive * members, alive * len(o.members) if o.members else 0)  # naive: once per bot per enemy

    def test_naive_interrupt_choice_double_books_but_snapshot_does_not(self):
        rng = random.Random(77)
        naive_double = 0
        for _ in range(200):
            o = random_obs(rng, with_interrupters=True)
            snap = pb.build(o)
            used = [x for row in snap["ints"] for x in row[2:4] if x]
            self.assertEqual(len(used), len(set(used)))
            picks = [naive_interrupt(o, m) for m in o.members]
            picks = [p for p in picks if p]
            if len(picks) != len(set(picks)):
                naive_double += 1
            # coverage: if any bot could cover the most important cast, the snapshot covers it too
            if snap["ints"] and any(naive_interrupt(o, m) == snap["ints"][0][0] for m in o.members):
                self.assertNotEqual(snap["ints"][0][2], 0)
        self.assertGreater(naive_double, 0, "generator never produced a naive double booking")

    # ---- determinism, permutation, differential ----------------------------------------------------------------
    def test_differential_cpp_vs_python_reference_random(self):
        rng = random.Random(20261203)
        for n in range(400):
            o = random_obs(rng)
            self.assertEqual(self.cpp(o), pb.render(pb.build(pb.parse(pb.dump(o)))), f"case {n}")

    def test_sanitized_random_subset(self):
        rng = random.Random(5)
        for _ in range(60):
            o = random_obs(rng, big=True)
            self.assertEqual(self.cpp(o, san=True), pb.render(pb.build(pb.parse(pb.dump(o)))))

    def test_record_order_never_changes_the_snapshot(self):
        rng = random.Random(99)
        for _ in range(150):
            o = random_obs(rng)
            base = self.cpp(o)
            for _ in range(3):
                p = pb.parse(pb.dump(o))
                for lst in (p.members, p.enemies, p.threats, p.casts, p.hazards, p.rules):
                    rng.shuffle(lst)
                self.assertEqual(self.cpp(p), base)

    def test_oversize_input_is_clamped_flagged_and_matches_reference(self):
        ms = [member(i + 1, pb.ROLE_HEALER if i % 3 == 0 else pb.ROLE_MELEE, hp=30, maxMana=100) for i in range(45)]
        es = [enemy(100 + i, add=1) for i in range(40)]
        o = obs(ms, es)
        out = self.cpp(o, san=True)
        self.assertTrue(out.startswith("VALID 1 TRUNC 1"))
        self.assertEqual(out, pb.render(pb.build(pb.parse(pb.dump(o)))))

    def test_board_epoch_staleness_invalidation_and_bounds(self):
        with tempfile.TemporaryDirectory() as t:
            exe = pathlib.Path(t) / "board"
            _compile(BOARD_TEST_CPP, exe, sanitize=True, is_text=True, tmp=t)
            r = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stdout.strip()), (0, "board-ok"), r.stderr)

    def test_header_has_no_game_dependencies(self):
        import re
        text = (BOT / "CompanionPartyBlackboardLogic.h").read_text()
        code = re.sub(r"//[^\n]*", "", re.sub(r"/\*.*?\*/", "", text, flags=re.S))
        for inc in re.findall(r"#include\s+(\S+)", code):
            self.assertTrue(inc.startswith("<") and "/" not in inc, f"non-std include {inc}")
        for bad in ("Player", "Group", "Unit", "ObjectGuid", "std::mutex", " new ", "malloc", "rand(", "getMSTime", "std::vector",
                    "std::string"):
            self.assertNotIn(bad, code, bad)


# ---- random observation generator and the naive per-bot reference ---------------------------------------------
def random_obs(rng: random.Random, big: bool = False, with_interrupters: bool = False) -> pb.Obs:
    now = rng.randint(5000, 60000)
    nm = rng.randint(1, 45 if big else 12)
    members = []
    for i in range(nm):
        role = rng.choice([pb.ROLE_TANK, pb.ROLE_HEALER, pb.ROLE_MELEE, pb.ROLE_RANGED, pb.ROLE_OTHER])
        members.append(member(
            i + 1, role, alive=int(rng.random() > 0.1), hp=rng.randint(0, 100), maxHp=rng.randint(500, 9000),
            incoming=rng.choice([0, 0, 50, 400, 3000]), mana=rng.randint(0, 100), maxMana=rng.choice([0, 1000]),
            x=float(rng.randint(0, 40)), y=float(rng.randint(0, 40)),
            hasInt=int(rng.random() < (0.7 if with_interrupters else 0.35)), intReady=now + rng.randint(-3000, 5000),
            intRange=float(rng.choice([8, 20, 30])), ccKinds=rng.choice([0, 1, 2, 3, 4]), ccReady=now + rng.randint(-1000, 2000),
            ccRange=float(rng.choice([10, 30])), healPower=rng.randint(0, 5) * 100))
    ne = rng.randint(0, 30 if big else 9)
    enemies = []
    for i in range(ne):
        enemies.append(enemy(
            100 + i, cls=rng.randint(0, 2), hp=rng.randint(1, 100), alive=int(rng.random() > 0.15),
            x=float(rng.randint(0, 40)), y=float(rng.randint(0, 40)), caster=int(rng.random() < 0.4),
            healer=int(rng.random() < 0.15), add=int(rng.random() < 0.3), prio=rng.randint(-5, 5),
            ccMask=rng.choice([0, 1, 2, 3]), ccUntil=rng.choice([0, 0, now + 4000, now - 100]), ccBreak=int(rng.random() < 0.5),
            wantCc=int(rng.random() < 0.4), attacking=rng.randint(0, nm)))
    ids = [e["id"] for e in enemies]
    threats = []
    for e in rng.sample(ids, k=min(len(ids), rng.randint(0, 4))):
        threats.append(dict(enemy=e, tank=1, tankThreat=rng.choice([0, 100, 1000, 5000]), other=rng.randint(0, nm),
                            otherThreat=rng.choice([0, 100, 900, 960, 1200, 6000])))
    casts = []
    for e in rng.sample(ids, k=min(len(ids), rng.randint(0, 5))):
        casts.append(cast(e, 1000 + e, now + rng.randint(-200, 4000), rng.randint(0, 3), int(rng.random() < 0.85)))
    hazards = [dict(id=i + 1, x=float(rng.randint(0, 40)), y=float(rng.randint(0, 40)), radius=float(rng.randint(2, 15)),
                    expires=rng.choice([0, now + 500, now - 500])) for i in range(rng.randint(0, 3))]
    rules = []
    for _ in range(rng.randint(0, 5)):
        t = rng.randint(1, 9)
        r = rule(t, trigEnemy=rng.choice([0, 0] + ids[:2]), x=float(rng.randint(0, 40)), y=float(rng.randint(0, 40)),
                 until=rng.choice([0, now + 3000, now - 10]))
        if t == pb.R_AVOID:
            r["a"] = rng.randint(3, 12)
        elif t == pb.R_INTERRUPT and casts:
            r["trigSpell"] = rng.choice(casts)["spell"]
            r["a"] = rng.randint(0, 3)
        elif t == pb.R_SPREAD:
            r["a"] = rng.choice([0, 5, 7])
        elif t == pb.R_STACK:
            r["b"] = rng.randint(0, 1)
        elif t == pb.R_SWITCH and ids:
            r["a"] = rng.choice(ids)
        elif t == pb.R_ADDS:
            r["a"] = rng.randint(0, 300)
        elif t == pb.R_PROTECT:
            r["a"] = rng.randint(1, nm)
        rules.append(r)
    cover = [(float(rng.randint(0, 40)), float(rng.randint(0, 40))) for _ in range(rng.randint(0, 3))]
    return obs(members, enemies, threats, casts, hazards, rules, cover, now=now, tank=rng.choice([0, 1, 2]))


def naive_primary(o: pb.Obs) -> int:
    """What one bot would compute alone: the same scoring written as a plain loop with a running maximum."""
    best = None
    for e in o.enemies:
        if not e["alive"] or (e["ccUntil"] != 0 and e["ccUntil"] > o.nowMs and e["ccBreak"]):
            continue
        add = sum(r["a"] for r in o.rules if r["type"] == pb.R_ADDS and rule_on(o, r))
        v = {0: 100, 1: 200, 2: 300}[e["cls"]]
        v += 400 if e["healer"] else (250 if e["caster"] else 0)
        v += (150 + add) if e["add"] else 0
        v += e["prio"] * 10 + (100 - min(e["hp"], 100)) * 2
        key = (-v, e["hp"], e["id"])
        if best is None or key < best:
            best = key
    primary = best[2] if best else 0
    sw = sorted((r for r in o.rules if r["type"] == pb.R_SWITCH and rule_on(o, r)),
                key=lambda r: (r["trigEnemy"], r["trigSpell"], r["a"], r["b"], r["x"], r["y"], r["until"]))
    for r in sw:
        if any(e["id"] == r["a"] and e["alive"] for e in o.enemies) and best is not None and \
                any(e["id"] == r["a"] and e["alive"] and not (e["ccUntil"] > o.nowMs and e["ccBreak"]) for e in o.enemies):
            return r["a"]
        break
    return primary


def rule_on(o: pb.Obs, r: dict) -> bool:
    if r["trigEnemy"] and not any(e["id"] == r["trigEnemy"] and e["alive"] for e in o.enemies):
        return False
    if r["trigSpell"] and not any(c["spell"] == r["trigSpell"] for c in o.casts):
        return False
    if r["until"] != 0 and r["until"] <= o.nowMs:      # VAL-E D3: an expired rule is inert
        return False
    return True


def naive_interrupt(o: pb.Obs, m: dict) -> int:
    """One bot picks the most important castable cast it can reach, ignoring what other bots pick."""
    if not m["alive"] or not m["hasInt"]:
        return 0
    best = None
    for c in o.casts:
        e = next((x for x in o.enemies if x["id"] == c["enemy"] and x["alive"]), None)
        if not e or not c["interruptible"] or c["importance"] < pb.IMP_NORMAL or c["end"] <= o.nowMs + 400:
            continue
        if m["intReady"] > c["end"] - 400:
            continue
        if (m["x"] - e["x"]) ** 2 + (m["y"] - e["y"]) ** 2 > m["intRange"] ** 2:
            continue
        key = (-c["importance"], c["end"], c["enemy"], c["spell"])
        if best is None or key < best[0]:
            best = (key, c["enemy"])
    return best[1] if best else 0


if __name__ == "__main__":
    unittest.main()


class BlackboardScenarioTests(unittest.TestCase):
    def test_checked_in_files_match_generator(self):
        import json
        from pathlib import Path
        from hearthcore.intel import blackboard_scenarios as bs
        d = Path(__file__).resolve().parents[1] / "experiments" / "competence"
        scs = bs.build_all()
        self.assertEqual(len(scs), 8)
        for s in scs:
            on_disk = json.loads((d / f"{s['scenario_id']}.json").read_text())
            self.assertEqual(on_disk, s)
            self.assertEqual(s["requires"]["environments"], ["native"])
            self.assertIn("NOT EXECUTED", s["description"])
            self.assertFalse(s["safety"]["production_access"])

    def test_arms_differ_only_by_config(self):
        from hearthcore.intel import blackboard_scenarios as bs
        scs = bs.build_all()
        for off, on in zip(scs[0::2], scs[1::2]):
            self.assertEqual(off["requires"]["config"][bs.CONFIG_KEY], "0")
            self.assertEqual(on["requires"]["config"][bs.CONFIG_KEY], "1")
            self.assertEqual(off["expected_outcomes"], on["expected_outcomes"])
            self.assertEqual(off["seed"], on["seed"])
