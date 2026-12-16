# Analysing a real run from files (no database)

**BLUF:** Lane A (the Acer agent) dumps one attempt with two read-only SELECTs and a checksum step. Crucible reads the files. Crucible never connects to the production database for this route and has no code that does.

**Who runs what.** Lane A runs the dump commands below on the Acer. Crucible does not. Crucible runs `analyze-dump` on the copied files, on any machine, with no database and no network.

## Files

One new directory per attempt, for example `dump-deadmines-autonomous-1/`:

| File | Content |
|---|---|
| `events.tsv` | Header row, then one line per `companion_telemetry_events` row, `ORDER BY seq`. |
| `counters.tsv` | Header row, then one line per `companion_telemetry_counters` row. |
| `dump.json` | Sidecar: `schema` (`crucible-dump/1`), `scenario_id`, `attempt_id`, `source` (must be `acer-production`), `dumped_at` (ISO-8601 UTC), `events_file`, `counters_file`, `events_rows`, `counters_rows`, `events_sha256`, `counters_sha256`. |

Format is `mysql --batch` output: tab separated, a header row, NULL written as `NULL` (legal only in `x`, `y`, `z`), and `\t`, `\n`, `\r`, `\0`, `\\` escaped in text.

Header row, exact column order of master's tables (`ops/sql/companion_schema.sql`):

- `events.tsv`: `id, scenario_id, attempt_id, seq, ts_ms, event_type, guid, group_id, instance_id, map_id, val_a, val_b, detail, x, y, z`.
- `counters.tsv`: `scenario_id, attempt_id, guid, counter_key, value`.

The reader refuses a different header or order.

## Read-only commands for Lane A

Replace `SCENARIO` and `ATTEMPT`. Use the read-only account and option file Lane A already uses for reads. Write no password on the command line. Do not use `INTO OUTFILE` or `INTO DUMPFILE`: the output goes to a file on the Acer through the shell, not through the server. Do not pass `--skip-column-names` (the header row is required).

```
mkdir dump-SCENARIO-ATTEMPT        # a new, empty directory
mysql --defaults-extra-file=<read-only option file> --batch <characters database> \
  --execute "SELECT id, scenario_id, attempt_id, seq, ts_ms, event_type, guid, group_id, instance_id, map_id, val_a, val_b, detail, x, y, z FROM companion_telemetry_events WHERE scenario_id = 'SCENARIO' AND attempt_id = ATTEMPT ORDER BY seq" \
  > dump-SCENARIO-ATTEMPT/events.tsv

mysql --defaults-extra-file=<read-only option file> --batch <characters database> \
  --execute "SELECT scenario_id, attempt_id, guid, counter_key, value FROM companion_telemetry_counters WHERE scenario_id = 'SCENARIO' AND attempt_id = ATTEMPT ORDER BY guid, counter_key" \
  > dump-SCENARIO-ATTEMPT/counters.tsv
```

Each statement is one SELECT with a `WHERE` on `scenario_id` and `attempt_id`. Nothing writes to the database. Run both after `.companion telemetry end` (the end writes the integrity counters). Then write the sidecar. This step reads the two files only:

```
python3 -m hearthcore.crucible dump-sidecar dump-SCENARIO-ATTEMPT --scenario-id SCENARIO --attempt ATTEMPT --dumped-at 2026-12-10T21:00:00Z
```

If Crucible's code is not on the Acer, build the sidecar by hand: `sha256sum` of each file, and the line count minus 1 for each row count.

Copy the directory to the analysis machine.

## Analysis

```
python3 -m hearthcore.crucible analyze-dump dump-SCENARIO-ATTEMPT --out capture-SCENARIO-ATTEMPT \
  --participants <guid,guid,...> --gm-help no --human-help no
# or, with the operator's identity block (the file deadmines-finalize writes), the Deadmines analysis runs too:
python3 -m hearthcore.crucible analyze-dump dump-SCENARIO-ATTEMPT --out capture-SCENARIO-ATTEMPT --identity identity.json
```

What it does, in order:
1. Reads `dump.json`. Refuses a missing sidecar, another schema, a `source` that is not `acer-production`.
2. Checks both file hashes and row counts against the sidecar, the exact headers, every number, and that every row belongs to the sidecar's scenario and attempt. Any failure stops the analysis (exit 1) and writes nothing.
3. Builds the same capture object `export-telemetry` builds and writes the same folder layout (`telemetry.jsonl`, `capture.json`). Provenance is recorded as `live`. The sidecar hashes go into `capture.json`.
4. Validates against the contract (`DATA_CONTRACT.md`), runs the integrity checks (`EVIDENCE_INTEGRITY.md`), and with an identity block the Deadmines analysis.

Exit 0: valid and conclusive. Exit 2: the capture is invalid or inconclusive (for example rows missing, or nobody declared whether help was given). Exit 1: the dump was refused.

## What this proves and does not prove

- Proves: the files are the ones the sidecar describes and have not changed since the sidecar was written.
- Does not prove: that the dump is the whole table. A SELECT cut off before the sidecar was written passes the hash check. The integrity checks then catch it (`missing_rows`, `seq_max_mismatch`, `no_run_end`). This is tested.
- Does not prove: that the sidecar's author told the truth about `source`. `acer-production` is a label.
- `export-telemetry` (database route, lab target only) selects the 12 original columns. This route also carries `x`, `y`, `z`.

## Summarising a run (`summarize-run`)

`summarize-run` turns one or more dump folders into the per-run report table. It reads `events.tsv`, `counters.tsv` and `dump.json` (the same checks as `analyze-dump`) and, with `--log`, a `Playerbots.log`. It writes nothing.

```
python3 -m hearthcore.crucible summarize-run dump-A dump-B [--log Playerbots.log] [--format md|json] \
  [--near-wipe-window 60] [--healer GUID ...] [--log-utc-offset-minutes N] [--participants GUIDS|auto]
```

Sample (SYNTHETIC dumps, not a real run):

```
| scenario | run | build rev | start | end | min | final state | bosses | wipes | near-wipes | deaths (no pos) | stalls | nav fail | events | dropped |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| deadmines-autonomous | 1 | abc123 | 2026-05-28T20:26:40Z | 2026-05-28T20:56:40Z | 30 | completed | 2 | 0 | 0 | 0 (0) | 0 | 1 | 5 | 0 |
| deadmines-autonomous | 2 | abc123 | 2026-05-28T20:26:40Z | 2026-05-28T20:51:40Z | 25 | wiped | 1 | 1 | 0 | 3 (0) | 0 | 0 | 7 | 0 |
| **total (2 runs)** | | | | | 55 | | 3 | 1 | 0 | 3 (0) | 0 | 1 | 12 | 0 |
```

Per-run detail lines follow the table: boss names in order, each wipe with x, y, z, near-wipes, deaths by guid, death clusters (2 or more deaths within 15 yd; NULL positions are skipped and counted), each `nav_failure` with tank position, target position and |dz|, lead `branch=` counts (with `--log`), and the integrity line (`events`, `_seq_max`, `_dropped_total`, with a WARNING when events were dropped).

What it cannot know, and says so:
- The final state comes from the log line `Opportunity #N finalized as '<state>' (<reason>)` when `--log` is given (for example `aborted (wipe_limit_exceeded)`). Without a log it is derived from telemetry: `completed` (final boss 639 killed), `wiped`, `partial`, `stalled` or `no_run_end`. No `time_limit` value exists in the data.
- Members are shown by guid. Pass `--healer GUID` to count a healer death as a near-wipe; without it only the "2 or more members dead" rule runs.
- Spirit releases are not in the dump format. The summary prints "not recorded".
- A `--log` file that holds several runs is counted whole unless `--log-utc-offset-minutes` is given (then only lines inside each run's window count).
- Counts of an event type whose bit is not set in `run_start.val_b` print "not recorded" and are `?` in the totals row. A mask of 0 prints "capability mask missing" once and keeps the counts. An unknown value is never summed as 0.
- With several dumps and no `--log-utc-offset-minutes`, the log is NOT applied per run: branch counts print once as "whole log, not scoped to a run" and each run keeps its telemetry state. If telemetry and the log disagree on the final state, both are printed.
- Lead `branch=<kind>@<N>s` samples and the separate `branch=<kind> key=value` lines (with a `coop_hold_far` split by `reason=`) are two tables. Both are rate-limited in the game, so they are samples, not occurrences.

### Only the lab bots: `--participants`

The dump holds the events of EVERY companion on the server, not only the bots in the dungeon. Without a filter, deaths, stalls and near-wipes of open-world companions count too, and the verdict is wrong. Both commands take the same option:

```
python3 -m hearthcore.crucible summarize-run dump-A --participants 1670,1671,1672,1673,1674
python3 -m hearthcore.crucible check-run dump-A --participants 1670,1671,1672,1673,1674 --lifecycle-state "completed (boss_killed:e639:b7:l4)"
```

- The list is the low guids of the lab bots: decimal numbers, comma separated, no empty item, no zero, no duplicate. Anything else exits 2.
- Which column names the actor: the `guid` column of `events.tsv` (the player's low guid, `PushFor` in `CompanionTelemetry.cpp`). `bot_death`: the victim. `party_wipe`: the last member to die. `boss_killed`: the killer (but see below: it is never filtered). `stuck_detected`: the stuck bot. `nav_failure`: the tank. `run_start`, `run_end` and `scenario_mark` have guid 0 (no actor) and are always kept. In `counters.tsv` the `guid` column is the bot; guid 0 rows are run-level and always kept.
- With the filter, a row with an actor counts only when its guid is in the list. EXCEPTION: `boss_killed` is never filtered. A boss kill counts for any killer guid (listed, foreign or 0), is never part of the excluded-row counts, and a non-zero killer outside the list adds the note `boss <entry> killed by non-participant guid <g> (counted)`. A `bot_death`, `party_wipe`, `stuck_detected` or `nav_failure` row with guid 0 cannot be attributed: it is counted and the output says so in a note.
- Integrity facts (`events`, `_seq_max`, rows after `run_end`) always use the whole dump.
- The output states the filter and the number of rows (and counter rows) excluded. A listed guid with no rows in the dump gets a note, and the filter line says `participants with rows: k of n`. If NO listed guid has a row (events or counters; a `boss_killed` killer counts), the list is probably wrong: `check-run` is UNKNOWN (exit 2) with the reason `no listed participant appears in the dump: check the list`, and `summarize-run` prints the same line as a WARNING.
- Without `--participants`, when the dump holds events of actors, the output prints `N distinct actors in dump; verdict covers all of them; use --participants`. `check-run` prints it next to the verdict.
- `--participants auto` uses the party members the dump records. The native producer does NOT record them (`run_start.detail` is the build identity only; `party_formed` carries a hash). The only recognised record is an optional `participants` list (distinct positive integers) that the operator adds to `dump.json`. Without it, `auto` exits 2 and nothing is guessed. The list is not covered by the sidecar hashes.

### Boss kills that telemetry missed: `--lifecycle-state`

A kill by a hunter pet can leave no `boss_killed` row (known defect, fix is native). The lifecycle state (`completed (boss_killed:e<final boss entry>:b<boss count>:l<loot count>)`, `FormatCompletionOutcomeReason` in `CompanionCoopLifecycleLogic.h`) is NOT in `events.tsv`, `counters.tsv` or `dump.json`; it is in the `Opportunity #N finalized as` log line. Pass it with `--lifecycle-state`. Use it with ONE dump: with `--set` and several dumps it exits 2. Only the full form `completed (boss_killed:e639:b7:l4)` is accepted; the bare `boss_killed:...` form exits 2. Criterion 5 becomes PASS only when all of these hold: the final boss (639) has a `boss_killed` row before `run_end`, the state says `e639`, its `b` count is at least the number of route bosses, no events were dropped and the `boss_killed` mask bit is set. The evidence then names the missing entries and says `credited by lifecycle state, telemetry row missing (known defect: kill by pet)`. A credited pass is marked: JSON `lifecycle_credited: true`, row 5 `basis: "lifecycle_state"` (`"telemetry"` otherwise), the md header reads `PASS (boss row credited by operator-supplied lifecycle state)`, and `--set` tables mark the run `(lifecycle-credited)`. A missing final boss is never credited. The state is operator input: the check cannot verify it. 

## Automatic run check (issue #17)

`check-run` judges ONE run against the contract below and prints one line per criterion: PASS, FAIL or UNKNOWN, with the evidence value and the threshold. It reuses `summarize-run` for all parsing and writes nothing.

```
python3 -m hearthcore.crucible check-run <dump_dir> [--route deadmines] [--max-wipes N] [--max-minutes M] [--log FILE] [--format md|json] \
  [--participants GUIDS|auto] [--lifecycle-state "completed (boss_killed:e639:b7:l4)"]
python3 -m hearthcore.crucible check-run --set <dump_dir> <dump_dir> ...
```

Exit code: 0 = PASS, 1 = FAIL, 2 = cannot decide (UNKNOWN, or the dump is refused). Overall is PASS only when every criterion is PASS, FAIL when any criterion is FAIL, else UNKNOWN. UNKNOWN is never turned into PASS.

| # | Criterion | PASS when | Counter or event used | UNKNOWN when |
|---|---|---|---|---|
| 1 | run_start | detail is `schema1\|rev=\|core=\|realm=\|boot=` with all four values (rev is reported) | `run_start.detail` | detail is not a full identity (producer before #283); FAIL when there is no run_start |
| 2 | run_end | a run_end row exists and no event row follows the last run_end | `run_end` | no run_end and its mask bit is cleared; FAIL when no run_end and the bit is set, or when any row follows run_end |
| 3 | integrity | `_dropped_total` is 0 and `_seq_max` equals the number of events | `_dropped_total`, `_seq_max` | either counter is missing; FAIL on any drop or a mismatch |
| 4 | no human | `_humans_online_max` is 0 | `_humans_online_max` | the counter is missing; FAIL when above 0 |
| 5 | all bosses | every route boss has a `boss_killed` row at or before the last run_end | `boss_killed` (entries from `experiments/deadmines/stages.json`; final boss 639) | bit cleared, or kills missing while events were dropped |
| 6 | wipes | `party_wipe` count <= `--max-wipes` | `party_wipe` | bit cleared, mask missing or events dropped (a 0 is then only a lower bound) |
| 7 | no stall | zero `stuck_detected` rows and telemetry state is not `stalled` | `stuck_detected` | bit cleared, mask missing or events dropped |
| 8 | duration | run_start to run_end <= `--max-minutes` (default 120) | `run_start`, `run_end` timestamps | no run_end |
| 9 | capability mask | the mask (`run_start.val_b`) has the bits for run_start, run_end, boss_killed, party_wipe, stuck_detected | `run_start.val_b` | a bit is cleared or the mask is 0 (missing) |

Notes on the table:
- **Wipe limit.** The dump does not record the run's own limit. `--max-wipes` defaults to 2 and the output says "default used". The game aborts at the wipe that reaches its limit (`wipeCount >= maxWipes`, default 3), so a run that completes has at most 2 wipes with the game default.
- **Human.** `_humans_online_max` is the most real (non-bot) players online on the whole server in one poll. A human ONLINE is not the same as a human IN THE GROUP: the dump cannot tell them apart. A value of 0 means nobody was seen in any poll; a login between two polls is not seen.
- **Rows after run_end.** A `boss_killed` row after `run_end` does not count for criterion 5, and any row after `run_end` is a FAIL in criterion 2.
- **`--allow-humans-online`.** With the flag, `_humans_online_max` above 0 is UNKNOWN ("human online on the server; group membership is not recorded") instead of FAIL. The overall result is then exit 2, never PASS. In `--set` mode it applies to every run.
- **Derived stall.** The telemetry state `stalled` is derived from boss and wipe rows. When the `boss_killed` or `party_wipe` bit is cleared or the mask is missing, criterion 7 is UNKNOWN, not FAIL. Real `stuck_detected` rows are still FAIL.
- **Mask.** A present row proves itself, so a boss kill or a stall row still counts when its bit is cleared. A count of 0 for an event whose bit is cleared or missing is not proof, so that criterion is UNKNOWN.
- **Set mode.** `--set` prints one row per run, the PASS / FAIL / UNKNOWN counts and the PASS rate with a 95% Wilson interval (`compare.wilson_interval`). UNKNOWN counts as not-PASS in the rate. Below 10 runs it adds: "n runs: this interval is wide; do not compare sets on fewer than 10 runs each". Exit code is 0, except 1 when a dump cannot be read.

Example (SYNTHETIC dump, not a real run; a run with 3 wipes and no human counter):

```
## check-run: FAIL (exit 1)

| # | criterion | result | evidence | threshold |
|---|---|---|---|---|
| 3 | integrity | PASS | events=11 _seq_max=11 _dropped_total=0 | _dropped_total == 0 and _seq_max == number of events; both counters must exist |
| 4 | no human | UNKNOWN | _humans_online_max not recorded | _humans_online_max == 0 (max real players online in one poll); counter must exist |
| 5 | all bosses | PASS | killed 6 of 6 | every boss of the route ... has a boss_killed event |
| 6 | wipes | FAIL | wipes=3 | party_wipe count <= 2 (default used: the dump does not record the run's own wipe limit) |
```

### What `check-run` does NOT prove
- It reads a dump after the fact. It does not prove the bots returned to normal play afterwards (no clean exit, no re-queue, no recovery is checked).
- It does not prove that loot or rewards were legitimate, that the group was not disbanded unsafely, or the failure and recovery matrix of issue #17. It does not cover the resource baseline.
- It does not prove that no human helped: it sees only humans online during a poll, not group members and not GM commands (there is no event for them).
- It was written without a real dump. All tests use synthetic dumps. The first real dumps may show that a counter or mask behaves differently from this contract; treat the first results as a test of the check, not of the bots.


## The seconds before each wipe (`wipe-forensics`)

`wipe-forensics` replaces the hand-made "90 seconds before the wipe" report. It reads the dump (and optionally the log) and writes nothing.

```
python3 -m hearthcore.crucible wipe-forensics <dump_dir> [--log Playerbots.log --log-utc-offset-minutes N] [--participants GUIDS|auto] \
  [--tank GUID] [--tank-name NAME] [--all-actors] [--window-seconds 90] [--near-wipe-window 60] [--healer GUID] [--format md|json]
python3 -m hearthcore.crucible wipe-forensics --set <dump_dir> <dump_dir> ...      # adds a count of labels over all runs
```

- One report per `party_wipe` and per near-wipe. The participant filter, the dump loader and the near-wipe rule are the ones of `summarize-run` (`--healer` and `--near-wipe-window` mean the same). For a near-wipe the window ends at its first death.
- Exit 0: a report was printed (also with no wipes: "no wipes"). Exit 2: unusable input (refused dump, bad `--participants`, missing `--log` file, no tank, `--window-seconds` not positive, several dumps without `--set`).
- **The tank.** `--tank GUID` wins. Otherwise only rows that state the tank are used: `tank_pull` (emitted by the tank pull action) and `nav_failure` (the tank cannot reach a target). One distinct guid is the tank. None, or several, exit 2 and ask for `--tank`. Class and name are never used. With no wipe and no near-wipe no tank is needed.
- **Log time.** The log has local time without a zone. `--log-utc-offset-minutes N` says log local time = UTC + N (same meaning as in `summarize-run`; a log on UTC-6 is `-360`). Without it the log is read but its lines are not placed on the dump clock, and every log field prints `needs --log-utc-offset-minutes`. Without `--log` they print `needs --log`. Nothing is guessed.
- **Labels are heuristics**, printed with the rule that fired: `pre_tank_engage` (a non-tank participant's combat episode began >= 5 s and <= 60 s before the tank's entry), `chained_fight` (a non-tank participant's overlapping episode began MORE than 60 s before the tank's entry: a continuous fight, not a pre-pull; it replaces `pre_tank_engage` for that member; the 60 s is the constant `CHAINED_FIGHT_S`, so exactly 60.0 s is `pre_tank_engage` and 60.1 s is `chained_fight`), `healer_far_pull` (a `branch=coop_engage` log line in the window with `healerDist` > 40), `boss_fight` (a `boss_engaged` row, or a `tank_pull` on a known route boss, in the window, and no label above fired), `unknown` (no rule fired or data is missing; the reason is printed). More than one label may apply, in that order (two different members can give both `pre_tank_engage` and `chained_fight`). For every wipe with `pre_tank_engage` or `chained_fight` the report prints the time of the earliest member's previous `combat_ended` and of the tank's previous `combat_ended` (or "none in dump"), so a reader sees whether the tank left a fight the member was still in.
- **Combat episodes.** Entry times come from `combat_engaged` / `combat_ended` edges of the WHOLE dump, not only the window. The fight that counts is the tank's episode open at the wipe (or the last one that began before it); finished earlier episodes are ignored, for the tank and for the members. A member's entry is the start of its earliest episode that overlaps the tank's fight, even if that began long before the window. The output prints the episode used per participant.
- `pre_tank_engage_seconds` = tank entry minus the earliest non-tank entry (positive = someone fought before the tank).
- **`not_evaluable`.** A rule prints `not_evaluable` when its data is missing. For `pre_tank_engage` this includes a member whose fight began before the dump (a `combat_ended` with no `combat_engaged` before it): only `>= N s (lower bound)` is known, and a lower bound never sets the label. A measured lead of another member can still fire it.
- **Chained-fight note.** When a member's episode began more than 60 s before the tank's entry, the report adds "member was in a continuous fight since <t>: may be a chained fight, not a pre-pull" next to the `chained_fight` label. `--set` counts include `chained_fight`.
- **Overlapping windows.** The window of a wipe starts after the previous wipe or near-wipe of the same run; their deaths and rows are not repeated (`window_clipped_at_previous_event`).
- **The log is streamed**, line by line; only lines inside the windows are kept. A log that is not UTF-8 text exits 2.
- **Other actors.** Without `--participants`, a dump with more than 5 distinct actor guids exits 2 (rows of world companions would set labels). `--all-actors` accepts it. `--tank GUID` with no row in the dump exits 2.

Where each output field comes from:

| Output field | Source | Where in the native code |
|---|---|---|
| combat entry order, deltas to the tank, `pre_tank_engage_seconds` | dump `combat_engaged` (guid, ts_ms; a = group size) | 2 s poll `CompanionTelemetry.cpp:252`, transition `CompanionTelemetryLogic.h:531` |
| pulls: branch (`normal`/`chain`), target entry, gate readiness, tank position | dump `tank_pull` (val_a, val_b, detail, x,y,z) | `OnTankPull` `CompanionTelemetry.cpp:412` |
| the tank (without `--tank`) | dump `tank_pull` / `nav_failure` guid | `CompanionTelemetry.cpp:433`, `docs/crucible/NATIVE_TELEMETRY.md` |
| boss in the window | dump `boss_engaged` (val_a = boss entry), `tank_pull` entry | `OnBossEngaged` `CompanionTelemetry.cpp:570` |
| deaths, first death, position | dump `bot_death` (guid = victim, x,y,z) | `OnBotDeath` `CompanionTelemetry.cpp:357` |
| wipe time and place | dump `party_wipe` (x,y,z = last to die) | `OnPartyWipe` `CompanionTelemetry.cpp:364` |
| holds by reason, healer distance | log `branch=coop_hold_far dist= healerDist= los= reason=` | `CompanionLeadStrategy.cpp:2546` |
| engage decisions (distance, healer distance, reason), `healer_far_pull` | log `branch=coop_engage ...` | `CompanionLeadStrategy.cpp:2543` |
| max attackers | log `braked stale pull path on combat entry (attackers=N)` | `CompanionBotMgr.cpp:2094` |
| lead target name and distance (lead=true lines) | log `lead decision: target= targetDist= ... branch=<kind>@<N>s` | `CompanionLeadStrategy.cpp:2786` |
| "last death" name cross-check | log `wipe in instance N (last death: name)` | `CompanionLeadStrategy.cpp:1291` |

Not recorded anywhere, so never printed as a value: a pet's combat entry, an attackers count in the dump (`combat_engaged` `a` is the group size), member names in the dump (guids are printed), a distance or reason on a `tank_pull` row, and a link between one `tank_pull` row and one log line (so pulls and engage decisions are listed side by side, not joined). `healerDist` is 0 when the group has no healer, so 0 cannot fire the rule. `combat_engaged` has about 2 s resolution and can be dropped by the producer's rate limit; log lines have whole seconds and are rate-limited (coop lines once per 5 s per tank).

Sample: the exact output of the command below on a SYNTHETIC dump and log (built from the real row and line formats, tank guid 101; NOT a real run):

```
python3 -m hearthcore.crucible wipe-forensics <dump_dir> --participants 101,102,103,104,105 --log <Playerbots.log> --log-utc-offset-minutes -360

# wipe-forensics

NOTE: The labels are heuristics. Each one is a fixed rule over the rows and log lines of the window (rules below); none of them proves a cause. More than one label may apply.

Rules:
- `pre_tank_engage`: a non-tank participant's combat episode began >= 5 s and <= 60 s before the tank's entry
- `chained_fight`: a non-tank participant's overlapping combat episode began MORE than 60 s before the tank's entry (a continuous fight, not a pre-pull; replaces pre_tank_engage for that member)
- `healer_far_pull`: a `branch=coop_engage` log line in the window has healerDist > 40 yd (needs --log and --log-utc-offset-minutes)
- `boss_fight`: a boss_engaged row, or a tank_pull whose target entry is a known route boss, is in the window, and no rule above fired
- `unknown`: no rule above fired, or the data a rule needs is missing (the output says which)

Limits: combat_engaged comes from a 2 s poll of companion Players (PollSeconds, default 2): entry times have about 2 s resolution; pets are not polled, so a pet's combat entry is not recorded anywhere. combat_engaged is not a milestone event: the producer's dedup and rate limit can drop rows. Log lines carry whole seconds and are rate-limited (coop lines once per 5 s per tank, lead decision once per 15 s per bot).

## Run deadmines-autonomous #1

- Participant filter: given 101,102,103,104,105; rows excluded: 0 of 14 (0 other actors; by type: none); counter rows excluded: 0; participants with rows: 5 of 5
- Log: given, log clock = UTC -360 min
- Tank: guid 101 (from tank_pull/nav_failure rows (guid = the tank))

### wipe at 2026-05-28T20:43:20Z, place -20.5,-375,52, window 90 s before

- Labels: pre_tank_engage  (heuristic)
  - rule `pre_tank_engage`: fired: member(s) [104, 105, 102, 103] entered 5..60 s before the tank
  - rule `chained_fight`: not_fired: pre_tank_engage_seconds=16 (pre_tank_engage 5..60 s, chained_fight > 60 s)
  - rule `healer_far_pull`: not_fired: no coop_engage line in the window with healerDist > 40 (0 engage line(s) seen; lines are rate-limited)
  - rule `boss_fight`: not_fired: no boss in the window
- pre_tank_engage_seconds: 16 (non-tank before the tank by 5 s or more: 104, 105, 102, 103; earliest 104)
- Previous combat_ended before the episodes used: earliest member 104: none in dump; tank: none in dump
- Combat episode used per participant (the tank's fight at the anchor; entry = episode start, t relative to the anchor; delta to the tank's entry):
  - 104: entry -89.0s, still in combat, -16.0 s
  - 105: entry -89.0s, still in combat, -16.0 s
  - 102: entry -87.0s, still in combat, -14.0 s
  - 103: entry -81.0s, still in combat, -8.0 s
  - 101 (tank): entry -73.0s, still in combat, +0.0 s
- Pulls (dump `tank_pull`): 1
  - -65.0s normal target 4416, gate ready, tank at -30,-340,50; distance and reason are not in the dump
- Engage decisions (log, `branch=coop_engage`): none in the window
- Holds (`coop_hold_far`): 1 line(s)
  - reason pack_on_path: 1 line(s), max healerDist 28.8
- Max attackers: 15 (from `braked stale pull path` lines only; the dump has no attackers count)
- First death: guid 101 at -48.0s (48 s before the anchor), -29.8,-370,52
- Deaths in order: 101@-48.0s, 102@-30.0s, 103@-20.0s, 104@-12.0s, 105@-3.0s
- Timeline (t relative to the anchor):
  - -89.0s [dump] combat_engaged guid=104
  - -89.0s [dump] combat_engaged guid=105
  - -87.0s [dump] combat_engaged guid=102
  - -81.0s [dump] combat_engaged guid=103
  - -73.0s [dump] combat_engaged guid=101 (tank)
  - -65.0s [dump] tank_pull target=4416 normal guid=101 (tank)
  - -65.0s [log] coop_hold_far dist=40.1 healerDist=28.8 los=1 reason=pack_on_path
  - -52.0s [log] braked stale pull path on combat entry (attackers=15)
  - -48.0s [dump] bot_death at (-29.8, -370, 52) guid=101 (tank)
  - -30.0s [dump] bot_death at (-28, -370, 52) guid=102
  - -20.0s [dump] bot_death at (-27, -370, 52) guid=103
  - -12.0s [dump] bot_death at (-26.2, -370, 52) guid=104
  - -3.0s [dump] bot_death at (-25.3, -370, 52) guid=105
  - -1.0s [log] wipe in instance 9 (last death: Proofblade)
  - 0.0s [dump] party_wipe at (-20.5, -375, 52) guid=105

## Summary table

| run | kind | time (UTC) | place x,y,z | labels | pre_tank_engage_seconds | max attackers | first death |
|---|---|---|---|---|---|---|---|
| 1 | wipe | 2026-05-28T20:43:20Z | -20.5,-375,52 | pre_tank_engage | 16.0 | 15 | guid 101 at -48.0s |
```

## Comparing two sets of runs: `compare-sets` (issue #336, C2)

People compared builds by hand ("Build C: 1 clear in 2 counted runs; Build D: ...") and over-read sets of 2 to 6 runs. `compare-sets` does the arithmetic and says what the samples can and cannot show. It reads files only (stdlib, no database, no network) and reuses `summarize-run`, `check-run` and `wipe-forensics` for every parse.

```
python3 -m hearthcore.crucible compare-sets --a DIR [DIR ...] --b DIR [DIR ...] [--a-name NAME] [--b-name NAME] \
    [--participants GUIDS|auto] [--log FILE --log-utc-offset-minutes N] [--count-log-pattern NAME=REGEX ...] [--format md|json]
```

Per run:
- **Counted or excluded.** Excluded, with the reason printed, when a human was online (`check-run` criterion 4 is not PASS), when the dump is incomplete (refused, or criterion 1 run_start, 2 run_end or 3 integrity is not PASS), or when `check-run` cannot decide (criterion 5 UNKNOWN, or overall UNKNOWN). Excluded runs are in no count.
- **Cleared.** `check-run` criterion 5 is PASS (every route boss has a `boss_killed` row before `run_end`).
- **Stalled.** `run_stalled` (`CompanionCoopLifecycleLogic.h:761`) and `coop_tank_stuck_water` (`CompanionLeadStrategy.cpp:3264`, `RequestAbort` `CompanionCoopLifecycleLogic.h:1160`) are NOT telemetry events. They appear only as the reason of the log line `Opportunity #N finalized as '<state>' (<reason>)`. So a stall is read from (1) that log reason, which needs `--log` and `--log-utc-offset-minutes`, or (2) the telemetry state `stalled` (run_end, no boss killed, no wipe; only when the capability mask records `boss_killed` and `party_wipe`). Without a log, only (2) exists, and the output says "telemetry only". A log shared by several runs is cut by each run's time window. A run with no `run_end` (criterion 2) is excluded, unless the log shows its finalize line with reason `run_stalled` or `coop_tank_stuck_water`: then it is a stall and a non-clear. Without a log it stays excluded with the note "possible stall without run_end; give --log".
- **Pet-kill gap.** A real clear can lack a `boss_killed` row (known telemetry defect), which makes criterion 5 FAIL. With `--log`, the run's finalize line `Opportunity #N finalized as 'completed' (boss_killed:e639:b6:l4)` (from run_start to 60 s after run_end: the first one after run_end, else the last one inside the run; the dump has no opportunity id) is passed to check-run as the lifecycle state, with the same rule as `check-run --lifecycle-state` (final boss row present and b at least the route's boss count). Such a run is `cleared (lifecycle credit)` and has its own count. Without it a run with criterion 5 FAIL and missing boss rows stays counted as not cleared, with a note naming the entries and a warning next to the verdict.
- The log is read once, line by line (`wipe_forensics.iter_file_lines`: UTF-8, a NUL byte or invalid UTF-8 exits 2), and only lines near a run window are kept in memory.
- Run minutes, wipes, near-wipes and lab deaths come from `summarize-run`. Wipe labels come from `wipe-forensics` (wipe events only) when `--log` is given; without it the cell says `needs --log`. A run whose labels cannot be computed (for example no tank row) says why.
- `--count-log-pattern NAME=REGEX` counts log lines inside each run's window (for the log line of a fix, for example `coop_pre_tank_block`). It needs `--log` and `--log-utc-offset-minutes`.

Per set: counted runs n, clears k, clear rate with a Wilson 95% interval, stalls, mean and range of minutes, wipes per run, label counts, pattern counts. Between sets: clear-rate difference with a Fisher exact two-sided p-value (exact hypergeometric sum), and the differences in stalls, minutes, wipes and label counts. The verdict line follows fixed rules that the output prints: it says the clear rate is higher in one set only when p < 0.05; otherwise "the samples cannot tell the sets apart on clear rate (p=..., n=... vs ...)". Stalls, wipes and label counts are counts, not conclusions. Exit 0: a report was printed. Exit 2: unusable input (an empty set, a directory that is not a dump, a directory listed twice, bad option); the message is on stderr.

Sample output. The dumps are SYNTHETIC and the log is made up; this shows the format, not a real result:

```
$ python3 -m hearthcore.crucible compare-sets --a a1 a2 --b b1 b2 b3 b4 --a-name "Build C" --b-name "Build D" \
    --log Playerbots.log --log-utc-offset-minutes -360 --count-log-pattern block=coop_pre_tank_block
## compare-sets

### Set Build C

| dump | counted | cleared | stalled | minutes | wipes | near-wipes | lab deaths | wipe labels | block |
|---|---|---|---|---|---|---|---|---|---|
| a1 | yes | yes | no (log and telemetry) | 40.0 | 0 | 0 | 0 | none | 2 |
| a2 | yes | no | no (log and telemetry) | 55.0 | 1 | 0 | 0 | unavailable: no tank_pull or nav_failure row names the tank: pass --tank GUID | 3 |
Note (a2): criterion 5 FAIL with missing boss rows: 639, 646, 647, 1763; may be a pet-kill telemetry gap; no usable 'completed' finalize line for this run in the log

### Set Build D

| dump | counted | cleared | stalled | minutes | wipes | near-wipes | lab deaths | wipe labels | block |
|---|---|---|---|---|---|---|---|---|---|
| b1 | yes | yes | no (log and telemetry) | 40.0 | 0 | 0 | 0 | none | 2 |
| b2 | yes | yes | no (log and telemetry) | 35.0 | 0 | 0 | 0 | none | 2 |
| b3 | EXCLUDED: human online or not ruled out (_humans_online_max=2) | - | - | 40.0 | 0 | 0 | 0 | none | 2 |
| b4 | yes | no | yes (telemetry state) | 30.0 | 0 | 0 | 0 | none | 2 |

### Per set (counted runs only)

| set | counted (excluded) | clears (lifecycle credit) | clear rate (Wilson 95%) | stalls | minutes mean (range) | wipes per run | near-wipes | lab deaths | block total (per run) |
|---|---|---|---|---|---|---|---|---|---|
| Build C | 2 (0) | 1 (0) | 50% (9% to 91%) | 0 | 47.5 (40.0 to 55.0) | 0.5 | 0 | 0 | 5 (2.5) |
| Build D | 3 (1) | 2 (0) | 67% (21% to 94%) | 1 | 35.0 (30.0 to 40.0) | 0.0 | 0 | 0 | 6 (2.0) |

Wipe labels, set Build C: none (runs with labels: 1 of 2)
Wipe labels, set Build D: none (runs with labels: 3 of 3)

### Comparison (B minus A)

- clear rate difference: 0.1667; Fisher exact two-sided p = 1.0
- stalls difference: 1 (a count, not a conclusion)
- mean run minutes difference: -12.5; wipes per run difference: -0.5
- label pre_tank_engage: Build C 0, Build D 0
- label chained_fight: Build C 0, Build D 0
- label healer_far_pull: Build C 0, Build D 0
- label boss_fight: Build C 0, Build D 0
- label unknown: Build C 0, Build D 0

### Verdict

- the samples cannot tell the sets apart on clear rate (p=1, n=2 vs 3)
- warning: Build C and Build D have fewer than 10 counted runs; a small sample can hide a real difference and can show a false one
- warning: counted runs with criterion 5 FAIL and missing boss rows are NOT clears here, but may be real clears with a pet-kill telemetry gap (Build C 1); give --log so the finalize line can credit them
- stalls (counts, no conclusion): Build C 0 of 2, Build D 1 of 3

### Rules behind the verdict

- R1. A set with no counted run: no comparison is made.
- R2. Fisher exact two-sided p < 0.05: the line says the clear rate is higher in the set that has the higher rate (p given). It does not say why: the sets may differ in more than the build.
- R3. p >= 0.05: the line says the samples cannot tell the sets apart on clear rate (p, n of both sets). 'better' and 'worse' are never used for clear rate unless R2 holds.
- R4. A set with fewer than 10 counted runs adds a warning line.
- R5. Stalls, wipes, run minutes and label counts are printed as counts and means only. They get no verdict.
- R6. A run is excluded when a human was online, the dump is incomplete, or check-run cannot decide. It is listed with the reason and is not in any count.
- R7. With --log, the run's own finalize line 'Opportunity #N finalized as 'completed' (boss_killed:e<entry>:b<count>:l<n>)' (from run_start to 60 s after run_end; the first one after run_end, else the last one inside the run) is passed to check-run as the lifecycle state: criterion 5 passes when the final boss row is present and b is at least the route's boss count. Such a run is 'cleared (lifecycle credit)' and counted on its own line. Without it, a run with criterion 5 FAIL and missing boss rows is counted as not cleared, with a note and a warning (possible pet-kill telemetry gap).
- R8. A run with no run_end whose finalize line has the reason run_stalled or coop_tank_stuck_water is counted as a stall and a non-clear. Without that line it stays excluded.

Run counts are small. A rate from a few runs has a wide interval, and a p-value from a few runs is weak evidence either way.
```
