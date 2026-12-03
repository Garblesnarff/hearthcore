# Persona lifecycle: an artificial player and its characters

Base: `734dfcc` + PR #170 (`persona_ambition.py`) + this branch. **Synthetic tests only. No live account, no alt, no session was touched.** Core characters are never switched automatically.

## 1. Finding: the registry flag is not a login

`PersonaRegistry.set_active_session` flips `persona_characters.session_active` in SQLite (`hearthcore/identity.py:1191`). The native server never reads it. Native login and logout come only from `companion_schedule`, keyed by character name (`CompanionBotMgr.cpp` `LoginMissingCompanions` ~L1019, `IsScheduledOnline` ~L985, `CompanionScheduleLogic.h`). It logs a bot in when its shift is on and out when the shift ends, and it never logs out a bot in combat, inside an instance, with an owner or in an authorised coop group.

So:
- "one active character per persona" is enforced in SQLite, not by the server;
- two alts of one persona with overlapping shifts WILL both log in;
- a registry switch changes a record; only a schedule change changes who is online.

`persona_lifecycle.py` keeps three things apart: the registry flag (record), the schedule (what native WILL do), and the observed native online set (what IS happening). `reconcile_sessions` reports `db_ahead_of_native`, `native_ahead_of_db`, `dual_native_online`, `schedule_overlap` or `consistent`.

## 2. What is implemented (pure logic, `hearthcore/persona_lifecycle.py`)

| Need | Function | Rule |
|---|---|---|
| Realize "one active" natively | `plan_persona_day` | One window per character (the schema holds one). A `GAP_HOURS`=1 hour gap between different characters so the first can log out before the next logs in. Windows under 2 hours, non-contiguous windows and overlapping blocks are refused, not faked. Unused characters are switched off (`days_mask=0`). |
| Prove it | `verify_updates`, `overlap_violations` | Finds every weekday-hour with two characters of one persona scheduled together, before and after a plan. |
| Shift rule fidelity | `is_on_shift` | Python mirror of `CompanionSchedule::IsOnShift`, tested against the compiled C++ header on 100,000+ combinations. |
| Core protection | `plan_persona_day` | Refuses a `core_protected` persona, and refuses any character whose schedule row is in a `core-*` shift group, even for an unprotected persona. |
| Shared vs character knowledge | `record_experience` | Player-level kinds (`preference, social, route, dungeon_lore, economy, guild`) are shared by all characters. Character kinds (`inventory, quest_state, spell_rank, location, gear, cooldown`) stay with one. Unknown kinds are refused. |
| Main preference | `choose_main`, `select_with_main` | The declared main, else the highest level. The main wins a near-tie (bonus 5). The online character's +15 or a clearly better fit still wins. |
| Independent reasons for an alt | `alt_reasons` | Only from evidence: a role shortage with wipe/readiness evidence ids and no existing character able to fill it, or open guild orders that need a skill no character has. Output feeds `propose_alt` from #170, which stays a proposal needing owner approval. |

The module contains no SQL, no subprocess and no network. It returns `ScheduleUpdate` rows for an operator to review. Applying them is the existing, audited `character_ctl.update_character_schedule` path (not called here).

## 3. The intended transition, step by step

1. A player-level ambition arrives. `select_with_main` picks an EXISTING character.
2. `plan_persona_day` turns the day into non-overlapping windows.
3. `verify_updates` must return `[]`.
4. The operator applies the schedule rows. The native pass logs the old character out when its shift ends and nothing blocks it (no combat, instance, owner, coop group), then logs the new one in after the gap.
5. Only after `reconcile_sessions` shows the native session did the registry flag change (`apply_transition` in #170). The flag follows reality; it does not lead it.

Known limits: the native logout can be delayed by combat or a group, so a character may still be online when the gap hour ends. `reconcile_sessions` reports that as `dual_native_online`. One window per character per day means "tank at 6pm, healer at 8pm, tank again at 10pm" is refused; supporting it needs a schedule schema change (several windows per name) or a native persona-aware login rule. Both are out of scope here.

## 4. Experiments restricted to non-Core personas

Only a persona with `core_protected=False` and no `core-*` schedule rows can be planned. The Core 4 groups (`core-wonky`, `core-logan`, `core-kaleb`) are never touched. Three tests prove the refusals.

## 5. Future applicability (design notes, not built)

- **Profession specialists.** `alt_reasons` already emits `profession_gap` from open-order evidence. A specialist alt would be a persona character whose ambition is a profession tier (`skill_tier` intentions) and whose window falls in the guild's crafting hours (Craft Night).
- **Dungeon roles.** `role_gap` ties to Crucible/readiness evidence (healer-readiness, wipes). The same persona can field its tank alt when a group lacks one, subject to the gap rule and the "not in a Core group" rule.
- **Level-bracket PvP (Red Banner).** A twink needs a character held at a level cap. That conflicts with the current progression-gated leveling, so it needs an owner-approved exception before any design work. Not started.

## 6. Owner decisions

1. Alt cap per persona (currently 4, from #170).
2. Whether a native persona-aware login rule (one active per persona, enforced in C++) is wanted instead of schedule windows.
3. Whether several windows per character name are worth a schema change.
