# Integration candidate (base 5848056)

Branch `claude/lucid-planck-kf860k-integration-candidate`. Rebuild: `ops/integration/build-candidate.sh` (`--tips` for new PR heads, `--verify` to prove the content tree).
Checks: `python3 ops/integration/check-integration.py [--build-dir DIR]`.

No merge. No deploy. Evidence level: unit, header-logic, stand-in build. No gameplay evidence.

## Readiness
| PR | Status | Note |
|---|---|---|
| 207 | Ready | provenance/stand-in separation; python tests only |
| 208 | Ready | header-only logic; inert in worldserver build |
| 209 | Ready | python only |
| 210 | Ready | Lua 5.1 tests pass locally and in CI |
| 211 | Needs-fix | Acer recovery tooling: VAL-D review pending (pins.json says 72 overlay files, tree has 78) |
| 212 | Blocked-on-Acer | no native call site; shadow mode needs verified interfaces |
| 213 | Needs-fix | Crucible: VAL-A adversarial findings pending |
| 214 | Blocked-on-Acer | native telemetry hooks need core hook availability check and a fresh cmake configure |
| 215 | Needs-fix | Atlas: VAL-B fixes pushed after this merge (tip 2e5913b); rebuild with --tips |
| 216 | Blocked-on-Acer | pins are inferred; installed-server source unproven |

## Evidence
- python3.13_real_lua5.1: 605 tests OK, 12 skipped (all MySQL-gated)
- python3.11: 605 tests OK, 12 skipped; CI CLI commands rc=0
- mysql8.4: 12 tests OK (bash ops/test-mysql.sh)
- native_logic_g++: 45 modules, 154 tests, 152 pass, 0 fail, 2 skipped (DB-gated); no worldserver started
- native_build: stand-in tree, NOT the installed server: 611/611 steps, 0 errors, 0 warnings, worldserver sha256 8c2709beb151e2b5...
- gameplay: NONE. No isolated or live gameplay evidence exists for any change.

## Known incompatibilities
1. new .cpp (CompanionTelemetry.cpp): Acer needs cmake re-run; C++ mirror direction is Acer->repo, copy by hand
2. Atlas slowlog.parse accepts un-timestamped [SlowTickBot] lines; stall_report.parse (used by Crucible) rejects them
3. ci.yml MySQL job omits test_character_sheet_and_controls.py and test_review_risks.py (pre-existing on master)
4. pins.json verified_overlay_files=72 but overlay has 78 files
5. MIRROR_STATE.json absent: mirror hash drift unverifiable
6. CompanionEquivalence.h, CompanionSchedPolicy.h, CompanionPartyBlackboardLogic.h are included by no server TU
7. core hooks PLAYERHOOK_ON_SPELL_CAST, PLAYERHOOK_ON_PLAYER_ENTER_COMBAT, UNITHOOK_ON_HEAL exist in the inferred core pin only
