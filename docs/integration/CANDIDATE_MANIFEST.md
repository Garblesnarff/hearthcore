# Integration candidate (base 5848056)

Branch `claude/lucid-planck-kf860k-integration-candidate`. Rebuild: `ops/integration/build-candidate.sh --tips`; prove: `--verify`. Checks: `python3 ops/integration/check-integration.py`.

No merge. No deploy. Evidence: unit, header-logic, stand-in syntax. No gameplay evidence. #217 (lab) is not part of the candidate.

## Merge order (final tips)
1. #207 7a1c2c89a
2. #208 c3b252685
3. #209 1d8a13609
4. #210 b76bb11b9
5. #211 350338a8c
6. #212 90b008fb0
7. #213 381ec19bc
8. #214 49df88c2d
9. #215 a4563f97a
10. #216 2376f9ded

## Integration fixes
- ops/integration/fixes/0001-atlas-slowlog-require-timestamp.patch: Atlas parse_slowlog accepted un-timestamped Slow lines that stall_report.parse drops; new require_timestamp=True mode (used by Atlas steps) plus tests/test_integration_parser_parity.py

## Readiness
| PR | Status | Reason |
|---|---|---|
| 207 | Ready | python/provenance only; tests pass |
| 208 | Ready | header-only logic, not included by any server TU; g++ tests pass |
| 209 | Ready | python only; tests pass |
| 210 | Ready | Lua 5.1 tests pass locally and in CI |
| 211 | Needs-fix | Acer recovery tooling: pins.json says 72 overlay files, tree has 79; MIRROR_STATE.json absent; completeness vs installed server unproven |
| 212 | Blocked-on-Acer | diff vs #208 is 24 intended blackboard files; shadow header not included by any TU; native call site needs verified interfaces |
| 213 | Blocked-on-Acer | VAL-A fixes in; needs real Deadmines run on a staging realm; new .cpp needs cmake re-run on Acer |
| 214 | Blocked-on-Acer | native telemetry hooks compile on the stand-in tree only; core hook availability on the real core unverified |
| 215 | Ready | VAL-B fixes in; Atlas strict timestamp mode added by integration-fix 0001; exploratory evidence only until native baseline exists |
| 216 | Blocked-on-Acer | pins inferred; installed-server source unproven; stand-in build only |

## Evidence
- python3.13_real_lua5.1: 755 tests OK, 12 skipped (MySQL-gated) before fix 0001; atlas suite 41 OK + parity 2 OK after
- python3.11: 755 tests OK, 12 skipped (before fix 0001)
- mysql8.4: 12 tests OK
- native_logic_g++: 182 tests, 180 passed, 0 failures, 2 skipped (DB-gated); no worldserver started
- native_syntax: stand-in tree, NOT the installed server: -fsyntax-only rc=0 for all 7 changed overlay .cpp and 3 new headers; full ninja -j2 build not run (about 40 min under shared load)
- native_full_build: last full build was the earlier candidate (611/611, 0 errors); not repeated for these tips
- gameplay: NONE

## Known incompatibilities
1. new .cpp CompanionTelemetry.cpp: Acer needs cmake re-run; mirror direction is Acer->repo, copy by hand
2. CI MySQL job omits test_character_sheet_and_controls.py and test_review_risks.py (pre-existing on master)
3. pins.json verified_overlay_files=72 but overlay has 79 files
4. MIRROR_STATE.json absent; mirror completeness vs installed server unproven
5. CompanionEquivalence.h, CompanionSchedPolicy.h, CompanionPartyBlackboardLogic.h, CompanionPartyBlackboardShadowLogic.h are included by no server TU
6. core hooks PLAYERHOOK_ON_SPELL_CAST, PLAYERHOOK_ON_PLAYER_ENTER_COMBAT, UNITHOOK_ON_HEAL verified only in the inferred core pin
7. Atlas/stall_report parser divergence still present in upstream #215 tips; fixed on candidate by integration-fix 0001 (default mode unchanged)
