# Playerbots AI audit

Scope: how upstream bots decide, and where Hearthcore's overlay changes that. All items **SRC** unless marked **HYP**.

## 1. Decision model (SRC)

- `Engine` (Bot/Engine/Engine.cpp) runs a per-state strategy set (combat, non-combat, dead, reaction). Strategies
  contribute `TriggerNode`s, each with a list of `NextAction{name, priority}`; the engine picks the highest-priority
  action among fired triggers, subject to `Multiplier`s that scale or zero action relevance. `getDefaultActions`
  provides fallback rotations. Values (`CalculatedValue`) are cached per bot and per tick.
- Spec strategy is chosen by talent tab in `AiFactory`; instance strategy by map id in `ApplyInstanceStrategies`
  (PlayerbotAI.cpp). 42 map ids map to a strategy at `86d1a19c774a` (21 dungeon, 21 raid).
- Cost controls that already exist upstream: `AllowActivity` / minimal mode, `DynamicReactDelay`,
  `AutoScaleActivity`, `PerfMonitor` (Bot/Engine). Atlas must reuse these, not duplicate them.
- `Util/EncounterHelpers.h` already provides: boss-in-progress queries, class-role assignment with announcement,
  shared per-instance creature lists ("one search serves every bot"), main/assist tank lookup, dps-hold and taunt
  classification, stop-attack helpers. It is the natural home for new shared encounter state.

## 2. Hearthcore overlay (SRC)

`CompanionLeadStrategy.cpp` adds lead mode: elected group lead tank, kill order through raid icons, healer tether,
wipe pause, unreachable-target tracking, chain pulls. State lives in global maps under `gStateMutex`.
Owner-led groups anchor on the human owner; coop (bot-only) groups anchor on a healer found by `FindGroupHealer`.

> **Status update (2026-12-03, master `5848056`).** Findings 1 (healer anchor), 9 (#39, #43, #44) are fixed in code by
> #188, #189, #190, #199. Findings 3, 4, 5, 7 are still open at upstream `7bae1b5c`. Finding 8 is partial. Finding 10
> still holds (50 of 93 rows). Details: `docs/integration/LANE_E_RECONCILIATION.md`. Nothing here is gameplay-verified.

## 3. Ranked defects and opportunities

Severity is a judgement from source only; effect sizes are **HYP** until native runs exist.

1. **Pull readiness anchor is weak (partly fixed for coop).** `ReadyToPull` (CompanionLeadStrategy.cpp:226) and the
   chain check (:723-752) use `FindGroupHealer` for coop groups, which fixes the core of #35 for bot-only groups.
   Remaining: (a) owner-led groups still gate on the human owner's mana (:304) even when a bot is the healer;
   (b) `FindGroupHealer` (:188) returns the first group slot with the heal role, with no alive, nearest, mana, or
   "which healer is on the tank" check, and returns null for coop groups with no healer. A group with two healers
   or a dead first healer gates on the wrong unit.
2. **No encounter logic for vanilla and most TBC dungeons.** 50 of 92 Hearthcore-supported dungeon rows have no
   upstream strategy, including The Deadmines and The Stockade (the first Crucible targets). See DUNGEON_RAID_CATALOG.md.
3. **Ground-effect avoidance is gated on a human master.** `AiFactory.cpp:291` adds `avoid aoe` only when
   `AutoAvoidAoe && HasGameClientMaster()`. Bot-only (autonomous) groups never dodge ground effects. **HYP:** an
   autonomous group will lose members to avoidable effects that player-led groups avoid.
4. **Interrupts lack an importance filter.** Interrupt actions fire on any interruptible cast. **HYP:** wasted
   interrupt cooldowns on trivial casts; missed interrupts on lethal ones.
5. **Healing target choice is percent-based and role-blind** (Value/PartyMemberToHeal.cpp:58-193 compare
   `GetHealthPct`). No incoming-damage, deficit, or tank-priority term. **HYP:** overheals low-max-HP members and
   under-prioritises a tank taking steady damage.
6. **Priority-scale inconsistency.** Strategy tables mix integer-scale priorities and raw floats (bear druid
   5.0-5.2 default plus 28/27 triggers; prot paladin 27.0 taunt shares a scale with other 27.x actions).
   Ties are resolved by insertion order. **HYP:** unintended action starvation in edge cases.
7. **Threat control is a binary cutoff.** Threat strategy uses a fixed ~80% cutoff and loops attackers x group for
   aoe-threat decisions (Strategy/ThreatStrategy.cpp, Value/ThreatValues.cpp). **HYP:** O(attackers x group) cost
   per bot per tick in big pulls; to be measured by Atlas, not assumed.
8. **Pull selection ignores pack composition.** `PACK_RADIUS` is used only in the far-pull path
   (CompanionPullLogic.h); chain pulls do not weigh pack size, caster/healer mix, or patrols.
9. **Dungeon contract issues #39/#43/#44 need native verification.** #39 appears partly addressed (map-local
   `GetPlayer(*bot, ...)` in FindGroupHealer); #43 and #44 not re-verified in this lane.
10. **Dungeon strategies exist as hand-written triggers per boss.** 21 dungeon + 21 raid strategies total
    ~ the largest being Temple of Ahn'Qiraj (72 actions), Black Temple (69), Serpentshrine (66). Maintenance cost grows linearly.

Opportunities: extend the existing icon/kill-order mechanism into a party tactical-intent blackboard
(ARCHITECTURE_OPTIONS.md); reuse `EncounterHelpers` instead of new per-strategy state; reuse `PerfMonitor` and
adaptive react delay for Atlas; use `hearthcore.intel.encounter_catalog` to rank which primitives to implement first.

## 4. Not verified here

No code was compiled or run in this lane. Priority tables were parsed statically (`strategy_catalog.py`);
priority expressions that were not literals were evaluated through a constants map (unknowns reported as None).
