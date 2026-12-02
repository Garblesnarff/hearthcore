// MICROBENCHMARK: per-scope overhead of hc_perf::ScopeTimer vs a re-implementation of the upstream
// PerfMonitor call pattern (global mutex + std::map<std::string> lookup + heap-allocated operation + per-data
// mutex), as read in mod-playerbots src/Bot/Debug/PerfMonitor.cpp @ 86d1a19. The upstream pattern here is a
// faithful structural copy for timing only; it is NOT upstream code and NOT a measurement of a worldserver.
//
// Build: g++ -std=c++17 -O2 -pthread -Imod-playerbots-companions/src/Bot ops/atlas/perf_overhead_bench.cpp -o /tmp/perf_bench
// Run:   /tmp/perf_bench            (prints one JSON object)
#include "CompanionPerf.h"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <map>
#include <mutex>
#include <string>
#include <thread>
#include <vector>

using Clock = std::chrono::steady_clock;

namespace upstream_like
{
struct Data { uint64_t mn = 0, mx = 0, total = 0, count = 0; std::mutex lock; };
struct Op
{
    Data* d; std::chrono::microseconds started;
    void finish()
    {
        uint64_t e = static_cast<uint64_t>((std::chrono::time_point_cast<std::chrono::microseconds>(
                         std::chrono::high_resolution_clock::now()).time_since_epoch() - started).count());
        std::lock_guard<std::mutex> g(d->lock);
        if (e > 0) { if (!d->mn || d->mn > e) d->mn = e; if (!d->mx || d->mx < e) d->mx = e; d->total += e; }
        ++d->count;
    }
};
std::map<int, std::map<std::string, Data*>> table;
std::mutex gl;
Op* start(int metric, std::string const name)
{
    std::lock_guard<std::mutex> g(gl);
    Data*& pd = table[metric][name];
    if (!pd) pd = new Data();
    return new Op{pd, std::chrono::time_point_cast<std::chrono::microseconds>(
                          std::chrono::high_resolution_clock::now()).time_since_epoch()};
}
}  // namespace upstream_like

static volatile uint64_t gSink = 0;

template <class F>
static double NsPerOp(F f, unsigned iters, unsigned reps)
{
    std::vector<double> r;
    for (unsigned k = 0; k < reps; ++k)
    {
        auto t0 = Clock::now();
        for (unsigned i = 0; i < iters; ++i)
            f(i);
        auto t1 = Clock::now();
        r.push_back(std::chrono::duration<double, std::nano>(t1 - t0).count() / iters);
    }
    std::sort(r.begin(), r.end());
    return r[r.size() / 2];   // median of reps
}

int main()
{
    constexpr unsigned N = 2000000, R = 7;
    double base = NsPerOp([](unsigned i) { gSink += i; }, N, R);

    hc_perf::EnabledFlag().store(false);
    double off = NsPerOp([](unsigned i) { hc_perf::ScopeTimer t(hc_perf::SQL); gSink += i; }, N, R);

    hc_perf::EnabledFlag().store(true);
    double on1 = NsPerOp([](unsigned i) { hc_perf::ScopeTimer t(hc_perf::SQL); gSink += i; }, N, R);
    (void)hc_perf::Registry::Instance().Drain();

    // 4 threads, each its own shard, same category
    double on4;
    {
        std::vector<double> per(4);
        std::vector<std::thread> ts;
        for (int t = 0; t < 4; ++t)
            ts.emplace_back([&per, t]() { per[t] = NsPerOp([](unsigned i) { hc_perf::ScopeTimer s(hc_perf::SQL); gSink += i; }, N / 2, 5); });
        for (auto& t : ts) t.join();
        on4 = *std::max_element(per.begin(), per.end());
    }
    (void)hc_perf::Registry::Instance().Drain();
    hc_perf::EnabledFlag().store(false);

    // Two clock reads per scope are the floor for any scoped timer: measure them alone, 1 and 4 threads.
    double clk1 = NsPerOp([](unsigned i) { gSink += hc_perf::NowNs() + hc_perf::NowNs() + i; }, N, R);
    double clk4;
    {
        std::vector<double> per(4);
        std::vector<std::thread> ts;
        for (int t = 0; t < 4; ++t)
            ts.emplace_back([&per, t]() { per[t] = NsPerOp([](unsigned i) { gSink += hc_perf::NowNs() + hc_perf::NowNs() + i; }, N / 2, 5); });
        for (auto& t : ts) t.join();
        clk4 = *std::max_element(per.begin(), per.end());
    }

    double up1 = NsPerOp([](unsigned i) { auto* o = upstream_like::start(3, "PlayerbotAI::Trigger name"); o->finish(); delete o; gSink += i; }, N / 4, R);
    double up4;
    {
        std::vector<double> per(4);
        std::vector<std::thread> ts;
        for (int t = 0; t < 4; ++t)
            ts.emplace_back([&per, t]() { per[t] = NsPerOp([](unsigned i) { auto* o = upstream_like::start(3, "PlayerbotAI::Trigger name"); o->finish(); delete o; gSink += i; }, N / 8, 5); });
        for (auto& t : ts) t.join();
        up4 = *std::max_element(per.begin(), per.end());
    }
    std::printf("{\"evidence\":\"MICROBENCHMARK\",\"iters\":%u,\"reps\":%u,\"ns_per_op\":{"
                "\"empty_loop\":%.2f,\"hc_scope_disabled\":%.2f,\"hc_scope_enabled_1thread\":%.2f,"
                "\"hc_scope_enabled_4threads_worst\":%.2f,\"two_clock_reads_1thread\":%.2f,\"two_clock_reads_4threads_worst\":%.2f,\"upstream_pattern_1thread\":%.2f,"
                "\"upstream_pattern_4threads_worst\":%.2f},\"hw_threads\":%u}\n",
                N, R, base, off, on1, on4, clk1, clk4, up1, up4, std::thread::hardware_concurrency());
    return 0;
}
