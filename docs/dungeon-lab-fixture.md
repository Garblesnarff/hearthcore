# Dungeon-lab fixture `F284-lab18`

How to rebuild the five-bot test party for a Deadmines series so that every run starts with the same characters.
Approved by Rob on 2026-12-10 ("Reset + lock", #284). Applies to the five `dungeon-lab` characters only:

| guid | name | class | role | spec (`Companion.Spec.<name>`) |
|---|---|---|---|---|
| 1670 | Proofwarden | druid | tank | 1, feral |
| 1671 | Proofmend | shaman | healer | 2, restoration |
| 1672 | Proofshot | hunter | damage | 0, beast mastery |
| 1673 | Proofhex | warlock | damage | 1, demonology |
| 1674 | Proofblade | rogue | damage | 0, assassination |

Never use this on family characters or named companions. Use server GM console commands; the only SQL write is the
`days_mask` toggle on the module table `companion_schedule`, because no GM command sets a schedule.

## Fixture

- **Level 18.** The server enforces the Deadmines finder band from the installed `LFGDungeons.dbc`, row 6:
  MinLevel 15, MaxLevel 25, target 19 (range 17-20). `CompanionBrain.cpp` passes the DBC bounds to the bridge, and
  `CompanionLfgBridgeLogic.h` prefers them over the table row, which is only a fallback (corrected from 15-28 to 15-25 on 2026-12-23, #367). A level above 25 is
  refused with `level_out_of_lfg_band`.
- **XP 0 and no XP gain.** Each bot has an assigned owner name that has no character (`Labnoowner`). The companion XP
  cap (#31) then resolves `unresolved_assignment` and fails closed: XP is zeroed, and quests still complete.
  - The game's own `PLAYER_FLAGS_NO_XP_GAIN` cannot hold: `RandomPlayerbotMgr::OnBotLoginInternal` clears it on every
    bot login while `AiPlayerbot.RandomBotFixedLevel = 0`.
- **Talents: 9 points in the configured tree.** A bot re-picks its spec on the level-up packet
  (`AutoMaintenanceOnLevelupAction::AutoPickTalents`). That is why the procedure goes to 17 while offline and to 18
  while online. Setting the level only while offline leaves the bot with no talents.
- **Gear:** no equipped item may require more than level 18.
- **Known spell deviations.** These are the same in every run, and the console cannot fix them, because `.learn` and
  `.unlearn` need an in-game target:
  - missing Dual Wield 674 (Proofblade) and Travel Form 783 (Proofwarden);
  - known above level 18: Healing Stream Totem R1 5394 (Proofmend), Summon Succubus 712 (Proofhex) and Poisons 2842
    (Proofblade).
- **No duties between runs.** The bots stay logged out (`days_mask=0`) and are logged in only for a run.
  - Duty weights cannot switch duties off: `CompanionBrain::Weight` clamps every override to 0.5x-1.5x of the default.
  - Between login and the group forming, the bots still run their normal duties. Holding them still needs the opt-in
    lab-hold change, which is not part of this fixture.

## Procedure

Before you start: LOGAN must be offline (standing rule), and the worldserver must be running. Console commands go to
the worldserver console (on the Acer: `companion-tests/task-20261209/console.sh '<command>'`).

1. **XP lock.** In `env/dist/etc/modules/playerbots.conf`, these five lines must be active (not commented out):
   ```
   AiPlayerbot.Companion.Owner.Proofwarden = "Labnoowner"
   AiPlayerbot.Companion.Owner.Proofmend = "Labnoowner"
   AiPlayerbot.Companion.Owner.Proofshot = "Labnoowner"
   AiPlayerbot.Companion.Owner.Proofhex = "Labnoowner"
   AiPlayerbot.Companion.Owner.Proofblade = "Labnoowner"
   ```
   Back up the file first, then run `.reload config`. Check that `Playerbots.log` shows
   `Companion XP cap: owner 'Labnoowner' state=unresolved_assignment ... (XP cap failing closed)`.
2. **Log the five out.** Run the SQL below, then `.companion schedule reload`. Wait until all five are offline.
   ```
   UPDATE acore_characters.companion_schedule SET days_mask=0 WHERE shift_group='dungeon-lab';
   ```
3. **Offline commands**, for each name:
   - `.character level <name> 17`
   - `.revive <name>`
   - `.tele name <name> Stormwind`
4. **Log the five in.** Set `days_mask=127` with the same UPDATE, then run `.companion schedule reload`. Wait until all
   five are online.
5. **Online commands:** for each name, `.character level <name> 18`. Then run `.saveall`.
6. **Check the fixture** (read-only SQL):
   - `characters.level = 18` and `xp = 0` for guids 1670-1674.
   - Each bot has `character_talent` rows, and their ranks add up to 9 in a single talent tab.
   - No equipped item (`bag=0`, `slot<19`) has `item_template.RequiredLevel > 18`.
7. **During a series**, the `[CompanionCoop] roster opp #N` line at group bind must show `l18` for all five, and the
   driver checks after each run that every bot is still level 18. Between runs, set `days_mask=0` again.
8. **After the series:** set `days_mask=0`, then `.companion schedule reload`.

## Undo

- XP lock: comment the five `Companion.Owner.Proof*` lines out again, then run `.reload config`.
- Schedule: restore the saved rows (`lab-schedule-before.tsv`: `0 24 127 always_online=1`), then run
  `.companion schedule reload`.

## History

- 2026-12-05: the lab was created by `.pdump` clones (#228). The `Labnoowner` lock was active, and its XP blocks were
  logged on 12-05 and 12-06.
- About 2026-12-06 20:18: the lock lines were commented out (the reason was not recorded). After that the bots levelled
  through their normal duties (Proofshot reached 27).
- 2026-12-09: 54 quests above level 18 were removed from the bots' quest logs by SQL, with Rob's approval, before the
  GM-command rule. The backup is `lab-queststatus-above18-backup.sql` on the Acer.
- 2026-12-10: `F284-lab18` was applied. Run 1 of the #284 baseline (opp #66) bound with all five at `l18`.
