/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_PARTY_BLACKBOARD_LOGIC_H
#define PLAYERBOTS_COMPANION_PARTY_BLACKBOARD_LOGIC_H

#include <algorithm>
#include <array>
#include <cstddef>
#include <cmath>
#include <cstdint>

// Pure C++17 per-party tactical context ("blackboard"). Lane E / docs/intel/BLACKBOARD_DESIGN.md.
//
// One publisher (the elected lead tank, or one designated observer) writes an Observation once per update
// window. Build() turns it into an immutable Snapshot: kill order, interrupt assignments, threat alerts, heal
// triage, crowd-control assignments, hazards and encounter directives. Every bot then READS the snapshot instead
// of recomputing the same party-wide facts. The snapshot ADVISES. Class strategies keep their own logic and fall
// back to it whenever IsUsable() is false.
//
// Rules of this file:
//  - Zero AzerothCore includes. No Player*, Group*, Unit*. Plain ids and numbers only.
//  - Fixed-size arrays. Inputs above the limits are clamped and flagged (Snapshot::truncated). No heap use.
//  - Deterministic. Every ordering has a total key that ends in the id. Input order never changes the result.
//  - No time source, no randomness, no I/O, no locks. The caller passes nowMs.
//  - Not thread safe. One group in one map instance is updated by one map thread. Own one Board per
//    (groupId, instanceId) and publish and read it on that thread.
//  - Nothing here calls an LLM. Encounter data (EncounterRule) may come from an offline file.
namespace CompanionPartyBlackboardLogic
{
constexpr std::uint32_t CONTRACT_VERSION = 1;

constexpr std::size_t MAX_MEMBERS = 40;
constexpr std::size_t MAX_ENEMIES = 32;
constexpr std::size_t MAX_CASTS = 16;
constexpr std::size_t MAX_THREATS = 32;
constexpr std::size_t MAX_HAZARDS = 16;
constexpr std::size_t MAX_RULES = 16;
constexpr std::size_t MAX_COVER = 8;
constexpr std::size_t MAX_DIRECTIVES = 96;

constexpr std::uint32_t NO_ID = 0;

enum class Role : std::uint8_t { Other = 0, Tank = 1, Healer = 2, Melee = 3, Ranged = 4 };
enum class EnemyClass : std::uint8_t { Normal = 0, Elite = 1, Boss = 2 };
enum class CastImportance : std::uint8_t { Trivial = 0, Normal = 1, High = 2, Lethal = 3 };

enum class RuleType : std::uint8_t
{
    AvoidArea = 1,        // a = radius (yards), x/y = centre, untilMs = expiry (0 = while rule is active)
    InterruptCast = 2,    // triggerSpellId = spell to raise, a = CastImportance value
    Spread = 3,           // a = ring radius in yards (0 = default); x/y = centre
    Stack = 4,            // x/y = stack point; b = 1 means "on the main tank"
    SwitchTarget = 5,     // a = enemy id to focus
    PrioritizeAdds = 6,   // a = extra score for enemies flagged isAdd
    ProtectVulnerable = 7,  // a = member id to protect (healers triage it first)
    StopDamage = 8,       // all damage dealers stop until untilMs
    BehindCover = 9       // members move to the nearest cover point
};

enum class DirectiveType : std::uint8_t
{
    MoveTo = 1,       // subject member moves to x/y (spread, stack, cover)
    SafePoint = 2,    // subject member leaves a hazard; x/y is the nearest safe point
    FocusTarget = 3,  // all damage dealers: target = enemy id
    Protect = 4,      // target = member id to protect
    StopDamage = 5    // all damage dealers stop until untilMs
};

constexpr std::uint8_t ALERT_STOP_DAMAGE = 1;
constexpr std::uint8_t ALERT_TAUNT = 2;

struct Config
{
    std::uint32_t maxAgeMs = 2000;            // snapshot older than this is unusable
    std::uint32_t reactionMs = 400;           // an interrupt must be ready this long before the cast ends
    CastImportance minInterruptImportance = CastImportance::Normal;
    std::int32_t addBonus = 150;
    std::int32_t healerEnemyBonus = 400;
    std::int32_t casterEnemyBonus = 250;
    std::int32_t woundedWeight = 2;           // score per missing health percent
    std::uint32_t stopMeleePermille = 935;    // holder threat / tank threat at which a melee dps stops
    std::uint32_t stopRangedPermille = 1105;  // same for ranged
    std::uint32_t criticalTtdMs = 3000;       // time to die under which a member is critical
    std::uint32_t healFloorPermille = 50;     // deficit below this and no incoming damage: no triage entry
    std::uint32_t healerLowManaPct = 20;
    std::int64_t hazardMarginMilli = 2000;    // 2.0 yards, in thousandths
    std::int64_t defaultSpreadYards = 8;
};

struct MemberObs
{
    std::uint32_t id = NO_ID;
    Role role = Role::Other;
    bool alive = true;
    std::uint32_t hpPct = 100;       // 0..100
    std::uint32_t maxHp = 1;
    std::uint32_t incomingDps = 0;   // observed damage taken per second over the last window
    std::uint32_t manaPct = 100;
    std::uint32_t maxMana = 0;
    double x = 0.0, y = 0.0;
    bool hasInterrupt = false;
    std::uint32_t interruptReadyMs = 0;   // absolute time the interrupt is off cooldown
    double interruptRange = 0.0;
    std::uint32_t ccKinds = 0;            // bit mask of crowd-control kinds this member can cast
    std::uint32_t ccReadyMs = 0;
    double ccRange = 0.0;
    std::uint32_t healPower = 0;          // healing per second estimate (ordering only)
};

struct EnemyObs
{
    std::uint32_t id = NO_ID;
    EnemyClass cls = EnemyClass::Normal;
    std::uint32_t hpPct = 100;
    bool alive = true;
    double x = 0.0, y = 0.0;
    bool isCaster = false;
    bool isHealer = false;
    bool isAdd = false;
    std::int32_t priorityOverride = 0;      // from encounter data, -100..100
    std::uint32_t ccMask = 0;               // crowd-control kinds this enemy accepts
    std::uint32_t ccActiveUntilMs = 0;      // 0 = not crowd controlled
    bool ccBreaksOnDamage = false;
    bool wantCc = false;                    // encounter data or lead policy asks for crowd control
    std::uint32_t attackingId = NO_ID;      // member the enemy currently attacks
};

struct ThreatObs
{
    std::uint32_t enemyId = NO_ID;
    std::uint32_t tankId = NO_ID;
    std::uint32_t tankThreat = 0;
    std::uint32_t topOtherId = NO_ID;
    std::uint32_t topOtherThreat = 0;
};

struct CastObs
{
    std::uint32_t enemyId = NO_ID;
    std::uint32_t spellId = 0;
    std::uint32_t endMs = 0;
    CastImportance importance = CastImportance::Normal;
    bool interruptible = true;
};

struct HazardObs
{
    std::uint32_t id = NO_ID;
    double x = 0.0, y = 0.0;
    double radius = 0.0;
    std::uint32_t expiresMs = 0;   // 0 = until removed
};

struct EncounterRule
{
    RuleType type = RuleType::AvoidArea;
    std::uint32_t triggerEnemyId = NO_ID;   // 0 = no enemy needed
    std::uint32_t triggerSpellId = 0;       // 0 = no cast needed
    std::int64_t a = 0;
    std::int64_t b = 0;
    double x = 0.0, y = 0.0;
    std::uint32_t untilMs = 0;
};

struct CoverPoint
{
    double x = 0.0, y = 0.0;
};

struct Observation
{
    std::uint32_t nowMs = 0;
    std::uint32_t groupId = 0;
    std::uint32_t instanceId = 0;
    std::uint32_t rosterHash = 0;   // caller hash of the member id set; a change invalidates the snapshot
    std::uint32_t mainTankId = NO_ID;
    Config cfg;
    std::array<MemberObs, MAX_MEMBERS> members{};
    std::size_t memberCount = 0;
    std::array<EnemyObs, MAX_ENEMIES> enemies{};
    std::size_t enemyCount = 0;
    std::array<ThreatObs, MAX_THREATS> threats{};
    std::size_t threatCount = 0;
    std::array<CastObs, MAX_CASTS> casts{};
    std::size_t castCount = 0;
    std::array<HazardObs, MAX_HAZARDS> hazards{};
    std::size_t hazardCount = 0;
    std::array<EncounterRule, MAX_RULES> rules{};
    std::size_t ruleCount = 0;
    std::array<CoverPoint, MAX_COVER> cover{};
    std::size_t coverCount = 0;
};

struct InterruptAssignment
{
    std::uint32_t enemyId = NO_ID;
    std::uint32_t spellId = 0;
    std::uint32_t primaryId = NO_ID;   // member who must interrupt; NO_ID when nobody can
    std::uint32_t backupId = NO_ID;    // only for Lethal casts
    std::uint32_t deadlineMs = 0;
};

struct ThreatAlert
{
    std::uint32_t enemyId = NO_ID;
    std::uint32_t holderId = NO_ID;
    std::uint32_t ratioPermille = 0;   // top other threat / tank threat * 1000
    std::uint8_t action = 0;           // ALERT_* bits
};

struct HealAssignment
{
    std::uint32_t healerId = NO_ID;
    std::uint32_t targetId = NO_ID;    // NO_ID = free (nothing to heal; may drink)
};

struct TriageEntry
{
    std::uint32_t memberId = NO_ID;
    std::int64_t urgency = 0;
    bool critical = false;
};

struct CcAssignment
{
    std::uint32_t enemyId = NO_ID;
    std::uint32_t casterId = NO_ID;
};

struct MemberHazardState
{
    std::uint32_t memberId = NO_ID;
    bool inHazard = false;
    bool safeFound = false;
    double safeX = 0.0, safeY = 0.0;
};

struct Directive
{
    DirectiveType type = DirectiveType::MoveTo;
    std::uint32_t subjectId = NO_ID;   // member the directive is for (NO_ID = all damage dealers)
    std::uint32_t targetId = NO_ID;
    double x = 0.0, y = 0.0;
    std::uint32_t untilMs = 0;
};

struct BuildStats
{
    std::uint32_t scoreEvals = 0;       // enemy scores computed
    std::uint32_t candidateChecks = 0;  // member-versus-cast, member-versus-enemy checks
};

struct Snapshot
{
    std::uint32_t contractVersion = CONTRACT_VERSION;
    std::uint32_t epoch = 0;
    bool valid = false;
    bool truncated = false;           // an input array was clamped
    std::uint32_t builtMs = 0;
    std::uint32_t maxAgeMs = 0;
    std::uint32_t groupId = 0;
    std::uint32_t instanceId = 0;
    std::uint32_t rosterHash = 0;

    std::array<std::uint32_t, MAX_ENEMIES> killOrder{};
    std::size_t killCount = 0;
    std::uint32_t primaryTarget = NO_ID;
    std::array<std::uint32_t, MAX_ENEMIES> noDamage{};   // crowd controlled, break on damage
    std::size_t noDamageCount = 0;

    std::array<InterruptAssignment, MAX_CASTS> interrupts{};
    std::size_t interruptCount = 0;

    std::array<ThreatAlert, MAX_THREATS> threatAlerts{};
    std::size_t threatAlertCount = 0;

    std::array<TriageEntry, MAX_MEMBERS> triage{};
    std::size_t triageCount = 0;
    std::array<HealAssignment, MAX_MEMBERS> heals{};
    std::size_t healCount = 0;
    std::uint32_t tankHealerId = NO_ID;
    std::uint32_t healersLowMana = 0;

    std::array<CcAssignment, MAX_ENEMIES> cc{};
    std::size_t ccCount = 0;

    std::array<MemberHazardState, MAX_MEMBERS> hazardState{};
    std::size_t hazardStateCount = 0;
    std::uint32_t activeHazards = 0;

    std::array<Directive, MAX_DIRECTIVES> directives{};
    std::size_t directiveCount = 0;
    bool stopDamageAll = false;
    std::uint32_t stopDamageUntilMs = 0;

    BuildStats stats;
};

namespace detail
{
template <typename T, std::size_t N>
inline std::size_t Clamp(std::size_t count, std::array<T, N> const&, bool& truncated)
{
    if (count > N)
    {
        truncated = true;
        return N;
    }
    return count;
}

inline std::int64_t RoleCost(Role r)
{
    switch (r)
    {
        case Role::Healer: return 3;
        case Role::Tank: return 2;
        default: return 0;
    }
}

inline double Dist2(double ax, double ay, double bx, double by)
{
    double const dx = ax - bx;
    double const dy = ay - by;
    return dx * dx + dy * dy;
}

// True when t lies strictly after `now`. Wrap-safe for spans below 2^31 ms (about 24 days).
inline bool After(std::uint32_t t, std::uint32_t now) { return static_cast<std::int32_t>(t - now) > 0; }
// True when a is strictly earlier than b, wrap-safe.
inline bool EarlierThan(std::uint32_t a, std::uint32_t b) { return static_cast<std::int32_t>(a - b) < 0; }

// In range only when both positions are finite and the range is a number >= 0. NaN never passes (VAL-E D2).
inline bool InRange(double ax, double ay, double bx, double by, double range)
{
    if (!std::isfinite(ax) || !std::isfinite(ay) || !std::isfinite(bx) || !std::isfinite(by))
        return false;
    return range >= 0.0 && Dist2(ax, ay, bx, by) <= range * range;
}

inline bool IsDamageDealer(Role r) { return r == Role::Melee || r == Role::Ranged || r == Role::Other; }

// Insertion sort with a strict "before(a,b)" predicate. N is at most 40, no allocation, stable and deterministic.
template <typename T, typename Less>
inline void SortN(T* a, std::size_t n, Less before)
{
    for (std::size_t i = 1; i < n; ++i)
    {
        T v = a[i];
        std::size_t j = i;
        while (j > 0 && before(v, a[j - 1]))
        {
            a[j] = a[j - 1];
            --j;
        }
        a[j] = v;
    }
}

template <typename A>
inline void ZeroPrefix(A& arr, std::size_t used)
{
    std::size_t const n = used < arr.size() ? used : arr.size();
    for (std::size_t i = 0; i < n; ++i)
        arr[i] = typename A::value_type{};
}

inline void AddDirective(Snapshot& s, Directive const& d)
{
    if (s.directiveCount < MAX_DIRECTIVES)
        s.directives[s.directiveCount++] = d;
    else
        s.truncated = true;
}
}  // namespace detail

// Direction table for safe-point and spread search. 8 compass directions, no trig.
constexpr double D45 = 0.7071067811865476;
constexpr std::array<double, 8> DIR_X = {1.0, D45, 0.0, -D45, -1.0, -D45, 0.0, D45};
constexpr std::array<double, 8> DIR_Y = {0.0, D45, 1.0, D45, 0.0, -D45, -1.0, -D45};

inline bool PointInHazard(Snapshot const&, Observation const& obs, HazardObs const* hz, std::size_t nh, double x,
                          double y, double marginYards)
{
    (void)obs;
    for (std::size_t i = 0; i < nh; ++i)
    {
        double const r = hz[i].radius + marginYards;
        if (detail::Dist2(x, y, hz[i].x, hz[i].y) < r * r)
            return true;
    }
    return false;
}

// Build the snapshot from one observation. Deterministic. Same observation (in any record order) gives the
// same snapshot. `epoch` is set by the Board, not here.
inline void Build(Observation const& in, Snapshot& out)
{
    std::uint32_t const keepEpoch = out.epoch;
    // Reset only what the previous Build wrote: the arrays beyond the counts are never read.
    detail::ZeroPrefix(out.killOrder, out.killCount); out.killCount = 0; out.primaryTarget = NO_ID;
    detail::ZeroPrefix(out.noDamage, out.noDamageCount); out.noDamageCount = 0;
    detail::ZeroPrefix(out.interrupts, out.interruptCount); out.interruptCount = 0;
    detail::ZeroPrefix(out.threatAlerts, out.threatAlertCount); out.threatAlertCount = 0;
    detail::ZeroPrefix(out.triage, out.triageCount); out.triageCount = 0;
    detail::ZeroPrefix(out.heals, out.healCount); out.healCount = 0;
    detail::ZeroPrefix(out.cc, out.ccCount); out.ccCount = 0;
    detail::ZeroPrefix(out.hazardState, out.hazardStateCount); out.hazardStateCount = 0;
    detail::ZeroPrefix(out.directives, out.directiveCount); out.directiveCount = 0;
    out.contractVersion = CONTRACT_VERSION; out.valid = false; out.truncated = false;
    out.tankHealerId = NO_ID; out.healersLowMana = 0; out.activeHazards = 0;
    out.stopDamageAll = false; out.stopDamageUntilMs = 0; out.stats = BuildStats{};
    out.epoch = keepEpoch;
    out.valid = true;
    out.builtMs = in.nowMs;
    out.maxAgeMs = in.cfg.maxAgeMs;
    out.groupId = in.groupId;
    out.instanceId = in.instanceId;
    out.rosterHash = in.rosterHash;
    Config const& cfg = in.cfg;
    std::uint32_t const now = in.nowMs;

    bool trunc = false;
    std::size_t const nm = detail::Clamp(in.memberCount, in.members, trunc);
    std::size_t const ne = detail::Clamp(in.enemyCount, in.enemies, trunc);
    std::size_t const nt = detail::Clamp(in.threatCount, in.threats, trunc);
    std::size_t const nc = detail::Clamp(in.castCount, in.casts, trunc);
    std::size_t const nh = detail::Clamp(in.hazardCount, in.hazards, trunc);
    std::size_t const nr = detail::Clamp(in.ruleCount, in.rules, trunc);
    std::size_t const ncv = detail::Clamp(in.coverCount, in.cover, trunc);
    out.truncated = trunc;

    MemberObs const* M = in.members.data();
    EnemyObs const* E = in.enemies.data();

    auto enemyAlive = [&](std::uint32_t id) {
        for (std::size_t i = 0; i < ne; ++i)
            if (E[i].id == id && E[i].alive)
                return true;
        return false;
    };
    auto castExists = [&](std::uint32_t spell) {
        for (std::size_t i = 0; i < nc; ++i)
            if (in.casts[i].spellId == spell)
                return true;
        return false;
    };
    auto ruleActive = [&](EncounterRule const& r) {
        if (r.triggerEnemyId != NO_ID && !enemyAlive(r.triggerEnemyId))
            return false;
        if (r.triggerSpellId != 0 && !castExists(r.triggerSpellId))
            return false;
        if (r.untilMs != 0 && !detail::After(r.untilMs, now))   // VAL-E D3: an expired rule is inert
            return false;
        return true;
    };

    // ---- active rules, in a canonical order (type, trigger enemy, trigger spell, a, b) -----------------------
    std::array<EncounterRule, MAX_RULES> rules{};
    std::size_t nrules = 0;
    for (std::size_t i = 0; i < nr; ++i)
        if (ruleActive(in.rules[i]))
            rules[nrules++] = in.rules[i];
    detail::SortN(rules.data(), nrules, [](EncounterRule const& a, EncounterRule const& b) {
        if (a.type != b.type) return a.type < b.type;
        if (a.triggerEnemyId != b.triggerEnemyId) return a.triggerEnemyId < b.triggerEnemyId;
        if (a.triggerSpellId != b.triggerSpellId) return a.triggerSpellId < b.triggerSpellId;
        if (a.a != b.a) return a.a < b.a;
        if (a.b != b.b) return a.b < b.b;
        if (a.x != b.x) return a.x < b.x;
        if (a.y != b.y) return a.y < b.y;
        return detail::EarlierThan(a.untilMs, b.untilMs);
    });

    std::int64_t addRuleBonus = 0;
    std::uint32_t switchTarget = NO_ID;
    std::uint32_t protectedMember = NO_ID;
    for (std::size_t i = 0; i < nrules; ++i)
    {
        EncounterRule const& r = rules[i];
        if (r.type == RuleType::PrioritizeAdds)
            addRuleBonus += r.a;
        else if (r.type == RuleType::SwitchTarget && switchTarget == NO_ID && enemyAlive(static_cast<std::uint32_t>(r.a)))
            switchTarget = static_cast<std::uint32_t>(r.a);
        else if (r.type == RuleType::ProtectVulnerable && protectedMember == NO_ID)
            protectedMember = static_cast<std::uint32_t>(r.a);
        else if (r.type == RuleType::StopDamage)
        {
            out.stopDamageAll = true;
            if (r.untilMs > out.stopDamageUntilMs)
                out.stopDamageUntilMs = r.untilMs;
        }
    }

    // ---- kill order and crowd-control protection ------------------------------------------------------------
    struct Scored
    {
        std::uint32_t id;
        std::int64_t score;
        std::uint32_t hp;
    };
    std::array<Scored, MAX_ENEMIES> sc{};
    std::size_t nsc = 0;
    for (std::size_t i = 0; i < ne; ++i)
    {
        EnemyObs const& e = E[i];
        if (!e.alive)
            continue;
        bool const ccd = e.ccActiveUntilMs != 0 && detail::After(e.ccActiveUntilMs, now);
        if (ccd && e.ccBreaksOnDamage)
        {
            out.noDamage[out.noDamageCount++] = e.id;
            continue;
        }
        ++out.stats.scoreEvals;
        std::int64_t s = e.cls == EnemyClass::Boss ? 300 : (e.cls == EnemyClass::Elite ? 200 : 100);
        if (e.isHealer) s += cfg.healerEnemyBonus;
        else if (e.isCaster) s += cfg.casterEnemyBonus;
        if (e.isAdd) s += cfg.addBonus + addRuleBonus;
        s += static_cast<std::int64_t>(e.priorityOverride) * 10;
        s += static_cast<std::int64_t>(100 - std::min<std::uint32_t>(e.hpPct, 100)) * cfg.woundedWeight;
        sc[nsc++] = Scored{e.id, s, e.hpPct};
    }
    detail::SortN(sc.data(), nsc, [](Scored const& a, Scored const& b) {
        if (a.score != b.score) return a.score > b.score;
        if (a.hp != b.hp) return a.hp < b.hp;
        return a.id < b.id;
    });
    detail::SortN(out.noDamage.data(), out.noDamageCount, [](std::uint32_t a, std::uint32_t b) { return a < b; });
    for (std::size_t i = 0; i < nsc; ++i)
        out.killOrder[out.killCount++] = sc[i].id;
    if (switchTarget != NO_ID)
    {
        bool inList = false;
        for (std::size_t i = 0; i < out.killCount; ++i)
            if (out.killOrder[i] == switchTarget)
                inList = true;
        if (inList)
        {
            std::size_t pos = 0;
            while (out.killOrder[pos] != switchTarget)
                ++pos;
            for (; pos > 0; --pos)
                out.killOrder[pos] = out.killOrder[pos - 1];
            out.killOrder[0] = switchTarget;
            // VAL-E D1: never focus an enemy that is crowd-controlled and breaks on damage.
            Directive d;
            d.type = DirectiveType::FocusTarget;
            d.targetId = switchTarget;
            detail::AddDirective(out, d);
        }
    }
    out.primaryTarget = out.killCount ? out.killOrder[0] : NO_ID;

    // ---- interrupts ------------------------------------------------------------------------------------------
    struct CastRef
    {
        std::uint32_t enemyId, spellId, endMs;
        CastImportance imp;
    };
    std::array<CastRef, MAX_CASTS> crs{};
    std::size_t ncr = 0;
    for (std::size_t i = 0; i < nc; ++i)
    {
        CastObs const& c = in.casts[i];
        if (!c.interruptible || !enemyAlive(c.enemyId))
            continue;
        CastImportance imp = c.importance;
        for (std::size_t k = 0; k < nrules; ++k)
            if (rules[k].type == RuleType::InterruptCast && rules[k].triggerSpellId == c.spellId &&
                static_cast<std::uint8_t>(rules[k].a) > static_cast<std::uint8_t>(imp))
                imp = static_cast<CastImportance>(rules[k].a);
        if (static_cast<std::uint8_t>(imp) < static_cast<std::uint8_t>(cfg.minInterruptImportance))
            continue;
        if (!detail::After(c.endMs, now + cfg.reactionMs))
            continue;
        crs[ncr++] = CastRef{c.enemyId, c.spellId, c.endMs, imp};
    }
    detail::SortN(crs.data(), ncr, [](CastRef const& a, CastRef const& b) {
        if (a.imp != b.imp) return static_cast<int>(a.imp) > static_cast<int>(b.imp);
        if (a.endMs != b.endMs) return detail::EarlierThan(a.endMs, b.endMs);
        if (a.enemyId != b.enemyId) return a.enemyId < b.enemyId;
        return a.spellId < b.spellId;
    });
    std::array<bool, MAX_MEMBERS> intTaken{};
    auto pickInterrupter = [&](CastRef const& c) -> std::uint32_t {
        EnemyObs const* en = nullptr;
        for (std::size_t i = 0; i < ne; ++i)
            if (E[i].id == c.enemyId)
                en = &E[i];
        if (!en)
            return NO_ID;
        std::size_t best = nm;
        for (std::size_t i = 0; i < nm; ++i)
        {
            ++out.stats.candidateChecks;
            MemberObs const& m = M[i];
            if (!m.alive || !m.hasInterrupt || intTaken[i])
                continue;
            if (detail::After(m.interruptReadyMs, c.endMs - cfg.reactionMs))
                continue;
            if (!detail::InRange(m.x, m.y, en->x, en->y, m.interruptRange))
                continue;
            if (best == nm)
            {
                best = i;
                continue;
            }
            MemberObs const& b = M[best];
            std::int64_t const mc = detail::RoleCost(m.role), bc = detail::RoleCost(b.role);
            if (mc != bc ? mc < bc : (m.interruptReadyMs != b.interruptReadyMs
                                          ? detail::EarlierThan(m.interruptReadyMs, b.interruptReadyMs)   // D9: wrap-safe
                                          : m.id < b.id))
                best = i;
        }
        if (best == nm)
            return NO_ID;
        intTaken[best] = true;
        return M[best].id;
    };
    for (std::size_t i = 0; i < ncr; ++i)
    {
        InterruptAssignment a;
        a.enemyId = crs[i].enemyId;
        a.spellId = crs[i].spellId;
        a.deadlineMs = crs[i].endMs;
        a.primaryId = pickInterrupter(crs[i]);
        if (a.primaryId != NO_ID && crs[i].imp == CastImportance::Lethal)
            a.backupId = pickInterrupter(crs[i]);
        out.interrupts[out.interruptCount++] = a;
    }

    // ---- threat -----------------------------------------------------------------------------------------------
    auto findMember = [&](std::uint32_t id) -> MemberObs const* {
        for (std::size_t i = 0; i < nm; ++i)
            if (M[i].id == id)
                return &M[i];
        return nullptr;
    };
    for (std::size_t i = 0; i < nt; ++i)
    {
        ThreatObs const& t = in.threats[i];
        if (!enemyAlive(t.enemyId))
            continue;
        std::uint64_t const tank = t.tankThreat == 0 ? 1 : t.tankThreat;
        std::uint64_t const ratio64 = static_cast<std::uint64_t>(t.topOtherThreat) * 1000ull / tank;
        std::uint32_t const ratio = ratio64 > 0xFFFFFFFFull ? 0xFFFFFFFFu : static_cast<std::uint32_t>(ratio64);
        MemberObs const* holder = findMember(t.topOtherId);
        std::uint8_t act = 0;
        if (holder && holder->alive && detail::IsDamageDealer(holder->role))
        {
            std::uint32_t const limit = holder->role == Role::Ranged ? cfg.stopRangedPermille : cfg.stopMeleePermille;
            if (ratio >= limit)
                act |= ALERT_STOP_DAMAGE;
        }
        if (ratio >= 1000 || t.tankThreat == 0)
            act |= ALERT_TAUNT;
        if (act)
            out.threatAlerts[out.threatAlertCount++] =
                ThreatAlert{t.enemyId, t.topOtherId, ratio, act};
    }
    detail::SortN(out.threatAlerts.data(), out.threatAlertCount, [](ThreatAlert const& a, ThreatAlert const& b) {
        if (a.ratioPermille != b.ratioPermille) return a.ratioPermille > b.ratioPermille;
        return a.enemyId < b.enemyId;
    });

    // ---- healer awareness ------------------------------------------------------------------------------------
    std::array<TriageEntry, MAX_MEMBERS> tri{};
    std::size_t ntri = 0;
    for (std::size_t i = 0; i < nm; ++i)
    {
        MemberObs const& m = M[i];
        if (!m.alive)
            continue;
        std::uint32_t const hp = std::min<std::uint32_t>(m.hpPct, 100);
        std::int64_t const deficit = static_cast<std::int64_t>(100 - hp) * 10;   // permille
        std::uint64_t const curHp = static_cast<std::uint64_t>(m.maxHp) * hp / 100u;
        std::uint64_t const ttd =
            m.incomingDps > 0 ? curHp * 1000ull / m.incomingDps : 0xFFFFFFFFull;
        bool const critical = ttd <= cfg.criticalTtdMs;
        bool const vulnerable = (m.id == protectedMember);
        if (deficit < static_cast<std::int64_t>(cfg.healFloorPermille) && !critical && !vulnerable)
            continue;
        std::int64_t u = deficit;
        u += m.role == Role::Tank ? 150 : (m.role == Role::Healer ? 100 : 0);
        u += critical ? 2000 : (ttd <= 2ull * cfg.criticalTtdMs ? 800 : 0);
        if (vulnerable) u += 1500;
        tri[ntri++] = TriageEntry{m.id, u, critical};
    }
    detail::SortN(tri.data(), ntri, [](TriageEntry const& a, TriageEntry const& b) {
        if (a.urgency != b.urgency) return a.urgency > b.urgency;
        return a.memberId < b.memberId;
    });
    for (std::size_t i = 0; i < ntri; ++i)
        out.triage[out.triageCount++] = tri[i];

    std::array<bool, MAX_MEMBERS> healerBusy{};
    std::array<bool, MAX_MEMBERS> healerUsable{};
    for (std::size_t i = 0; i < nm; ++i)
    {
        MemberObs const& m = M[i];
        if (m.role != Role::Healer || !m.alive)
            continue;
        if (m.maxMana > 0 && m.manaPct == 0)
            continue;   // out of mana: cannot heal
        healerUsable[i] = true;
        if (m.maxMana > 0 && m.manaPct < cfg.healerLowManaPct)
            ++out.healersLowMana;
    }
    auto bestHealer = [&](bool avoidLowMana) -> std::size_t {
        std::size_t best = nm;
        for (std::size_t i = 0; i < nm; ++i)
        {
            ++out.stats.candidateChecks;
            if (!healerUsable[i] || healerBusy[i])
                continue;
            bool const low = M[i].maxMana > 0 && M[i].manaPct < cfg.healerLowManaPct;
            if (avoidLowMana && low)
                continue;
            if (best == nm)
            {
                best = i;
                continue;
            }
            MemberObs const& a = M[i];
            MemberObs const& b = M[best];
            if (a.healPower != b.healPower ? a.healPower > b.healPower : a.id < b.id)
                best = i;
        }
        return best;
    };
    // The tank healer is the best usable healer (not low on mana if possible). It takes the main tank first.
    std::size_t tankIdx = nm;
    MemberObs const* const liveTank = findMember(in.mainTankId);
    if (in.mainTankId != NO_ID && liveTank && liveTank->alive)   // VAL-E D4: no reservation for a dead or absent tank
    {
        tankIdx = bestHealer(true);
        if (tankIdx == nm)
            tankIdx = bestHealer(false);
        if (tankIdx != nm)
            out.tankHealerId = M[tankIdx].id;
    }
    std::array<bool, MAX_MEMBERS> triDone{};
    if (tankIdx != nm)
        for (std::size_t t = 0; t < ntri; ++t)
            if (tri[t].memberId == in.mainTankId)
            {
                healerBusy[tankIdx] = true;
                triDone[t] = true;
                out.heals[out.healCount++] = HealAssignment{M[tankIdx].id, tri[t].memberId};
            }
    for (std::size_t t = 0; t < ntri; ++t)
    {
        if (triDone[t])
            continue;
        std::size_t h = bestHealer(true);
        if (h == nm)
            h = bestHealer(false);
        if (h == nm)
            break;
        healerBusy[h] = true;
        triDone[t] = true;
        out.heals[out.healCount++] = HealAssignment{M[h].id, tri[t].memberId};
    }
    // Spare healers: a second healer joins a critical target only when no healer is free for the triage list.
    bool allCovered = true;
    for (std::size_t t = 0; t < ntri; ++t)
        if (!triDone[t])
            allCovered = false;
    for (std::size_t t = 0; t < ntri && allCovered && out.healCount < MAX_MEMBERS; ++t)
    {
        if (!tri[t].critical)
            continue;
        std::size_t h = bestHealer(false);
        if (h == nm)
            break;
        healerBusy[h] = true;
        out.heals[out.healCount++] = HealAssignment{M[h].id, tri[t].memberId};
    }
    for (std::size_t i = 0; i < nm && out.healCount < MAX_MEMBERS; ++i)
        if (healerUsable[i] && !healerBusy[i])
            out.heals[out.healCount++] = HealAssignment{M[i].id, NO_ID};
    detail::SortN(out.heals.data(), out.healCount, [](HealAssignment const& a, HealAssignment const& b) {
        if (a.healerId != b.healerId) return a.healerId < b.healerId;
        return a.targetId < b.targetId;
    });

    // ---- crowd control ---------------------------------------------------------------------------------------
    std::array<std::uint32_t, MAX_ENEMIES> ccWant{};
    std::size_t nwant = 0;
    for (std::size_t k = 0; k < out.killCount; ++k)   // highest priority enemy first
        for (std::size_t i = 0; i < ne; ++i)
            if (E[i].id == out.killOrder[k] && E[i].wantCc && E[i].ccMask != 0 &&
                !(E[i].ccActiveUntilMs != 0 && detail::After(E[i].ccActiveUntilMs, now)))
                ccWant[nwant++] = E[i].id;
    std::array<bool, MAX_MEMBERS> ccTaken{};
    for (std::size_t w = 0; w < nwant; ++w)
    {
        EnemyObs const* en = nullptr;
        for (std::size_t i = 0; i < ne; ++i)
            if (E[i].id == ccWant[w])
                en = &E[i];
        std::size_t best = nm;
        for (std::size_t i = 0; i < nm; ++i)
        {
            ++out.stats.candidateChecks;
            MemberObs const& m = M[i];
            if (!m.alive || ccTaken[i] || m.role == Role::Tank || (m.ccKinds & en->ccMask) == 0)
                continue;
            if (detail::After(m.ccReadyMs, now))
                continue;
            if (!detail::InRange(m.x, m.y, en->x, en->y, m.ccRange))
                continue;
            if (best == nm)
            {
                best = i;
                continue;
            }
            MemberObs const& b = M[best];
            std::int64_t const mc = detail::RoleCost(m.role), bc = detail::RoleCost(b.role);
            if (mc != bc ? mc < bc : m.id < b.id)
                best = i;
        }
        if (best == nm)
            continue;
        ccTaken[best] = true;
        out.cc[out.ccCount++] = CcAssignment{en->id, M[best].id};
    }

    // ---- hazards ---------------------------------------------------------------------------------------------
    std::array<HazardObs, MAX_HAZARDS + MAX_RULES> hz{};
    std::size_t nhz = 0;
    for (std::size_t i = 0; i < nh; ++i)
        if (in.hazards[i].expiresMs == 0 || detail::After(in.hazards[i].expiresMs, now))
            hz[nhz++] = in.hazards[i];
    for (std::size_t i = 0; i < nrules; ++i)
        if (rules[i].type == RuleType::AvoidArea && (rules[i].untilMs == 0 || detail::After(rules[i].untilMs, now)))
            hz[nhz++] = HazardObs{0, rules[i].x, rules[i].y, static_cast<double>(rules[i].a), rules[i].untilMs};
    out.activeHazards = static_cast<std::uint32_t>(nhz);
    // VAL-E D5/D6: at most one movement directive per member (a safe point wins over rule moves; the first rule in
    // canonical order wins over later rules). With this cap the directive list can never reach MAX_DIRECTIVES.
    std::array<Directive, MAX_MEMBERS> moveSlot{};
    std::array<bool, MAX_MEMBERS> hasMove{};
    double const margin = static_cast<double>(cfg.hazardMarginMilli) / 1000.0;
    if (nhz > 0)
    {
        for (std::size_t i = 0; i < nm; ++i)
        {
            MemberObs const& m = M[i];
            if (!m.alive)
                continue;
            if (!PointInHazard(out, in, hz.data(), nhz, m.x, m.y, margin))
                continue;
            MemberHazardState st;
            st.memberId = m.id;
            st.inHazard = true;
            static constexpr double steps[5] = {5.0, 10.0, 15.0, 20.0, 30.0};
            for (std::size_t s = 0; s < 5 && !st.safeFound; ++s)
                for (std::size_t d = 0; d < 8 && !st.safeFound; ++d)
                {
                    double const px = m.x + DIR_X[d] * steps[s];
                    double const py = m.y + DIR_Y[d] * steps[s];
                    if (!PointInHazard(out, in, hz.data(), nhz, px, py, margin))
                    {
                        st.safeFound = true;
                        st.safeX = px;
                        st.safeY = py;
                    }
                }
            out.hazardState[out.hazardStateCount++] = st;
            if (st.safeFound)
            {
                Directive d;
                d.type = DirectiveType::SafePoint;
                d.subjectId = m.id;
                d.x = st.safeX;
                d.y = st.safeY;
                moveSlot[i] = d;
                hasMove[i] = true;
            }
        }
    }

    // ---- remaining encounter primitives ----------------------------------------------------------------------
    MemberObs const* mainTank = findMember(in.mainTankId);
    // Offer a rule move to member index k. Refused when the member already has a move, the destination is not a
    // finite point, or the destination lies inside an active hazard (VAL-E D5/D6/D7).
    auto offerMove = [&](std::size_t k, double x, double y) {
        if (hasMove[k] || !std::isfinite(x) || !std::isfinite(y))
            return;
        if (nhz > 0 && PointInHazard(out, in, hz.data(), nhz, x, y, margin))
            return;
        Directive d;
        d.type = DirectiveType::MoveTo;
        d.subjectId = M[k].id;
        d.x = x;
        d.y = y;
        moveSlot[k] = d;
        hasMove[k] = true;
    };
    auto indexOf = [&](std::uint32_t id) {
        for (std::size_t k = 0; k < nm; ++k)
            if (M[k].id == id)
                return k;
        return nm;
    };
    for (std::size_t i = 0; i < nrules; ++i)
    {
        EncounterRule const& r = rules[i];
        if (r.type == RuleType::Stack)
        {
            double sx = r.x, sy = r.y;
            if (r.b == 1 && mainTank)
            {
                sx = mainTank->x;
                sy = mainTank->y;
            }
            for (std::size_t k = 0; k < nm; ++k)
                if (M[k].alive && M[k].role != Role::Tank)
                    offerMove(k, sx, sy);
        }
        else if (r.type == RuleType::Spread)
        {
            double const radius = r.a > 0 ? static_cast<double>(r.a) : static_cast<double>(cfg.defaultSpreadYards);
            std::size_t idx = 0;
            // members in ascending id order
            std::array<std::uint32_t, MAX_MEMBERS> ids{};
            std::size_t nid = 0;
            for (std::size_t k = 0; k < nm; ++k)
                if (M[k].alive && M[k].role != Role::Tank)
                    ids[nid++] = M[k].id;
            detail::SortN(ids.data(), nid, [](std::uint32_t a, std::uint32_t b) { return a < b; });
            for (; idx < nid; ++idx)
            {
                double const ring = radius * static_cast<double>(1 + idx / 8);
                offerMove(indexOf(ids[idx]), r.x + DIR_X[idx % 8] * ring, r.y + DIR_Y[idx % 8] * ring);
            }
        }
        else if (r.type == RuleType::BehindCover && ncv > 0)
        {
            for (std::size_t k = 0; k < nm; ++k)
            {
                if (!M[k].alive)
                    continue;
                std::size_t bi = 0;
                double bd = detail::Dist2(M[k].x, M[k].y, in.cover[0].x, in.cover[0].y);
                for (std::size_t c = 1; c < ncv; ++c)
                {
                    double const d2 = detail::Dist2(M[k].x, M[k].y, in.cover[c].x, in.cover[c].y);
                    if (d2 < bd)
                    {
                        bd = d2;
                        bi = c;
                    }
                }
                offerMove(k, in.cover[bi].x, in.cover[bi].y);
            }
        }
        else if (r.type == RuleType::ProtectVulnerable)
        {
            MemberObs const* pm = findMember(static_cast<std::uint32_t>(r.a));
            if (!pm || !pm->alive)   // VAL-E D8: no protect directive for an absent or dead member
                continue;
            Directive d;
            d.type = DirectiveType::Protect;
            d.targetId = static_cast<std::uint32_t>(r.a);
            detail::AddDirective(out, d);
        }
        else if (r.type == RuleType::StopDamage)
        {
            Directive d;
            d.type = DirectiveType::StopDamage;
            d.untilMs = r.untilMs;
            detail::AddDirective(out, d);
        }
    }
    for (std::size_t k = 0; k < nm; ++k)
        if (hasMove[k])
            detail::AddDirective(out, moveSlot[k]);
    // Directives: canonical order (type, subject, target, x, y).
    detail::SortN(out.directives.data(), out.directiveCount, [](Directive const& a, Directive const& b) {
        if (a.type != b.type) return a.type < b.type;
        if (a.subjectId != b.subjectId) return a.subjectId < b.subjectId;
        if (a.targetId != b.targetId) return a.targetId < b.targetId;
        if (a.x != b.x) return a.x < b.x;
        return a.y < b.y;
    });
    std::sort(out.cc.begin(), out.cc.begin() + static_cast<std::ptrdiff_t>(out.ccCount),
              [](CcAssignment const& a, CcAssignment const& b) { return a.enemyId < b.enemyId; });
    std::sort(out.hazardState.begin(), out.hazardState.begin() + static_cast<std::ptrdiff_t>(out.hazardStateCount),
              [](MemberHazardState const& a, MemberHazardState const& b) { return a.memberId < b.memberId; });
}

// Owner of one snapshot. Epoch rises on every Publish and every Invalidate.
class Board
{
public:
    void Publish(Observation const& obs)
    {
        ++epoch_;
        snap_.epoch = epoch_;
        Build(obs, snap_);
    }
    // Wipe, instance change, roster change, leader change, owner command: drop everything now.
    void Invalidate()
    {
        ++epoch_;
        snap_ = Snapshot{};
        snap_.epoch = epoch_;
    }
    Snapshot const& Get() const { return snap_; }
    std::uint32_t Epoch() const { return epoch_; }

private:
    std::uint32_t epoch_ = 0;
    Snapshot snap_{};
};

// Readers call this first. False means: use the existing per-bot logic.
inline bool IsUsable(Snapshot const& s, std::uint32_t nowMs, std::uint32_t groupId, std::uint32_t instanceId,
                     std::uint32_t rosterHash)
{
    if (!s.valid || s.contractVersion != CONTRACT_VERSION)
        return false;
    if (s.groupId != groupId || s.instanceId != instanceId || s.rosterHash != rosterHash)
        return false;
    std::uint32_t const age = nowMs - s.builtMs;   // unsigned wrap is intended
    return age <= s.maxAgeMs;
}

// ---- O(small) per-bot lookups ---------------------------------------------------------------------------------
inline std::uint32_t InterruptTargetFor(Snapshot const& s, std::uint32_t memberId, std::uint32_t* spellOut = nullptr)
{
    for (std::size_t i = 0; i < s.interruptCount; ++i)
        if (s.interrupts[i].primaryId == memberId || s.interrupts[i].backupId == memberId)
        {
            if (spellOut)
                *spellOut = s.interrupts[i].spellId;
            return s.interrupts[i].enemyId;
        }
    return NO_ID;
}

inline std::uint32_t HealTargetFor(Snapshot const& s, std::uint32_t healerId)
{
    for (std::size_t i = 0; i < s.healCount; ++i)
        if (s.heals[i].healerId == healerId)
            return s.heals[i].targetId;
    return NO_ID;
}

inline bool MustStopDamage(Snapshot const& s, std::uint32_t memberId, std::uint32_t nowMs)
{
    if (s.stopDamageAll && (s.stopDamageUntilMs == 0 || detail::After(s.stopDamageUntilMs, nowMs)))   // D9 wrap-safe
        return true;
    for (std::size_t i = 0; i < s.threatAlertCount; ++i)
        if (s.threatAlerts[i].holderId == memberId && (s.threatAlerts[i].action & ALERT_STOP_DAMAGE))
            return true;
    return false;
}

inline bool TankMustTaunt(Snapshot const& s, std::uint32_t enemyId)
{
    for (std::size_t i = 0; i < s.threatAlertCount; ++i)
        if (s.threatAlerts[i].enemyId == enemyId && (s.threatAlerts[i].action & ALERT_TAUNT))
            return true;
    return false;
}

inline bool IsProtectedFromDamage(Snapshot const& s, std::uint32_t enemyId)
{
    for (std::size_t i = 0; i < s.noDamageCount; ++i)
        if (s.noDamage[i] == enemyId)
            return true;
    return false;
}

inline std::uint32_t CcCasterFor(Snapshot const& s, std::uint32_t enemyId)
{
    for (std::size_t i = 0; i < s.ccCount; ++i)
        if (s.cc[i].enemyId == enemyId)
            return s.cc[i].casterId;
    return NO_ID;
}

inline MemberHazardState const* HazardStateFor(Snapshot const& s, std::uint32_t memberId)
{
    for (std::size_t i = 0; i < s.hazardStateCount; ++i)
        if (s.hazardState[i].memberId == memberId)
            return &s.hazardState[i];
    return nullptr;
}
}  // namespace CompanionPartyBlackboardLogic

#endif  // PLAYERBOTS_COMPANION_PARTY_BLACKBOARD_LOGIC_H
