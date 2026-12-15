#!/usr/bin/env bash
# Unattended Deadmines lab run driver (#308 N8).
# Runs N back-to-back lab runs on fixture F284-lab18 under a scenario slug, dumps each attempt per
# docs/crucible/DUMP_ROUTE.md (events.tsv, counters.tsv, dump.json), runs crucible check-run &
# summarize-run on each run's isolated Playerbots.log slice, and optionally posts the per-run table
# to a GitHub issue.
set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCENARIO=""
MAX_RUNS=3
CUTOFF_HHMM=""
OUT_DIR=""
HEALER_GUID=1671
MAX_WIPES=2
LOG_UTC_OFFSET=-360
POST_ISSUE=""
REPO_SLUG="Garblesnarff/hearthcore"
PLOG="${PLAYERBOTS_LOG:-$HOME/AzerothCore/azerothcore-wotlk/env/dist/logs/Playerbots.log}"
CONSOLE_SH="${WORLDSERVER_CONSOLE_SH:-$HOME/companion-tests/task-20261209/console.sh}"
DRY_RUN=0

usage() {
  cat <<'EOF'
Usage: ops/lab_run_driver.sh --scenario <slug> [options]

Options:
  --scenario <slug>       Required. Lowercase telemetry scenario_id matching ^[a-z0-9_.-]{3,64}$
  --runs <N>              Number of back-to-back runs (default: 3)
  --cutoff <HHMM>         Optional local HHMM cutoff; stops before starting a new run once >= HHMM and < 0600
  --out-dir <DIR>         Output directory (default: runtime/lab-runs/<scenario>)
  --healer-guid <GUID>    Healer GUID for summarize-run (default: 1671)
  --max-wipes <N>         Wipe limit for check-run (default: 2)
  --log-utc-offset <MIN>  UTC offset in minutes for summarize-run (default: -360)
  --post-issue <NUM>      Optional GitHub issue number to post each run's summary via gh
  --repo <owner/name>     GitHub repo for --post-issue (default: Garblesnarff/hearthcore)
  --dry-run               Validate arguments, print execution plan, and exit 0
  -h, --help              Show this help
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --scenario)       SCENARIO="${2:-}"; shift 2 ;;
    --runs)           MAX_RUNS="${2:-}"; shift 2 ;;
    --cutoff)         CUTOFF_HHMM="${2:-}"; shift 2 ;;
    --out-dir)        OUT_DIR="${2:-}"; shift 2 ;;
    --healer-guid)    HEALER_GUID="${2:-}"; shift 2 ;;
    --max-wipes)      MAX_WIPES="${2:-}"; shift 2 ;;
    --log-utc-offset) LOG_UTC_OFFSET="${2:-}"; shift 2 ;;
    --post-issue)     POST_ISSUE="${2:-}"; shift 2 ;;
    --repo)           REPO_SLUG="${2:-}"; shift 2 ;;
    --dry-run)        DRY_RUN=1; shift ;;
    -h|--help)        usage; exit 0 ;;
    *)                echo "ERROR: unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [ -z "$SCENARIO" ]; then
  echo "ERROR: --scenario is required" >&2
  exit 2
fi
if ! printf '%s' "$SCENARIO" | grep -Eq '^[a-z0-9_.-]{3,64}$'; then
  echo "ERROR: --scenario '$SCENARIO' must match ^[a-z0-9_.-]{3,64}$ (lowercase only)" >&2
  exit 2
fi
if ! printf '%s' "$MAX_RUNS" | grep -Eq '^[1-9][0-9]*$'; then
  echo "ERROR: --runs '$MAX_RUNS' must be a positive integer" >&2
  exit 2
fi
if [ -n "$CUTOFF_HHMM" ] && ! printf '%s' "$CUTOFF_HHMM" | grep -Eq '^[0-2][0-9][0-5][0-9]$'; then
  echo "ERROR: --cutoff '$CUTOFF_HHMM' must be HHMM (e.g. 0215)" >&2
  exit 2
fi
if [ -z "$OUT_DIR" ]; then
  OUT_DIR="$REPO_ROOT/runtime/lab-runs/$SCENARIO"
fi

if [ "$DRY_RUN" = 1 ]; then
  echo "DRY_RUN scenario=$SCENARIO runs=$MAX_RUNS cutoff=${CUTOFF_HHMM:-none} out_dir=$OUT_DIR healer_guid=$HEALER_GUID max_wipes=$MAX_WIPES post_issue=${POST_ISSUE:-none}"
  exit 0
fi

mkdir -p "$OUT_DIR"
NAMES="Proofwarden Proofmend Proofshot Proofhex Proofblade"

log() { echo "$(date -Is) $*" | tee -a "$OUT_DIR/driver.log"; }
q()  { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" -N -e \"$1\" 2>/dev/null"; }
qb() { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" --batch -e \"$1\" 2>/dev/null"; }
qt() { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" -t -e \"$1\" 2>/dev/null"; }
humans() { q "SELECT COUNT(*) FROM acore_characters.characters c JOIN acore_auth.account a ON a.id=c.account WHERE c.online=1 AND a.username NOT LIKE 'RNDBOT%' AND a.username NOT REGEXP '^(PARTY|GUILD|DUNGEONLAB)[0-9]*\\\$'"; }
labonline() { q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1"; }
running() { [ "$(docker inspect ac-worldserver -f '{{.State.Status}}' 2>/dev/null)" = running ]; }
con() { "$CONSOLE_SH" "$1" >/dev/null 2>&1; sleep 2; }
shift_to() { q "UPDATE acore_characters.companion_schedule SET days_mask=$1 WHERE shift_group='dungeon-lab'"; con ".companion schedule reload"; }
stop() { log "$1, STOP"; shift_to 0; exit 1; }
wait_lab() { for _ in $(seq 1 $(( $2 * 4 ))); do [ "$(labonline)" = "$1" ] && return 0; sleep 15; done; return 1; }
fixture_ok() {
  [ "$(q "SELECT COUNT(*) FROM acore_characters.characters c WHERE c.guid BETWEEN 1670 AND 1674 AND c.level=18 AND c.xp=0 AND EXISTS (SELECT 1 FROM acore_characters.character_talent t WHERE t.guid=c.guid)")" = 5 ]
}
roster() {
  qt "SELECT c.guid,c.name,c.level,c.xp,c.online,c.map,c.zone,c.money,(SELECT COUNT(*) FROM acore_characters.character_talent t WHERE t.guid=c.guid) talent_rows FROM acore_characters.characters c WHERE c.guid BETWEEN 1670 AND 1674;
      SELECT ci.guid owner, ci.slot, ii.itemEntry FROM acore_characters.character_inventory ci JOIN acore_characters.item_instance ii ON ii.guid=ci.item WHERE ci.guid BETWEEN 1670 AND 1674 AND ci.bag=0 AND ci.slot<19 ORDER BY ci.guid, ci.slot;"
}
past_cutoff() {
  [ -n "$CUTOFF_HHMM" ] || return 1
  local now_hhmm
  now_hhmm=$(date +%H%M)
  [ "$now_hhmm" -ge "$CUTOFF_HHMM" ] && [ "$now_hhmm" -lt 0600 ]
}

log "driver start (scenario=$SCENARIO runs=$MAX_RUNS cutoff=${CUTOFF_HHMM:-none} fixture=F284-lab18)"
for n in $(seq 1 "$MAX_RUNS"); do
  if past_cutoff; then
    log "run $n: past cutoff $CUTOFF_HHMM ($(date +%H:%M)), stopping cleanly before starting new run"
    break
  fi
  waited=0
  while ! running || [ "$(humans)" != 0 ]; do
    running || stop "run $n: server not running"
    [ $waited -ge 60 ] && stop "run $n: human stayed online 60 min"
    log "run $n: human online ($(humans)), waiting"; sleep 60; waited=$((waited+1))
  done
  if [ "$(labonline)" = 0 ]; then
    for g in $NAMES; do con ".revive $g"; con ".tele name $g Stormwind"; done
  fi
  shift_to 127
  wait_lab 5 15 || stop "run $n: the 5 lab bots did not log in within 15 min (online=$(labonline))"
  sleep 60
  con ".saveall"; sleep 5
  fixture_ok || { roster > "$OUT_DIR/run$n-roster-fixturefail.txt"; stop "run $n: fixture check failed (level/xp/talents)"; }
  grep -a -q "owner 'Labnoowner' state=unresolved_assignment" "$PLOG" || stop "run $n: XP-cap lock line not found"
  log "run $n: fixture OK (level 18, xp 0, talents); humans online at start=$(humans)"
  roster > "$OUT_DIR/run$n-roster-before.txt"

  plog_start_bytes=$(stat -c%s "$PLOG" 2>/dev/null || echo 0)
  ok=0; for _ in 1 2 3; do
    con ".companion telemetry begin $SCENARIO $n"
    tail -c 3000000 "$PLOG" | grep -a -q "telemetry begin scenario=$SCENARIO attempt=$n" && { ok=1; break; }
  done
  [ $ok = 1 ] || stop "run $n: telemetry begin did not take"

  opp=$(q "INSERT INTO acore_characters.companion_opportunities (schema_version,revision,kind,creator_guid,faction,guild_id,dungeon_map_id,difficulty,roles_json,state,created_at,recruit_until,estimated_minutes,group_guid,outcome_reason,is_shadow,lfg_dungeon_id,native_queue_id,native_proposal_id,native_run_id,correlation_key) VALUES (1,1,'dungeon_run',1670,'alliance',6,36,0,'{\\\"damage\\\":3,\\\"healer\\\":1,\\\"tank\\\":1}','assembling',UNIX_TIMESTAMP(),UNIX_TIMESTAMP()+1800,45,0,'',0,6,'',0,'',''); SELECT LAST_INSERT_ID();")
  q "UPDATE acore_characters.companion_opportunities SET correlation_key=CONCAT('opp:',id,':rev1') WHERE id=$opp;
     INSERT INTO acore_characters.companion_opportunity_interests (opportunity_id,opportunity_revision,persona_id,character_guid,role,state,reason_code,available_until,reserved_until,created_at,updated_at) VALUES
     ($opp,1,'per_proofwarden',1670,'tank','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP()),
     ($opp,1,'per_proofmend',1671,'healer','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP()),
     ($opp,1,'per_proofshot',1672,'damage','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP()),
     ($opp,1,'per_proofhex',1673,'damage','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP()),
     ($opp,1,'per_proofblade',1674,'damage','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP());"
  log "run $n: telemetry $SCENARIO attempt $n begun, opportunity #$opp inserted"
  echo "$opp" > "$OUT_DIR/run$n-opp"

  st=""; formed=0; qsince=0
  for _ in $(seq 1 240); do
    row=$(q "SELECT state, group_guid, IF(native_queue_id='','-',native_queue_id), native_proposal_id FROM acore_characters.companion_opportunities WHERE id=$opp")
    read -r st gg nq np <<< "$row"
    case "$st" in completed|aborted|cancelled|expired|failed|drained) break ;; esac
    running || stop "run $n: server stopped during the run"
    if [ "${gg:-0}" != 0 ] || [ "${np:-0}" != 0 ]; then
      [ $formed = 0 ] && log "run $n: proposal/group seen (proposal=$np group=$gg)"; formed=1
    fi
    if [ $formed = 0 ] && [ "${nq:--}" != "-" ] && [ $qsince = 0 ]; then
      qsince=$(date +%s); log "run $n: all five confirmed queued ($nq)"
    fi
    if [ $formed = 0 ] && [ $qsince != 0 ] && [ $(( $(date +%s) - qsince )) -ge 600 ]; then
      q "UPDATE acore_characters.companion_opportunities SET state='cancelled', outcome_reason='operator_no_proposal_10min' WHERE id=$opp AND state='assembling'"
      log "run $n: no proposal 10 min after all five queued, opportunity #$opp cancelled"; st=cancelled; break
    fi
    sleep 30
  done

  reason=$(q "SELECT outcome_reason FROM acore_characters.companion_opportunities WHERE id=$opp")
  log "run $n: humans online at end=$(humans); opportunity #$opp final state=$st reason=$reason"
  sleep 60
  ok=0; for _ in 1 2 3; do
    con ".companion telemetry end"; sleep 5
    [ "$(q "SELECT COUNT(*) FROM acore_characters.companion_telemetry_events WHERE scenario_id='$SCENARIO' AND attempt_id=$n AND event_type='run_end'")" != 0 ] && { ok=1; break; }
  done
  [ $ok = 1 ] || log "run $n: WARNING run_end row not found after 3 tries"
  con ".saveall"; sleep 5
  roster > "$OUT_DIR/run$n-roster-after.txt"
  log "run $n: telemetry ended"

  # Dump per docs/crucible/DUMP_ROUTE.md
  DUMP_DIR="$OUT_DIR/dump-${SCENARIO}-${n}"
  rm -rf "$DUMP_DIR"
  mkdir -p "$DUMP_DIR"
  qb "SELECT id, scenario_id, attempt_id, seq, ts_ms, event_type, guid, group_id, instance_id, map_id, val_a, val_b, detail, x, y, z FROM acore_characters.companion_telemetry_events WHERE scenario_id = '$SCENARIO' AND attempt_id = $n ORDER BY seq" > "$DUMP_DIR/events.tsv"
  qb "SELECT scenario_id, attempt_id, guid, counter_key, value FROM acore_characters.companion_telemetry_counters WHERE scenario_id = '$SCENARIO' AND attempt_id = $n ORDER BY guid, counter_key" > "$DUMP_DIR/counters.tsv"
  PYTHONPATH="$REPO_ROOT" python3 -m hearthcore.crucible dump-sidecar "$DUMP_DIR" \
    --scenario-id "$SCENARIO" --attempt "$n" --dumped-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
    >> "$OUT_DIR/driver.log" 2>&1 || log "run $n: WARNING dump-sidecar failed"

  # Slice Playerbots.log and run crucible check-run + summarize-run
  plog_end_bytes=$(stat -c%s "$PLOG" 2>/dev/null || echo 0)
  if [ "$plog_end_bytes" -gt "$plog_start_bytes" ]; then
    tail -c "+$((plog_start_bytes + 1))" "$PLOG" | head -c "$((plog_end_bytes - plog_start_bytes))" > "$OUT_DIR/run${n}-playerbots.log"
  else
    : > "$OUT_DIR/run${n}-playerbots.log"
  fi
  gather_blocked=$(grep -ac "coop dungeon gather blocked" "$OUT_DIR/run${n}-playerbots.log" || true)
  echo "$gather_blocked" > "$OUT_DIR/run${n}-gather-blocked.txt"

  PYTHONPATH="$REPO_ROOT" python3 -m hearthcore.crucible check-run "$DUMP_DIR" \
    --max-wipes "$MAX_WIPES" --log "$OUT_DIR/run${n}-playerbots.log" \
    > "$OUT_DIR/run${n}-check.md" 2>&1 || true
  PYTHONPATH="$REPO_ROOT" python3 -m hearthcore.crucible summarize-run "$DUMP_DIR" \
    --log "$OUT_DIR/run${n}-playerbots.log" --healer "$HEALER_GUID" --log-utc-offset-minutes "$LOG_UTC_OFFSET" \
    > "$OUT_DIR/run${n}-summary.md" 2>&1 || true
  log "RUN_COMPLETE $n state=$st reason=$reason gather_blocked=$gather_blocked dump=$DUMP_DIR"

  if [ -n "$POST_ISSUE" ] && command -v gh >/dev/null 2>&1; then
    {
      echo "**Lab run \`$SCENARIO\` #$n** (opp \`#$opp\`, state=\`$st\`, reason=\`$reason\`, \`coop dungeon gather blocked\`=$gather_blocked)"
      echo ""
      cat "$OUT_DIR/run${n}-summary.md"
      echo ""
      cat "$OUT_DIR/run${n}-check.md"
    } | gh issue comment "$POST_ISSUE" -R "$REPO_SLUG" --body-file - >> "$OUT_DIR/driver.log" 2>&1 || \
      log "run $n: WARNING gh issue comment #$POST_ISSUE failed"
  fi

  shift_to 0
  wait_lab 0 15 || stop "run $n: the lab bots did not log out within 15 min"
  [ "$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND level=18")" = 5 ] || \
    stop "run $n: a lab bot is no longer level 18 (XP lock failed)"
  log "run $n: lab bots offline, still level 18 (xp: $(q "SELECT GROUP_CONCAT(xp) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674"))"
  [ "$n" -lt "$MAX_RUNS" ] && sleep 120
done
log "driver DONE"
echo DONE > "$OUT_DIR/done"
