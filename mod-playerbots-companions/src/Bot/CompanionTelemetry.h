/*
 * Project Crucible: bounded native gameplay telemetry for reproducible experiments.
 *
 * Default OFF (AiPlayerbot.Companion.Telemetry.Enable = 0). Even when enabled, nothing is recorded until a GM
 * starts a scenario attempt with `.companion telemetry begin <scenario_id> <attempt>`. Normal play therefore
 * costs one relaxed atomic load per hook. Events are transition events and aggregated counters, never per tick.
 * Rows go to companion_telemetry_events / companion_telemetry_counters in batches through the async DB queue.
 * See docs/crucible/NATIVE_TELEMETRY.md and docs/crucible/NATIVE_HOOKS.md.
 */
#ifndef PLAYERBOTS_COMPANION_TELEMETRY_H
#define PLAYERBOTS_COMPANION_TELEMETRY_H

#include "Define.h"

#include <string>

class ChatHandler;
class Creature;
class Player;
class Spell;
class Unit;

namespace CompanionTelemetry
{
// True only while a scenario attempt is running. Cheap; call it before building any argument.
bool Active();

// World thread, every world update. Polls transitions (login/logout, combat, group, dungeon, equipment, distance)
// at the configured interval and flushes batches.
void Update(uint32 elapsedMs);

// Hooks (any thread). Each returns at once when not Active().
void OnBotDeath(Player* victim);
void OnPartyWipe(Player* lastDead);                       // called only when the lead logic detects a real wipe
void OnBossKilled(Player* killer, Creature* boss);
void OnPullReadiness(Player* tank, bool ready);           // edge only: emits on change
void OnTankPull(Player* tank, Unit* target);              // b = last pull-gate readiness: 1 ready, 0 not, -1 unknown
void OnActivitySelected(uint32 lowGuid, std::string const& name);
void OnActivityEnd(uint32 lowGuid, std::string const& name, uint8 how);  // 0 done, 1 failed, 2 interrupted
void OnStuck(Player* bot, char const* kind);
void OnNavFailure(Player* bot, char const* kind, uint32 targetEntry);
void OnLifeEvent(uint32 lowGuid, std::string const& type, std::string const& summary, uint32 zoneId);
// Map-thread hooks for combat totals (lock-free accumulation, drained into counters at the poll interval).
void OnDamage(Unit* attacker, Unit* victim, uint32 damage);   // UnitScript::OnDamage; already hooked by Playerbots.cpp
void OnHeal(Unit* healer, Unit* receiver, uint32 gain);       // UnitScript::OnHeal; gain is effective healing
void OnSpellCast(Player* caster, Spell* spell);
void OnBossEngaged(Player* player, Unit* enemy);             // PlayerScript::OnPlayerEnterCombat; boss only, 1 per 30 s               // PlayerScript::OnPlayerSpellCast: a cast START, not a result
void OnAbility(uint32 lowGuid, uint32 spellId, uint8 outcome, char const* reason);  // 0 attempt, 1 ok, 2 fail

// .companion telemetry <begin <scenario_id> <attempt> | mark <label> | end | status | flush>
bool HandleCommand(ChatHandler* handler, std::string const& args);
}  // namespace CompanionTelemetry

#endif
