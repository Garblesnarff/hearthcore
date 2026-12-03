/*
 * RECONSTRUCTED COMPILE-ONLY HEADER (Hearthcore native-build gap-fill). NOT the installed code.
 * Derived from CompanionCraftStrategy.cpp. Do not use for gameplay claims.
 */
#ifndef PLAYERBOTS_COMPANIONCRAFTSTRATEGY_H
#define PLAYERBOTS_COMPANIONCRAFTSTRATEGY_H

class PlayerbotAI;
class Trigger;
class Action;

// Re-equips the main/off-hand weapons saved before a fishing session. True when a saved set existed.
bool CompanionRestoreWeapons(PlayerbotAI* botAI);

Trigger* CreateCompanionCraftActiveTrigger(PlayerbotAI* botAI);
Action* CreateCompanionCraftAction(PlayerbotAI* botAI);

#endif
