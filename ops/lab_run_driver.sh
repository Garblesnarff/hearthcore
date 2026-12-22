#!/usr/bin/env bash
# Unattended Deadmines lab run driver (#308 N8).
# Runs N back-to-back lab runs on fixture F284-lab18 under a scenario slug, dumps each attempt per
# docs/crucible/DUMP_ROUTE.md (events.tsv, counters.tsv, dump.json), runs crucible check-run &
# summarize-run on each run's isolated Playerbots.log slice, and optionally posts the per-run table
# to a GitHub issue.
#
# Authorized SQL writes (exact list — enforced by tests/test_lab_run_driver.py):
#   1. UPDATE acore_characters.companion_schedule SET days_mask=$1 WHERE shift_group='dungeon-lab'
#   2. INSERT INTO acore_characters.companion_opportunities (...) VALUES (...,1670,'alliance',6,$MAP_ID,...,$LFG_DUNGEON_ID,...,'$corr_key')
#   3. UPDATE acore_characters.companion_opportunities SET correlation_key=... WHERE id=$opp
#   4. INSERT INTO acore_characters.companion_opportunity_interests (...) VALUES (...1670..1674...)
#   5. UPDATE acore_characters.companion_opportunities SET state='cancelled', outcome_reason='...' WHERE (id=$opp | correlation_key='$corr_key' AND creator_guid=1670) AND state IN (...)
set -u

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCENARIO=""
MAX_RUNS=3
CUTOFF_HHMM=""
OUT_DIR=""
MAP_ID=36
EXPECTED_LEVEL=""
HEALER_GUID=1671
PARTICIPANTS="1670,1671,1672,1673,1674"
MAX_WIPES=2
LOG_UTC_OFFSET=""
POST_ISSUE=""
REPO_SLUG="Garblesnarff/hearthcore"
PLOG="${PLAYERBOTS_LOG:-$HOME/AzerothCore/azerothcore-wotlk/env/dist/logs/Playerbots.log}"
LIVE_POS_JSON="${LAB_DRIVER_LIVE_POS_JSON:-$(dirname "$PLOG")/live_positions.json}"
CONSOLE_SH="${WORLDSERVER_CONSOLE_SH:-$HOME/companion-tests/task-20261209/console.sh}"
LOCK_FILE="${LAB_DRIVER_LOCK_FILE:-/tmp/hearthcore-lab-run-driver.lock}"
POLL_MAX=240
FAST_MODE=0
if [ "${LAB_DRIVER_TEST_MODE:-0}" = "1" ]; then
  echo "WARNING: LAB_DRIVER_TEST_MODE=1 active (test pacing overrides enabled)" >&2
  [ "${LAB_DRIVER_FAST:-0}" = "1" ] && FAST_MODE=1
  if [ -n "${LAB_DRIVER_POLL_MAX:-}" ] && [[ "${LAB_DRIVER_POLL_MAX}" =~ ^[1-9][0-9]*$ ]]; then
    POLL_MAX="${LAB_DRIVER_POLL_MAX}"
  fi
fi
DRY_RUN=0

# Optional test-only fast pacing (only honoured when LAB_DRIVER_TEST_MODE=1).
do_sleep() {
  if [ "$FAST_MODE" = "1" ]; then
    return 0
  fi
  sleep "$1"
}

utc_offset_minutes() {
  local z sign hh mm
  z=$(date +%z)
  sign="${z:0:1}"
  hh=$((10#${z:1:2}))
  mm=$((10#${z:3:2}))
  if [ "$sign" = "-" ]; then
    echo "$(( -(hh * 60 + mm) ))"
  else
    echo "$(( hh * 60 + mm ))"
  fi
}

usage() {
  cat <<'EOF'
Usage: ops/lab_run_driver.sh --scenario <slug> [options]

Options:
  --scenario <slug>       Required. Lowercase telemetry scenario_id matching ^[a-z0-9][a-z0-9_.-]{2,63}$
  --runs <N>              Number of back-to-back runs (default: 3)
  --map <36|34>           Dungeon map id: 36=Deadmines (default), 34=The Stockade
  --level <N>             Expected lab-bot level (default: 18 for map 36, 24 for map 34)
  --cutoff <HHMM>         Optional local HHMM (0000-2359) cutoff; next occurrence in epoch seconds
  --out-dir <DIR>         Output directory (default: runtime/lab-runs/<scenario>)
  --healer-guid <GUID>    Healer GUID for summarize-run (default: 1671)
  --max-wipes <N>         Wipe limit for check-run (default: 2)
  --log-utc-offset <MIN>  UTC offset in minutes for summarize-run (default: auto from date +%z)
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
    --map)            MAP_ID="${2:-}"; shift 2 ;;
    --level)          EXPECTED_LEVEL="${2:-}"; shift 2 ;;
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

# Strict anchored validation (rejects embedded newlines and shell/SQL metacharacters).
if [ -z "$SCENARIO" ] || [[ ! "$SCENARIO" =~ ^[a-z0-9][a-z0-9_.-]{2,63}$ ]]; then
  echo "ERROR: --scenario '$SCENARIO' must match ^[a-z0-9][a-z0-9_.-]{2,63}$ (lowercase, no newlines)" >&2
  exit 2
fi
if [[ ! "$MAX_RUNS" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: --runs '$MAX_RUNS' must be a positive integer" >&2
  exit 2
fi
case "$MAP_ID" in
  36)
    LFG_DUNGEON_ID=6
    ROUTE_NAME="deadmines"
    [ -z "$EXPECTED_LEVEL" ] && EXPECTED_LEVEL=18
    FIXTURE_ID="F284-lab${EXPECTED_LEVEL}"
    ;;
  34)
    LFG_DUNGEON_ID=12
    ROUTE_NAME="stockade"
    [ -z "$EXPECTED_LEVEL" ] && EXPECTED_LEVEL=24
    FIXTURE_ID="F34-lab${EXPECTED_LEVEL}"
    ;;
  *)
    echo "ERROR: --map '$MAP_ID' is unsupported (allowed: 36=Deadmines, 34=The Stockade)" >&2
    exit 2
    ;;
esac
if [[ ! "$EXPECTED_LEVEL" =~ ^[1-9][0-9]*$ ]] || [ "$EXPECTED_LEVEL" -lt 15 ] || [ "$EXPECTED_LEVEL" -gt 34 ]; then
  echo "ERROR: --level '$EXPECTED_LEVEL' must be an integer between 15 and 34" >&2
  exit 2
fi
if [[ ! "$HEALER_GUID" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: --healer-guid '$HEALER_GUID' must be a positive integer" >&2
  exit 2
fi
if [[ ! "$MAX_WIPES" =~ ^[0-9]+$ ]]; then
  echo "ERROR: --max-wipes '$MAX_WIPES' must be a non-negative integer" >&2
  exit 2
fi
if [ -n "$POST_ISSUE" ] && [[ ! "$POST_ISSUE" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: --post-issue '$POST_ISSUE' must be a positive integer" >&2
  exit 2
fi
if [[ ! "$REPO_SLUG" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]]; then
  echo "ERROR: --repo '$REPO_SLUG' must match owner/name" >&2
  exit 2
fi
if [ -n "$CUTOFF_HHMM" ] && [[ ! "$CUTOFF_HHMM" =~ ^([01][0-9]|2[0-3])[0-5][0-9]$ ]]; then
  echo "ERROR: --cutoff '$CUTOFF_HHMM' must be HHMM with hour 00-23 and minute 00-59" >&2
  exit 2
fi
if [ -z "$LOG_UTC_OFFSET" ]; then
  LOG_UTC_OFFSET="$(utc_offset_minutes)"
fi
if [[ ! "$LOG_UTC_OFFSET" =~ ^-?[0-9]+$ ]]; then
  echo "ERROR: --log-utc-offset '$LOG_UTC_OFFSET' must be an integer" >&2
  exit 2
fi
if [ -z "$OUT_DIR" ]; then
  OUT_DIR="$REPO_ROOT/runtime/lab-runs/$SCENARIO"
fi

# Compute next-occurrence epoch timestamp for --cutoff (works across midnight, e.g. 2330 -> 0215).
CUTOFF_EPOCH=0
if [ -n "$CUTOFF_HHMM" ]; then
  now_epoch=$(date +%s)
  ch="${CUTOFF_HHMM:0:2}"
  cm="${CUTOFF_HHMM:2:2}"
  today_ymd=$(date -d "@$now_epoch" +%Y-%m-%d)
  CUTOFF_EPOCH=$(date -d "$today_ymd $ch:$cm:00" +%s)
  if [ "$CUTOFF_EPOCH" -le "$now_epoch" ]; then
    CUTOFF_EPOCH=$((CUTOFF_EPOCH + 86400))
  fi
fi

if [ "$DRY_RUN" = 1 ]; then
  echo "DRY_RUN scenario=$SCENARIO runs=$MAX_RUNS cutoff=${CUTOFF_HHMM:-none} cutoff_epoch=$CUTOFF_EPOCH out_dir=$OUT_DIR healer_guid=$HEALER_GUID max_wipes=$MAX_WIPES utc_offset=$LOG_UTC_OFFSET post_issue=${POST_ISSUE:-none} repo=$REPO_SLUG"
  exit 0
fi

mkdir -p "$OUT_DIR"
# Single-instance lock: prevent overlapping drivers.
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "ERROR: another lab_run_driver instance holds lock $LOCK_FILE" >&2
  exit 1
fi

NAMES="Proofwarden Proofmend Proofshot Proofhex Proofblade"
ACTIVE_OPP=""
TELEMETRY_OPEN=0
CLEANUP_ARMED=0
CLEANED_UP=0

log() { echo "$(date -Is) $*" | tee -a "$OUT_DIR/driver.log"; }
q()  { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" -N -e \"$1\" 2>/dev/null"; }
qb() { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" --batch -e \"$1\" 2>/dev/null"; }
qt() { docker exec ac-database sh -c "mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" -t -e \"$1\" 2>/dev/null"; }
require_uint() {
  local val="$1" label="$2"
  if [[ ! "$val" =~ ^[0-9]+$ ]]; then
    stop "DB query for $label returned non-integer ('$val')"
  fi
}
# LAB_DRIVER_ALLOWED_HUMAN_ACCOUNT (optional): one owner account that may stay online without blocking a run.
# Every other human account still blocks. Must be a plain account name (letters, digits, underscore).
ALLOWED_HUMAN_ACCOUNT="${LAB_DRIVER_ALLOWED_HUMAN_ACCOUNT:-}"
if [ -n "$ALLOWED_HUMAN_ACCOUNT" ] && ! [[ "$ALLOWED_HUMAN_ACCOUNT" =~ ^[A-Za-z0-9_]+$ ]]; then
  echo "ERROR: LAB_DRIVER_ALLOWED_HUMAN_ACCOUNT must be a plain account name" >&2; exit 2
fi
humans() { q "SELECT COUNT(*) FROM acore_characters.characters c JOIN acore_auth.account a ON a.id=c.account WHERE c.online=1 AND a.username NOT LIKE 'RNDBOT%' AND a.username NOT REGEXP '^(PARTY|GUILD|DUNGEONLAB)[0-9]*\\\$'${ALLOWED_HUMAN_ACCOUNT:+ AND a.username <> '$ALLOWED_HUMAN_ACCOUNT'}"; }
labonline() { q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND online=1"; }
running() { [ "$(docker inspect ac-worldserver -f '{{.State.Status}}' 2>/dev/null)" = running ]; }
con() { "$CONSOLE_SH" "$1" >/dev/null 2>&1; do_sleep 2; }
shift_to() { q "UPDATE acore_characters.companion_schedule SET days_mask=$1 WHERE shift_group='dungeon-lab'"; con ".companion schedule reload"; }
past_cutoff() { [ "$CUTOFF_EPOCH" -gt 0 ] && [ "$(date +%s)" -ge "$CUTOFF_EPOCH" ]; }

cleanup() {
  local rc=$?
  [ "$CLEANUP_ARMED" = 1 ] || return "$rc"
  [ "$CLEANED_UP" = 1 ] && return 0
  CLEANED_UP=1
  if [ -n "$ACTIVE_OPP" ]; then
    q "UPDATE acore_characters.companion_opportunities SET state='cancelled', outcome_reason='operator_driver_cleanup' WHERE id=$ACTIVE_OPP AND state IN ('assembling','active')" || true
    ACTIVE_OPP=""
  fi
  if [ "$TELEMETRY_OPEN" = 1 ]; then
    con ".companion telemetry end" || true
    TELEMETRY_OPEN=0
  fi
  shift_to 0 || true
  return $rc
}
trap 'log "signal received, cleaning up"; cleanup; exit 130' INT TERM
trap 'cleanup' EXIT

stop() { log "$1, STOP"; exit 1; }
wait_lab() {
  local want="$1" mins="$2" respect_cutoff="${3:-1}"
  for _ in $(seq 1 $(( mins * 4 ))); do
    [ "$(labonline)" = "$want" ] && return 0
    if [ "$respect_cutoff" = "1" ] && past_cutoff; then
      return 2
    fi
    do_sleep 15
  done
  return 1
}
fixture_ok() {
  [ "$(q "SELECT COUNT(*) FROM acore_characters.characters c WHERE c.guid BETWEEN 1670 AND 1674 AND c.level=$EXPECTED_LEVEL AND c.xp=0 AND EXISTS (SELECT 1 FROM acore_characters.character_talent t WHERE t.guid=c.guid)")" = 5 ]
}
roster() {
  qt "SELECT c.guid,c.name,c.level,c.xp,c.online,c.map,c.zone,c.money,(SELECT COUNT(*) FROM acore_characters.character_talent t WHERE t.guid=c.guid) talent_rows FROM acore_characters.characters c WHERE c.guid BETWEEN 1670 AND 1674;
      SELECT ci.guid owner, ci.slot, ii.itemEntry FROM acore_characters.character_inventory ci JOIN acore_characters.item_instance ii ON ii.guid=ci.item WHERE ci.guid BETWEEN 1670 AND 1674 AND ci.bag=0 AND ci.slot<19 ORDER BY ci.guid, ci.slot;"
}

# Refuse to start if any lab opportunity is already assembling/active (BEFORE arming cleanup so we never disturb it).
existing_opp=$(q "SELECT COUNT(*) FROM acore_characters.companion_opportunities WHERE creator_guid=1670 AND state IN ('assembling','active')")
require_uint "$existing_opp" "existing_opp"
if [ "$existing_opp" != "0" ]; then
  stop "refusing to start: $existing_opp lab opportunity already assembling/active"
fi
CLEANUP_ARMED=1

log "driver start (scenario=$SCENARIO runs=$MAX_RUNS map=$MAP_ID lfg=$LFG_DUNGEON_ID level=$EXPECTED_LEVEL cutoff=${CUTOFF_HHMM:-none} cutoff_epoch=$CUTOFF_EPOCH fixture=$FIXTURE_ID)"
HUMAN_ABORTED=0
for n in $(seq 1 "$MAX_RUNS"); do
  if past_cutoff; then
    log "run $n: past cutoff $CUTOFF_HHMM, stopping cleanly before starting new run"
    break
  fi

  # Refuse a (scenario, attempt) that already has telemetry rows (fail closed on empty/non-numeric).
  existing_rows=$(q "SELECT COUNT(*) FROM acore_characters.companion_telemetry_events WHERE scenario_id='$SCENARIO' AND attempt_id=$n")
  require_uint "$existing_rows" "existing_rows"
  if [ "$existing_rows" != "0" ]; then
    stop "run $n: scenario=$SCENARIO attempt=$n already has $existing_rows telemetry rows"
  fi

  waited=0
  while true; do
    running || stop "run $n: server not running"
    h_now=$(humans)
    require_uint "$h_now" "humans_online"
    [ "$h_now" = "0" ] && break
    if past_cutoff; then
      log "run $n: past cutoff while waiting for 0 humans, stopping cleanly"
      break 2
    fi
    [ $waited -ge 60 ] && stop "run $n: human stayed online 60 min"
    log "run $n: human online ($h_now), waiting"; do_sleep 60; waited=$((waited+1))
  done

  plog_boot_bytes=$(stat -c%s "$PLOG" 2>/dev/null || echo 0)
  if [ "$(labonline)" = 0 ]; then
    for g in $NAMES; do con ".revive $g"; con ".tele name $g Stormwind"; done
  fi
  shift_to 127
  wait_lab 5 15 1
  wrc=$?
  if [ "$wrc" = 2 ]; then
    log "run $n: past cutoff while waiting for lab login, stopping cleanly"
    break
  elif [ "$wrc" != 0 ]; then
    stop "run $n: the 5 lab bots did not log in within 15 min (online=$(labonline))"
  fi
  do_sleep 60
  con ".saveall"; do_sleep 5
  fixture_ok || { roster > "$OUT_DIR/run$n-roster-fixturefail.txt"; stop "run $n: fixture check failed (level/xp/talents)"; }
  # Verify XP-cap fail-closed lock: prefer live_positions.json (updated every 3s from live worldserver memory;
  # Playerbots.log deduplicates the Labnoowner transition once per server boot).
  xp_lock_ok=0
  if [ -f "$LIVE_POS_JSON" ]; then
    if python3 - "$LIVE_POS_JSON" <<'PYEOF'
import json, os, sys, time
path = sys.argv[1]
now = time.time()
st = os.stat(path)
if abs(now - st.st_mtime) > 30:
    sys.exit(1)
d = json.load(open(path, encoding="utf-8"))
t = d.get("t")
if not isinstance(t, (int, float)) or abs(now - float(t)) > 30:
    sys.exit(1)
by_g = {u.get("g"): u for u in d.get("units", [])}
ok = all(
    g in by_g and by_g[g].get("xp_fail_closed") is True and by_g[g].get("xp_eligible") is False
    for g in (1670, 1671, 1672, 1673, 1674)
)
sys.exit(0 if ok else 1)
PYEOF
    then
      xp_lock_ok=1
    fi
  elif tail -c "+$((plog_boot_bytes + 1))" "$PLOG" 2>/dev/null | grep -a -q "owner 'Labnoowner' state=unresolved_assignment"; then
    xp_lock_ok=1
  fi
  if [ "$xp_lock_ok" != 1 ]; then
    stop "run $n: XP-cap fail-closed lock check failed (live_positions.json / Playerbots.log)"
  fi
  log "run $n: fixture OK (level $EXPECTED_LEVEL, xp 0, talents); humans online at start=$(humans)"
  roster > "$OUT_DIR/run$n-roster-before.txt"

  plog_start_bytes=$(stat -c%s "$PLOG" 2>/dev/null || echo 0)
  ok=0; for _ in 1 2 3; do
    con ".companion telemetry begin $SCENARIO $n"
    if tail -c "+$((plog_start_bytes + 1))" "$PLOG" 2>/dev/null | grep -a -q "telemetry begin scenario=$SCENARIO attempt=$n"; then
      ok=1; TELEMETRY_OPEN=1; break
    fi
  done
  [ $ok = 1 ] || stop "run $n: telemetry begin did not take"

  corr_key="lab:${SCENARIO}:run${n}:pid$$:$(date +%s)"
  opp=$(q "INSERT INTO acore_characters.companion_opportunities (schema_version,revision,kind,creator_guid,faction,guild_id,dungeon_map_id,difficulty,roles_json,state,created_at,recruit_until,estimated_minutes,group_guid,outcome_reason,is_shadow,lfg_dungeon_id,native_queue_id,native_proposal_id,native_run_id,correlation_key) VALUES (1,1,'dungeon_run',1670,'alliance',6,$MAP_ID,0,'{\\\"damage\\\":3,\\\"healer\\\":1,\\\"tank\\\":1}','assembling',UNIX_TIMESTAMP(),UNIX_TIMESTAMP()+1800,45,0,'',0,$LFG_DUNGEON_ID,'',0,'','$corr_key'); SELECT LAST_INSERT_ID();")
  if [[ ! "$opp" =~ ^[1-9][0-9]*$ ]]; then
    opp=$(q "SELECT id FROM acore_characters.companion_opportunities WHERE correlation_key='$corr_key' ORDER BY id DESC LIMIT 1")
  fi
  if [[ ! "$opp" =~ ^[1-9][0-9]*$ ]]; then
    q "UPDATE acore_characters.companion_opportunities SET state='cancelled', outcome_reason='driver_unreadable_id' WHERE correlation_key='$corr_key' AND creator_guid=1670 AND state IN ('assembling','proposed','queued','active')" >/dev/null || true
    stop "run $n: INSERT opportunity returned invalid id ('$opp'); orphan cancelled by correlation_key=$corr_key"
  fi
  ACTIVE_OPP="$opp"
  q "UPDATE acore_characters.companion_opportunities SET correlation_key=CONCAT('opp:',id,':rev1') WHERE id=$opp;
     INSERT INTO acore_characters.companion_opportunity_interests (opportunity_id,opportunity_revision,persona_id,character_guid,role,state,reason_code,available_until,reserved_until,created_at,updated_at) VALUES
     ($opp,1,'per_proofwarden',1670,'tank','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP()),
     ($opp,1,'per_proofmend',1671,'healer','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP()),
     ($opp,1,'per_proofshot',1672,'damage','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP()),
     ($opp,1,'per_proofhex',1673,'damage','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP()),
     ($opp,1,'per_proofblade',1674,'damage','accepted','',UNIX_TIMESTAMP()+7200,0,UNIX_TIMESTAMP(),UNIX_TIMESTAMP());"
  log "run $n: telemetry $SCENARIO attempt $n begun, opportunity #$opp inserted"
  echo "$opp" > "$OUT_DIR/run$n-opp"

  st=""; formed=0; qsince=0; entered_at=0; lead_seen=0; human_seen=0; timed_out=1
  no_tank_sec="${LAB_DRIVER_NO_TANK_ELECTED_SEC:-180}"
  for _ in $(seq 1 "$POLL_MAX"); do
    row=$(q "SELECT state, group_guid, IF(native_queue_id='','-',native_queue_id), native_proposal_id FROM acore_characters.companion_opportunities WHERE id=$opp")
    read -r st gg nq np <<< "$row"
    case "$st" in completed|aborted|cancelled|expired|failed|drained) timed_out=0; break ;; esac
    running || stop "run $n: server stopped during the run"
    h_poll=$(humans)
    require_uint "$h_poll" "humans_poll"
    if [ "$h_poll" != "0" ]; then
      if [ "$human_seen" = 0 ]; then
        human_seen=1
        log "run $n: human logged in mid-run (state=$st); marking human_online"
      fi
      if [ "$st" = "assembling" ]; then
        q "UPDATE acore_characters.companion_opportunities SET state='cancelled', outcome_reason='operator_human_online' WHERE id=$opp AND state IN ('assembling')"
        st="cancelled"
        timed_out=0
        break
      fi
      # If already active in dungeon, let the active run finish cleanly without kicking bots mid-fight.
    fi
    if [ "${gg:-0}" != 0 ] || [ "${np:-0}" != 0 ]; then
      [ $formed = 0 ] && log "run $n: proposal/group seen (proposal=$np group=$gg)"; formed=1
    fi
    if [ "$st" = "active" ] && [ $entered_at = 0 ]; then
      entered_at=$(date +%s)
    fi
    if [ $entered_at != 0 ] && [ $lead_seen = 0 ]; then
      if tail -c "+$((plog_start_bytes + 1))" "$PLOG" 2>/dev/null | grep -a -q "lead elected"; then
        lead_seen=1
      elif [ "$no_tank_sec" -gt 0 ] && [ $(( $(date +%s) - entered_at )) -ge "$no_tank_sec" ]; then
        q "UPDATE acore_characters.companion_opportunities SET state='cancelled', outcome_reason='no_tank_elected' WHERE id=$opp AND state IN ('assembling','active')"
        log "run $n: no lead elected within ${no_tank_sec}s after entry, opportunity #$opp cancelled (no_tank_elected)"
        st=cancelled; timed_out=0; break
      fi
    fi
    if [ $formed = 0 ] && [ "${nq:--}" != "-" ] && [ $qsince = 0 ]; then
      qsince=$(date +%s); log "run $n: all five confirmed queued ($nq)"
    fi
    if [ $formed = 0 ] && [ $qsince != 0 ] && [ $(( $(date +%s) - qsince )) -ge 600 ]; then
      q "UPDATE acore_characters.companion_opportunities SET state='cancelled', outcome_reason='operator_no_proposal_10min' WHERE id=$opp AND state IN ('assembling')"
      log "run $n: no proposal 10 min after all five queued, opportunity #$opp cancelled"; st=cancelled; timed_out=0; break
    fi
    do_sleep 30
  done

  if [ "$timed_out" = 1 ]; then
    q "UPDATE acore_characters.companion_opportunities SET state='cancelled', outcome_reason='operator_run_timeout' WHERE id=$opp AND state IN ('assembling','active')"
    ACTIVE_OPP=""
    stop "run $n: TIMEOUT after $POLL_MAX polls; opportunity #$opp cancelled"
  fi
  ACTIVE_OPP=""

  reason=$(q "SELECT outcome_reason FROM acore_characters.companion_opportunities WHERE id=$opp")
  log "run $n: humans online at end=$(humans) human_seen=$human_seen; opportunity #$opp final state=$st reason=$reason"
  do_sleep 60
  ok=0; for _ in 1 2 3; do
    con ".companion telemetry end"; do_sleep 5
    run_end_cnt=$(q "SELECT COUNT(*) FROM acore_characters.companion_telemetry_events WHERE scenario_id='$SCENARIO' AND attempt_id=$n AND event_type='run_end'")
    if [[ "$run_end_cnt" =~ ^[1-9][0-9]*$ ]]; then ok=1; break; fi
  done
  TELEMETRY_OPEN=0
  [ $ok = 1 ] || log "run $n: WARNING run_end row not found after 3 tries"
  con ".saveall"; do_sleep 5
  roster > "$OUT_DIR/run$n-roster-after.txt"
  log "run $n: telemetry ended"

  # Dump per docs/crucible/DUMP_ROUTE.md
  DUMP_DIR="$OUT_DIR/dump-${SCENARIO}-${n}"
  rm -rf "$DUMP_DIR"
  mkdir -p "$DUMP_DIR"
  dump_ok=1
  qb "SELECT id, scenario_id, attempt_id, seq, ts_ms, event_type, guid, group_id, instance_id, map_id, val_a, val_b, detail, x, y, z FROM acore_characters.companion_telemetry_events WHERE scenario_id = '$SCENARIO' AND attempt_id = $n ORDER BY seq" > "$DUMP_DIR/events.tsv" || dump_ok=0
  qb "SELECT scenario_id, attempt_id, guid, counter_key, value FROM acore_characters.companion_telemetry_counters WHERE scenario_id = '$SCENARIO' AND attempt_id = $n ORDER BY guid, counter_key" > "$DUMP_DIR/counters.tsv" || dump_ok=0
  if [ "$dump_ok" = 1 ]; then
    sidecar_args=(--scenario-id "$SCENARIO" --attempt "$n" --dumped-at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" --participants "$PARTICIPANTS")
    classes_csv=$(q "SELECT GROUP_CONCAT(CONCAT(guid, ':', class) ORDER BY guid SEPARATOR ',') FROM acore_characters.characters WHERE guid IN ($PARTICIPANTS)")
    if [[ "$classes_csv" =~ ^[0-9]+:[0-9]+(,[0-9]+:[0-9]+)*$ ]]; then
      sidecar_args+=(--classes "$classes_csv")
    fi
    if [ -n "$st" ]; then
      lifecycle_token="$st"
      [ -n "$reason" ] && lifecycle_token="$st ($reason)"
      sidecar_args+=(--lifecycle-state "$lifecycle_token")
    fi
    PYTHONPATH="$REPO_ROOT" python3 -m hearthcore.crucible dump-sidecar "$DUMP_DIR" \
      "${sidecar_args[@]}" \
      >> "$OUT_DIR/driver.log" 2>&1 || dump_ok=0
  fi

  # Slice Playerbots.log
  plog_end_bytes=$(stat -c%s "$PLOG" 2>/dev/null || echo 0)
  if [ "$plog_end_bytes" -gt "$plog_start_bytes" ]; then
    tail -c "+$((plog_start_bytes + 1))" "$PLOG" | head -c "$((plog_end_bytes - plog_start_bytes))" > "$OUT_DIR/run${n}-playerbots.log"
  else
    : > "$OUT_DIR/run${n}-playerbots.log"
  fi
  gather_blocked=$(grep -ac "coop dungeon gather blocked" "$OUT_DIR/run${n}-playerbots.log" || true)
  echo "$gather_blocked" > "$OUT_DIR/run${n}-gather-blocked.txt"

  verdict="DUMP_FAILED"
  if [ "$dump_ok" = 1 ]; then
    check_args=(--max-wipes "$MAX_WIPES" --participants "$PARTICIPANTS" --log "$OUT_DIR/run${n}-playerbots.log")
    [ "$human_seen" = 1 ] && check_args+=(--allow-humans-online)
    PYTHONPATH="$REPO_ROOT" python3 -m hearthcore.crucible check-run "$DUMP_DIR" "${check_args[@]}" \
      > "$OUT_DIR/run${n}-check.md" 2> "$OUT_DIR/run${n}-check.err"
    check_rc=$?
    case "$check_rc" in
      0) verdict="PASS" ;;
      1) verdict="FAIL" ;;
      2) verdict="UNKNOWN" ;;
      *) verdict="ERROR($check_rc)" ;;
    esac
    PYTHONPATH="$REPO_ROOT" python3 -m hearthcore.crucible summarize-run "$DUMP_DIR" \
      --participants "$PARTICIPANTS" --log "$OUT_DIR/run${n}-playerbots.log" \
      --healer "$HEALER_GUID" --log-utc-offset-minutes "$LOG_UTC_OFFSET" \
      > "$OUT_DIR/run${n}-summary.md" 2> "$OUT_DIR/run${n}-summary.err" || true
  fi
  log "RUN_COMPLETE $n state=$st reason=$reason verdict=$verdict human_seen=$human_seen gather_blocked=$gather_blocked dump=$DUMP_DIR"

  if [ "$dump_ok" = 1 ] && [ -n "$POST_ISSUE" ] && command -v gh >/dev/null 2>&1; then
    {
      echo "**Lab run \`$SCENARIO\` #$n** (opp \`#$opp\`, state=\`$st\`, reason=\`$reason\`, verdict=\`$verdict\`, human_seen=$human_seen, \`coop dungeon gather blocked\`=$gather_blocked)"
      echo ""
      cat "$OUT_DIR/run${n}-summary.md"
      echo ""
      cat "$OUT_DIR/run${n}-check.md"
    } | gh issue comment "$POST_ISSUE" -R "$REPO_SLUG" --body-file - >> "$OUT_DIR/driver.log" 2>&1 || \
      log "run $n: WARNING gh issue comment #$POST_ISSUE failed"
  fi

  shift_to 0
  # Logout wait MUST ignore cutoff so bots are always cleanly logged out.
  wait_lab 0 15 0 || stop "run $n: the lab bots did not log out within 15 min"
  [ "$(q "SELECT COUNT(*) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674 AND level=$EXPECTED_LEVEL")" = 5 ] || \
    stop "run $n: a lab bot is no longer level $EXPECTED_LEVEL (XP lock failed)"
  log "run $n: lab bots offline, still level $EXPECTED_LEVEL (xp: $(q "SELECT GROUP_CONCAT(xp) FROM acore_characters.characters WHERE guid BETWEEN 1670 AND 1674"))"
  if [ "$human_seen" = 1 ]; then
    HUMAN_ABORTED=1
    log "run $n: stopping driver because human logged in mid-run"
    break
  fi
  [ "$n" -lt "$MAX_RUNS" ] && do_sleep 120
done
if [ "$HUMAN_ABORTED" = 1 ]; then
  log "driver STOPPED (human_online)"
  exit 3
fi
log "driver DONE"
echo DONE > "$OUT_DIR/done"
