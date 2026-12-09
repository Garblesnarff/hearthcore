/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANIONQUESTSTRATEGY_H
#define PLAYERBOTS_COMPANIONQUESTSTRATEGY_H

#include "NonCombatStrategy.h"

// Companion quest trips (turn-in, work, hub, mount; see CompanionQuest.h). On only in autonomy mode (TickBot adds and
// removes it with "companion duty"). The trigger "companion quest trip" runs the travel action at ACTION_HIGH - 1:
// above new-rpg (3), grind (4) and the stock quest actions, below the duty action.
class CompanionQuestStrategy : public NonCombatStrategy
{
public:
    CompanionQuestStrategy(PlayerbotAI* botAI) : NonCombatStrategy(botAI) {}

    std::string const getName() override { return "companion quest"; }
    void InitTriggers(std::vector<TriggerNode*>& triggers) override;
};

class Trigger;
class Action;
Trigger* CreateCompanionQuestTripTrigger(PlayerbotAI* botAI);
Action* CreateCompanionQuestTravelAction(PlayerbotAI* botAI);

#endif
