/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_NODE_CLAIM_LOGIC_H
#define PLAYERBOTS_COMPANION_NODE_CLAIM_LOGIC_H

#include <cstdint>
#include <unordered_map>

// Short claims on gather nodes, so companions with the same need do not converge on one node. No AzerothCore headers,
// so a standalone C++17 test compiles it. One companion holds at most one claim; picking a new node moves it. A claim
// expires by itself, so a companion that dies, logs out or loses its way never blocks a node for long. The caller
// holds its own lock.
namespace CompanionNodeClaim
{
inline constexpr std::uint32_t CLAIM_SECONDS = 600;

class Table
{
public:
    // True when another companion holds a live claim on the node.
    bool ClaimedByOther(std::uint32_t spawnId, std::uint32_t owner, std::uint32_t nowSec) const
    {
        auto it = _byNode.find(spawnId);
        return it != _byNode.end() && it->second.owner != owner && Live(it->second, nowSec);
    }

    // Claims the node for the owner and drops the owner's earlier claim. False when another companion holds it.
    bool Claim(std::uint32_t spawnId, std::uint32_t owner, std::uint32_t nowSec, std::uint32_t ttl = CLAIM_SECONDS)
    {
        if (ClaimedByOther(spawnId, owner, nowSec))
            return false;
        Release(owner);
        _byNode[spawnId] = Entry{owner, nowSec + ttl};
        _byOwner[owner] = spawnId;
        return true;
    }

    void Release(std::uint32_t owner)
    {
        auto it = _byOwner.find(owner);
        if (it == _byOwner.end())
            return;
        auto node = _byNode.find(it->second);
        if (node != _byNode.end() && node->second.owner == owner)
            _byNode.erase(node);
        _byOwner.erase(it);
    }

    // Drops expired claims. Cheap enough to call on every claim.
    void Prune(std::uint32_t nowSec)
    {
        for (auto it = _byNode.begin(); it != _byNode.end();)
        {
            if (Live(it->second, nowSec))
            {
                ++it;
                continue;
            }
            auto owner = _byOwner.find(it->second.owner);
            if (owner != _byOwner.end() && owner->second == it->first)
                _byOwner.erase(owner);
            it = _byNode.erase(it);
        }
    }

    std::size_t Size() const { return _byNode.size(); }

private:
    struct Entry
    {
        std::uint32_t owner = 0;
        std::uint32_t untilSec = 0;
    };
    static bool Live(Entry const& e, std::uint32_t nowSec) { return nowSec < e.untilSec; }

    std::unordered_map<std::uint32_t, Entry> _byNode;   // spawn id -> claim
    std::unordered_map<std::uint32_t, std::uint32_t> _byOwner;   // companion -> its claimed spawn id
};
}  // namespace CompanionNodeClaim

#endif
