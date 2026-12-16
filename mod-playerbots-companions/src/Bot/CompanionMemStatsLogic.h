/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_MEM_STATS_LOGIC_H
#define PLAYERBOTS_COMPANION_MEM_STATS_LOGIC_H

#include <cstddef>
#include <cstdint>
#include <sstream>
#include <string>
#include <utility>
#include <vector>

// Pure C++17 formatting helper for the 10-minute `companion_mem:` diagnostic log line (#308 N2).
// Zero AzerothCore dependencies so unit tests and worldserver share identical output format.
namespace CompanionMemStatsLogic
{
inline constexpr std::uint32_t MEM_STATS_INTERVAL_MS = 600000u;  // 10 minutes

struct WorldMemCounts
{
    std::size_t bots = 0;
    std::size_t humans = 0;
    std::size_t maps = 0;
    std::size_t gridsLoaded = 0;
    std::size_t gridsContinent = 0;
    std::size_t gridsInstance = 0;
    std::size_t creatures = 0;
    std::size_t gameobjects = 0;
};

using StatPair = std::pair<std::string, std::size_t>;
using StatList = std::vector<StatPair>;

inline std::string FormatMemStatsLine(WorldMemCounts const& w, StatList const& containers)
{
    std::ostringstream os;
    os << "companion_mem: bots=" << w.bots
       << " humans=" << w.humans
       << " maps=" << w.maps
       << " grids_loaded=" << w.gridsLoaded
       << " grids_continent=" << w.gridsContinent
       << " grids_instance=" << w.gridsInstance
       << " creatures=" << w.creatures
       << " gameobjects=" << w.gameobjects;
    for (auto const& kv : containers)
        os << ' ' << kv.first << '=' << kv.second;
    return os.str();
}
}  // namespace CompanionMemStatsLogic

#endif
