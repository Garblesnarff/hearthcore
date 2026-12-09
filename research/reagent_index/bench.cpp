// SYNTHETIC MICROBENCHMARK. Sandbox only. Not a server measurement.
// Compares designs for "is this bag item a reagent of an uncapped craft spell" on seeded random workloads.
// Every candidate must first agree with the original per-item rule on EVERY item of EVERY gate workload (else INVALID).
#include "CompanionReagentIndexLogic.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <functional>
#include <random>
#include <string>
#include <unordered_set>
#include <vector>

using namespace CompanionReagentIndexLogic;
using u32 = std::uint32_t;

struct Workload { Input in; std::vector<u32> items; };

static Workload Make(unsigned seed, int nSpells, int nItems, int pool, double recipeFrac)
{
    std::mt19937 g(seed);
    auto R = [&](int lo, int hi) { return std::uniform_int_distribution<int>(lo, hi)(g); };
    auto P = [&](double p) { return std::uniform_real_distribution<double>(0, 1)(g) < p; };
    Workload w;
    w.in.areaEnabled = true;
    u32 craft[] = {164, 165, 171, 185, 186, 197, 202, 129, 755, 773};
    for (u32 s : craft)
        if (P(0.35)) w.in.skills.push_back({s, true, (u32)R(0, 300), (u32)(P(0.3) ? 0 : 300)});
    w.in.skills.push_back({182, true, 100, 300});  // herbalism, not craft
    std::vector<u32> used;
    for (int i = 0; i < nSpells; ++i)
    {
        KnownSpell sp;
        sp.removed = P(0.05);
        sp.active = !P(0.1);
        if (P(recipeFrac))
            for (int r = 0, n = R(1, 5); r < n; ++r) { int v = R(1, pool); sp.reagent[R(0, 7)] = v; used.push_back(v); }
        int nl = P(0.1) ? 0 : (P(0.2) ? 2 : 1);
        for (int k = 0; k < nl; ++k) sp.skillLines.push_back(P(0.8) ? craft[R(0, 9)] : 333u);
        w.in.spells.push_back(std::move(sp));
    }
    for (int i = 0; i < nItems; ++i)
        w.items.push_back(!used.empty() && P(0.3) ? used[R(0, (int)used.size() - 1)] : (u32)R(1, pool + 2000));
    return w;
}

// ---- original rule (reference oracle and timing baseline) ----
static bool IsCraft(u32 id) { return IsCraftSkillId(id); }
static bool Orig(Input const& in, u32 entry)
{
    if (!entry || !in.areaEnabled) return false;
    for (KnownSpell const& sp : in.spells)
    {
        if (sp.removed || !sp.active || !sp.hasInfo) continue;
        bool uses = false;
        for (int i = 0; i < 8 && !uses; ++i) uses = sp.reagent[i] > 0 && (u32)sp.reagent[i] == entry;
        if (!uses) continue;
        for (u32 l : sp.skillLines)
        {
            if (!IsCraft(l)) continue;
            bool has = false; u32 pv = 0, mx = 0;
            for (auto const& s : in.skills) if (s.skillId == l) { has = s.has; pv = s.pureValue; mx = s.pureMax; }
            if (has && pv < mx) return true;
        }
    }
    return false;
}

// ---- helper: collect reagent ids of qualifying spells (shared by index candidates; part of build cost) ----
static void Collect(Input const& in, std::vector<u32>& ids)
{
    if (!in.areaEnabled) return;
    for (KnownSpell const& sp : in.spells)
    {
        if (sp.removed || !sp.active || !sp.hasInfo) continue;
        bool any = false;
        for (int i = 0; i < 8; ++i) any = any || sp.reagent[i] > 0;
        if (!any) continue;
        bool open = false;
        for (u32 l : sp.skillLines) open = open || (IsCraft(l) && SkillOpen(in.skills, l));
        if (!open) continue;
        for (int i = 0; i < 8; ++i) if (sp.reagent[i] > 0) ids.push_back((u32)sp.reagent[i]);
    }
}

using Scan = std::function<u32(Workload const&, std::vector<u32>*)>;  // returns hit count; optional per-item answers

static void Rec(std::vector<u32>* out, bool b) { if (out) out->push_back(b); }

static u32 ScanOrig(Workload const& w, std::vector<u32>* out) { u32 h = 0; for (u32 e : w.items) { bool b = Orig(w.in, e); h += b; Rec(out, b); } return h; }
static u32 ScanOrigCopy(Workload const& w, std::vector<u32>* out) { return ScanOrig(w, out); }  // A/A twin

// precompute per-spell "open" flag once, still scan spells per item
static u32 ScanPerSpellOpen(Workload const& w, std::vector<u32>* out)
{
    struct S { bool ok; int32_t r[8]; };
    std::vector<S> v;
    for (KnownSpell const& sp : w.in.spells)
    {
        S s{}; bool open = false;
        for (u32 l : sp.skillLines) open = open || (IsCraft(l) && SkillOpen(w.in.skills, l));
        s.ok = w.in.areaEnabled && !sp.removed && sp.active && sp.hasInfo && open;
        for (int i = 0; i < 8; ++i) s.r[i] = sp.reagent[i];
        if (s.ok) v.push_back(s);
    }
    u32 h = 0;
    for (u32 e : w.items)
    {
        bool b = false;
        if (e) for (S const& s : v) { for (int i = 0; i < 8; ++i) if (s.r[i] > 0 && (u32)s.r[i] == e) { b = true; break; } if (b) break; }
        h += b; Rec(out, b);
    }
    return h;
}
static u32 ScanSorted(Workload const& w, std::vector<u32>* out)
{
    std::vector<u32> ids; Collect(w.in, ids); std::sort(ids.begin(), ids.end()); ids.erase(std::unique(ids.begin(), ids.end()), ids.end());
    u32 h = 0; for (u32 e : w.items) { bool b = e && std::binary_search(ids.begin(), ids.end(), e); h += b; Rec(out, b); } return h;
}
static u32 ScanUnordered(Workload const& w, std::vector<u32>* out)
{
    std::vector<u32> ids; Collect(w.in, ids); std::unordered_set<u32> s(ids.begin(), ids.end());
    u32 h = 0; for (u32 e : w.items) { bool b = e && s.count(e); h += b; Rec(out, b); } return h;
}
static u32 ScanFlatHeader(Workload const& w, std::vector<u32>* out)  // the header under test
{
    ReagentIndex idx = BuildReagentIndex(w.in);
    u32 h = 0; for (u32 e : w.items) { bool b = idx.Contains(e); h += b; Rec(out, b); } return h;
}
static u32 ScanBloomSorted(Workload const& w, std::vector<u32>* out)  // 4096-bit prefilter then exact sorted check
{
    std::vector<u32> ids; Collect(w.in, ids); std::sort(ids.begin(), ids.end()); ids.erase(std::unique(ids.begin(), ids.end()), ids.end());
    std::uint64_t bits[64] = {0};
    for (u32 id : ids) { u32 k = (id * 2654435761u) >> 20; bits[k >> 6] |= 1ull << (k & 63); }
    u32 h = 0;
    for (u32 e : w.items)
    {
        bool b = false;
        if (e) { u32 k = (e * 2654435761u) >> 20; if (bits[k >> 6] >> (k & 63) & 1) b = std::binary_search(ids.begin(), ids.end(), e); }
        h += b; Rec(out, b);
    }
    return h;
}
static u32 ScanDirectBitmap(Workload const& w, std::vector<u32>* out)  // 65536-bit direct map + sorted fallback above
{
    std::vector<u32> ids; Collect(w.in, ids);
    std::vector<std::uint64_t> bm(1024, 0); std::vector<u32> hi;
    for (u32 id : ids) { if (id < 65536) bm[id >> 6] |= 1ull << (id & 63); else hi.push_back(id); }
    std::sort(hi.begin(), hi.end());
    u32 h = 0;
    for (u32 e : w.items)
    {
        bool b = e && (e < 65536 ? (bm[e >> 6] >> (e & 63) & 1) : std::binary_search(hi.begin(), hi.end(), e));
        h += b; Rec(out, b);
    }
    return h;
}
static u32 ScanLinearDedup(Workload const& w, std::vector<u32>* out)  // unsorted vector, linear scan
{
    std::vector<u32> ids; Collect(w.in, ids);
    u32 h = 0; for (u32 e : w.items) { bool b = e && std::find(ids.begin(), ids.end(), e) != ids.end(); h += b; Rec(out, b); } return h;
}
static u32 ScanBuildPerItem(Workload const& w, std::vector<u32>* out)  // rebuilds the index for every item (no sharing)
{
    u32 h = 0; for (u32 e : w.items) { ReagentIndex idx = BuildReagentIndex(w.in); bool b = idx.Contains(e); h += b; Rec(out, b); } return h;
}

struct Cand { const char* name; Scan fn; bool valid = true; };

static volatile u32 sink;

static double TimeOne(Scan const& fn, Workload const& w, int reps)
{
    auto t0 = std::chrono::steady_clock::now();
    u32 acc = 0;
    for (int i = 0; i < reps; ++i) acc += fn(w, nullptr);
    auto t1 = std::chrono::steady_clock::now();
    sink = acc;
    return std::chrono::duration<double, std::nano>(t1 - t0).count() / reps;
}

int main(int argc, char** argv)
{
    int rounds = argc > 1 ? std::atoi(argv[1]) : 21;
    std::vector<Cand> cands = {
        {"oracle", ScanOrig}, {"oracle_AA_twin", ScanOrigCopy}, {"per_spell_open_precompute", ScanPerSpellOpen},
        {"sorted_vector_bsearch", ScanSorted}, {"std_unordered_set", ScanUnordered}, {"flat_hash_header", ScanFlatHeader},
        {"bloom4096_plus_sorted", ScanBloomSorted}, {"direct_bitmap64k_plus_fallback", ScanDirectBitmap},
        {"unsorted_vector_linear", ScanLinearDedup}, {"build_per_item_naive", ScanBuildPerItem}};
    // ---- correctness gate: every item, many seeds, several shapes ----
    std::uint64_t gateItems = 0;
    for (unsigned seed = 1; seed <= 150; ++seed)
    {
        int ns = (seed % 5 == 0) ? 500 : 20 + (int)(seed * 7 % 330);
        Workload w = Make(seed, ns, 120, seed % 3 ? 600 : 3000, 0.2 + 0.1 * (seed % 5));
        std::vector<u32> ref; ScanOrig(w, &ref);
        for (auto& c : cands)
        {
            std::vector<u32> got; c.fn(w, &got);
            if (got != ref) c.valid = false;
        }
        gateItems += ref.size();
    }
    std::printf("{\"gate_items_per_candidate\":%llu,\"candidates\":[", (unsigned long long)gateItems);
    struct Shape { const char* id; int spells, items, pool; unsigned seed; };
    Shape shapes[] = {{"small_20items_x_100spells", 100, 20, 800, 901}, {"realistic_75items_x_350spells", 350, 75, 1500, 902},
                      {"large_120items_x_500spells", 500, 120, 2500, 903}};
    bool firstC = true;
    for (auto& c : cands) { std::printf("%s{\"name\":\"%s\",\"valid\":%s}", firstC ? "" : ",", c.name, c.valid ? "true" : "false"); firstC = false; }
    std::printf("],\"shapes\":[");
    bool firstS = true;
    for (auto const& sh : shapes)
    {
        Workload w = Make(sh.seed, sh.spells, sh.items, sh.pool, 0.4);
        std::vector<int> reps(cands.size());
        for (size_t i = 0; i < cands.size(); ++i)  // calibrate: about 4 ms per sample
        {
            double ns = TimeOne(cands[i].fn, w, 1); int r = (int)(4e6 / std::max(ns, 50.0)); reps[i] = std::max(1, std::min(r, 200000));
        }
        std::vector<std::vector<double>> t(cands.size());
        for (int r = 0; r < rounds; ++r)  // interleaved: rotate start every round
            for (size_t k = 0; k < cands.size(); ++k)
            {
                size_t i = (k + r) % cands.size();
                t[i].push_back(TimeOne(cands[i].fn, w, reps[i]));
            }
        std::printf("%s{\"shape\":\"%s\",\"results\":[", firstS ? "" : ",", sh.id); firstS = false;
        for (size_t i = 0; i < cands.size(); ++i)
        {
            auto v = t[i]; std::sort(v.begin(), v.end());
            auto q = [&](double p) { return v[(size_t)(p * (v.size() - 1))]; };
            std::printf("%s{\"name\":\"%s\",\"median_ns\":%.1f,\"q1_ns\":%.1f,\"q3_ns\":%.1f,\"min_ns\":%.1f,\"max_ns\":%.1f,\"samples\":%zu}",
                        i ? "," : "", cands[i].name, q(0.5), q(0.25), q(0.75), v.front(), v.back(), v.size());
        }
        std::printf("]}");
    }
    // memory of the index for the realistic and large shapes (analytic from the header's table)
    std::printf("],\"memory\":[");
    bool firstM = true;
    for (auto const& sh : shapes)
    {
        Workload w = Make(sh.seed, sh.spells, sh.items, sh.pool, 0.4);
        ReagentIndex idx = BuildReagentIndex(w.in);
        std::printf("%s{\"shape\":\"%s\",\"entries\":%zu,\"flat_hash_bytes\":%zu,\"sorted_vector_bytes\":%zu}", firstM ? "" : ",", sh.id, idx.Size(), idx.MemoryBytes(), idx.Size() * 4); firstM = false;
    }
    std::printf("]}\n");
    return 0;
}
