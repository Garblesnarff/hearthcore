#ifndef _PLAYERBOT_COMPANIONTANKPULLLOGIC_H
#define _PLAYERBOT_COMPANIONTANKPULLLOGIC_H

#include <cstdint>
#include <vector>

// Pure C++17 logic for all-class tank pre-pull self-buffs and ranged-pull openers (#256).
// Zero AzerothCore header dependencies so CompanionLeadStrategy.cpp and standalone C++17 tests
// share identical decision rules across Warrior, Paladin, Death Knight, and Druid tanks.
namespace CompanionTankPullLogic
{
inline constexpr std::uint8_t CLASS_ID_WARRIOR = 1;
inline constexpr std::uint8_t CLASS_ID_PALADIN = 2;
inline constexpr std::uint8_t CLASS_ID_DEATH_KNIGHT = 6;
inline constexpr std::uint8_t CLASS_ID_DRUID = 11;

inline constexpr float MIN_RANGED_PULL_DIST = 8.0f;
inline constexpr float MAX_RANGED_PULL_DIST = 30.0f;
inline constexpr float CROWDED_PACK_RADIUS = 15.0f;
inline constexpr std::uint32_t CROWDED_NEIGHBOR_THRESHOLD = 2;

// One self-buff slot: if none of `coveredBy` auras is active on the tank, try casting `castSpell`.
struct SelfBuffSlot
{
    char const* castSpell = nullptr;
    // Null-terminated list of aura names that satisfy this slot (any one present = already covered).
    char const* const* coveredBy = nullptr;
};

struct PullOpenerCandidate
{
    char const* spellName = nullptr;
    float minRange = 0.0f;
    float maxRange = 30.0f;
    bool requiresBattleStance = false;  // Warrior Charge needs Battle Stance (leaves Defensive Stance aura 71)
    bool isMeleeCharge = false;         // Closes distance into melee (avoid when pack is crowded)
};

// Returns ordered essential pre-pull self-buffs for the given tank class.
// CompanionLeadPullAction checks these out of combat before initiating a pull so high-priority
// lead pull triggers (55.0f) never starve low-priority class buff triggers (10.0f-13.0f).
inline std::vector<SelfBuffSlot> TankPrePullSelfBuffs(std::uint8_t classId)
{
    static constexpr char const* kDruidMotw[] = {"mark of the wild", "gift of the wild", nullptr};
    static constexpr char const* kDruidThorns[] = {"thorns", nullptr};

    static constexpr char const* kPaladinRf[] = {"righteous fury", nullptr};
    static constexpr char const* kPaladinAura[] = {
        "devotion aura", "retribution aura", "concentration aura", "shadow resistance aura",
        "frost resistance aura", "fire resistance aura", "crusader aura", nullptr};
    static constexpr char const* kPaladinSeal[] = {
        "seal of vengeance", "seal of corruption", "seal of righteousness", "seal of command",
        "seal of wisdom", "seal of light", "seal of justice", nullptr};
    static constexpr char const* kPaladinBlessing[] = {
        "blessing of kings", "greater blessing of kings", "blessing of sanctuary",
        "greater blessing of sanctuary", "blessing of might", "greater blessing of might",
        "blessing of wisdom", "greater blessing of wisdom", nullptr};

    static constexpr char const* kWarriorShout[] = {"commanding shout", "battle shout", nullptr};

    static constexpr char const* kDkPresence[] = {"frost presence", nullptr};
    static constexpr char const* kDkHorn[] = {"horn of winter", nullptr};
    static constexpr char const* kDkBone[] = {"bone shield", nullptr};

    switch (classId)
    {
        case CLASS_ID_DRUID:
            return {
                {"mark of the wild", kDruidMotw},
                {"thorns", kDruidThorns},
            };
        case CLASS_ID_PALADIN:
            return {
                {"righteous fury", kPaladinRf},
                {"devotion aura", kPaladinAura},
                {"seal of vengeance", kPaladinSeal},
                {"seal of corruption", kPaladinSeal},
                {"seal of righteousness", kPaladinSeal},
                {"seal of command", kPaladinSeal},
                {"blessing of sanctuary", kPaladinBlessing},
                {"blessing of kings", kPaladinBlessing},
                {"blessing of might", kPaladinBlessing},
            };
        case CLASS_ID_WARRIOR:
            return {
                {"commanding shout", kWarriorShout},
                {"battle shout", kWarriorShout},
            };
        case CLASS_ID_DEATH_KNIGHT:
            return {
                {"frost presence", kDkPresence},
                {"horn of winter", kDkHorn},
                {"bone shield", kDkBone},
            };
        default:
            return {};
    }
}

// Returns ordered pull openers for a tank at `dist` yards from `target` (out of combat, in LOS).
// `nearbyHostiles` is the count of other pullable hostiles within CROWDED_PACK_RADIUS of the target.
// When crowded, ranged pulls are preferred over melee Charge to avoid body-pulling adjacent packs.
inline std::vector<PullOpenerCandidate> TankPullOpeners(std::uint8_t classId, float dist,
                                                        std::uint32_t nearbyHostiles, bool inBearForm,
                                                        bool knowsFeralFaerieFire = false)
{
    std::vector<PullOpenerCandidate> raw;
    switch (classId)
    {
        case CLASS_ID_DRUID:
            if (knowsFeralFaerieFire)
            {
                // Druid tank with Faerie Fire (Feral): stay in Bear Form and never shift to caster for Moonfire/FF.
                raw.push_back({"faerie fire (feral)", 8.0f, 30.0f, false, false});
            }
            else
            {
                if (inBearForm)
                    raw.push_back({"faerie fire (feral)", 8.0f, 30.0f, false, false});
                raw.push_back({"moonfire", 8.0f, 30.0f, false, false});
                raw.push_back({"faerie fire", 8.0f, 30.0f, false, false});
            }
            break;
        case CLASS_ID_PALADIN:
            raw.push_back({"avenger's shield", 8.0f, 30.0f, false, false});
            raw.push_back({"hand of reckoning", 8.0f, 30.0f, false, false});
            raw.push_back({"exorcism", 8.0f, 30.0f, false, false});
            raw.push_back({"judgement of light", 5.0f, 10.0f, false, false});
            raw.push_back({"judgement of wisdom", 5.0f, 10.0f, false, false});
            break;
        case CLASS_ID_DEATH_KNIGHT:
            raw.push_back({"icy touch", 8.0f, 20.0f, false, false});
            raw.push_back({"death grip", 8.0f, 30.0f, false, false});
            raw.push_back({"death coil", 8.0f, 30.0f, false, false});
            break;
        case CLASS_ID_WARRIOR:
            if (nearbyHostiles >= CROWDED_NEIGHBOR_THRESHOLD)
            {
                // Crowded room: pull pack out to the tank with Throw/Shoot before falling back to Charge.
                raw.push_back({"throw", 8.0f, 30.0f, false, false});
                raw.push_back({"shoot", 8.0f, 30.0f, false, false});
                raw.push_back({"charge", 8.0f, 25.0f, true, true});
            }
            else
            {
                raw.push_back({"charge", 8.0f, 25.0f, true, true});
                raw.push_back({"throw", 8.0f, 30.0f, false, false});
                raw.push_back({"shoot", 8.0f, 30.0f, false, false});
            }
            break;
        default:
            break;
    }

    std::vector<PullOpenerCandidate> filtered;
    for (auto const& c : raw)
    {
        if (dist >= c.minRange && dist <= c.maxRange)
            filtered.push_back(c);
    }
    return filtered;
}

// True when a tank should step into ranged-pull range (25 yd) rather than walking into melee range
// before opening, given that the tank class has a 30 yd ranged pull option.
inline bool ShouldApproachToRangedPull(std::uint8_t classId, float dist)
{
    if (dist <= MAX_RANGED_PULL_DIST)
        return false;
    return classId == CLASS_ID_DRUID || classId == CLASS_ID_PALADIN ||
           classId == CLASS_ID_DEATH_KNIGHT || classId == CLASS_ID_WARRIOR;
}

// Forward-waypoint bias for FindFarPull in cooperative dungeons (#256):
// Penalizes far candidates that pull the tank *away* from the next progression waypoint (or off an
// elevated dock/balcony into lower water/alcoves), while keeping nearby threats (< 35 yd) unpenalized.
inline float WaypointProgressPenalty(float botToCandDist, float botToWpDist, float candToWpDist,
                                     float candZ, float wpZ)
{
    if (botToCandDist <= 35.0f)
        return 0.0f;
    float penalty = 0.0f;
    // Backtracking penalty: candidate is farther from the waypoint than the tank currently is.
    float const regress = candToWpDist - botToWpDist;
    if (regress > 0.0f)
        penalty += regress * 2.5f;
    // Elevation-drop penalty: candidate sits significantly below the waypoint's floor (e.g. underwater).
    float const dropBelowWp = wpZ - candZ;
    if (dropBelowWp > 12.0f)
        penalty += (dropBelowWp - 12.0f) * 3.0f;
    return penalty;
}

inline constexpr std::uint32_t MAX_RANGED_PULL_ATTEMPTS = 2;
inline constexpr std::uint32_t RANGED_PULL_COOLDOWN_MS = 15000;
inline constexpr std::uint32_t PRE_PULL_BUFF_COOLDOWN_MS = 10000;

struct RangedPullAttemptState
{
    std::uint64_t targetGuid = 0;
    std::uint32_t lastAttemptMs = 0;
    std::uint32_t attempts = 0;
    bool fallbackLogged = false;
};

// Returns true when another ranged-pull attempt on `targetGuid` is permitted.
// Caps retries at MAX_RANGED_PULL_ATTEMPTS per target within RANGED_PULL_COOLDOWN_MS so a patrolling
// or LOS-jittering target cannot stall the tank; once capped, the caller falls through to Attack().
inline bool CanAttemptRangedPull(RangedPullAttemptState const& state, std::uint64_t targetGuid, std::uint32_t nowMs)
{
    if (state.targetGuid != targetGuid)
        return true;
    std::uint32_t const elapsed = nowMs - state.lastAttemptMs;
    if (elapsed >= RANGED_PULL_COOLDOWN_MS)
        return true;
    return state.attempts < MAX_RANGED_PULL_ATTEMPTS;
}

// Records a ranged-pull attempt and returns the updated attempt count for this target window.
inline std::uint32_t RecordRangedPullAttempt(RangedPullAttemptState& state, std::uint64_t targetGuid,
                                             std::uint32_t nowMs)
{
    std::uint32_t const elapsed = nowMs - state.lastAttemptMs;
    if (state.targetGuid != targetGuid || elapsed >= RANGED_PULL_COOLDOWN_MS)
    {
        state.targetGuid = targetGuid;
        state.lastAttemptMs = nowMs;
        state.attempts = 1;
        state.fallbackLogged = false;
        return state.attempts;
    }
    state.lastAttemptMs = nowMs;
    ++state.attempts;
    return state.attempts;
}

// True when a pre-pull self-buff attempt is off cooldown for this (tank, spell) pair.
inline bool CanAttemptPrePullBuff(std::uint32_t lastAttemptMs, bool hasAttempted, std::uint32_t nowMs)
{
    if (!hasAttempted)
        return true;
    return (nowMs - lastAttemptMs) >= PRE_PULL_BUFF_COOLDOWN_MS;
}

}  // namespace CompanionTankPullLogic

#endif
