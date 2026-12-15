/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_COOP_GATHER_LOGIC_H
#define PLAYERBOTS_COMPANION_COOP_GATHER_LOGIC_H

#include <vector>

// Pure C++17 guard for in-dungeon profession gathering & chest detours in bot-only coop runs (#284).
// Prevents a companion from stopping to mine/herb/loot a chest 60-80 yd behind the tank while the
// rest of the party advances into the next room. Zero effect on owner-led groups.
namespace CompanionCoopGatherLogic
{
inline constexpr float kCoopDungeonGatherMaxPartySpreadYards = 15.0f;

struct CoopDungeonGatherMember
{
    bool alive = false;
    bool inSameInstance = false;
    bool inCombat = false;
    float distToGatherer = 0.0f;
};

inline bool AllowDungeonGather(bool isGroupedWithOwner, bool inAuthorizedCoopGroup, bool anyMemberInCombat,
                               std::vector<CoopDungeonGatherMember> const& members)
{
    if (isGroupedWithOwner)
        return true;
    if (!inAuthorizedCoopGroup || anyMemberInCombat || members.empty())
        return false;
    for (CoopDungeonGatherMember const& m : members)
    {
        if (!m.alive || !m.inSameInstance || m.inCombat)
            return false;
        if (!(m.distToGatherer >= 0.0f) || m.distToGatherer > kCoopDungeonGatherMaxPartySpreadYards)
            return false;
    }
    return true;
}
}  // namespace CompanionCoopGatherLogic

#endif
