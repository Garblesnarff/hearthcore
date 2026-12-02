# Acer experiments (to run by the owner; nothing here has been run)

**BLUF:** Every number in Atlas is non-native until these run. Steps of 50 -> 100 -> 200 bots are **research milestones, not capacity promises.** Run on a staging copy of the realm, not the live one. No deployment is done by this repo.

## Step 0: free ranking, no code (about 30 min)
In `worldserver.conf` (staging): `AiPlayerbot.PerfMonEnabled = 1`, `MinRecordUpdateTimeDiff = 0`, `RecordUpdateTimeDiffInterval = 60000`.
After 10 minutes of steady play: in game `.playerbots pmon`, then:
```bash
python -m hearthcore.atlas pmon --log Server.log --top 30
python -m hearthcore.atlas ticks --log Server.log
```
Answers: which triggers/values/actions dominate (A1-A4). Note PerfMonitor adds its own overhead, so rank only.

## Step 1: Atlas scopes (needs a build of this branch)
Add `AiPlayerbot.Companion.Perf.Enable = 1`, `AiPlayerbot.Companion.Perf.FlushSeconds = 60`. Output: `logs/companion_perf.jsonl`.
```bash
python -m hearthcore.atlas perf-report --perf companion_perf.jsonl
```
Answers: SQL, bank, recipe, inventory and planner time and tail (B1, B2). Percentiles are histogram bucket upper edges (within +25%).

## Step 2: scaling steps 50 -> 100 -> 200
For each N: start N companion/bot sessions, wait 10 minutes of warmup, then sample 20 minutes:
```bash
bash ops/atlas/sample-host.sh $(pidof worldserver) 5 step_N_host.csv 1200
```
Copy the world tick log slice to `step_N_ticks.log` and the perf file to `step_N_perf.jsonl`. Set `gameplay_ok` true only if Crucible scenarios passed on the same build. Write `steps.json`:
```json
{"steps":[{"label":"50","bots":50,"host_csv":"step_50_host.csv","ticklog":"step_50_ticks.log","perf":"step_50_perf.jsonl","gameplay_ok":true}]}
```
```bash
python -m hearthcore.atlas steps --steps steps.json
```
A step is flagged invalid if windows are under 10 minutes, fewer than 3 tick samples, swap-out occurred, or `gameplay_ok` is missing/false. Then 400 and 1000 only if 200 is valid and p99 tick stays under 600 ms; those are targets to investigate, not promises.

## Step 3: A/B for one change
Same scenario, same seed, baseline vs candidate build, at least 3 repeats each. Compare tick p99/max and Crucible results. Only report a gain with the raw files attached.

## What each result is labelled
Step 0/1/2: NATIVE-MEASUREMENT of the Acer only. Gameplay claims need Crucible evidence on top.
