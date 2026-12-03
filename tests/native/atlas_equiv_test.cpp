// Native tests for CompanionEquivalence.h. Evidence level: compiled + run header-only logic (NOT a worldserver).
#include "CompanionEquivalence.h"
#include "CompanionHotspotOptLogic.h"

#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <limits>
#include <vector>

using namespace CompanionEquivalence;
using CompanionHotspotOpt::ScoredCandidate;
using CompanionHotspotOpt::SelectFirstPassingByScore;

#define CHECK(c)                                                                  \
    do                                                                            \
    {                                                                             \
        if (!(c))                                                                 \
        {                                                                         \
            std::printf("CHECK FAILED %s:%d: %s\n", __FILE__, __LINE__, #c);      \
            std::exit(1);                                                         \
        }                                                                         \
    } while (0)

struct Spawn { float score; bool safe; };
struct Input { std::vector<Spawn> spawns; };

// Baseline = the legacy linear improving scan #204 replaced. Result = index of the winner or -1.
static int Baseline(Input const& in)
{
    float best = std::numeric_limits<float>::max();
    int win = -1;
    for (std::size_t i = 0; i < in.spawns.size(); ++i)
    {
        if (in.spawns[i].score >= best)
            continue;
        if (!in.spawns[i].safe)
            continue;
        best = in.spawns[i].score;
        win = static_cast<int>(i);
    }
    return win;
}

// Candidate = master's SelectFirstPassingByScore.
static int Candidate(Input const& in)
{
    std::vector<ScoredCandidate<int>> c;
    for (std::size_t i = 0; i < in.spawns.size(); ++i)
        c.push_back({in.spawns[i].score, i, static_cast<int>(i)});
    int const* w = SelectFirstPassingByScore(c, [&](int idx) { return in.spawns[idx].safe; });
    return w ? *w : -1;
}

// Planted defect: forgets the index tie-break (picks the LAST of equal scores).
static int BrokenCandidate(Input const& in)
{
    float best = std::numeric_limits<float>::max();
    int win = -1;
    for (std::size_t i = 0; i < in.spawns.size(); ++i)
        if (in.spawns[i].safe && in.spawns[i].score <= best)
        {
            best = in.spawns[i].score;
            win = static_cast<int>(i);
        }
    return win;
}

static Input Gen(std::mt19937_64& rng, std::size_t)
{
    Input in;
    int const n = 1 + static_cast<int>(rng() % 150);
    for (int i = 0; i < n; ++i)
        in.spawns.push_back({static_cast<float>(rng() % 40), (rng() % 100) < 60});   // quantised: many ties
    return in;
}

static bool Eq(int a, int b) { return a == b; }

int main()
{
    // 1. Real optimisation is equivalent on 5000 seeded trials.
    Report ok = CheckEquivalent(7, 5000, Gen, Baseline, Candidate, Eq);
    CHECK(ok.compared == 5000 && ok.mismatched == 0 && ok.Equivalent());

    // 2. The harness detects a planted tie-break defect and records replayable ids.
    Report bad = CheckEquivalent(7, 5000, Gen, Baseline, BrokenCandidate, Eq);
    CHECK(bad.mismatched > 0 && !bad.Equivalent() && bad.recorded > 0 && bad.recorded <= kMaxRecordedMismatches);

    // 3. Zero trials is NOT equivalence.
    CHECK(!CheckEquivalent(7, 0, Gen, Baseline, Candidate, Eq).Equivalent());

    // 4. Shadow disabled (default): candidate never runs, baseline returned.
    {
        ShadowCompare s;
        int candCalls = 0;
        for (int i = 0; i < 50; ++i)
        {
            int r = s.Run([] { return 1; }, [&] { ++candCalls; return 2; }, Eq);
            CHECK(r == 1);
        }
        CHECK(candCalls == 0 && !s.Enabled() && s.Counters().compared == 0 && s.Counters().skipped == 50);
    }

    // 5. Shadow enabled with a WRONG candidate: baseline still returned every time; sampling bound holds;
    //    mismatch records are bounded.
    {
        ShadowCompare s(3);
        int candCalls = 0;
        for (int i = 0; i < 100; ++i)
        {
            int r = s.Run([] { return 1; }, [&] { ++candCalls; return 2; }, Eq);
            CHECK(r == 1);
        }
        CHECK(candCalls == 33 && s.Counters().compared == 33 && s.Counters().mismatched == 33);
        CHECK(s.Counters().recorded == kMaxRecordedMismatches);
        CHECK(s.Counters().baselineCalls == 100 && s.Counters().skipped == 67);
        s.Reset();
        CHECK(s.Counters().compared == 0 && s.Counters().recorded == 0);
    }

    // 6. Shadow enabled with the real candidate on real inputs: zero mismatches, baseline always returned.
    {
        ShadowCompare s(1);
        std::mt19937_64 rng(11);
        for (std::size_t t = 0; t < 2000; ++t)
        {
            Input in = Gen(rng, t);
            int expect = Baseline(in);
            CHECK(s.Run([&] { return Baseline(in); }, [&] { return Candidate(in); }, Eq) == expect);
        }
        CHECK(s.Counters().compared == 2000 && s.Counters().mismatched == 0);
    }
    std::printf("atlas_equiv_test OK\n");
    return 0;
}
