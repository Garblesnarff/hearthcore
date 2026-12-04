/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANIONDUTYSTRATEGY_H
#define PLAYERBOTS_COMPANIONDUTYSTRATEGY_H

#include "NonCombatStrategy.h"

// Companion duties (sell, repair, bank, train). On only in autonomy mode, see CompanionBotMgr::TickBot.
// The trigger "companion duty active" runs the duty action at ACTION_HIGH, above the new rpg and quest actions.
class CompanionDutyStrategy : public NonCombatStrategy
{
public:
    CompanionDutyStrategy(PlayerbotAI* botAI) : NonCombatStrategy(botAI) {}

    std::string const getName() override { return "companion duty"; }
    void InitTriggers(std::vector<TriggerNode*>& triggers) override;
};

// Factories used by the context registries.
class Trigger;
class Action;
Trigger* CreateCompanionDutyActiveTrigger(PlayerbotAI* botAI);
Action* CreateCompanionDoDutyAction(PlayerbotAI* botAI);
// Owner's "why" in party or whisper: activity, top three scores, last two choices, lease. "why not <activity>"
// (or "why <activity>"): blocking condition, last attempt, failures, retry time (CompanionLease::WhyNot).
Action* CreateCompanionWhyAction(PlayerbotAI* botAI);

#endif
