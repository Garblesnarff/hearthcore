# Lantern keyboard progression (compact layout)

Status: implemented and tested against a **mocked** WoW 3.3.5a API. Not yet verified in the real client
(see [CLIENT_VERIFICATION_CHECKLIST.md](CLIENT_VERIFICATION_CHECKLIST.md)).
Code: `addons/LoganReads/LoganReads_Keys.lua` (pure logic) and `LoganReads_Coach.lua` (applies it).

## What was missing before

The merged hunter profile (PR #157, #160) still used scattered letters: C, R, T, V, H (Wing Clip on H) next to 1-6.
The owner asked for compact, progressive keyboard learning. Nothing in the code did that, so this change adds it.

## Layouts

| Layout | Who | Notes |
|---|---|---|
| `legacy` | Everyone by default. Warrior always. | Exactly today's keys. Nothing changes until a parent migrates. |
| `compact` | Hunter and Rogue, by explicit parent command | Number row first, then single keys one at a time. |

Compact hunter layout (`K.COMPACT.HUNTER`):

| Stage | Key | Ability | Introduced |
|---|---|---|---|
| 1 | 1 2 3 4 | Arcane Shot, Raptor Strike, Auto Shot, Serpent Sting | At migration (the four that matter most) |
| 1 | 5 6 | Hunter's Mark, Concussive Shot | At migration |
| 2 | R F Z X C | Multi-Shot, Kill Shot, Mend Pet, Wing Clip, Steady Shot | One at a time (see below) |
| 2 | Q | Bestial Wrath | Only after a parent approves (replaces strafe-left) |
| 3 | T G V | Pet Attack, Pet Follow, Call Pet / Revive Pet | After three stage-2 keys |

Abilities are bound only after the character has learned them. Wing Clip is no longer on H.
Aspects stay clicked (bar slots 69-72). Bars mirror keys: number key N is main bar button N; letters use
bottom-left bar slots 61-67; Feed Pet sits on main bar button 12.

Compact rogue layout (`K.COMPACT.ROGUE`). Keys 1-6, R and C match the legacy rogue keys, so their recorded
"Press <key>!" clips stay true; Evasion (V to F) and Gouge (T to Z) play the name-only clip in compact:

| Stage | Key | Ability | Introduced |
|---|---|---|---|
| 1 | 1 2 3 4 | Sinister Strike, Eviscerate, Slice and Dice, Rupture | At migration (once learned) |
| 1 | 5 6 | Riposte, Adrenaline Rush | At migration (once learned: talents, Lv 20 / Lv 40) |
| 2 | R F Z X C | Kick, Evasion, Gouge, Blade Flurry, Cheap Shot | One at a time (unlearned ones are skipped) |
| 3 | V | Sprint | After three stage-2 keys |

Legacy rogue layout: 1 Sinister Strike, 2 Eviscerate, 3 Slice and Dice, 4 Rupture, 5 Riposte, 6 Adrenaline Rush,
C Cheap Shot (`/cast [nostealth] Stealth; Cheap Shot`: first press sneaks, second press opens), R Kick, T Gouge,
V Evasion, H Sprint. Blade Flurry (slot 70) and Killing Spree (slot 71) are clicked. One ability per key: a shared
key would cast whichever came last in the table, not what the coach shows. Rogue main-bar slots are only filled while
unstealthed (Stealth pages Bar 1).

## Rules the code enforces (each has a test)

1. **One new key at a time, additive only, approved by a parent by default.** The addon only *proposes* a key (one chat
   line, once). A parent unlocks it. `keys auto on` is an explicit opt-in; v1 saved data is reset to manual once. The next key (order R F Z X C T G V) is offered only when the previous
   new key has a familiarity score of 8 (presses + practice hits), and the first needs two familiar number keys.
2. **No automatic rearrangement.** When an ability is bound to a key it is remembered (`assigned`). A later addon update
   cannot move it. Only an explicit `layout` command changes layouts.
3. **Q needs approval.** `/lr coach keys unlock Q` is refused. `/lr coach keys approve Q` is the explicit step. The old
   Q binding (strafe-left) is saved and comes back on `revoke Q`, `keys off`, or `layout restore`.
4. **Movement and essentials never used:** W A S D E, B, M, Space, Escape, Enter, Tab. No Shift/Ctrl/Alt anywhere.
5. **Reversible migration.** `layout compact` takes a backup. `layout restore` returns to the previous layout.
   The coach's original-binding backup (`savedBindings`) is shared with `keys off`, which restores every key
   the coach ever touched to the exact binding it had before. A key the player rebound since is **not** touched
   (the player's choice wins). A refused `SetBinding` is not recorded as bound. The first backup is kept if a parent
   switches layouts twice. A backup with the wrong shape is refused and nothing is changed. No binding call runs in
   combat (it is queued until combat ends).
6a. **Action bars are never overwritten.** The addon only places an ability on an *empty* slot (`HasAction`). A slot with
   anything on it is left alone and listed by `/lr coach bars`; the key binding still works.
6. **Voice tells the truth.** Recorded "Level 1" clips say a fixed key (for example "Press H! Wing Clip!").
   The addon plays one only if that is the real, currently usable key. Otherwise it plays the ability-only clip
   and the big on-screen letter shows the real key. Clips that would be wrong are listed in
   [MISSING_AUDIO_MANIFEST.json](MISSING_AUDIO_MANIFEST.json). No audio was generated.
7. **Two separate records.** Keyboard familiarity (`coach.kbd.familiarity`: shown, pressed, practiced, missed)
   is separate from ability mastery (`coach.levels`).
8. **No guessing the physical key.** A successful spellcast never counts as a key press. A press is counted only
   when the secure key button's `PreClick` runs (the binding itself fired), or when the practice window sees the key.
   A key press that arrives by action bar click or mouse is not counted as a keyboard press.

## Commands (parent)

```
/lr coach layout status|compact|legacy|restore
/lr coach keys on|off|status|practice
/lr coach keys unlock <key>|lock <key>
/lr coach keys approve Q|revoke Q
/lr coach keys auto on|off        (default off: the addon proposes, a parent unlocks)
```

All binding changes happen out of combat only (queued until combat ends).

## Keyboard practice

`/lr coach keys practice` opens a small window outside combat. It shows one key at a time (6 rounds, drawn from the keys
already bound; deterministic from a seed). The window captures the keyboard only while it is open. It closes by
itself after 45 seconds, on Esc, and at once when combat starts. Practice hits add to *familiarity* only.

## Migration walk-through

1. Parent types `/lr coach keys on` (if not already on), then `/lr coach layout compact`.
2. Old scattered keys are returned to their original bindings. Keys 1-6 are bound to learned abilities.
3. As the child uses the number keys, the coach proposes one new key at a time in chat. The parent unlocks it with
   `keys unlock <key>`. (`keys auto on` lets the addon add them without asking.)
4. To go back: `/lr coach layout restore` (or `layout legacy`). To remove everything: `/lr coach keys off`.
