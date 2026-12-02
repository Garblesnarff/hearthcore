/*
 * RECONSTRUCTED COMPILE-ONLY HEADER (Hearthcore native-build gap-fill). NOT the installed code.
 * The real header exists only on the Acer `companions` branch and is not mirrored in this repository.
 * Declarations are derived from CompanionClassStrategy.cpp and its callers. Do not use for gameplay claims.
 */
#ifndef PLAYERBOTS_COMPANIONCLASSSTRATEGY_H
#define PLAYERBOTS_COMPANIONCLASSSTRATEGY_H

#include <string>
#include <utility>
#include <vector>

#include "Strategy.h"

class PlayerbotAI;
class Player;
class Unit;
class Trigger;
class Action;

namespace CompanionClass
{
constexpr uint8 DIAMOND_ICON = 2;  // raid target icon index (Star0 Circle1 Diamond2 Triangle3 Moon4 Square5 Cross6 Skull7)

bool MasterEnabled();
bool ItemEnabled(char const* item);
float MendPetBelowPct();
void SyncStrategies(PlayerbotAI* botAI);
bool IsKeepItem(Player* bot, uint32 itemId);
std::vector<std::pair<uint32, uint32>> WantedConsumables(Player* bot);
bool BlockPullForConsumables(PlayerbotAI* tankAI);
Unit* DiamondUnit(PlayerbotAI* botAI);
bool IsOffTankUnit(PlayerbotAI* botAI, Unit* unit);
}  // namespace CompanionClass

class CompanionClassNonCombatStrategy : public Strategy
{
public:
    CompanionClassNonCombatStrategy(PlayerbotAI* botAI) : Strategy(botAI) {}
    std::string const getName() override { return "companion class nc"; }
    void InitTriggers(std::vector<TriggerNode*>& triggers) override;
};

class CompanionClassCombatStrategy : public Strategy
{
public:
    CompanionClassCombatStrategy(PlayerbotAI* botAI) : Strategy(botAI) {}
    std::string const getName() override { return "companion class cb"; }
    void InitTriggers(std::vector<TriggerNode*>& triggers) override;
};

Trigger* CreateCompanionClassTrigger(PlayerbotAI* botAI, std::string const& name);
Action* CreateCompanionClassAction(PlayerbotAI* botAI, std::string const& name);

#endif
