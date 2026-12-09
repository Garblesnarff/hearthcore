# Hunter pet education: audit and API evidence

Evidence labels: **FrameXML** = read in the Blizzard 3.3.5 UI source (`Gethe/wow-ui-source`, branch `3.3.5`, files
fetched 2026-12-02). **Mock** = only exercised by the repository's mocked tests. **Unverified** = needs the real client.

| Need | Before | Now | API / evidence |
|---|---|---|---|
| Mend Pet | Rule existed (pet <65% HP) | Unchanged | `UnitHealth("pet")`, buff check. Mock. |
| Revive Pet | Rule existed (dead pet) | Shown with the V key in the compact layout | V macro `/cast [nopet] Call Pet; [target=pet,dead] Revive Pet`. Macro conditionals **Unverified** in client. |
| Call Pet | Nothing | Prompt when no pet exists, not in combat, not mounted | Spell "Call Pet". `IsMounted`. Mock. |
| Feed Pet / happiness | Nothing | Prompt when happiness = 1 (unhappy) and no "Feed Pet Effect" buff | `GetPetHappiness()` returns 1/2/3 and `HasPetUI()` returns hasPetUI, isHunterPet: **FrameXML** (`PetFrame.lua` `PetFrame_SetHappiness`). Buff name "Feed Pet Effect": **Unverified**. The child still picks the food. |
| Pet Attack | Nothing | Prompt in combat: hostile creature target, pet alive and healthy (>= 35%), pet not already on it, **safe target** | `PetAttack(target)` is called by the `/petattack` secure command: **FrameXML** (`ChatFrame.lua` `SecureCmdList["PET_ATTACK"]`). Event `PET_ATTACK_START`: **FrameXML** (`PetFrame.lua`). |
| Pet Follow | Nothing | Prompt when a pet is still fighting after combat ends, or is below 35% in combat (and Mend Pet is not ready) | `PetFollow()` via `/petfollow`: **FrameXML** (`ChatFrame.lua`). |
| Pet bar clicks | n/a | Counted as manual commands | Pet bar buttons call `CastPetAction(id)`: **FrameXML** (`PetActionBarFrame.lua`). `IsPetAttackAction(id)` and token names `PET_ACTION_ATTACK` / `PET_ACTION_FOLLOW` (`GetPetActionInfo` 4th return `isToken`): **FrameXML** (`PetActionBarFrame.lua`, `GlobalStrings.lua`). Real click path **Unverified**. |
| Pet appears | n/a | `UNIT_PET` event refreshes which pet commands exist | `UNIT_PET`: **FrameXML** (`PetFrame.lua`). |

## Safe pet engagement

A pet prompt is never shown when any information is missing, when the target is a player, a skull-level or
higher-than-pet+3 creature, an elite / rare elite / world boss, or tapped by another player
(`UnitIsPlayer`, `UnitLevel`, `UnitClassification`, `UnitIsTapped`, `UnitIsTappedByPlayer`). Mock-tested only.

## Credit for manually initiated commands

A pet command earns a star only when **both** happen after the prompt appeared, within 2 seconds of each other:
(1) a command by the child (key press running `/petattack`, `/petfollow`, or a pet-bar click), seen through post-hooks on
`PetAttack`, `PetFollow` and `CastPetAction`; and (2) for Attack, the `PET_ATTACK_START` event.
`PET_ATTACK_START` alone is never credited, because an aggressive pet starts fights by itself. Call Pet and Feed Pet are credited
by `UNIT_SPELLCAST_SUCCEEDED` of that spell, like every other ability.

## Not done / not possible from the cloud

- Passive / Defensive / Aggressive stance teaching (no verified safe trigger yet).
- Detecting which food the pet likes (`GetPetFoodTypes` was not verified, and bag scanning by diet needs item tooltips).
- No recorded voice clips exist for any pet prompt: prompts are visual only (see the missing-audio manifest).
