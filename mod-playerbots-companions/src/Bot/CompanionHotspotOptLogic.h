/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_HOTSPOT_OPT_LOGIC_H
#define PLAYERBOTS_COMPANION_HOTSPOT_OPT_LOGIC_H

#include <algorithm>
#include <cmath>
#include <cstddef>
#include <vector>

// Pure C++17 measured hotspot optimization helpers (Issue #49).
// Sort-by-cheap-score-first + early-exit selection guarantees the exact same optimal winner as
// evaluating expensive safety/path/lease predicates on every progressively improving candidate,
// while executing the expensive predicate only until the first valid winner is found.
namespace CompanionHotspotOpt
{
template <typename T>
struct ScoredCandidate
{
    float score = 0.0f;
    std::size_t originalIndex = 0;
    T payload;
};

// Sorts `candidates` by ascending `score` (ties broken by `originalIndex` for 100% determinism and
// exact equivalence with linear scans that use strict `<` improvement), then invokes `predicate(payload)`
// in order and returns a pointer to the FIRST candidate that passes, or nullptr if none pass.
// `outPredicateCalls` (optional) records how many times the expensive predicate was actually called.
template <typename T, typename Predicate>
T const* SelectFirstPassingByScore(std::vector<ScoredCandidate<T>>& candidates, Predicate&& predicate,
                                   std::size_t* outPredicateCalls = nullptr)
{
    if (outPredicateCalls)
        *outPredicateCalls = 0;
    if (candidates.empty())
        return nullptr;

    if (candidates.data() && candidates.size() > 1)
    {
        std::sort(candidates.begin(), candidates.end(),
                  [](ScoredCandidate<T> const& a, ScoredCandidate<T> const& b)
                  {
                      bool const aNan = std::isnan(a.score);
                      bool const bNan = std::isnan(b.score);
                      if (aNan != bNan)
                          return !aNan;   // non-NaN always precedes NaN (strict weak ordering)
                      if (!aNan && a.score != b.score)
                          return a.score < b.score;
                      return a.originalIndex < b.originalIndex;
                  });
    }

    for (ScoredCandidate<T> const& c : candidates)
    {
        if (outPredicateCalls)
            ++(*outPredicateCalls);
        if (predicate(c.payload))
            return &c.payload;
    }
    return nullptr;
}

}   // namespace CompanionHotspotOpt

#endif
