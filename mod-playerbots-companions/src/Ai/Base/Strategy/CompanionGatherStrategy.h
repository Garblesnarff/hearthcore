/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANIONGATHERSTRATEGY_H
#define PLAYERBOTS_COMPANIONGATHERSTRATEGY_H

#include "Define.h"
#include "ObjectGuid.h"
#include "Strategy.h"

#include <cstddef>
#include <string>
#include <utility>
#include <vector>

class Action;
class PlayerbotAI;
class Trigger;
class Unit;

// Companion gathering inside dungeons (brain phase 2, part 1) and the fishing-pole weapon guard.
//
// In a dungeon, grouped with the owner, out of combat and while no group member fights: a companion with Mining or
// Herbalism walks to the nearest node within AiPlayerbot.Companion.Gather.DungeonRange (40 yd) that its skill opens
// (lock skill, see LootObject), gathers it with the stock "open loot" action, then the follow / lead strategies bring
// it back. A companion with Skinning skins every skinnable corpse within Gather.SkinRange (30 yd) its skill allows
// (Spell.cpp: (level - 10) x 10 below skill 100, else level x 5). A node with an unengaged hostile unit within that
// unit's aggro range + 5 yd is not gathered; the unit is published as a priority pull for the companion tank. The
// tank gathers too (relevance above its lead pull), only between fights. A gather cast started before a pull finishes
// (PlayerbotAI::UpdateAI waits for a preparing cast); the action never starts during a group fight. The ready check
// and the far-pull wait skip a gathering member, so the tank does not wait for it. Outside dungeons the stock gather
// strategy stays as it is. Each gather is logged:
//   Companion <Name>: gather kind=<node|corpse> entry=<e> name="<n>" skill=<id> value=<v> req=<r> dist=<d> map=<m>
//                     role=<tank|gatherer|skinner>
//   Companion <Name>: gather guarded node=<entry> guard=<entry> guardDist=<d> aggro=<a>
//   Companion <Name>: gather give-up kind=<..> entry=<e> reason=<timeout|not-possible>
//   Companion <Name>: gather skip kind=<node|corpse> entry=<e> giveUpMinutes=<m>   (once per given-up node)
// A need with no node source (CompanionCraft::GatherNeeds source 0: a cooking reagent, a drop) walks to no node.
namespace CompanionGather
{
// CompanionBotMgr::ApplyLeadStrategies (every sync): adds or removes "companion prof" (both states).
void SyncStrategies(PlayerbotAI* botAI);
// Any thread. True while the companion walks to or works a node or corpse (expires after 8 s without work).
bool IsGathering(uint32 lowGuid);
// Tank: a unit guarding a node that a companion in the tank's group wants (seen in the last 10 s). Null when none.
Unit* PriorityPull(PlayerbotAI* tankAI);
// Any thread. True while a companion's scan saw the object as a guarded node (AddAllLootAction leaves it alone).
bool IsGuardedNode(ObjectGuid guid);
}  // namespace CompanionGather

// Both states: dungeon gathering (non-combat in effect) and the weapon restore after fishing (combat and non-combat).
class CompanionProfStrategy : public Strategy
{
public:
    CompanionProfStrategy(PlayerbotAI* botAI) : Strategy(botAI) {}

    std::string const getName() override { return "companion prof"; }
    void InitTriggers(std::vector<TriggerNode*>& triggers) override;
};

Trigger* CreateCompanionGatherTrigger(PlayerbotAI* botAI);
Action* CreateCompanionGatherAction(PlayerbotAI* botAI);
Trigger* CreateCompanionWeaponsTrigger(PlayerbotAI* botAI);
Action* CreateCompanionRestoreWeaponsAction(PlayerbotAI* botAI);

namespace CompanionGather
{
void AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out);
}  // namespace CompanionGather

#endif
