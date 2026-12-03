// MICROBENCHMARK only: cost of one Build() on synthetic observations. Not a game measurement.
// g++ -std=c++17 -O2 -I mod-playerbots-companions/src/Bot tests/native/party_blackboard_bench.cpp -o /tmp/pbb && /tmp/pbb
#include "CompanionPartyBlackboardLogic.h"

#include <chrono>
#include <cstdio>
#include <memory>

using namespace CompanionPartyBlackboardLogic;

static std::uint32_t rngState = 12345;
static std::uint32_t Rnd(std::uint32_t n)
{
    rngState = rngState * 1664525u + 1013904223u;
    return (rngState >> 8) % n;
}

static void Fill(Observation& o, std::size_t nm, std::size_t ne)
{
    o = Observation{};
    o.nowMs = 100000; o.mainTankId = 1; o.groupId = 1; o.instanceId = 1;
    o.memberCount = nm; o.enemyCount = ne; o.castCount = ne / 2; o.threatCount = ne; o.hazardCount = 2;
    for (std::size_t i = 0; i < nm; ++i)
    {
        MemberObs& m = o.members[i];
        m.id = static_cast<std::uint32_t>(i + 1);
        m.role = i == 0 ? Role::Tank : (i % 5 == 1 ? Role::Healer : (i % 2 ? Role::Melee : Role::Ranged));
        m.hpPct = 40 + Rnd(60); m.maxHp = 5000; m.incomingDps = Rnd(500); m.maxMana = m.role == Role::Healer ? 1000 : 0;
        m.x = static_cast<double>(Rnd(40)); m.y = static_cast<double>(Rnd(40));
        m.hasInterrupt = i % 3 == 0; m.interruptRange = 30.0; m.healPower = Rnd(5) * 100;
    }
    for (std::size_t i = 0; i < ne; ++i)
    {
        EnemyObs& e = o.enemies[i];
        e.id = static_cast<std::uint32_t>(100 + i); e.hpPct = 20 + Rnd(80); e.isCaster = i % 3 == 0; e.isAdd = i % 4 == 0;
        e.x = static_cast<double>(Rnd(40)); e.y = static_cast<double>(Rnd(40));
        o.threats[i] = ThreatObs{e.id, 1, 1000, static_cast<std::uint32_t>(2 + Rnd(static_cast<std::uint32_t>(nm - 1))), Rnd(1200)};
    }
    for (std::size_t i = 0; i < o.castCount; ++i)
        o.casts[i] = CastObs{static_cast<std::uint32_t>(100 + i), static_cast<std::uint32_t>(500 + i), 100000u + 1000u + Rnd(3000), CastImportance::High, true};
    o.hazards[0] = HazardObs{1, 20.0, 20.0, 6.0, 0};
    o.hazards[1] = HazardObs{2, 5.0, 5.0, 4.0, 0};
}

static void Run(char const* label, std::size_t nm, std::size_t ne, int iters)
{
    auto obs = std::make_unique<Observation>();
    auto snap = std::make_unique<Snapshot>();
    Fill(*obs, nm, ne);
    std::uint64_t sink = 0;
    auto t0 = std::chrono::steady_clock::now();
    for (int i = 0; i < iters; ++i)
    {
        obs->nowMs += 1;
        Build(*obs, *snap);
        sink += snap->primaryTarget + snap->interruptCount + snap->healCount;
    }
    auto t1 = std::chrono::steady_clock::now();
    double const ns = std::chrono::duration<double, std::nano>(t1 - t0).count() / iters;
    std::printf("%-28s members=%2zu enemies=%2zu  %.0f ns/Build  (scoreEvals=%u candidateChecks=%u sink=%llu)\n", label,
                nm, ne, ns, snap->stats.scoreEvals, snap->stats.candidateChecks, static_cast<unsigned long long>(sink));
}

int main()
{
    Run("5-player dungeon pull", 5, 6, 200000);
    Run("10-player", 10, 12, 100000);
    Run("25-player raid", 25, 24, 50000);
    Run("40-player (limit)", 40, 32, 20000);
    return 0;
}
