// Native unit tests for CompanionSchedPolicy.h: pure, deterministic. Includes the safety invariant:
// a bot in a calm activity that becomes urgent must be re-evaluated within a bounded time.
#include "CompanionSchedPolicy.h"

#include <cstdio>

static int gFail = 0;
#define CHECK(cond)                                                                      \
    do                                                                                   \
    {                                                                                    \
        if (!(cond))                                                                     \
        {                                                                                \
            std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);                  \
            ++gFail;                                                                     \
        }                                                                                \
    } while (0)

using namespace hc_sched;

static uint32_t gSeed = 12345;
static uint32_t Rand()
{
    gSeed = gSeed * 1664525u + 1013904223u;   // deterministic LCG
    return gSeed >> 8;
}

// Exhaustive over a coarse grid of the whole state space.
static void TestExhaustiveInvariants()
{
    Policy const p;
    uint32_t const sinceVals[] = {0, 1, 100, 249, 250, 499, 500, 999, 1000, 2499, 2500, 100000, kNever};
    uint32_t const hotVals[] = {0, 1000, 2999, 3000, 100000, kNever};
    uint32_t const wakeVals[] = {WAKE_NONE, WAKE_DAMAGE_RECEIVED, WAKE_SPELL_COMPLETE, WAKE_MOVEMENT_COMPLETE,
                                 WAKE_TARGET_CHANGE, WAKE_GROUP_COMMAND, WAKE_OWNER_INVITE, WAKE_DANGER,
                                 WAKE_RESOURCE, WAKE_INTERRUPTED, WAKE_COMBAT_ENGAGE, WAKE_THREAT_CHANGE,
                                 kAllWakeMask};
    unsigned states = 0;
    for (unsigned a = 0; a <= kActivityCount + 2; ++a)    // includes invalid raw values
        for (int cb = 0; cb < 2; ++cb)
            for (int hs = 0; hs < 2; ++hs)
                for (int hm = 0; hm < 2; ++hm)
                    for (uint32_t since : sinceVals)
                        for (uint32_t hot : hotVals)
                            for (uint32_t wake : wakeVals)
                            {
                                BotState s;
                                s.activity = static_cast<uint8_t>(a);
                                s.inCombat = cb;
                                s.hostileWithinAggro = hs;
                                s.humanMasterNearby = hm;
                                s.sinceLastEvalMs = since;
                                s.sinceUrgentMs = hot;
                                s.pendingWake = wake;
                                Decision const d = Decide(p, s);
                                ++states;
                                // 1. execution is never throttled (compile-time constant, checked at runtime too)
                                CHECK(Decision::runExecution);
                                // 2. any pending wake event forces evaluation
                                if (wake)
                                    CHECK(d.evaluate && d.reason == Reason::WakeEvent);
                                // 3. the interval never exceeds the stale cap
                                CHECK(d.effectiveIntervalMs <= p.staleCapMs);
                                // 4. alert states are evaluated at least every alertCapMs
                                if (hs || hm)
                                {
                                    CHECK(d.effectiveIntervalMs <= p.alertCapMs);
                                    if (since != kNever && since >= p.alertCapMs)
                                        CHECK(d.evaluate);
                                }
                                // 5. combat evaluates on every call (Combat interval is 0)
                                if (cb || a == static_cast<unsigned>(Activity::Combat))
                                    CHECK(d.evaluate);
                                // 6. invalid activity fails safe: evaluate every call
                                if (a >= kActivityCount)
                                    CHECK(d.evaluate);
                                // 7. never evaluated -> evaluate
                                if (since == kNever)
                                    CHECK(d.evaluate);
                                // 8. a hot window keeps evaluating every call
                                if (hot != kNever && hot < p.hotHoldMs)
                                    CHECK(d.evaluate || p.hotIntervalMs > 0);
                                // 9. skipped implies the interval has not elapsed and no wake
                                if (!d.evaluate)
                                    CHECK(!wake && since != kNever && since < d.effectiveIntervalMs);
                            }
    CHECK(states > 100000);
    std::printf("exhaustive states checked: %u\n", states);
}

// Simulation: bot ticks every tickMs. At a random time the world turns urgent. Measure the delay until the
// first policy-approved evaluation after the change.
//   visible=true : the change is observable through cheap flags (hostileWithinAggro) or a wake event.
//   visible=false: silent change, only the stale cap protects. The bound is staleCapMs + tickMs.
static uint32_t Reaction(Policy const& p, Activity act, uint32_t tickMs, uint32_t changeAtMs, bool useEvent,
                         bool visible)
{
    ShadowBot bot;
    ShadowStats stats;
    uint32_t pending = 0;
    uint32_t lastUrgent = kNever;
    for (uint32_t now = 0; now < changeAtMs + 20000; now += tickMs)
    {
        BotState s;
        s.activity = static_cast<uint8_t>(act);
        bool const changed = now >= changeAtMs;
        if (changed && useEvent && now - changeAtMs < tickMs)
        {
            pending |= WAKE_DANGER;
            lastUrgent = now;
        }
        s.hostileWithinAggro = changed && visible && !useEvent;
        s.pendingWake = pending;
        s.sinceUrgentMs = lastUrgent == kNever ? kNever : now - lastUrgent;
        Decision const d = bot.Observe(p, s, now, stats);
        if (d.evaluate)
        {
            if (changed)
                return now - changeAtMs;
            pending = 0;
        }
    }
    return 0xFFFFFFFFu;
}

static void TestSafetyInvariantSimulation()
{
    Policy const p;
    uint32_t const ticks[] = {50, 100, 150, 250};
    Activity const calm[] = {Activity::Questing, Activity::SafeTravel, Activity::Gathering, Activity::Crafting,
                             Activity::Fishing, Activity::Resting, Activity::Idle, Activity::HostileExploration};
    for (uint32_t tick : ticks)
        for (Activity a : calm)
            for (int i = 0; i < 200; ++i)
            {
                uint32_t const at = 1000 + Rand() % 9000;
                // Event-driven: immediate (next tick at the latest).
                CHECK(Reaction(p, a, tick, at, true, true) <= tick);
                // Visible cheap flag (hostile in aggro range): bounded by alert cap + one tick.
                CHECK(Reaction(p, a, tick, at, false, true) <= p.alertCapMs + tick);
                // Silent change: bounded by the stale cap + one tick.
                CHECK(Reaction(p, a, tick, at, false, false) <= p.staleCapMs + tick);
            }
}

static void TestShadowAccounting()
{
    Policy const p;
    ShadowBot bot;
    ShadowStats stats;
    // A bot on a safe road, called every 100 ms for 10 s: policy interval 1000 ms => about 10 evaluations.
    unsigned evals = 0;
    for (uint32_t now = 0; now < 10000; now += 100)
    {
        BotState s;
        s.activity = static_cast<uint8_t>(Activity::SafeTravel);
        Decision const d = bot.Observe(p, s, now, stats);
        evals += d.evaluate;
    }
    CHECK(evals == 10);
    CHECK(stats.total[static_cast<unsigned>(Activity::SafeTravel)] == 100);
    CHECK(stats.wouldSkip[static_cast<unsigned>(Activity::SafeTravel)] == 90);
    CHECK(stats.SkipFraction() > 0.89 && stats.SkipFraction() < 0.91);
    // Combat bot: nothing skipped.
    ShadowBot cbot;
    ShadowStats cs;
    for (uint32_t now = 0; now < 10000; now += 100)
    {
        BotState s;
        s.activity = static_cast<uint8_t>(Activity::Combat);
        s.inCombat = true;
        cbot.Observe(p, s, now, cs);
    }
    CHECK(cs.SkipFraction() == 0.0);
    // Wake events force evaluation and are counted.
    ShadowBot wbot;
    ShadowStats ws;
    BotState s;
    s.activity = static_cast<uint8_t>(Activity::Idle);
    wbot.Observe(p, s, 0, ws);
    s.pendingWake = WAKE_TARGET_CHANGE;
    Decision const d = wbot.Observe(p, s, 10, ws);
    CHECK(d.evaluate && d.reason == Reason::WakeEvent);
    CHECK(ws.wakeForced[static_cast<unsigned>(Activity::Idle)] == 1);
}

static void TestNoOverflow()
{
    Policy p;
    p.staleCapMs = 0xFFFFFFF0u;
    BotState s;
    s.activity = static_cast<uint8_t>(Activity::Idle);
    s.sinceLastEvalMs = 0xFFFFFFFEu;
    Decision const d = Decide(p, s);
    CHECK(d.evaluate);
    ShadowBot b;
    ShadowStats st;
    b.Observe(p, s, 0xFFFFFFF0u, st);
    b.Observe(p, s, 5, st);   // clock wrap: unsigned subtraction stays defined
    CHECK(st.total[static_cast<unsigned>(Activity::Idle)] == 2);
}

int main()
{
    TestExhaustiveInvariants();
    TestSafetyInvariantSimulation();
    TestShadowAccounting();
    TestNoOverflow();
    if (gFail)
    {
        std::printf("%d check(s) failed\n", gFail);
        return 1;
    }
    std::printf("atlas_sched_test OK\n");
    return 0;
}
