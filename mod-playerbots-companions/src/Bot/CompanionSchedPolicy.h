/*
 * Hearthcore Atlas: adaptive strategy-evaluation scheduling policy (PROTOTYPE, SHADOW MODE ONLY).
 *
 * Pure C++17, standard library only, deterministic, no clock reads: callers pass time in milliseconds.
 *
 * WHAT IT DECIDES
 *   Only whether the expensive part of a decision (trigger and strategy re-evaluation: upstream
 *   Engine::ProcessTriggers + PushDefaultActions) should run on this call. It never decides anything about
 *   movement, spell casting, aura handling or world updates. Those always run: Decision::runExecution is a
 *   constant true, and the tests enumerate every state to prove it.
 *
 * WHAT IT DOES NOT DO
 *   It is not wired into live behaviour. The intended first use is shadow mode: for each real evaluation the
 *   caller asks "would the policy have skipped this?" and counts the answer (ShadowBot / ShadowStats). That
 *   yields an upper bound on avoidable evaluations without changing gameplay. Any real saving is a
 *   HYPOTHESIS until a native A/B measurement exists.
 *
 * RELATION TO UPSTREAM
 *   mod-playerbots already throttles with nextAICheckDelay (ReactDelay, GlobalCooldown, DynamicReactDelay),
 *   a per-activity-type gate (AllowActivity, 4.5-5 s cached) and a `minimal` evaluation mode that only runs
 *   triggers with relevance >= 100. This policy is a finer, activity-aware layer to be compared against that
 *   baseline in shadow mode first. See docs/atlas/ADAPTIVE_SCHEDULING.md.
 */
#ifndef HEARTHCORE_COMPANION_SCHED_POLICY_H
#define HEARTHCORE_COMPANION_SCHED_POLICY_H

#include <algorithm>
#include <array>
#include <cstdint>

namespace hc_sched
{
enum class Activity : uint8_t
{
    Combat = 0,
    DungeonRaid,
    HostileExploration,
    Questing,
    SafeTravel,
    Gathering,
    Crafting,
    Fishing,
    Resting,
    Idle,
    Count
};
constexpr unsigned kActivityCount = static_cast<unsigned>(Activity::Count);

// Wake events. Every event forces an immediate evaluation. Urgent events also open a "hot window".
enum WakeEvent : uint32_t
{
    WAKE_NONE = 0,
    WAKE_DAMAGE_RECEIVED = 1u << 0,
    WAKE_COMBAT_ENGAGE = 1u << 1,
    WAKE_THREAT_CHANGE = 1u << 2,
    WAKE_SPELL_COMPLETE = 1u << 3,
    WAKE_MOVEMENT_COMPLETE = 1u << 4,
    WAKE_TARGET_CHANGE = 1u << 5,
    WAKE_GROUP_COMMAND = 1u << 6,
    WAKE_OWNER_INVITE = 1u << 7,
    WAKE_DANGER = 1u << 8,
    WAKE_RESOURCE = 1u << 9,
    WAKE_INTERRUPTED = 1u << 10
};
constexpr uint32_t kUrgentMask = WAKE_DAMAGE_RECEIVED | WAKE_COMBAT_ENGAGE | WAKE_THREAT_CHANGE |
                                 WAKE_GROUP_COMMAND | WAKE_OWNER_INVITE | WAKE_DANGER | WAKE_INTERRUPTED;
constexpr uint32_t kAllWakeMask = kUrgentMask | WAKE_SPELL_COMPLETE | WAKE_MOVEMENT_COMPLETE | WAKE_TARGET_CHANGE |
                                  WAKE_RESOURCE;

struct Policy
{
    // Minimum milliseconds between strategy evaluations while in each activity. 0 = evaluate on every call.
    // Defaults are PROPOSALS for shadow measurement, not tuned values.
    std::array<uint32_t, kActivityCount> intervalMs{{
        0,      // Combat
        0,      // DungeonRaid
        250,    // HostileExploration
        500,    // Questing
        1000,   // SafeTravel
        500,    // Gathering
        1000,   // Crafting
        1500,   // Fishing
        2000,   // Resting
        2000    // Idle
    }};
    // No state may ever wait longer than this between evaluations (worst-case reaction to a silent change).
    uint32_t staleCapMs = 2500;
    // After an urgent event, keep evaluating at hotIntervalMs for this long.
    uint32_t hotHoldMs = 3000;
    uint32_t hotIntervalMs = 0;
    // A hostile within aggro range, or a human master nearby, caps the interval here.
    uint32_t alertCapMs = 250;
};

constexpr uint32_t kNever = 0xFFFFFFFFu;

// Cheap, already-available facts about the bot. The caller must compute these WITHOUT running the strategy
// engine (flags and cached values only).
struct BotState
{
    uint8_t activity = static_cast<uint8_t>(Activity::Idle);   // raw so an invalid value fails safe
    bool inCombat = false;
    bool hostileWithinAggro = false;
    bool humanMasterNearby = false;
    uint32_t sinceLastEvalMs = kNever;   // kNever: never evaluated
    uint32_t sinceUrgentMs = kNever;     // time since last urgent wake event
    uint32_t pendingWake = WAKE_NONE;    // events received since the last evaluation
};

enum class Reason : uint8_t
{
    WakeEvent,
    NeverEvaluated,
    IntervalElapsed,
    Skipped
};

struct Decision
{
    bool evaluate = true;                       // run trigger/strategy evaluation now
    static constexpr bool runExecution = true;  // movement, casts, auras, world updates: NEVER throttled
    Reason reason = Reason::IntervalElapsed;
    uint32_t effectiveIntervalMs = 0;
};

inline uint32_t EffectiveIntervalMs(Policy const& p, BotState const& s)
{
    uint32_t interval;
    if (s.activity < kActivityCount)
        interval = p.intervalMs[s.activity];
    else
        interval = 0;   // unknown activity: fail safe, evaluate every call
    if (s.inCombat)
        interval = std::min(interval, p.intervalMs[static_cast<unsigned>(Activity::Combat)]);
    if (s.hostileWithinAggro || s.humanMasterNearby)
        interval = std::min(interval, p.alertCapMs);
    if (s.sinceUrgentMs != kNever && s.sinceUrgentMs < p.hotHoldMs)
        interval = std::min(interval, p.hotIntervalMs);
    return std::min(interval, p.staleCapMs);
}

inline Decision Decide(Policy const& p, BotState const& s)
{
    Decision d;
    d.effectiveIntervalMs = EffectiveIntervalMs(p, s);
    if (s.pendingWake & kAllWakeMask)
    {
        d.evaluate = true;
        d.reason = Reason::WakeEvent;
    }
    else if (s.sinceLastEvalMs == kNever)
    {
        d.evaluate = true;
        d.reason = Reason::NeverEvaluated;
    }
    else if (s.sinceLastEvalMs >= d.effectiveIntervalMs)
    {
        d.evaluate = true;
        d.reason = Reason::IntervalElapsed;
    }
    else
    {
        d.evaluate = false;
        d.reason = Reason::Skipped;
    }
    return d;
}

// ---- shadow mode -------------------------------------------------------------------------------------------

struct ShadowStats
{
    std::array<uint64_t, kActivityCount> total{};
    std::array<uint64_t, kActivityCount> wouldSkip{};
    std::array<uint64_t, kActivityCount> wakeForced{};

    void Observe(unsigned activity, Decision const& d)
    {
        if (activity >= kActivityCount)
            activity = static_cast<unsigned>(Activity::Combat);   // fail-safe bucket
        ++total[activity];
        if (!d.evaluate)
            ++wouldSkip[activity];
        if (d.reason == Reason::WakeEvent)
            ++wakeForced[activity];
    }
    // Fraction of observed evaluations the policy would have skipped (upper bound on avoidable work).
    double SkipFraction() const
    {
        uint64_t t = 0, s = 0;
        for (unsigned i = 0; i < kActivityCount; ++i)
        {
            t += total[i];
            s += wouldSkip[i];
        }
        return t ? static_cast<double>(s) / static_cast<double>(t) : 0.0;
    }
};

// Per-bot shadow bookkeeping. The bot keeps evaluating exactly as today; this only tracks what the policy
// would have done. `Observe` must be called once per REAL evaluation opportunity (each DoNextAction call).
class ShadowBot
{
public:
    Decision Observe(Policy const& p, BotState s, uint32_t nowMs, ShadowStats& stats)
    {
        s.sinceLastEvalMs = haveEval_ ? nowMs - lastShadowEvalMs_ : kNever;
        Decision d = Decide(p, s);
        if (d.evaluate)
        {
            lastShadowEvalMs_ = nowMs;
            haveEval_ = true;
        }
        stats.Observe(s.activity, d);
        return d;
    }

private:
    uint32_t lastShadowEvalMs_ = 0;
    bool haveEval_ = false;
};

}  // namespace hc_sched

#endif  // HEARTHCORE_COMPANION_SCHED_POLICY_H
