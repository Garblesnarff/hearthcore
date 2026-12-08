# Native mapping and first research campaign (issue #228, sections 5 and 6)

**BLUF:** Master already writes useful lifecycle lines (bind, native RDF join, LFG accept, exit, finalize, final boss, wipe, revive) and one `companion_events` table. It does not write a per-pull event, a dungeon-entry event with an instance id, an interrupt event, or any threat, healing or mana sample that is tied to an attempt. The draft telemetry in #213 would close most of that gap, but it is not on master, and #214 refuses to certify a capture without it. The blackboard (#212) cannot run in shadow mode today: its native adapter is not written. Nothing in this document is a measured gameplay result.

## 0. Evidence labels and scope

| Label | Meaning |
|---|---|
| **SRC** | Read or grepped in the named file at the revision stated below. |
| **LOG-UNCONFIRMED** | A `LOG_INFO`/`LOG_WARN` string exists in source. Not confirmed in a live `Playerbots.log`, which was not read. |
| **MEASURED** | A number from a real worldserver run. None is produced here. The only measured figures quoted are from other documents and are labelled where they appear. |
| **PLANNED** | Proposed, not done. |
| **NOT CHECKED** | Not verified. The reason is given inline. |

Revisions used: `origin/master` = `bf34a1c` (#245). Draft heads are the `headRefOid` values from `gh pr view`. The integration candidate is `12b8399`. Live MySQL was **not** queried; table shapes come from `ops/sql/companion_schema.sql` and the `CREATE`/`INSERT` statements in source. Character levels, gear and specs are **NOT CHECKED** for the same reason.

Nothing in this document touches Docker, the game server, databases or the family realm.

## 1. Draft PRs

Mergeability was checked with `git merge-tree --write-tree master <head>` against `bf34a1c`. A clean merge-tree means git found no textual conflict. It does **not** mean the behaviour is compatible. Files that both the PR and master changed since the PR's merge-base are listed where that applies.

**#212 (intel party blackboard, draft).** Base is `claude/lucid-planck-kf860k-int-e-intel` (`c3b2526`), which sits on merge-base `5848056`. Adds a Python reference model (`hearthcore/intel/party_blackboard.py`, `blackboard_scenarios.py`), pure-logic C++ headers (`mod-playerbots-companions/src/Bot/CompanionPartyBlackboardLogic.h`, `...ShadowLogic.h`), oracles, mutants, and eight `experiments/competence/bb-*.json` scenarios. It expects enemy cast and remaining time, interruptibility, threat per enemy, crowd-control state, member hp, mana and alive, and an incoming-damage window. Today: enemy casts exist as core API (`Unit::GetCurrentSpell`) and are used by `IsCastingHeal` (SRC, cited in the PR's own `docs/intel/BLACKBOARD_NATIVE_BOUNDARY.md`); crowd control exists as `IsCrowdControlled` (SRC, same doc). Threat, incoming damage per second, hazards, and interruptibility are **not** present in any log or table on master. Conflicts: no file overlap with master since `5848056`; merge-tree clean. Missing interfaces: see section 4. Not checked: the test suite was not run.

**#213 (Crucible salvage, draft).** Base is `master` at `5848056`. Adds native telemetry (`mod-playerbots-companions/src/Bot/CompanionTelemetry.{h,cpp}`, `CompanionTelemetryLogic.h`), hooks in `CompanionLeadStrategy.cpp` (death, boss kill, pull readiness, nav failure) and `CompanionBotMgr.cpp` (update tick, stuck), a `.companion telemetry` GM command, migration `ops/sql/migrations/004_crucible_telemetry.sql` (tables `companion_telemetry_events` and `companion_telemetry_counters`), and `hearthcore/crucible/*`. It expects the event and counter list in its own `docs/crucible/NATIVE_TELEMETRY.md`. Today: none of these tables or the command exists on master (SRC: `git grep companion_telemetry master` returns nothing). The overlapping lifecycle facts exist only as log lines and `companion_events`. Conflicts: textual overlap with master since base in `CompanionLeadStrategy.cpp` and `CompanionBotMgr.cpp` (master commits `#220`, `#221`, `#223`, `#226`, `#227`, `#240`, `#243`, `#244` touched the same pull, tether and bot-manager code). Merge-tree is clean. **Semantic check, not done in full:** #213's `CompanionTelemetry::OnTankPull` "reuses the last gate result", and the gate result it reuses is the one computed by `ReadyToPull(botAI, true)` at the pull-selection site (master `CompanionLeadStrategy.cpp` ~line 1238). Master also calls `ReadyToPull(botAI, false)` on the chain path (~lines 2152, 2251, 2329). So a `tank_pull` row emitted from a chain-path pull would carry a readiness value computed with a different range argument. NOT CHECKED: which call sites emit `OnTankPull`. Missing interfaces: `dungeon_entered` (poll) supplies the `instance_id` that #214 requires.

**#214 (autonomous Deadmines experiment, draft).** Base is the #213 branch head (`6d82fbf`), so it stacks on #213. Adds `hearthcore/crucible/deadmines.py`, `identity.py`, `logchannel.py`, `capture.py`, `experiments/deadmines/stages.json`, `ops/crucible/run-deadmines.sh`, and `ops/crucible/sample-live-positions.sh` (a read-only JSONL sampler of `live_positions.json`). It expects Playerbots.log lines, Server.log `Update time diff`, `live_positions` samples, and telemetry rows. Today: `logchannel.py` matches these master strings (SRC, all present): `lfg_accepted` (`LfgActions.cpp:311`), `boss_kill` (`CompanionBrain.cpp:2001`), `opp_final` (`CompanionBrain.cpp:2769`), `wipe` (`CompanionLeadStrategy.cpp:1167`), `chain_pull` (`CompanionLeadStrategy.cpp:2426`), `tether_wait` (`CompanionLeadStrategy.cpp:695`), `killorder` (`:2077`), `lead_change` (`:1734`), `lease_*`. It does **not** parse the bind, RDF-join, exit, revive, waypoint, or ready-gate lines, which exist on master (section 2). Its identity contract (`docs/crucible/EXPERIMENT_IDENTITY.md`) needs `instance_id` from telemetry `dungeon_entered` rows, so a capture built only from master's logs is **INVALID by design**. The `chain_pull` pattern is inert in the bot-only dungeon baseline (section 2, row 10). Conflicts: no master overlap in code files since its base; merge-tree clean. `docs/crucible/README.md` and `hearthcore/crucible/__main__.py` also change on #213, so the stack will conflict on those if rebased. NOT CHECKED: `ops/crucible/run-deadmines.sh` was not executed.

**#215 (Atlas performance measurement, draft).** Base is `master` at `5848056`. Adds `hearthcore/atlas/*` parsers (`slowlog.py`, `ticklog.py`, `presence.py`, `pmon.py`, `hostsample.py`, `stats.py`, and others), `ops/atlas/*` run and abort scripts, `CompanionEquivalence.h`, `CompanionSchedPolicy.h`, and a `[SlowDutyEval]` split inside `CompanionDuty.cpp`. Expects `[SlowTickBot]`, `[SlowDuty]`, `[SlowDutyEval]` and core `Update time diff`. Today: `[SlowTickBot]` (`CompanionBotMgr.cpp:2552`) and `[SlowDuty]` (`CompanionDuty.cpp:1664`) exist on master (SRC); `[SlowDutyEval]` does not (SRC: only on the PR). Both tags fire only at ≥200 ms, so they describe the slow tail, not the average. The core `Update time diff` line is in the upstream core, not in this repo: NOT CHECKED on the installed core. Conflicts: no master overlap; merge-tree clean. This is a CPU measurement tool, not a gameplay signal, and it has no attempt key.

**#216 (native source integrity recovery, draft).** Base is `master` at `5848056`, but master has moved on. Master now contains #229 (`c83f081`, which recovered eight genuine source files including `FollowActions.cpp`, `CompanionClassStrategy.h`, `CompanionCraftStrategy.h`, `CompanionGatherStrategy.h`, `CompanionQuestStrategy.h`, and `CompanionDutyStrategy.{h,cpp}`) and #245 (`bf34a1c`, which exported the core and module patches). SRC: `git ls-tree master ops/native-build` is empty; the gap-fill directory exists only on #216. Its review comment (posted under #216) states that `ops/native-build/apply-gapfill.py` copies stand-ins over the four genuine headers that are now on master, and that the stand-in Gather header duplicates functions defined in master's `CompanionGatherStrategy.cpp`, so the default build should fail. **Confirmed** that those four paths exist on master and that the gap-fill is not on master. Merge-tree is clean because #216 adds new files, not because the semantics are compatible. Its sync list also omits recovered files. NOT CHECKED: #216's tests and build were not run. Do not merge #216 as-is.

**#217 (disposable lab, draft).** Base is `master` at `5848056`. Adds `docs/lab/*`, `ops/lab/lab_guard.py` (refuses `acore_*` databases, non-loopback hosts, and ports 3306/8787), `reset.sh`, `extract.sh`, `make_fixture.py`, and `tests/test_lab_guard.py`. Expects owner-extracted client data and a Mac-side loopback MySQL. Today: nothing native. Conflicts: none textual; merge-tree clean. Not runnable in the cloud, per its own doc. NOT CHECKED: `lab_guard` tests were not run.

**#218 (AutoResearch pilot, draft).** Base is the integration candidate (`12b8399`), not master, so merging #218 brings the whole integration stack. Adds `hearthcore/autoresearch/*`, a `research/programs/blackboard/` program that edits `CompanionPartyBlackboardLogic.h` `Build()` only, and `docs/autoresearch/PILOT_RESULTS.md`. Expects nothing native at runtime. The measured figure in its docs is a **microbenchmark**: 20 experiments, one accepted candidate at a 13.5% lower component runtime on synthetic inputs, on a shared cloud VM. It says nothing about gameplay. Conflicts: merge-tree of `master` and #218's head is clean. NOT CHECKED: whether the pilot's ledger reproduces.

**Integration candidate (`claude/lucid-planck-kf860k-integration-candidate`, `12b8399`).** Merge-base with master is `5848056`. It has 65 commits master lacks and master has 26 commits it lacks (`#219`–`#245` lifecycle and recovery work). Merge-tree against `bf34a1c` is **clean**. Files changed on both sides since the merge-base: `azeroth-watch/static/app.js`, `CompanionLeadStrategy.cpp`, `CompanionBotMgr.cpp`. The tree diff `git diff --stat master <branch>` reports 315 files, 41,651 insertions and 71,343 deletions. Those deletions are **master-only commits, not reverts**: the branch never had those files. The diff from the merge-base shows 101 deletions inside existing files and no deleted files (`git diff --diff-filter=D`). A merge keeps master's tests and does not remove them.

## 2. Mapping: Crucible/Atlas item to existing native source

Key legend. **Attempt** = `companion_opportunities.id` (opportunity id). **Participant** = `character_guid` in MySQL, or bot name in a log line (name-to-guid mapping needed). **Instance** = instance id. **Group** = native group id. A column marked "no" means that the source does not carry it; in that case attribution uses time plus name, group or map, and is inferred, not recorded.

| # | Crucible/Atlas item | Native source today (evidence) | Attempt | Participant | Instance | Group | Gap |
|---|---|---|---|---|---|---|---|
| 1 | Attempt bound to a group | `[CompanionCoop] {Bound\|Rebound} opportunity #N (rev R) to native {LFG }group G (k members)`, `CompanionBrain.cpp:3233` (SRC, LOG-UNCONFIRMED) | yes | no (count only) | no | yes | `coop_report._BOUND` (`hearthcore/coop_report.py:13`) matches only `Bound … to native LFG group`. It misses `Rebound` (lowercase `b`, so `Bound` does not match) and non-LFG binds. Rebinds leave a stale `bound_at`. |
| 2 | Participants of an attempt | `companion_opportunity_interests` (`opportunity_id`, `character_guid`, `role`, `state`) (SRC, `ops/sql/companion_schema.sql`) | yes | yes (guid) | no | no | This is **declared interest and reservation**, not confirmed group membership. No join-confirmed roster table exists. |
| 3 | Native RDF join sent | `[CompanionCoop] {} sent native RDF join for opp #{} (lfgId={}, map={}, roleMask={})`, `CompanionBrain.cpp:1883` (SRC) | yes | yes (name) | no (map only) | no | Gives the queued role mask, which is needed to check the role assignment (section 3). |
| 4 | Proposal accepted or declined | `[CompanionCoop] {} accepted native LFG proposal {} for opp #{} (lfgId={})`, `LfgActions.cpp:311`; `… LFG proposal {} declined ({})`, `LfgActions.cpp:294` (SRC) | yes | yes (name) | no | no | Logged per bot. A proposal that succeeds for five bots is not checked as a single record. |
| 5 | Dungeon entry, with instance | **None on master.** Telemetry `dungeon_entered` (instance id) exists only in #213. The `dungeon` event type is listed in a protected set (`CompanionLife.cpp:217`), but no literal `"dungeon"` emitter was found on master (SRC, grep). | — | — | **missing** | — | **Largest gap.** #214 cannot certify without it. |
| 6 | Attempt end | `Opportunity #N finalized as 'S' (reason)`, `CompanionBrain.cpp:2769` (SRC, LOG-UNCONFIRMED) | yes | no | no | no | Gives the outcome state. |
| 7 | Per-participant exit | `{} exiting cooperative group {} (opp #{}, outcome={}, reason={})`, `CompanionBotMgr.cpp:2278` (SRC) | yes | yes (name) | no | yes | Per-participant end boundary. This is the closest thing to an instance-exit marker. |
| 8 | Final boss kill | `[CompanionCoop] Group {} defeated final boss {} (entry {}) on map {} — starting loot grace`, `CompanionBrain.cpp:2001` (SRC) | no (via group) | no | no (map only) | yes | `coop_report` defines `_BOSS_FINAL` but does not use it. |
| 9 | Route bosses (six in Deadmines) | `companion_events` `event_type='boss_kill'`, `summary='Defeated <name>'`, `CompanionLife.cpp:1498` (SRC). Not in `logchannel.py`. | no | yes (guid, per member) | no (zone_id only) | no | Boss entry is **not** in the summary (name only). Attribution is by time window. Protected from pruning. |
| 10 | Pull, any | **None on the normal path.** `[Companion] {} chain pull {} (engaged {}, owner mana {}%)`, `CompanionLeadStrategy.cpp:2426`, is chain-path only. `[Companion] {} pull target {} unreachable, set aside for {} s`, `:2297`, is a failure, not a pull. | no | bot name | no | no | **Missing: a per-pull event.** Also: since #227 (`CompanionBotMgr.cpp:1918-1919`, `wantChain = wantLead && ownerGroup`), chain pulling is **off** in bot-only coop. So `chain_pull` reads about zero by construction for the baseline party. |
| 11 | Tank pull with healer not ready (unsafe-pull proxy) | **Not on master.** `ready gate: reason=…` (`CompanionLeadStrategy.cpp:417`) is throttled to one line per companion per 15 s and is emitted only when the roster gate blocks. #213 adds `tank_pull.b` (PR only). | no | bot name | no | no | **Missing.** A pull that happens when the gate says "not ready" has no record on master. |
| 12 | Healer availability | Tether: `[Companion] {} healer tether wait: reason= healer= dist= los=` (`:695`), `healer tether: Waiting for heals.` (`:700`), stall watchdog (`:706`), all SRC. `live_positions.json` samples every 3 s (`CompanionBotMgr.cpp:889-936`) with `g`, `m`, `z` (zone id), `x`, `y`, `hp`, `combat`, `grp`, `lfg`. Healer hold: `[Companion] {} healer hold: hold= lost= dist= los= casting= tankHp= mana=` exists **only** in `native-patches/healer-combat-hold.patch` and `working-tree-noncompanion.diff`. | no | bot name; samples carry guid | no | `grp` (sample only) | **Healer mana, range and LoS per tick are not on master.** The healer-hold patch is not confirmed in the running binary (NOT CHECKED). |
| 13 | Target priority | `[Companion] {} killorder pack={} reason={} moves={} engaged={} order=[…]`, `CompanionLeadStrategy.cpp:2077`; `[Companion] {} lead: {} -> {} reason={} tankDist=`, `:1734` (SRC) | no | tank name / bot name | no | no | No outcome record: the logs show the chosen order, not whether the chosen target died first or whether a mob was pulled off. |
| 14 | Interrupts and dangerous casts | **No interrupt tag found** in the `LOG_` lines of `CompanionLeadStrategy.cpp` (SRC). Module-wide search NOT CHECKED. | — | — | — | — | Entire row missing. |
| 15 | Threat and aggro | None on master. #213 has `threat` counters marked "hook missing". | — | — | — | — | Entire row missing. |
| 16 | Party cohesion and waiting | `[Companion] {} waiting for group` (`:2366`); `[Companion] {} waypoint (x,y,z) dist= moveStarted= pathType=` (`:2353`) (SRC) | no | bot name | no | no | No group id and no attempt key. |
| 17 | Death | `companion_events` `event_type='death'`, `summary='Fell to <killer> in <zone>'` (`CompanionLife.cpp:1512`) (SRC) | no | yes (guid) | no | no | **Prunable:** `CompanionLife.cpp:216-221` keeps the newest 250 non-protected rows per guid. `death` is **not** in the protected list. Export promptly or pruning drops deaths. |
| 18 | Wipe | `[Companion] wipe in instance {} (last death: {})` (`CompanionLeadStrategy.cpp:1167`) (SRC) | no | text only | **yes** | no | No group and no opportunity id. The only native instance id on master. |
| 19 | Recovery after death | `[CompanionCoop] {} revived from graveyard (map={}) and returned to LFG dungeon (map={}, wait={}s)`, `ReviveFromCorpseAction.cpp:143` (SRC) | no | yes (name) | no | no | Per participant. No group-level recovery record. |
| 20 | Completion | Opportunity state (`companion_opportunities.state`, `outcome_reason`) plus the finalize line. "Five exits after the kill" needs per-participant exit lines (row 7). | yes | yes | no | yes | Partial. #214 defines "full success" from these. |
| 21 | Duration | Bind line and finalize line timestamps (second resolution, host local time). | yes | — | — | — | Derivable, not stored as a field. |
| 22 | Human or GM intervention | GM command lines, e.g. `[Companion] {} lead mode {} by GM command` (`PlayerbotCommandScript.cpp:228`), `… healer tether overridden by owner pull command` (`CompanionLeadStrategy.cpp:1207`). **No generic log for every command.** | — | — | — | — | NOT CHECKED: whether every operator action is logged. Must be declared by hand (#214 requires it). |
| 23 | CPU and update latency | `[SlowTickBot]` (`CompanionBotMgr.cpp:2552`), `[SlowDuty]` (`CompanionDuty.cpp:1664`), core `Update time diff`, PerfMonitor (`PlayerbotCommandScript.cpp:641-655`, config-gated, output format NOT CHECKED), `hearthcore/benchmark.py` (tick histograms, not checked in detail). | no | bot name | no | no | Slow tail only (≥200 ms). Not attempt-scoped. The core line needs `MinRecordUpdateTimeDiff` lowered for silence to mean anything. |
| 24 | Memory | No native log line found. `hearthcore/benchmark.py` NOT CHECKED. | — | — | — | — | Missing. |
| 25 | Live position and HP | `live_positions.json` writer (`CompanionBotMgr.cpp:889-936`) is **in this repo**, on master. The external sampler that reads it is `ops/crucible/sample-live-positions.sh` in #214 (JSONL, every 3 s). | no (time) | yes (`g`) | no (`m` is map) | yes (`grp`) | Sampled, 3 s resolution. No instance field. |

**How to read this table.** Only rows 1, 3, 4, 6, 7 and 20 carry the attempt key. Only row 18 carries an instance id. Row 17 and row 9 have a participant key but no group or instance. For every other row, attempt and instance boundaries are **inferred** from (group, map, time window). That inference is what #214 and the NATIVE_TELEMETRY design are meant to replace. Any Crucible metric built on rows 9–19 or 23–25 is attempt-scoped only by time window, and must be labelled that way.

## 3. First native research campaign

### 3.1 Status

**Planned. No run has happened, and no measured gameplay result exists.** Every hypothesis below is PLANNED. Nothing here is claimed as improvement.

### 3.2 Hypotheses

| ID | Hypothesis | Primary metric | Measured today? |
|---|---|---|---|
| H1 | Fewer unsafe pulls under the current tank pull gate | pulls per attempt where the healer gate was not ready (needs row 11) | No source (row 11 missing) |
| H2 | Healer available for the tank's pull | healer-not-ready share of pull-eligible time (needs row 12 mana and range) | No source |
| H3 | Better target priority | fraction of chosen targets that die first (needs row 13 outcome) | No source |
| H4 | Fewer preventable deaths and wipes | deaths and wipes per attempt, deaths classified as avoidable | Partial (rows 17, 18), time-window attribution |
| H5 | More reliable completion | completed attempts out of N, with the same party and the same build | Partial (row 20) |
| H6 | No unnecessary CPU overhead | slow-tick share and update diff, per attempt window | Partial (row 23) |

Rejected changes (not tried, listed so they are not retried by accident): anything that trades completion for speed; any change that enables chain pulling in bot-only coop without a human owner (#227 turned it off on purpose); any dungeon-specific patch for Deadmines (issue section 1 asks for generalized primitives).

### 3.3 Controlled baseline

| Guid | Name (repo profile) | Class (repo profile) | Brief role | Role per `azeroth-watch/data_maps.py` | Status |
|---|---|---|---|---|---|
| 1637 | Bramblepaw | druid | tank | tank | Consistent |
| 1639 | Tidecaller | shaman (resto, per brief) | healer | healer | Consistent |
| 1638 | Flintlock | hunter | rdps | rdps | Consistent |
| 1640 | Ashwick | warlock | (not given) | **healer** | **Conflict.** A warlock labelled healer. Confirm the queued role before use. |
| 1635 | Roehl | shaman | (not given) | **tank** | **Conflict.** Two tanks in the baseline would be unsafe. Confirm the queued role. |

The brief's party has one tank and one healer and three DPS only if Roehl and Ashwick queue as DPS. That has to be confirmed from `roleMask` in the RDF join line (row 3) and `companion_opportunity_interests.role` before any attempt counts. Levels (brief: 18), gear and specs are **NOT CHECKED** (database off-limits). Dungeon: Deadmines, one instance per attempt.

### 3.4 Attempts and comparison size

- **Baseline first.** Record at least **6 baseline attempts** before any variant. #214's non-inferiority comparison needs 6 per side (SRC: `compare.noninferiority` in #213's docs), so 6 is the minimum, not a target. PLANNED: 10 baseline attempts, to see the spread.
- **Variants later.** One variant at a time, at least 6 attempts per side, same party, same build, same config hash.
- **Isolation.** The family realm cannot be reset, so the controlled series must run on isolated staging (the issue's own constraint). Only one worldserver at a time.
- **Record per attempt:** opportunity id (attempt), group id, instance id (row 5 or 18, otherwise NOT RECORDED), map, participants and roles queued, start and end (rows 1, 6), outcome and reason, deaths by guid (row 17), wipes (row 18), pulls and unsafe pulls (row 10 or 11, currently missing), healer-not-ready time (row 12, missing), target-priority outcome (row 13, missing), CPU window (row 23), operator interventions (row 22, declared by hand), and the build provenance (core and module revision, config hash).

### 3.5 Hard stop and safety gates

Stop, do not start, or abort the attempt when any of these hold:

1. Any human player of the family realm is online. No run, build or restart while that is true.
2. Any GM or human intervention that is not declared in advance.
3. More than one wipe in one attempt, or any party member dies more than a fixed number of times (threshold to be set before the first baseline attempt, PLANNED).
4. A worldserver update diff or slow-tick share above a threshold set before the baseline (PLANNED).
5. Free disk below a threshold before a build (the build-disk hazard in project notes applies; NOT CHECKED here).
6. Any telemetry or log channel with `failed` or `truncated` status. The attempt is then INCONCLUSIVE, not a pass.
7. Any character outside the declared five in the attempt's group or instance.

### 3.6 What must be true before any variant is tried

1. Row 5 is closed: a native dungeon-entry line (or #213 telemetry) carries opportunity id, group, map, instance and guid. Without this, #214's identity contract refuses the capture.
2. Row 10 or 11 is closed: a per-pull event on the normal path, with the healer readiness value and the healer's name.
3. Row 12 is closed: healer mana and range per tick, or a sampled equivalent that is attempt-scoped.
4. `coop_report._log_window` is bounded by the group or opportunity end line (row 7 or 6), and it matches `Rebound` and non-LFG binds.
5. `companion_events` death rows are exported before pruning, or `death` is added to the protected list.
6. `MinRecordUpdateTimeDiff` is lowered for the staging config, so silence is not read as good performance. **PLANNED** config change, not applied.
7. Baseline is stable across at least 6 attempts (completion, deaths, wipes), and the baseline party roles are confirmed.
8. #216's gap-fill is resolved so that the build is the one that runs, and the build provenance is recorded.
9. An owner-approved rollback path exists.

## 4. Blackboard (#212, #218): can it run in shadow mode today?

**No.** The shadow comparator exists as pure logic (`CompanionPartyBlackboardShadowLogic.h`) and as a Python reference. The PR's own boundary document states that no adapter, trigger, multiplier, or config key was written. SRC: `AiPlayerbot.Companion.Blackboard.Enable` does not exist on master or in the PR.

Interfaces missing for shadow mode, in order:

1. **Observation builder.** Something that fills `Obs` per bot per update from live state: enemy casts with remaining time (core API exists, not wired), interruptibility (unverified), threat per enemy (core API exists, not read), crowd-control duration (only "breaks on damage" is read today), member hp, mana and alive (standard accessors, unverified), and an incoming-damage window (none exists).
2. **Stock-choice recorder.** Records what the stock per-bot logic chose: primary target, interrupt target, heal target. No such record exists on master.
3. **Report emitter.** Writes the shadow `Report` counters to a log or a table with the attempt key, so Crucible can replay it. Nothing exists.
4. **Invalidation hooks.** For wipe, instance change, roster change and leader change. The lead code counts wipes, but no hook is named.
5. **Cost measurement.** The publisher's cost per update, with the blackboard on and off, in a native build.

The only partial offline replay possible from master's logs is target priority, from the `killorder` and `lead:` lines (row 13). That covers one of the blackboard's decisions and none of its interrupt, heal, or threat inputs. It is a replay of logs, not a shadow run.

## 5. Asks for cloud agents

1. **Native dungeon-entry line** (planned ask, not written): one INFO line at dungeon entry with opportunity id, group, map, instance and guid. This closes row 5.
2. **Per-pull event** on the normal path, with healer readiness and the healer's name (rows 10, 11).
3. **Fix `coop_report._log_window`**: bound it by the opportunity's exit or finalize line, and match `Rebound` and non-LFG binds.
4. **Do not merge #216 as-is.** Remove or rebase the gap-fill so that it does not overwrite master's genuine headers. Confirm the sync list covers the recovered files.
5. **Resolve #213's `OnTankPull` semantics** for the chain path before any `tank_pull` metric is used.
6. **Death pruning:** exempt `death` from the prune in `CompanionLife.cpp:216`, or export promptly.
7. **Confirm the queued roles** of Roehl and Ashwick, and the baseline levels and gear, through the owner's own read-only query. The cloud must not query the database.
8. **Confirm the live tags:** someone with log access should grep one real `Playerbots.log` for every tag in section 2. No tag has been confirmed in a live log.
9. **Confirm the healer-hold patch** is in the running binary, or record that it is not.
10. **Decide the stack order.** #213 before #214. #212 and #218 each sit on branches, not master. Merging #218 drags the whole integration candidate.
11. **Confirm the core `Update time diff` threshold** on the installed core.
