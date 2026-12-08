/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANIONCRAFTSTRATEGY_H
#define PLAYERBOTS_COMPANIONCRAFTSTRATEGY_H

class Action;
class PlayerbotAI;
class Trigger;

// Runner of the CRAFT and FISH duties (CompanionCraft). The "companion duty" strategy has the trigger
// "companion craft active" (the active duty is craft or fish) with the action "companion craft" above the duty walk.
// Steps: guild bank withdraw -> vendor purchase (materials, tools, fishing pole) -> station (spell focus spawn or a
// summoned campfire; water for fishing) -> work (one craft per cast, or fishing casts and the bobber) -> done.
// Each step reports a rising value to the lease (step x 10000 + crafts x 10 - distance), so walking and crafting are
// progress. The duty ends with CompanionDuty::CompleteDuty (lease end success or failure) after the batch.
//
// Log lines (Info, playerbots):
//   Companion <Name>: craft start spell=<id> name="<n>" skill=<id> value=<v>/<max> color=<c> crafts=<n> source=<s>
//                     vendorCost=<c>
//   Companion <Name>: craft buy item=<e> count=<n> cost=<c> vendor=<entry>
//   Companion <Name>: craft station focus=<id> by=<spawn|spell> id=<spawn or spell>
//   Companion <Name>: craft made spell=<id> item=<e> n=<i>/<n> skill=<id> value=<before>-><after> color=<c>
//   Companion <Name>: craft end spell=<id> made=<i>/<n> skill=<id> value=<start>-><now> reason=<r>
//   Companion <Name>: fish start water=<pool:<spawn>|here> chance=<pct> skill=<v>/<max>
//   Companion <Name>: fish cast n=<i> skill=<v>
//   Companion <Name>: fish end casts=<n> skill=<start>-><now> reason=<r>
//   Companion <Name>: weapons restored main=<entry> off=<entry>
Trigger* CreateCompanionCraftActiveTrigger(PlayerbotAI* botAI);
Action* CreateCompanionCraftAction(PlayerbotAI* botAI);
// Puts the weapons saved before fishing back in the hands. True when something was restored.
bool CompanionRestoreWeapons(PlayerbotAI* botAI);

#endif
