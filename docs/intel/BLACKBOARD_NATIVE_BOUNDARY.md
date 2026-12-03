# Blackboard native boundary and shadow mode (VAL-E)

Status: investigation only. No native wiring is written. Evidence level: source inspection of the syntax-check tree
(`/home/user/native/acore`, core `7f12e89e`, module `7bae1b5c`, stand-ins marked `HEARTHCORE-GAPFILL`). This tree is
NOT the installed server. Every line below marked VERIFIED was read in that tree. Anything else is UNVERIFIED.

Paths are relative to `/home/user/native/acore/modules/mod-playerbots/src` ("M:") or `/home/user/native/acore/src/server/game` ("C:").

## 1. Hook points (VERIFIED signatures)

| Need | Upstream symbol | Where | Note |
|---|---|---|---|
| Add a trigger | `Strategy::InitTriggers(std::vector<TriggerNode*>&)` | `M:Bot/Engine/Strategy/Strategy.h:74` | virtual, default empty |
| Add a multiplier | `Strategy::InitMultipliers(std::vector<Multiplier*>&)` | `Strategy.h:75` | engine loads them at `M:Bot/Engine/Engine.cpp:127` |
| Multiplier contract | `virtual float GetValue(Action*)`, default `1.0f` | `M:Bot/Engine/Multiplier.h:18` | engine multiplies relevance and stops at `<= 0`: `Engine.cpp:186-196` |
| Trigger contract | `virtual bool IsActive()`, `virtual Event Check()` | `M:Bot/Engine/Trigger/Trigger.h:26,29` | |
| Value contract | `Value<T>::Get()`, `CalculatedValue<T>::Calculate()` | `M:Bot/Engine/Value/Value.h:50,72,123` | |
| Existing publisher slot | `CompanionLead::UpdateKillOrder(PlayerbotAI*)` | decl `M:Ai/Base/Strategy/CompanionLeadStrategy.h:39`, def `CompanionLeadStrategy.cpp:1710` | runs only on the elected lead tank (`IsGroupLead`, def `:1059`) and only when `companionLeadKillOrder` (`M:PlayerbotAIConfig.h:543`) is set; already invoked from `CompanionChainReadyTrigger::IsActive` (`CompanionLeadStrategy.cpp:2130`) |
| Stock interrupt trigger | `InterruptSpellTrigger::IsActive` | `M:Ai/Base/Trigger/GenericTriggers.cpp:419` | calls `PlayerbotAI::IsInterruptableSpellCasting(Unit*, std::string spell)` (`M:Bot/PlayerbotAI.cpp:4293`) |
| Role helpers | `PlayerbotAI::IsTank(Player*, bool)`, `IsHeal(Player*, bool)` | `M:Bot/PlayerbotAI.h:425-426` | static |

Per-update order in the engine (VERIFIED): `DoNextAction` (`Engine.cpp:143`) calls `ProcessTriggers` (`:158`, def `:442`), then picks actions and applies every multiplier.

## 2. Observation sources (what the publisher must read)

| Observation field | Candidate upstream source | Status |
|---|---|---|
| enemy cast and remaining time | `Unit::GetCurrentSpell(CurrentSpellTypes)` (`C:Entities/Unit/Unit.h:1581`), `Spell::GetCastTimeRemaining()` (`C:Spells/Spell.h:566`) | VERIFIED existence. `IsCastingHeal` (`CompanionLeadStrategy.cpp:494`) shows the working pattern with `CURRENT_GENERIC_SPELL` and `CURRENT_CHANNELED_SPELL` |
| enemy cast "interruptible" | `SpellInfo::InterruptFlags`, `PreventionType` (`C:Spells/SpellInfo.h:376,414`) | UNVERIFIED. Stock `IsInterruptableSpellCasting` does NOT answer this: it takes the bot's own interrupt spell name and asks whether that spell can interrupt (`PlayerbotAI.cpp:4298-4316`). Creature immunity to interrupt (`IsImmunedToSpellEffect`) is also not covered |
| threat per enemy | `Unit::GetThreatMgr()` (`Unit.h:957`), `ThreatManager::GetThreat(Unit const*, bool)` (`C:Combat/ThreatManager.h:124`), `GetSortedThreatList()` (`:131`) | VERIFIED existence. How to read the top non-tank holder cheaply: UNVERIFIED |
| crowd control state | `IsCrowdControlled(Unit*)` = `IsPolymorphed() \|\| HasBreakableByDamageCrowdControlAura()` (`CompanionLeadStrategy.cpp:270`) | VERIFIED. It gives "breaks on damage" but not the remaining duration, so `ccActiveUntilMs` needs a new read. UNVERIFIED how |
| member hp, mana, alive | `Player` accessors | UNVERIFIED (standard core API, not read here) |
| incoming damage per second | none found | UNVERIFIED: no existing value. The publisher would have to keep a sliding window of damage taken |
| hazards (ground effects) | none found | UNVERIFIED: needs dynamic-object or encounter data, absent in this tree |
| silence, stun, line of sight | not in the observation schema | design gap, see findings G1 |

## 3. Threading and lifetime

- `gStateMutex` and `gLeadMutex` guard the lead maps (`CompanionLeadStrategy.cpp:177,481`). The header is lock free. The design keeps one `Board` per `(groupId, instanceId)`; reading it from a different thread than the writer is a data race. UNVERIFIED: whether every bot of one group updates on the same map thread. The kill-order code writes group icons "on the single elected lead bot's update thread" (`CompanionLeadStrategy.cpp:465-467`), which suggests a single publisher thread but does not prove that readers share it.
- Invalidation triggers (wipe, instance change, roster change, leader change): the lead strategy already counts wipes (`NoteDeath`, header comment near `CompanionLeadStrategy.h:60`). UNVERIFIED which hook to call `Board::Invalidate` from.

## 4. Shadow mode (implemented, pure logic only)

`CompanionPartyBlackboardShadowLogic.h` compares a snapshot with what the stock per-bot logic chose. It cannot change a bot's behaviour: it reads a snapshot and plain `StockChoice` records and returns a `Report`.

Per bot the adapter (not written) would record: primary target, enemy it is about to interrupt, member it is about to heal. The report counts four kinds of disagreement and two double-booking counts (stock logic sending two bots to one interrupt or two healers to one member, the failure the blackboard is meant to remove).

Reading the report: a disagreement is a place to look, not a proof that the snapshot is right. The same counters must be logged together with the observation so that Crucible can replay the situation.

Exit criteria before any live step (all UNVERIFIED, none met):
1. publisher cost per update measured in a native build, with the blackboard on and off;
2. over N recorded boss fights, snapshot-vs-stock disagreements reviewed by hand, and the snapshot judged correct in each reviewed case;
3. zero use of a stale snapshot (`IsUsable` false) acted upon;
4. Crucible A/B on `bb-*` scenarios with the hard-failure gates of docs/crucible.

## 5. What was NOT done

- No file under `/home/user/native` was changed. No ninja run (only VAL-C may).
- No adapter, trigger, multiplier or config key was added. `AiPlayerbot.Companion.Blackboard.Enable` does not exist yet.
- No claim of better play is made. The header is verified against independent oracles on synthetic input only.
