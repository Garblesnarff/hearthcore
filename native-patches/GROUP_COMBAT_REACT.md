# AiPlayerbot.GroupCombatReact (issue #228)

Opt-in (default 0). Patch applies to mod-playerbots build/merged-fixes-20261201 (13634514) in the live module tree.

Problem: with DynamicReactDelay=1, a bot not itself in combat ticks every 1.5-4.5 s (3-30 s while resting).
A healer whose tank is fighting stays on that slow tick until it is attacked, so it does not heal or reposition.

Change: GetReactDelay() uses the combat rate (base*5) while another group member is in combat.

Evidence: run 19 (2026-12-04 08:40) healer engaged and healed the tank; run 18 (before the change) the healer stood still for 15 s.
Not yet: repeatability. The post-boss room still lost the tank in run 19.
