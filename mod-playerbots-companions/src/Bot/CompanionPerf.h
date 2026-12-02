/*
 * Hearthcore Atlas: bounded, opt-in native cost attribution for the companion subsystem.
 *
 * This header is PURE C++17 (standard library only) so that its logic can be unit-tested with g++ without
 * AzerothCore headers. The server glue (config, periodic flush to a file) lives in CompanionPerf.cpp.
 *
 * Design rules:
 *  - Disabled by default (AiPlayerbot.Companion.Perf.Enable = 0). When disabled a scope costs one relaxed
 *    atomic load and a branch. No clock read, no allocation, no lock.
 *  - Fixed memory: kCategoryCount * kShards * (kBuckets + 3) 64-bit counters, allocated statically.
 *  - No per-tick SQL, no per-tick logging. One compact JSON line per flush interval (default 60 s).
 *  - Latency histogram: 4 sub-buckets per octave, so a reported percentile is within +25% of the true
 *    value (it is the bucket upper edge). Values are nanoseconds.
 *  - This facility complements, and does not replace, upstream PerfMonitor (.playerbots pmon). Upstream
 *    PerfMonitor takes a mutex per sample and builds std::string names, and has no percentiles.
 *
 * Evidence level of any number produced by this facility: NATIVE-MEASUREMENT only when it ran inside a
 * worldserver. Unit tests and the microbenchmark in ops/atlas/ are MICROBENCHMARK evidence.
 */
#ifndef HEARTHCORE_COMPANION_PERF_H
#define HEARTHCORE_COMPANION_PERF_H

#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <string>

namespace hc_perf
{
enum Category : uint8_t
{
    AI_UPDATE = 0,
    STRATEGY_EVAL,
    TRIGGER_EVAL,
    ACTION_EXEC,
    TARGET_SELECT,
    SPELL_CHECK,
    AURA_CHECK,
    PATH_MOVE,
    INVENTORY_SCAN,
    EQUIP_SCORE,
    RECIPE_SELECT,
    BANK_INSPECT,
    SQL,
    COMPANION_PLANNER,
    TELEMETRY,
    CATEGORY_COUNT
};

inline char const* CategoryName(unsigned c)
{
    static char const* const names[CATEGORY_COUNT] = {
        "ai_update",   "strategy_eval",  "trigger_eval",   "action_exec", "target_select",
        "spell_check", "aura_check",     "path_move",      "inventory_scan", "equip_score",
        "recipe_select", "bank_inspect", "sql",            "companion_planner", "telemetry"};
    return c < CATEGORY_COUNT ? names[c] : "?";
}

// Plain counters (not timers). The first two are bookkeeping, the rest are the adaptive-scheduler shadow
// counters. Shadow counters are written by the scheduler policy prototype in CompanionSchedPolicy.h.
enum Counter : uint8_t
{
    CTR_FLUSHES = 0,
    CTR_FLUSH_ERRORS,
    // shadow scheduler, indexed by activity (10 activities): total evaluations seen, evaluations that the
    // policy would have skipped, evaluations forced by a wake event.
    CTR_SHADOW_TOTAL_BASE,                          // + activity (10)
    CTR_SHADOW_SKIP_BASE = CTR_SHADOW_TOTAL_BASE + 10,   // + activity (10)
    CTR_SHADOW_WAKE_BASE = CTR_SHADOW_SKIP_BASE + 10,    // + activity (10)
    CTR_COUNT = CTR_SHADOW_WAKE_BASE + 10
};

inline char const* CounterName(unsigned c)
{
    static char const* const act[10] = {"combat",   "dungeon_raid", "hostile_explore", "questing", "safe_travel",
                                        "gathering", "crafting",     "fishing",         "resting",  "idle"};
    static thread_local char buf[64];
    if (c == CTR_FLUSHES)
        return "flushes";
    if (c == CTR_FLUSH_ERRORS)
        return "flush_errors";
    if (c >= CTR_SHADOW_TOTAL_BASE && c < CTR_SHADOW_SKIP_BASE)
        std::snprintf(buf, sizeof buf, "shadow_total_%s", act[c - CTR_SHADOW_TOTAL_BASE]);
    else if (c >= CTR_SHADOW_SKIP_BASE && c < CTR_SHADOW_WAKE_BASE)
        std::snprintf(buf, sizeof buf, "shadow_skip_%s", act[c - CTR_SHADOW_SKIP_BASE]);
    else if (c >= CTR_SHADOW_WAKE_BASE && c < CTR_COUNT)
        std::snprintf(buf, sizeof buf, "shadow_wake_%s", act[c - CTR_SHADOW_WAKE_BASE]);
    else
        return "?";
    return buf;
}

// ---- log histogram -----------------------------------------------------------------------------------------

constexpr unsigned kSubBits = 2;                 // 4 sub-buckets per octave
constexpr unsigned kSub = 1u << kSubBits;
constexpr unsigned kBuckets = 160;               // covers [0, 2^41) ns (about 36 minutes); larger values clamp

// Maps a nanosecond value to its bucket. Contiguous: 0..3 exact, then 4 buckets per power of two.
inline unsigned BucketIndex(uint64_t v)
{
    if (v < kSub)
        return static_cast<unsigned>(v);
    unsigned const msb = 63u - static_cast<unsigned>(__builtin_clzll(v));
    unsigned const idx = ((msb - kSubBits + 1u) << kSubBits) + static_cast<unsigned>((v >> (msb - kSubBits)) & (kSub - 1u));
    return idx < kBuckets ? idx : kBuckets - 1u;
}

inline uint64_t BucketLower(unsigned idx)
{
    if (idx < kSub)
        return idx;
    unsigned const msb = (idx >> kSubBits) + kSubBits - 1u;
    return (uint64_t{1} << msb) + (uint64_t{idx & (kSub - 1u)} << (msb - kSubBits));
}

inline uint64_t BucketUpper(unsigned idx)
{
    if (idx < kSub)
        return idx;
    unsigned const msb = (idx >> kSubBits) + kSubBits - 1u;
    return BucketLower(idx) + (uint64_t{1} << (msb - kSubBits)) - 1u;
}

// Plain (non-atomic) histogram used for snapshots and for pure aggregation tests.
struct Hist
{
    uint64_t count = 0;
    uint64_t sum = 0;
    uint64_t max = 0;
    std::array<uint64_t, kBuckets> b{};

    void Record(uint64_t ns)
    {
        ++count;
        sum += ns;
        if (ns > max)
            max = ns;
        ++b[BucketIndex(ns)];
    }
    void Merge(Hist const& o)
    {
        count += o.count;
        sum += o.sum;
        max = std::max(max, o.max);
        for (unsigned i = 0; i < kBuckets; ++i)
            b[i] += o.b[i];
    }
    // Upper edge of the bucket holding the q-quantile (0 < q <= 1), clamped to the observed max.
    uint64_t Percentile(double q) const
    {
        if (!count)
            return 0;
        uint64_t rank = static_cast<uint64_t>(q * static_cast<double>(count));
        if (static_cast<double>(rank) < q * static_cast<double>(count))
            ++rank;                                   // ceil
        if (rank < 1)
            rank = 1;
        uint64_t cum = 0;
        for (unsigned i = 0; i < kBuckets; ++i)
        {
            cum += b[i];
            if (cum >= rank)
                return std::min(BucketUpper(i), max);
        }
        return max;
    }
};

// ---- lock-free registry ------------------------------------------------------------------------------------

constexpr unsigned kShards = 4;

struct AtomicCat
{
    std::atomic<uint64_t> count{0};
    std::atomic<uint64_t> sum{0};
    std::atomic<uint64_t> max{0};
    std::array<std::atomic<uint64_t>, kBuckets> b{};
};

struct Shard
{
    std::array<AtomicCat, CATEGORY_COUNT> cat;
    std::array<std::atomic<uint64_t>, CTR_COUNT> ctr{};
};

struct Drained
{
    std::array<Hist, CATEGORY_COUNT> cat;
    std::array<uint64_t, CTR_COUNT> ctr{};
};

class Registry
{
public:
    static Registry& Instance()
    {
        static Registry r;
        return r;
    }

    void Record(Category c, uint64_t ns)
    {
        AtomicCat& a = MyShard().cat[c];
        a.count.fetch_add(1, std::memory_order_relaxed);
        a.sum.fetch_add(ns, std::memory_order_relaxed);
        a.b[BucketIndex(ns)].fetch_add(1, std::memory_order_relaxed);
        uint64_t cur = a.max.load(std::memory_order_relaxed);
        while (ns > cur && !a.max.compare_exchange_weak(cur, ns, std::memory_order_relaxed))
        {
        }
    }

    void Add(Counter c, uint64_t n = 1)
    {
        if (c < CTR_COUNT)
            MyShard().ctr[c].fetch_add(n, std::memory_order_relaxed);
    }

    // Reads and resets every counter. Intended for one caller at a time (the flush). A sample recorded
    // concurrently with a drain lands either in this interval or the next; the three fields of one sample
    // can in rare cases straddle the boundary (count in one interval, sum in the next). Documented, bounded.
    Drained Drain()
    {
        Drained d;
        for (Shard& s : shards_)
        {
            for (unsigned c = 0; c < CATEGORY_COUNT; ++c)
            {
                AtomicCat& a = s.cat[c];
                Hist& h = d.cat[c];
                h.count += a.count.exchange(0, std::memory_order_relaxed);
                h.sum += a.sum.exchange(0, std::memory_order_relaxed);
                h.max = std::max(h.max, a.max.exchange(0, std::memory_order_relaxed));
                for (unsigned i = 0; i < kBuckets; ++i)
                    h.b[i] += a.b[i].exchange(0, std::memory_order_relaxed);
            }
            for (unsigned i = 0; i < CTR_COUNT; ++i)
                d.ctr[i] += s.ctr[i].exchange(0, std::memory_order_relaxed);
        }
        return d;
    }

private:
    Shard& MyShard()
    {
        static std::atomic<unsigned> next{0};
        static thread_local unsigned const id = next.fetch_add(1, std::memory_order_relaxed) % kShards;
        return shards_[id];
    }
    std::array<Shard, kShards> shards_;
};

// Global enable flag. Written by config load / GM toggle, read with relaxed ordering.
inline std::atomic<bool>& EnabledFlag()
{
    static std::atomic<bool> f{false};
    return f;
}
inline bool Enabled() { return EnabledFlag().load(std::memory_order_relaxed); }

inline uint64_t NowNs()
{
    return static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::nanoseconds>(std::chrono::steady_clock::now().time_since_epoch())
            .count());
}

class ScopeTimer
{
public:
    explicit ScopeTimer(Category c) : cat_(c), start_(0), active_(Enabled())
    {
        if (active_)
            start_ = NowNs();
    }
    ~ScopeTimer()
    {
        if (active_)
            Registry::Instance().Record(cat_, NowNs() - start_);
    }
    ScopeTimer(ScopeTimer const&) = delete;
    ScopeTimer& operator=(ScopeTimer const&) = delete;

private:
    Category cat_;
    uint64_t start_;
    bool active_;
};

// One compact JSON line (schema hc-perf/1). Sparse buckets "b" let an offline tool merge intervals exactly
// and recompute percentiles; percentile fields in the line are for human reading only.
inline std::string FormatJsonLine(Drained const& d, uint64_t wallMs, uint32_t intervalMs)
{
    std::string out;
    out.reserve(2048);
    char buf[160];
    std::snprintf(buf, sizeof buf, "{\"schema\":\"hc-perf/1\",\"t_ms\":%llu,\"interval_ms\":%u,\"cats\":{",
                  static_cast<unsigned long long>(wallMs), static_cast<unsigned>(intervalMs));
    out += buf;
    bool firstCat = true;
    for (unsigned c = 0; c < CATEGORY_COUNT; ++c)
    {
        Hist const& h = d.cat[c];
        if (!h.count)
            continue;
        if (!firstCat)
            out += ',';
        firstCat = false;
        std::snprintf(buf, sizeof buf,
                      "\"%s\":{\"n\":%llu,\"sum_ns\":%llu,\"max_ns\":%llu,\"p50_ns\":%llu,\"p95_ns\":%llu,"
                      "\"p99_ns\":%llu,\"b\":[",
                      CategoryName(c), static_cast<unsigned long long>(h.count),
                      static_cast<unsigned long long>(h.sum), static_cast<unsigned long long>(h.max),
                      static_cast<unsigned long long>(h.Percentile(0.50)),
                      static_cast<unsigned long long>(h.Percentile(0.95)),
                      static_cast<unsigned long long>(h.Percentile(0.99)));
        out += buf;
        bool firstB = true;
        for (unsigned i = 0; i < kBuckets; ++i)
        {
            if (!h.b[i])
                continue;
            if (!firstB)
                out += ',';
            firstB = false;
            std::snprintf(buf, sizeof buf, "[%u,%llu]", i, static_cast<unsigned long long>(h.b[i]));
            out += buf;
        }
        out += "]}";
    }
    out += "},\"ctr\":{";
    bool firstCtr = true;
    for (unsigned i = 0; i < CTR_COUNT; ++i)
    {
        if (!d.ctr[i])
            continue;
        if (!firstCtr)
            out += ',';
        firstCtr = false;
        std::snprintf(buf, sizeof buf, "\"%s\":%llu", CounterName(i), static_cast<unsigned long long>(d.ctr[i]));
        out += buf;
    }
    out += "}}";
    return out;
}

// Server glue (CompanionPerf.cpp). Safe to call from the world thread only.
void Tick(uint32_t elapsedMs);

}  // namespace hc_perf

#define HC_PERF_CAT2(a, b) a##b
#define HC_PERF_CAT(a, b) HC_PERF_CAT2(a, b)
// Time the rest of the enclosing scope into category `cat` (an hc_perf::Category enumerator name).
#define HC_PERF_SCOPE(cat) ::hc_perf::ScopeTimer HC_PERF_CAT(hcPerfScope_, __LINE__)(::hc_perf::cat)

#endif  // HEARTHCORE_COMPANION_PERF_H
