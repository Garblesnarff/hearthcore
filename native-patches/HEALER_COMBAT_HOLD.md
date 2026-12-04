# Healer combat hold (issue #228)

Applies on top of `group-combat-react.patch`. Gated by `AiPlayerbot.GroupCombatReact`.

- A bot only enters the combat engine by attacking, so a healer that never attacks never ran its combat heal triggers.
  While another living group member on the same map fights, the healer now holds the combat engine.
- The first version of the hold (Opportunity #23) was a regression: `follow` exists only in the non-combat engine, so
  a held healer without line of sight to the tank had no heal target and no way to move, and nothing returned her to
  non-combat. The tank waited on the healer tether for about 8 minutes.
- This version closes on the tank (more than 30 yd or no line of sight), hands back to non-combat when the fight ends,
  and logs `[Companion] <bot> healer hold: ...` every 5 s.

Verification status: recorded in the issue after the next live run.
