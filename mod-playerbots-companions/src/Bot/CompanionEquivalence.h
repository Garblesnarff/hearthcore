/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_EQUIVALENCE_H
#define PLAYERBOTS_COMPANION_EQUIVALENCE_H

#include <array>
#include <cstddef>
#include <cstdint>
#include <random>
#include <utility>

// Atlas behavioural-equivalence harness (pure C++17, no game types, no I/O, no allocation after construction).
//
// Purpose: prove, BEFORE any cost optimisation or adaptive throttling is trusted, that a candidate computes the
// same decision as the baseline. Two uses:
//
//  1. Offline: CheckEquivalent() drives baseline and candidate over a seeded random input stream (what the
//     #204 and #45 tests do by hand) and returns a bounded report. Used by the unit tests.
//  2. In-process SHADOW mode: ShadowCompare::Run() ALWAYS returns the baseline result. When enabled it also
//     evaluates the candidate on a sampled subset of calls and counts disagreements. Disabled (default) it never
//     calls the candidate, so it cannot change behaviour or cost. The candidate MUST be side-effect free
//     (no SQL, no state writes, no logging); the harness cannot enforce that.
//
// Counters are plain integers. Companion code that owns a ShadowCompare calls it from one thread (the world
// thread); give each thread its own instance otherwise. No claim here that any candidate is faster.
namespace CompanionEquivalence
{
constexpr std::size_t kMaxRecordedMismatches = 8;

struct Report
{
    std::uint64_t compared = 0;
    std::uint64_t mismatched = 0;
    std::uint64_t skipped = 0;       // shadow mode: calls where the candidate was not evaluated
    std::uint64_t baselineCalls = 0;
    std::uint64_t candidateCalls = 0;
    // Seeds / sequence numbers of the first mismatches, so a failure can be replayed deterministically.
    std::array<std::uint64_t, kMaxRecordedMismatches> firstMismatch{};
    std::size_t recorded = 0;

    bool Equivalent() const { return compared > 0 && mismatched == 0; }
    void Note(std::uint64_t id)
    {
        if (recorded < kMaxRecordedMismatches)
            firstMismatch[recorded++] = id;
    }
};

// gen(rng, trial) -> Input ; base(input) -> Result ; cand(input) -> Result ; eq(a, b) -> bool.
template <typename Gen, typename Base, typename Cand, typename Eq>
Report CheckEquivalent(std::uint64_t seed, std::size_t trials, Gen&& gen, Base&& base, Cand&& cand, Eq&& eq)
{
    Report r;
    std::mt19937_64 rng(seed);
    for (std::size_t t = 0; t < trials; ++t)
    {
        auto input = gen(rng, t);
        auto b = base(input);
        auto c = cand(input);
        ++r.baselineCalls;
        ++r.candidateCalls;
        ++r.compared;
        if (!eq(b, c))
        {
            ++r.mismatched;
            r.Note(t);
        }
    }
    return r;
}

class ShadowCompare
{
public:
    // sampleEvery = 1 compares every call; N compares every N-th call (bounds the extra cost). 0 disables.
    explicit ShadowCompare(std::uint32_t sampleEvery = 0) : _sampleEvery(sampleEvery) {}

    void Configure(std::uint32_t sampleEvery) { _sampleEvery = sampleEvery; }
    bool Enabled() const { return _sampleEvery != 0; }
    Report const& Counters() const { return _report; }
    void Reset() { _report = Report(); _seq = 0; }

    // Always returns the baseline result.
    template <typename Base, typename Cand, typename Eq>
    auto Run(Base&& base, Cand&& cand, Eq&& eq) -> decltype(base())
    {
        auto b = base();
        ++_report.baselineCalls;
        ++_seq;
        if (_sampleEvery == 0 || (_seq % _sampleEvery) != 0)
        {
            ++_report.skipped;
            return b;
        }
        auto c = cand();
        ++_report.candidateCalls;
        ++_report.compared;
        if (!eq(b, c))
        {
            ++_report.mismatched;
            _report.Note(_seq);
        }
        return b;
    }

private:
    std::uint32_t _sampleEvery;
    std::uint64_t _seq = 0;
    Report _report;
};
}   // namespace CompanionEquivalence

#endif
