// Native unit tests for CompanionPerf.h (pure logic, no AzerothCore). Built by tests/test_atlas_native.py with
// g++ -std=c++17 -Wall -Wextra -Werror -pthread. Run with no arguments, or `buckets` (reads uint64 values from
// stdin, prints "value index lower upper" per line) for cross-language checks.
#include "CompanionPerf.h"

#include <cstdio>
#include <cstdlib>
#include <iostream>
#include <thread>
#include <vector>

static int gFail = 0;
#define CHECK(cond)                                                                                  \
    do                                                                                               \
    {                                                                                                \
        if (!(cond))                                                                                 \
        {                                                                                            \
            std::printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);                              \
            ++gFail;                                                                                 \
        }                                                                                            \
    } while (0)

using namespace hc_perf;

static void TestBuckets()
{
    // Exact small values and contiguity.
    for (unsigned v = 0; v < 4; ++v)
        CHECK(BucketIndex(v) == v);
    unsigned prev = 0;
    for (uint64_t v = 0; v < 200000; ++v)
    {
        unsigned const i = BucketIndex(v);
        CHECK(i >= prev);
        CHECK(i - prev <= 1);
        CHECK(BucketLower(i) <= v && v <= BucketUpper(i));
        prev = i;
    }
    // Octave boundaries.
    for (unsigned msb = 2; msb < 40; ++msb)
    {
        uint64_t const v = uint64_t{1} << msb;
        unsigned const i = BucketIndex(v);
        CHECK(BucketLower(i) == v);
        CHECK(BucketIndex(v - 1) + 1 == i);
        // relative bucket width is at most 25%
        CHECK((BucketUpper(i) - BucketLower(i) + 1) * 4 <= BucketLower(i));
    }
    // Clamp.
    CHECK(BucketIndex(~uint64_t{0}) == kBuckets - 1);
    CHECK(BucketIndex(uint64_t{1} << 41) == kBuckets - 1);
}

static void TestPercentiles()
{
    Hist h;
    for (uint64_t us = 1; us <= 1000; ++us)
        h.Record(us * 1000);   // 1 us .. 1 ms in ns
    CHECK(h.count == 1000);
    CHECK(h.max == 1000000);
    struct Q { double q; uint64_t truth; };
    for (Q q : {Q{0.50, 500000}, Q{0.95, 950000}, Q{0.99, 990000}, Q{1.0, 1000000}})
    {
        uint64_t const p = h.Percentile(q.q);
        CHECK(p >= q.truth);                       // upper edge never under-reports
        CHECK(p <= q.truth + q.truth / 4 + 1);     // and is within the 25% bucket width
    }
    Hist empty;
    CHECK(empty.Percentile(0.5) == 0);
    Hist one;
    one.Record(1234);
    CHECK(one.Percentile(0.5) == 1234);            // clamped to the observed max
    CHECK(one.Percentile(0.99) == 1234);
}

static void TestMerge()
{
    Hist a, b, both;
    for (uint64_t i = 1; i <= 500; ++i)
    {
        a.Record(i * 37);
        both.Record(i * 37);
    }
    for (uint64_t i = 1; i <= 500; ++i)
    {
        b.Record(i * 91 + 5);
        both.Record(i * 91 + 5);
    }
    a.Merge(b);
    CHECK(a.count == both.count && a.sum == both.sum && a.max == both.max);
    for (unsigned i = 0; i < kBuckets; ++i)
        CHECK(a.b[i] == both.b[i]);
    CHECK(a.Percentile(0.95) == both.Percentile(0.95));
}

static void TestRegistryThreads()
{
    Registry& r = Registry::Instance();
    (void)r.Drain();
    constexpr int kThreads = 4;
    constexpr int kPer = 100000;
    std::vector<std::thread> ts;
    for (int t = 0; t < kThreads; ++t)
        ts.emplace_back(
            [&r, t]()
            {
                for (int i = 0; i < kPer; ++i)
                {
                    r.Record(static_cast<Category>(i % 3), static_cast<uint64_t>(100 + t));
                    r.Add(CTR_FLUSHES);
                }
            });
    for (auto& t : ts)
        t.join();
    Drained d = r.Drain();
    uint64_t n = 0, sum = 0;
    for (unsigned c = 0; c < 3; ++c)
    {
        n += d.cat[c].count;
        sum += d.cat[c].sum;
    }
    CHECK(n == uint64_t{kThreads} * kPer);
    uint64_t expect = 0;
    for (int t = 0; t < kThreads; ++t)
        expect += uint64_t{kPer} * static_cast<uint64_t>(100 + t);
    CHECK(sum == expect);
    CHECK(d.ctr[CTR_FLUSHES] == uint64_t{kThreads} * kPer);
    CHECK(d.cat[0].max >= 100 && d.cat[0].max <= 103);
    Drained d2 = r.Drain();
    for (unsigned c = 0; c < CATEGORY_COUNT; ++c)
        CHECK(d2.cat[c].count == 0 && d2.cat[c].max == 0);
}

static void TestScopeTimer()
{
    Registry& r = Registry::Instance();
    (void)r.Drain();
    EnabledFlag().store(false);
    {
        HC_PERF_SCOPE(SQL);
    }
    Drained off = r.Drain();
    CHECK(off.cat[SQL].count == 0);
    EnabledFlag().store(true);
    {
        HC_PERF_SCOPE(SQL);
        HC_PERF_SCOPE(BANK_INSPECT);
    }
    Drained on = r.Drain();
    EnabledFlag().store(false);
    CHECK(on.cat[SQL].count == 1);
    CHECK(on.cat[BANK_INSPECT].count == 1);
}

static void TestJson()
{
    Drained d;
    d.cat[SQL].Record(1500);
    d.cat[SQL].Record(2500);
    d.cat[AI_UPDATE].Record(40);
    d.ctr[CTR_FLUSHES] = 3;
    d.ctr[CTR_SHADOW_SKIP_BASE + 3] = 7;
    std::string const j = FormatJsonLine(d, 1700000000123ull, 60000);
    CHECK(j.find("\"schema\":\"hc-perf/1\"") != std::string::npos);
    CHECK(j.find("\"t_ms\":1700000000123") != std::string::npos);
    CHECK(j.find("\"sql\":{\"n\":2,\"sum_ns\":4000,\"max_ns\":2500") != std::string::npos);
    CHECK(j.find("\"ai_update\":{\"n\":1,\"sum_ns\":40") != std::string::npos);
    CHECK(j.find("\"shadow_skip_questing\":7") != std::string::npos);
    CHECK(j.find("\"flushes\":3") != std::string::npos);
    CHECK(j.find('\n') == std::string::npos);
    int depthB = 0, depthC = 0;
    for (char ch : j)
    {
        depthB += ch == '[' ? 1 : ch == ']' ? -1 : 0;
        depthC += ch == '{' ? 1 : ch == '}' ? -1 : 0;
        CHECK(depthB >= 0 && depthC >= 0);
    }
    CHECK(depthB == 0 && depthC == 0);
    // Categories with no samples are omitted (bounded line size).
    CHECK(j.find("\"trigger_eval\"") == std::string::npos);
}

int main(int argc, char** argv)
{
    if (argc > 1 && std::string(argv[1]) == "buckets")
    {
        unsigned long long v;
        while (std::cin >> v)
        {
            unsigned const i = BucketIndex(v);
            std::printf("%llu %u %llu %llu\n", v, i, static_cast<unsigned long long>(BucketLower(i)),
                        static_cast<unsigned long long>(BucketUpper(i)));
        }
        return 0;
    }
    if (argc > 1 && std::string(argv[1]) == "emit")
    {
        // Deterministic sample line from the real FormatJsonLine, for the Python parser test.
        Drained d;
        for (uint64_t i = 1; i <= 200; ++i)
            d.cat[SQL].Record(i * 5000);
        for (uint64_t i = 1; i <= 1000; ++i)
            d.cat[TRIGGER_EVAL].Record(i * 300);
        d.ctr[CTR_SHADOW_TOTAL_BASE + 3] = 100;
        d.ctr[CTR_SHADOW_SKIP_BASE + 3] = 60;
        d.ctr[CTR_SHADOW_WAKE_BASE + 3] = 4;
        std::printf("%s\n", FormatJsonLine(d, 1700000000000ull, 60000).c_str());
        return 0;
    }
    TestBuckets();
    TestPercentiles();
    TestMerge();
    TestRegistryThreads();
    TestScopeTimer();
    TestJson();
    if (gFail)
    {
        std::printf("%d check(s) failed\n", gFail);
        return 1;
    }
    std::printf("atlas_perf_test OK\n");
    return 0;
}
