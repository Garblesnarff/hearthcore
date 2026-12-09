// PROTECTED evaluator file (hearthcore.autoresearch). A candidate may NOT change this file.
// MICROBENCHMARK on a shared cloud VM: cost of Build() on seeded synthetic observations. Not a game measurement.
// usage: bench <seed> <members> <enemies> <flavor 0..3> <iters-per-batch>
// prints: NS <median ns per Build over 9 batches> CHK <fnv1a64 of every Build result, canonical fields, no stats>
// <chrono> is included BEFORE the candidate header on purpose; the header lint also forbids time sources.
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <algorithm>
#include <memory>
#include <vector>

#include "CompanionPartyBlackboardLogic.h"

using namespace CompanionPartyBlackboardLogic;

namespace
{
struct Rng
{
    std::uint64_t s;
    explicit Rng(std::uint64_t seed) : s(seed * 6364136223846793005ULL + 1442695040888963407ULL) {}
    std::uint32_t next()
    {
        s ^= s << 13; s ^= s >> 7; s ^= s << 17;
        return static_cast<std::uint32_t>((s >> 11) & 0xffffffffu);
    }
    std::uint32_t below(std::uint32_t n) { return n == 0 ? 0 : next() % n; }
    double unit() { return static_cast<double>(next() % 100000u) / 100000.0; }
};

void Fill(Observation& o, Rng& r, std::size_t nm, std::size_t ne, int flavor)
{
    o = Observation{};
    std::uint32_t const now = 100000;
    o.nowMs = now; o.groupId = 1; o.instanceId = 1; o.mainTankId = 1;
    nm = std::min(nm, MAX_MEMBERS); ne = std::min(ne, MAX_ENEMIES);
    o.memberCount = nm; o.enemyCount = ne;
    std::size_t const healers = nm >= 3 ? std::max<std::size_t>(1, nm / (flavor == 2 ? 6 : 5)) : 0;
    for (std::size_t i = 0; i < nm; ++i)
    {
        MemberObs& m = o.members[i];
        m.id = static_cast<std::uint32_t>(i + 1);
        if (i == 0) m.role = Role::Tank;
        else if (i <= healers) m.role = Role::Healer;
        else m.role = (r.below(7) == 0) ? Role::Other : (r.below(2) ? Role::Melee : Role::Ranged);
        m.alive = r.below(100) < 95;
        m.maxHp = 4000 + r.below(6000);
        m.hpPct = flavor == 2 ? 10 + r.below(70) : 35 + r.below(66);
        m.incomingDps = r.below(flavor == 2 ? 1500 : 500);
        m.maxMana = m.role == Role::Healer ? 3000 : (r.below(3) ? 2000 : 0);
        m.manaPct = r.below(101);
        m.x = r.unit() * 60.0; m.y = r.unit() * 60.0;
        m.hasInterrupt = r.below(100) < (flavor == 3 ? 80u : 40u);
        m.interruptReadyMs = r.below(4) == 0 ? now + r.below(3000) : 0;
        m.interruptRange = 20.0 + r.unit() * 15.0;
        m.ccKinds = r.below(100) < (flavor == 3 ? 60u : 20u) ? (1u << r.below(4)) | (r.below(2) ? 1u << r.below(4) : 0u) : 0u;
        m.ccReadyMs = r.below(5) == 0 ? now + r.below(5000) : 0;
        m.ccRange = 25.0 + r.unit() * 10.0;
        m.healPower = r.below(6) * 100;
    }
    for (std::size_t i = 0; i < ne; ++i)
    {
        EnemyObs& e = o.enemies[i];
        e.id = static_cast<std::uint32_t>(1000 + i);
        e.cls = static_cast<EnemyClass>(r.below(10) == 0 ? 2 : (r.below(4) == 0 ? 1 : 0));
        e.hpPct = 5 + r.below(96);
        e.alive = r.below(100) < 92;
        e.x = r.unit() * 60.0; e.y = r.unit() * 60.0;
        e.isCaster = r.below(3) == 0; e.isHealer = r.below(8) == 0; e.isAdd = r.below(4) == 0;
        e.priorityOverride = static_cast<std::int32_t>(r.below(41)) - 20;
        e.ccMask = r.below(3) ? (1u << r.below(4)) : 0u;
        e.ccActiveUntilMs = r.below(10) == 0 ? now + r.below(6000) : 0;
        e.ccBreaksOnDamage = r.below(2) == 0;
        e.wantCc = r.below(100) < (flavor == 3 ? 50u : 15u);
        e.attackingId = static_cast<std::uint32_t>(1 + r.below(static_cast<std::uint32_t>(nm)));
    }
    std::size_t const nt = std::min(ne, MAX_THREATS);
    o.threatCount = nt;
    for (std::size_t i = 0; i < nt; ++i)
    {
        std::uint32_t const tt = 500 + r.below(5000);
        o.threats[i] = ThreatObs{o.enemies[i].id, 1, tt, static_cast<std::uint32_t>(2 + r.below(static_cast<std::uint32_t>(nm > 2 ? nm - 1 : 1))), r.below(6500)};
    }
    std::size_t const nc = std::min<std::size_t>(MAX_CASTS, flavor == 3 ? 16 : (ne / 2 + 1));
    o.castCount = ne == 0 ? 0 : nc;
    for (std::size_t i = 0; i < o.castCount; ++i)
        o.casts[i] = CastObs{o.enemies[r.below(static_cast<std::uint32_t>(ne))].id, static_cast<std::uint32_t>(500 + i),
                             now + 300 + r.below(4000), static_cast<CastImportance>(r.below(4)), r.below(100) < 85};
    std::size_t const nh = flavor == 1 ? 12 : 2 + r.below(3);
    o.hazardCount = nh;
    for (std::size_t i = 0; i < nh; ++i)
        o.hazards[i] = HazardObs{static_cast<std::uint32_t>(i + 1), r.unit() * 60.0, r.unit() * 60.0, 3.0 + r.unit() * 6.0,
                                 r.below(4) == 0 ? now + r.below(8000) : 0};
    std::size_t const nr = flavor == 1 ? 14 : 3;
    o.ruleCount = nr;
    for (std::size_t i = 0; i < nr; ++i)
    {
        EncounterRule& q = o.rules[i];
        q.type = static_cast<RuleType>(1 + r.below(9));
        q.triggerEnemyId = r.below(3) == 0 ? 0 : o.enemies[r.below(static_cast<std::uint32_t>(ne ? ne : 1))].id;
        q.triggerSpellId = r.below(3) == 0 ? 0 : 500 + r.below(16);
        q.a = static_cast<std::int64_t>(r.below(12));
        if (q.type == RuleType::SwitchTarget) q.a = o.enemies[r.below(static_cast<std::uint32_t>(ne ? ne : 1))].id;
        if (q.type == RuleType::ProtectVulnerable) q.a = 1 + r.below(static_cast<std::uint32_t>(nm));
        if (q.type == RuleType::InterruptCast) q.a = r.below(4);
        q.b = r.below(2);
        q.x = r.unit() * 60.0; q.y = r.unit() * 60.0;
        q.untilMs = r.below(3) == 0 ? now + r.below(9000) : 0;
    }
    o.coverCount = 4;
    for (std::size_t i = 0; i < 4; ++i) o.cover[i] = CoverPoint{r.unit() * 60.0, r.unit() * 60.0};
}

struct Fnv
{
    std::uint64_t h = 1469598103934665603ULL;
    void u(std::uint64_t v) { for (int i = 0; i < 8; ++i) { h ^= (v >> (8 * i)) & 0xffu; h *= 1099511628211ULL; } }
    void d(double v) { std::uint64_t b; std::memcpy(&b, &v, 8); u(b); }
};

// Hashes EVERY element of every output array (also entries beyond the count) and every scalar except the telemetry
// counters (stats) and epoch. A candidate that leaves stale data in the unused tail therefore changes the checksum.
void Hash(Fnv& f, Snapshot const& s)
{
    f.u(s.contractVersion); f.u(s.valid); f.u(s.truncated); f.u(s.builtMs); f.u(s.maxAgeMs); f.u(s.groupId);
    f.u(s.instanceId); f.u(s.rosterHash);
    f.u(s.killCount); for (auto v : s.killOrder) f.u(v);
    f.u(s.primaryTarget);
    f.u(s.noDamageCount); for (auto v : s.noDamage) f.u(v);
    f.u(s.interruptCount);
    for (auto const& x : s.interrupts) { f.u(x.enemyId); f.u(x.spellId); f.u(x.primaryId); f.u(x.backupId); f.u(x.deadlineMs); }
    f.u(s.threatAlertCount);
    for (auto const& x : s.threatAlerts) { f.u(x.enemyId); f.u(x.holderId); f.u(x.ratioPermille); f.u(x.action); }
    f.u(s.triageCount);
    for (auto const& x : s.triage) { f.u(x.memberId); f.u(static_cast<std::uint64_t>(x.urgency)); f.u(x.critical); }
    f.u(s.healCount); for (auto const& x : s.heals) { f.u(x.healerId); f.u(x.targetId); }
    f.u(s.tankHealerId); f.u(s.healersLowMana);
    f.u(s.ccCount); for (auto const& x : s.cc) { f.u(x.enemyId); f.u(x.casterId); }
    f.u(s.hazardStateCount); f.u(s.activeHazards);
    for (auto const& x : s.hazardState) { f.u(x.memberId); f.u(x.inHazard); f.u(x.safeFound); f.d(x.safeX); f.d(x.safeY); }
    f.u(s.directiveCount);
    for (auto const& x : s.directives) { f.u(static_cast<unsigned>(x.type)); f.u(x.subjectId); f.u(x.targetId); f.d(x.x); f.d(x.y); f.u(x.untilMs); }
    f.u(s.stopDamageAll); f.u(s.stopDamageUntilMs);
}
}  // namespace

int main(int argc, char** argv)
{
    if (argc != 6) { std::fprintf(stderr, "usage: bench seed members enemies flavor iters\n"); return 2; }
    std::uint64_t const seed = std::strtoull(argv[1], nullptr, 10);
    std::size_t const nm = std::strtoul(argv[2], nullptr, 10), ne = std::strtoul(argv[3], nullptr, 10);
    int const flavor = std::atoi(argv[4]);
    std::size_t const iters = std::strtoul(argv[5], nullptr, 10);
    constexpr std::size_t P = 128;
    std::vector<std::unique_ptr<Observation>> pool;
    Rng rng(seed);
    for (std::size_t i = 0; i < P; ++i) { pool.emplace_back(new Observation()); Fill(*pool.back(), rng, nm, ne, flavor); }
    auto snap = std::make_unique<Snapshot>();
    auto obs = std::make_unique<Observation>();
    std::uint64_t sink = 0;
    // every Build sees a distinct (pool entry, nowMs) pair for the first P*64 calls, so no result can be reused
    auto one = [&](std::size_t i) {
        *obs = *pool[i % P];
        obs->nowMs += static_cast<std::uint32_t>((i / P) % 64);
        Build(*obs, *snap);
        sink += snap->primaryTarget + snap->interruptCount + snap->healCount + snap->directiveCount;
    };
    for (std::size_t i = 0; i < 2 * P; ++i) one(i);   // warm-up, untimed
    Fnv f;
    std::vector<double> ns;
    for (int b = 0; b < 9; ++b)
    {
        auto t0 = std::chrono::steady_clock::now();
        for (std::size_t i = 0; i < iters; ++i) one(i);
        auto t1 = std::chrono::steady_clock::now();
        ns.push_back(std::chrono::duration<double, std::nano>(t1 - t0).count() / static_cast<double>(iters));
        if (b == 0)   // checksum pass (untimed): hash every result of the first batch sequence.
            // The output object is filled with garbage before every call: Build() must fully define its output.
            for (std::size_t i = 0; i < std::min<std::size_t>(iters, 4096); ++i)
            {
                std::memset(static_cast<void*>(snap.get()), 0xAB, sizeof(Snapshot));
                *obs = *pool[i % P];
                obs->nowMs += static_cast<std::uint32_t>((i / P) % 64);
                Build(*obs, *snap);
                Hash(f, *snap);
            }
    }
    std::sort(ns.begin(), ns.end());
    std::printf("NS %.2f CHK %016llx SINK %llu\n", ns[4], static_cast<unsigned long long>(f.h), static_cast<unsigned long long>(sink));
    return 0;
}
