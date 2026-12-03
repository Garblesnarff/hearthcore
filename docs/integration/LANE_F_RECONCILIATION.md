# Lane F reconciliation: Persona and Lantern PRs vs master `5848056`

Date: 2026-12-03. Method: `git diff 734dfcc..origin/master` on the paths each PR touches, plus a clean merge of each
PR branch onto `5848056` and a full test run. Evidence level for everything below: **source inspection, mocked game API
(Lua 5.1 + API mock) and host-side Python/g++ tests. No real WoW client, no native worldserver run.**

## What master changed that matters here

| Path | Changed since `734dfcc`? | Consequence |
|---|---|---|
| `addons/LoganReads/**`, `tests/test_loganreads_*`, `docs/lantern/**`, `.github/workflows/ci.yml` | No | #173/#174/#176 merge with no conflict. |
| `hearthcore/identity.py` | No | #170/#179 still match the registry they build on. |
| `mod-playerbots-companions/src/Bot/CompanionScheduleLogic.h` | No | The C++ rule-equivalence test in #179 still compares against the same header, and it runs (not skipped). |
| `CompanionBotMgr.cpp` | Yes (#194 telemetry export, #190 logout clock reset) | Reviewed: the schedule read still uses `companion_schedule` by character name and `CompanionScheduleLogic.h`. #190 only adds `OnCompanionLogout` clock resets. #179's finding (registry `session_active` never logs anyone in) still holds. |
| `hearthcore/bridge.py` | Yes | No persona or schedule code touched. |

## Classification

| PR | Content | Class | Notes |
|---|---|---|---|
| #170 | `persona_ambition.py` + tests | **Unique and valuable** | No equivalent on master. Core never auto-switched (test). |
| #179 | `persona_lifecycle.py`, `docs/persona/LIFECYCLE.md` + tests | **Unique and valuable** | Master did not add a persona-aware login rule. Python shift rule equals the C++ header on the full matrix (test runs). |
| #173 | Keyboard progression, hunter pet coaching, parent guide | **Unique and valuable** | Superseded in behaviour (not file) by #176 for the auto-intro default, bar handling and restore. |
| #174 | Profession coach follow-up | **Partially superseded** | Stale recipe-colour handling is replaced by #176's fix. Rest is unique. |
| #176 | Review fixes + Lua 5.1 in CI | **Unique and valuable** | Folded into the Lantern salvage PR. |

Nothing is Obsolete or Conflicting. Deferred (not done here): native persona-aware login rule, several schedule windows
per character per day, Mining and herbalism navigation (design doc only), voice, any new educational feature.

## Salvage PRs

1. Persona: `#170 + #179` merged onto master, unchanged code. 36 tests, 0 skipped.
2. Lantern: `#173 + #174 + #176` merged onto master, plus two defects found in a fresh review of the combined diff:
   - Practice window counted Shift, Ctrl, Alt, F-keys and arrows as **misses**. Now ignored.
   - `/lr coach keys lock 3` reported success for a number key that can never be locked. Now says so.
   Both have regression tests that fail on the old code.

## Core 4 and child-data protections kept

- Core personas: never switched, never realized into a schedule, never provisioned (tests in `test_persona_*`).
- Key introduction is manual by default. Q needs parent approval. Binding restore is reversible; action-bar slots the
  player filled are never overwritten. Pet and profession commands the child started are never replaced.
- Diff scan: no credentials, no child names, no transcripts (`ops/sync-monorepo.sh --scan-only` and a grep over the
  changed files).

## Still unverified in a real client

See `docs/lantern/CLIENT_VERIFICATION_CHECKLIST.md` (section H). New item from this review: confirm that the practice
frame's `OnKeyDown` reports modifier keys under names such as `LSHIFT`, and that holding Shift is ignored.
