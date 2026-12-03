// Unit test of CompanionPartyBlackboardShadowLogic.h and of the wrap/staleness behaviour of the lookups.
// Prints "PASS <name>" or "FAIL <name>" per check. Exit code 1 on any failure.
#include <cstdio>
#include <limits>

#include "CompanionPartyBlackboardShadowLogic.h"

namespace BB = CompanionPartyBlackboardLogic;
namespace SH = CompanionPartyBlackboardShadow;
static int failures = 0;
#define CHECK(name, cond) do { if (cond) std::printf("PASS %s\n", name); else { std::printf("FAIL %s\n", name); ++failures; } } while (0)

static BB::MemberObs M(std::uint32_t id, BB::Role r, double x = 0.0)
{
    BB::MemberObs m;
    m.id = id; m.role = r; m.alive = true; m.hpPct = 100; m.maxHp = 1000; m.x = x;
    return m;
}

static BB::Observation Base(std::uint32_t now)
{
    BB::Observation o;
    o.nowMs = now; o.groupId = 7; o.instanceId = 36; o.rosterHash = 99; o.mainTankId = 1;
    o.members[0] = M(1, BB::Role::Tank);
    o.members[1] = M(2, BB::Role::Melee, 3.0);
    o.members[2] = M(3, BB::Role::Melee, 4.0);
    o.members[3] = M(4, BB::Role::Healer);
    o.members[3].maxMana = 1000; o.members[3].manaPct = 50; o.members[3].healPower = 10;
    o.members[4] = M(5, BB::Role::Healer);
    o.members[4].maxMana = 1000; o.members[4].manaPct = 50; o.members[4].healPower = 5;
    o.memberCount = 5;
    o.enemies[0].id = 10; o.enemies[0].alive = true; o.enemies[0].hpPct = 100; o.enemies[0].cls = BB::EnemyClass::Boss;
    o.enemies[1].id = 11; o.enemies[1].alive = true; o.enemies[1].hpPct = 100; o.enemies[1].isCaster = true;
    o.enemyCount = 2;
    for (int i : {1, 2}) { o.members[i].hasInterrupt = true; o.members[i].interruptRange = 30.0; o.members[i].interruptReadyMs = now; }
    o.casts[0].enemyId = 11; o.casts[0].spellId = 2001; o.casts[0].endMs = now + 3000; o.casts[0].interruptible = true;
    o.casts[0].importance = BB::CastImportance::High;
    o.castCount = 1;
    return o;
}

int main()
{
    BB::Board board;
    BB::Observation o = Base(100000);
    board.Publish(o);
    BB::Snapshot const& s = board.Get();
    std::uint32_t const adv = BB::InterruptTargetFor(s, 2) ? 2 : 3;   // whichever member the snapshot picked
    std::uint32_t const other = adv == 2 ? 3 : 2;

    // 1. Agreement: stock logic does what the snapshot advises -> no mismatch.
    SH::StockChoice st[5] = {};
    st[0] = {1, 0, 0, 0, false, false};
    st[1] = {2, 11, 0, 0, false, true};
    st[2] = {3, 11, 0, 0, false, true};
    st[3] = {4, 0, 0, 0, true, false};
    st[4] = {5, 0, 0, 0, true, false};
    st[adv - 1].interruptEnemy = 11;
    SH::Report r = SH::Compare(s, st, 5, 100500, 7, 36, 99);
    CHECK("usable", r.usable);
    CHECK("compared-5", r.compared == 5);
    CHECK("primary-is-caster-or-boss", s.primaryTarget == 10 || s.primaryTarget == 11);

    // 2. Stock interrupts with the wrong bot too: double booking and a disagreement.
    st[other - 1].interruptEnemy = 11;
    r = SH::Compare(s, st, 5, 100500, 7, 36, 99);
    CHECK("double-booked-interrupt-counted", r.doubleBookedInterrupts == 1);
    CHECK("unassigned-interrupt-flagged", r.counts[static_cast<int>(SH::Kind::InterruptUnassigned)] == 1);
    st[other - 1].interruptEnemy = 0;

    // 3. Missing interrupt: the snapshot names a bot that the stock logic leaves idle.
    st[adv - 1].interruptEnemy = 0;
    r = SH::Compare(s, st, 5, 100500, 7, 36, 99);
    CHECK("missing-interrupt-flagged", r.counts[static_cast<int>(SH::Kind::InterruptMissing)] == 1);

    // 4. Wrong primary target.
    st[1].primaryTarget = s.primaryTarget == 10 ? 11 : 10;
    r = SH::Compare(s, st, 5, 100500, 7, 36, 99);
    CHECK("primary-mismatch-flagged", r.counts[static_cast<int>(SH::Kind::PrimaryTarget)] >= 1);

    // 5. Two healers heal the same target; the snapshot assigned them apart.
    st[3].healTarget = 2; st[4].healTarget = 2;
    r = SH::Compare(s, st, 5, 100500, 7, 36, 99);
    CHECK("double-booked-heal-counted", r.doubleBookedHeals == 1);

    // 6. Unusable snapshots compare nothing.
    r = SH::Compare(s, st, 5, 100000 + 2001, 7, 36, 99);
    CHECK("stale-snapshot-not-compared", !r.usable && r.compared == 0);
    r = SH::Compare(s, st, 5, 100500, 8, 36, 99);
    CHECK("wrong-group-not-compared", !r.usable);
    r = SH::Compare(s, st, 5, 100500, 7, 36, 100);
    CHECK("roster-change-not-compared", !r.usable);
    r = SH::Compare(s, st, 5, 99000, 7, 36, 99);   // clock earlier than the snapshot: age wraps, unusable
    CHECK("snapshot-from-the-future-not-compared", !r.usable);
    board.Invalidate();
    r = SH::Compare(board.Get(), st, 5, 100500, 7, 36, 99);
    CHECK("invalidated-not-compared", !r.usable);
    r = SH::Compare(s, nullptr, 5, 100500, 7, 36, 99);
    CHECK("null-stock-safe", !r.usable);
    r = SH::Compare(s, st, 5000, 100500, 7, 36, 99);
    CHECK("count-clamped", r.compared <= BB::MAX_MEMBERS);

    // 7. Wrap behaviour of the lookups (clock passes 2^32).
    BB::Board b2;
    BB::Observation w = Base(0xFFFFFF00u);
    w.rules[0].type = BB::RuleType::StopDamage; w.rules[0].untilMs = 0xFFFFFF00u + 1000u;   // wraps to 744
    w.ruleCount = 1;
    w.casts[0].endMs = 0xFFFFFF00u + 3000u;
    b2.Publish(w);
    CHECK("wrap-usable-after-wrap", BB::IsUsable(b2.Get(), 0xFFFFFF00u + 500u, 7, 36, 99));
    CHECK("wrap-stop-damage-active-before-deadline", BB::MustStopDamage(b2.Get(), 2, 0xFFFFFF00u + 900u));
    CHECK("wrap-stop-damage-ended-after-deadline", !BB::MustStopDamage(b2.Get(), 2, 0xFFFFFF00u + 1001u));
    CHECK("wrap-interrupt-assigned", BB::InterruptTargetFor(b2.Get(), 2) == 11 || BB::InterruptTargetFor(b2.Get(), 3) == 11);

    std::printf("%s\n", failures ? "FAILURES" : "ALL PASS");
    return failures ? 1 : 0;
}
