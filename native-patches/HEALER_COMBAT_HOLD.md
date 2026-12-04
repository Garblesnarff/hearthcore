# Healer combat hold (issue #228)

Applies on top of `group-combat-react.patch`. Gated by `AiPlayerbot.GroupCombatReact`.

- A bot only enters the combat engine by attacking, so a healer that never attacks never ran its combat heal triggers.
  While another living group member on the same map fights, the healer now holds the combat engine.
- The first version of the hold (Opportunity #23) was a regression: `follow` exists only in the non-combat engine, so
  a held healer without line of sight to the tank had no heal target and no way to move, and nothing returned her to
  non-combat. The tank waited on the healer tether for about 8 minutes.
- This version closes on the tank (more than 30 yd or no line of sight), hands back to non-combat when the fight ends,
  and logs `[Companion] <bot> healer hold: ...` every 5 s.

## Second defect: heals never ran (trace, Opportunity #32)

A held healer has no enemy target, so `invalid target` fired every tick and `drop target` (relevance 99) succeeded
every tick. The engine stops at the first success, so heals (relevance 11-25) never executed. `DropTargetAction` now
reports failure when a held healer has nothing to drop.

Verification (Opportunity #33): heals land (11 large in-combat heals on the tank in the first 6 minutes, mana spent).
Not yet shown: a full Deadmines clear or repeatability. Mana exhaustion in long fights is the next limit.
