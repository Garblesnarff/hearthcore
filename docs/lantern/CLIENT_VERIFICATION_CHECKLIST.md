# Actual-client verification checklist (Mac / WoW 3.3.5a)

Use a **disposable test character** or a hunter you can safely reset. Record each result as PASS, FAIL or SKIP with a note.
Nothing below has been run in a real client yet. Everything marked *mock* in the docs is unproven until these pass.

Setup: install the branch's `addons/LoganReads` folder, `/reload`, then `/lr on`, `/lr coach on`, `/lr coach stage B`.

## A. Install and regression (legacy layout)
- [ ] A1 Addon loads with no Lua error; `/lr coach status` prints.
- [ ] A2 `/lr coach layout status` says `legacy`. Warrior profile and keys unchanged (C R T V H and number keys).
- [ ] A3 Hunter combat prompts still appear (Auto Shot, Serpent Sting, Arcane Shot, Raptor Strike in melee).

## B. Migration and keys
- [ ] B1 `/lr coach keys on` then `/lr coach layout compact`: keys 1-6 do the learned abilities; H no longer casts Wing Clip.
- [ ] B2 Old letter bindings are back (check Key Bindings UI for H, R, C, T, V).
- [ ] B3 `/lr coach layout restore`: old keys return exactly. `/lr coach keys off`: every binding as before (compare to a screenshot taken first).
- [ ] B4 Press 4 in game: the secure button runs (Serpent Sting casts). Check `/lr coach keys status` shows a practice score for 4 after presses.
- [ ] B5 `PreClick` fires once per physical press, not twice (key down + key up). If twice, the 0.25 s debounce is the only guard.
- [ ] B6 `/lr coach keys unlock X`: X casts Wing Clip; `lock X` returns X to Sit/Stand.
- [ ] B7 Q: `keys unlock Q` is refused. `keys approve Q` binds Bestial Wrath and A/D still turn. `keys revoke Q` restores strafe-left.
- [ ] B8 Binding changes requested in combat are delayed until combat ends; no taint / "action blocked" messages.
- [ ] B9 Bars: after `/lr coach bars`, main bar buttons 1-6 hold the keyed spells; slots 61-67 hold R F Z X C Q V spells.
- [ ] B10 Automatic introduction: use keys 1 and 2 about 8 times each; one new key (R) is announced after about 5 s out of combat, not several.

## C. Practice window
- [ ] C1 `/lr coach keys practice` opens only outside combat; shows a key; right key = chime; Esc closes.
- [ ] C2 While open, movement keys do nothing (expected); after it closes, movement works again.
- [ ] C3 Pulling an enemy while open closes it immediately.

## D. Voice truth
- [ ] D1 Compact layout, level 1 (`/lr coach level 1`): Arcane Shot says "Press 1" (true). Wing Clip/Hunter's Mark/Kill Shot play the name-only clip, never "Press H/T/4".
- [ ] D2 Missing clips (pet prompts) show text only, no error.

## E. Hunter pet
- [ ] E1 No pet out of combat: "Call Pet" prompt. `V` macro `/cast [nopet] Call Pet; [target=pet,dead] Revive Pet` calls the pet, and revives a dead pet. (macro conditionals unverified)
- [ ] E2 Unhappy pet: "Feed Pet" prompt appears, and stops when the pet is eating (buff name "Feed Pet Effect": confirm).
- [ ] E3 Safe enemy in combat: "Pet Attack" prompt; T sends the pet; one star. Pet that attacked by itself earns **no** star.
- [ ] E4 Pet-bar Attack button click earns the star too (hook on `CastPetAction`). If not, record FAIL: credit is simply missing, not wrong.
- [ ] E5 Elite, skull, much higher level, or another player's tagged mob: no Pet Attack prompt.
- [ ] E6 Pet hurt below 35% with Mend Pet on cooldown: "Pet Follow" prompt; G calls it back; one star.

## F. Professions (hunter with Skinning + Leatherworking)
- [ ] F1 Existing skinning flow (Phase 1 checklist from PR #159) still works: kill, loot, skin prompt, manual skin, credit once.
- [ ] F2 Interrupt a skinning cast (move): no credit; the corpse is still promptable.
- [ ] F3 `skin train on` at 5 points below a tier cap: one reminder about 25 s, then silence.
- [ ] F4 Open the Leatherworking window, `skin craft on`, have materials: one "Make ..." idea (orange/yellow only); craft it: one star. `skin craft status` counts match the bags.
- [ ] F5 Recipes under a collapsed header are not seen: confirm and note (known limit).
- [ ] F6 Skill-up chat line is counted (English client).
- [ ] F7 Prompts do not show while the quest, merchant, loot or trade-skill window is open.

## H. Maintenance fixes (lantern2) — all MOCKED only until these pass
- [ ] H1 Fresh hunter, `layout compact`, press 1 and 2 about 9 times each: chat shows ONE "ready for a new key: R" line; R is NOT bound; `keys unlock R` binds it.
- [ ] H2 `keys auto on`: next key is added without asking; `keys auto off` stops it.
- [ ] H3 Put an item/macro on main bar button 4, then `layout compact`: the item stays; key 4 still casts Serpent Sting; `/lr coach bars` lists "slot 4" as left alone.
- [ ] H4 Same for bottom-left bar slots 61-67 (legacy layout).
- [ ] H5 In the key-bindings window, rebind H to something else, then `keys off`: your H binding stays. Other keys return.
- [ ] H6 Confirm in the client what `SetBinding` returns on success and on failure (the addon treats only `false` as failure) and that `HasAction` is true for items, macros and spells.
- [ ] H7 `layout compact` / `keys off` while in combat: nothing changes until combat ends, then it applies once.
- [ ] H8 Call the pet back (G or pet bar Follow), then attack a safe enemy: no "Pet Attack" prompt for 10 seconds. Send the pet in, leave combat: no "Pet Follow" for 10 seconds, but a pet below 35% still gets the Follow prompt.
- [ ] H9 Leatherworking: open the window, skill up 10 points, do not reopen it: no "Make ..." idea until you reopen the window.

## R. Combat Rogue (MOCKED only until these pass)
- [ ] R1 Fresh rogue, `keys on`: only 1 (Sinister Strike) and 2 (Eviscerate) are bound; C R T V H and 3-6 bind as each ability is learned. W A S D Q E B M untouched.
- [ ] R2 `GetComboPoints("player", "target")` drives the prompts: 0 points Sinister Strike; 1 point Slice and Dice; 4 points + Slice and Dice + healthy enemy Rupture; otherwise Eviscerate.
- [ ] R3 C out of Stealth casts Stealth; C in Stealth casts Cheap Shot (confirm the `[nostealth]` macro conditional) and does not start auto-attack first. T (Gouge) never starts auto-attack.
- [ ] R4 Enemy caster: "Kick" prompt while the cast bar is interruptible; nothing for a shielded (not interruptible) cast (confirm 9th return of `UnitCastingInfo` / 8th of `UnitChannelInfo`). Kick on cooldown: "Gouge".
- [ ] R5 Two mobs hitting you: Evasion, then Blade Flurry. Below 45% health: Evasion.
- [ ] R6 Riposte prompt appears only right after a parry (`IsUsableSpell`).
- [ ] R7 Level 20+, a poison in the bags, nothing targeted, out of combat, bare main hand: "Poison your weapon!" Prompt stops once `GetWeaponEnchantInfo()` reports a main-hand enchant. Confirm whether "Poisons" appears in the 3.3.5a spellbook (the bag check alone also enables the reminder).
- [ ] R8 A targeted skinnable corpse still gets the skin/loot prompt, not the poison reminder.
- [ ] R9 `/lr coach bars` while in Stealth leaves Bar 1 alone (stealth page); out of Stealth it fills 1-6.
- [ ] R10 `layout compact`: 1-6 as legacy; `keys unlock R/F/Z/X/C` give Kick/Evasion/Gouge/Blade Flurry/Cheap Shot; `layout restore` and `keys off` return every binding.

## L. Live action-bar hotkeys (MOCKED only until these pass)
- [ ] L1 Warrior, `keys on`: drag Rend onto button 5. Big letter, small keyboard and voice change at once (voice says only "Rend!"); R does its old job again.
- [ ] L2 Drag it back to the bottom-left bar: R again, "Press R! Rend!".
- [ ] L3 Key Bindings window: bind a key to a bottom-left button that holds a coached spell. After closing the window that key is shown.
- [ ] L4 Change stance with Rend on a different button of each stance bar (keys off): the letter follows. Also page 2 (confirm page 2 hides the stance bar). With `keys on`, a moved spell shows no key while a bar without it is visible (other stance, Stealth).
- [ ] L5 A macro with one `/cast` shows its key (`GetMacroSpell`). Pick up a spell and hold it: the coach does not drop it or refill the slot.
- [ ] L6 Existing character with `keys on`, first login after the update: icons sitting on keys the coach already uses change nothing. A coached spell on a key the coach does not use is followed at once.

## K. Seven new classes (MOCKED only until these pass)
- [ ] K1 Each class at a low level: first prompts can be cast; self heals work with an enemy targeted.
- [ ] K2 Druid: `Mangle (Cat)()`, `Swipe (Cat)()`, `Faerie Fire (Feral)()` work in macros, `IsUsableSpell`, `IsSpellInRange`. T in Cat Form shifts out and casts Rejuvenation. C in Cat Form does not shift out.
- [ ] K3 Priest: does Shadowform page Bar 1? Either way the shown keys must work.
- [ ] K4 Death Knight: prompts respect runes; Rune Strike only after a dodge or parry. Warlock: no Voidwalker or Felguard prompt without a shard.

## G. Gathering (design only, nothing to test yet)
- [ ] G1 Confirm whether any client API can list nearby gatherable nodes (source inspection says no). Record the answer.

## Report back
Exact addon commit, client build, class/level of the test character, and PASS/FAIL per line. Attach Lua error text (BugSack or the in-game error frame) for any FAIL.

## I. Added in integration review (lane F)
- [ ] In `/lr coach keys practice`, hold Shift, Ctrl or Alt and press F1 or an arrow: the miss count must not change (the code ignores any key that is not a single letter or number; the exact key names the client sends are unverified).
- [ ] `/lr coach keys lock 3` prints "keys 1-6 are always available and cannot be locked" and changes nothing.
