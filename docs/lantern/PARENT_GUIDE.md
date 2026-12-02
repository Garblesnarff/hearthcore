# LoganReads coach: parent configuration guide

Everything here is optional, local to the computer, and reversible. The addon never presses a key, casts a spell,
attacks, moves or loots for your child. It shows prompts and (where a recording exists) speaks them.
No data leaves the computer. Only counts and ability names are saved, in the character's own saved-variables file.

## Quick start (hunter, one time)

Type these in the game chat box, out of combat:

```
/lr on
/lr coach on
/lr coach keys on
/lr coach layout compact
```

What happens: keys 1 to 6 are set to the hunter's learned abilities. The old scattered letter keys go back to what they were
before. More keys appear **one at a time** as your child gets used to the earlier ones.

## Settings you control

| Want | Type |
|---|---|
| See what is set | `/lr coach layout status` and `/lr coach keys status` |
| Stop new keys appearing by themselves | `/lr coach keys auto off` (add one by hand: `/lr coach keys unlock R`) |
| Take a key away again | `/lr coach keys lock R` |
| Let the Q key be used (it replaces "strafe left") | `/lr coach keys approve Q` — undo with `/lr coach keys revoke Q` |
| Short key-finding game (about 20 seconds, never in combat) | `/lr coach keys practice` (Esc stops it) |
| Go back to the old keys | `/lr coach layout restore` |
| Remove all coach key changes | `/lr coach keys off` (every key returns to its original action) |
| Less on screen / quiet | `/lr coach level 3` (icon only, no voice) |

Profession helpers are **off** until you turn them on:

```
/lr coach skin on            corpse helper: Loot the beast!, You can skin this beast!
/lr coach skin train on      one short reminder per skill tier: visit a trainer
/lr coach skin craft on      one idea at a time for something your child can make now (Leatherworking)
/lr coach skin dismiss       hide the current prompt for a long time
/lr coach skin status        what the coach can see
```

Crafting ideas need your child to open the Leatherworking window once so the recipe list can be read.
Only recipes that can still raise skill are suggested. Skill-up messages are counted in English only.

## What your child will notice

- A big key letter and ability name for the next good action. The letter is always correct, even when a recorded voice line
  would name a different key: the addon then plays the shorter name-only line instead.
- Pet helpers for hunters (compact layout): call the pet, feed it when it is unhappy, send it at a safe enemy, call it back
  when it is hurt. These are on-screen only; no voice recordings exist for them yet.
- A star and chime when they do what the prompt asked. Stars are not a streak and nothing is lost for not earning them.

## Privacy and limits

- Nothing is sent anywhere. There is no recording of the keyboard: the practice window only looks at keys while it is open.
- Practice and prompts stop in combat. Changing keys while a fight is going waits until the fight ends.
- Keyboard familiarity and ability skill are saved separately. `/lr coach reset` clears ability stars and levels.
  To clear the keyboard record, delete the `kbd` entry by removing the character's `LoganReads.lua` saved-variables file
  while the game is closed (this also resets all other LoganReads settings).

## Known limits

- Audio: no new recordings were made. Some old "Press <key>" lines would be wrong under the compact layout, so the addon
  does not play them there (see `MISSING_AUDIO_MANIFEST.json`).
- Everything above was tested with a **simulated** game, not the real client. The first real session should follow
  `CLIENT_VERIFICATION_CHECKLIST.md`.
