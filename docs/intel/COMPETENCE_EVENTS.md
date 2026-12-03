# Proposed competence events

Native events required by `experiments/competence/*.json`. **Proposed; none are emitted today.**
Each event: JSON line with `t`, `bot`, `scenario_id`, plus fields below.

| Event | Fields | Emitted when |
|---|---|---|
| tank_threat_acquired | target, margin | tank first reaches top threat on a target |
| taunt_cast | target, spell | a taunt is cast |
| mitigation_cooldown_used | spell | a defensive cooldown is used |
| aggro_on_healer | mob | a hostile unit targets the healer |
| tank_idle_in_combat | ms | tank takes no action for N ms with a target alive |
| heal_cast, heal_cast_on_tank | target, spell, overheal_pct | a heal lands |
| overheal_cast | target, overheal_pct | heal with >50% overheal |
| healer_idle_with_injured_ally | ally, hp_pct | healer idle while an ally <60% HP |
| hot_applied, dot_applied, dispel_cast | target, spell | effect applied |
| chain_heal_multi_target | targets | chain heal hits >=2 |
| damage_dealt | target, amount | damage tick |
| interrupt_cast | target, spell | interrupt lands on a cast |
| target_switch_to_marked_kill_target | target | focus follows kill order |
| dps_pulled_before_tank_threat | target | dps aggroes before tank threat |
| dps_stalled | ms | dps without an action for N ms |
| threat_drop_ability_used | spell | hunter/rogue/mage threat drop |
| pet_attack | pet | pet attacks |
| subject_died | - | scenario subject dies |

Implementation belongs to the Crucible native-instrumentation lane (#17, #35, #39, #44); this lane only fixes names.
