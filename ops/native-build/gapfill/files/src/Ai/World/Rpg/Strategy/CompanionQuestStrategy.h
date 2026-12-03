/*
 * RECONSTRUCTED COMPILE-ONLY HEADER (Hearthcore native-build gap-fill). NOT the installed code.
 * Derived from CompanionQuestStrategy.cpp. Do not use for gameplay claims.
 */
#ifndef PLAYERBOTS_COMPANIONQUESTSTRATEGY_H
#define PLAYERBOTS_COMPANIONQUESTSTRATEGY_H

#include <string>
#include <vector>

#include "Strategy.h"

class PlayerbotAI;
class Trigger;
class Action;

class CompanionQuestStrategy : public Strategy
{
public:
    CompanionQuestStrategy(PlayerbotAI* botAI) : Strategy(botAI) {}
    std::string const getName() override { return "companion quest"; }
    void InitTriggers(std::vector<TriggerNode*>& triggers) override;
};

Trigger* CreateCompanionQuestTripTrigger(PlayerbotAI* botAI);
Action* CreateCompanionQuestTravelAction(PlayerbotAI* botAI);

#endif
