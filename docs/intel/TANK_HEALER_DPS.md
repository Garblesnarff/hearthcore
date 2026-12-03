# Tank, healer and DPS

## Tank (SRC)
- Threat: ThreatStrategy and ThreatValues use a binary threshold rather than a continuous "threat margin"; the aoe-threat
  path loops attackers x group. Taunt exists per class; Prot paladin's sits at 27.0 among other 27.x actions.
- Overlay: lead tank elected per group; kill order via raid icons; healer tether keeps the tank near the healer.
- Proposal (HYP): add `tank_threat_margin` per target to the blackboard; taunt when a mob attacking a non-tank has
  threat margin <= 0 for >1 tick; use a mitigation cooldown when incoming-damage rate exceeds healer throughput.

## Healer (SRC)
- Target selection (Value/PartyMemberToHeal.cpp) ranks by `GetHealthPct`, with separate branches for pets and charms.
- Proposal (HYP): rank by projected deficit (incoming damage over ~2 s minus health), tank bonus when tanking, and
  prefer HoT/efficient spells when the deficit is small. Needs `deficitByMember` on the blackboard.
- Pull gate: `FindGroupHealer` picks the first heal-role slot; fix by choosing the alive, in-instance healer with the
  highest relevance (tank-assigned) and aggregating mana across all healers.

## DPS (SRC)
- Target choice: DpsTargetValue plus overlay kill order via icons. Autonomous groups get no `avoid aoe` (AiFactory.cpp:291).
- Interrupts: no importance filter. Proposal (HYP): a table of lethal/high-value casts per encounter in
  `EncounterHelpers`-style shared state; trivial casts ignored unless the interrupt is off cooldown for >= N s.
- DPS should hold until tank threat is established; `IsDpsHoldCandidate` in EncounterHelpers already supports this.

Every proposal is gated on Crucible A/B (native). None is implemented in this PR.
