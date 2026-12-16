/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANIONCLASSSTRATEGY_H
#define PLAYERBOTS_COMPANIONCLASSSTRATEGY_H

#include <string>
#include <utility>
#include <vector>

#include "ObjectGuid.h"
#include "Strategy.h"

class Action;
class Item;
class Player;
class PlayerbotAI;
class Trigger;
class Unit;

// Class play tweaks for the four companions (Brannoc warrior, Aldric paladin, Kelda hunter, Wren rogue). Every
// trigger and action checks CompanionBotMgr::IsCompanion(bot), so random bots are untouched. Each item has a switch
// AiPlayerbot.Companion.Class.<Item>.Enabled (default 1); AiPlayerbot.Companion.Class.Enabled is the master switch.
namespace CompanionClass
{
// Raid target icon index of the diamond (RtiTargetValue::GetRtiIndex: "diamond" -> 2). The skull is 7.
constexpr uint8 DIAMOND_ICON = 2;

// Master switch AiPlayerbot.Companion.Class.Enabled.
bool MasterEnabled();
// AiPlayerbot.Companion.Class.<item>.Enabled (and the master switch).
bool ItemEnabled(char const* item);
// AiPlayerbot.Companion.Class.MendPet.BelowPct (default 50): the pet health under which a companion hunter mends.
float MendPetBelowPct();

// Called from CompanionBotMgr::ApplyLeadStrategies (every sync): adds or removes the "companion class nc" and
// "companion class cb" strategies, and turns the stock paladin blessing strategies off when the blessing list is on.
void SyncStrategies(PlayerbotAI* botAI);
// Enables default Paladin blessings (Wisdom for mana users, Kings for non-mana users) for random Paladin bots
// grouped inside a dungeon/raid, and removes the strategy again once they leave.
void SyncRandomPaladinDungeonBlessing(PlayerbotAI* botAI);

// Item rule for CompanionBrain::ClassifyItem: true when the item is on this companion's consumables list
// (AiPlayerbot.Companion.<Name>.Consumables), so it must stay in the bags and is never sold or banked.
bool IsKeepItem(Player* bot, uint32 itemId);
// The same list as (item id, wanted count) pairs, for the bank withdraw step. Names are resolved from item_template.
std::vector<std::pair<uint32, uint32>> WantedConsumables(Player* bot);

// Ready check hook (CompanionLeadStrategy ReadyToPull): true while a companion in the tank's group needs to eat
// (Smoked Sagefish and no Well Fed buff, or is eating), for at most Consumables.ReadyWaitSeconds (default 20) per
// need. After that it returns false and the pull goes on. tankAI is the pulling tank's AI.
bool BlockPullForConsumables(PlayerbotAI* tankAI);

// Kelda's diamond unit (hostile, alive, same map, in sight) when the bot is a companion hunter with a pet. Null
// otherwise. IsOffTankUnit is true for that unit: the hunter does not shoot it, her pet holds it.
Unit* DiamondUnit(PlayerbotAI* botAI);
bool IsOffTankUnit(PlayerbotAI* botAI, Unit* unit);

// Temporarily restores the Paladin blessing overlay around manual chat strategy commands (co/nc)
// so PlayerbotRepository::Save never persists the transient overlay to the DB.
bool SuspendPaladinBlessingOverlay(PlayerbotAI* botAI);
void ResumePaladinBlessingOverlay(PlayerbotAI* botAI);
}  // namespace CompanionClass

// Non-combat half: blessings, consumables, heals, Gift of the Naaru, pet autocast, rogue stealth and opener.
class CompanionClassNonCombatStrategy : public Strategy
{
public:
    CompanionClassNonCombatStrategy(PlayerbotAI* botAI) : Strategy(botAI) {}

    std::string const getName() override { return "companion class nc"; }
    void InitTriggers(std::vector<TriggerNode*>& triggers) override;
};

// Combat half: free Heroic Strike, heals, Gift of the Naaru, pet autocast, diamond off-tank, Furious Howl, rogue rotation.
class CompanionClassCombatStrategy : public Strategy
{
public:
    CompanionClassCombatStrategy(PlayerbotAI* botAI) : Strategy(botAI) {}

    std::string const getName() override { return "companion class cb"; }
    void InitTriggers(std::vector<TriggerNode*>& triggers) override;
};

// Factories used by the context registries (name = the registered trigger or action name).
Trigger* CreateCompanionClassTrigger(PlayerbotAI* botAI, std::string const& name);
Action* CreateCompanionClassAction(PlayerbotAI* botAI, std::string const& name);

namespace CompanionClass
{
void AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out);
// One-shot login crash recovery (#326): restores REACT_DEFENSIVE only if a companion logs in on a
// dungeon map, not grouped with its owner, with a REACT_PASSIVE pet (saved before a crash).
void OnLogin(Player* player);
// Restores REACT_DEFENSIVE before pet save if tracked in gCoopPassivePets, then clears per-bot tracking (#326).
void OnLogout(Player* player);
}  // namespace CompanionClass

#endif
