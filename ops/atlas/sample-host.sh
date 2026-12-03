#!/usr/bin/env bash
# Atlas host sampler: records process CPU, memory, swap and pressure for one PID to a NEW CSV. READ-ONLY: it only
# reads /proc. It does not attach to, signal, renice or ptrace the process.
#
# Usage: ops/atlas/sample-host.sh <pid> <interval_s> <out.csv> [duration_s]
#   duration_s omitted or 0 = run until interrupted (Ctrl-C / kill of THIS script).
# Safety checks (adversarial review of #215):
#   * refuses to write into an existing file (no appending to an old capture; exit 2);
#   * the process name (/proc/PID/comm) must equal $ATLAS_EXPECT_COMM (default "worldserver"), else exit 2;
#   * the process start time (/proc/PID/stat field 22) is recorded and re-checked every sample: a different value
#     means the PID was reused or the server restarted: exit 4;
#   * the process disappearing is exit 5 (not a clean end); the window is then invalid.
# Exit: 0 duration elapsed, 2 bad usage/refused, 4 pid identity changed, 5 process ended early.
# Columns (header line is written once; a comment line records CLK_TCK, pid and start time):
#   epoch_s,cpu_ticks,rss_kb,threads,mem_avail_kb,swap_free_kb,pswpin,pswpout,psi_cpu_some_avg10,psi_mem_some_avg10,load1
# Docker note: for ac-worldserver run it on the HOST with the host PID (`docker top ac-worldserver` or
# `docker inspect -f '{{.State.Pid}}' ac-worldserver`).
set -euo pipefail
pid="${1:?pid}"; interval="${2:?interval_s}"; out="${3:?out.csv}"; duration="${4:-0}"
expect_comm="${ATLAS_EXPECT_COMM:-worldserver}"
[[ "$pid" =~ ^[0-9]+$ && "$pid" -gt 1 ]] || { echo "ERROR: pid must be an integer > 1" >&2; exit 2; }
[[ -r "/proc/$pid/stat" ]] || { echo "ERROR: cannot read /proc/$pid/stat" >&2; exit 2; }
[[ "$interval" =~ ^[0-9]+$ && "$interval" -ge 1 ]] || { echo "ERROR: interval_s must be an integer >= 1" >&2; exit 2; }
[[ "$duration" =~ ^[0-9]+$ ]] || { echo "ERROR: duration_s must be an integer" >&2; exit 2; }
if [[ -e "$out" ]]; then echo "ERROR: $out exists: samples are never appended to an old capture" >&2; exit 2; fi
comm="$(cat "/proc/$pid/comm" 2>/dev/null || true)"
[[ "$comm" == "$expect_comm" ]] || { echo "ERROR: pid $pid is '$comm', expected '$expect_comm'" >&2; exit 2; }
starttime_of() { sed 's/^.*) //' "/proc/$1/stat" 2>/dev/null | awk '{print $20}'; }
start_ticks="$(starttime_of "$pid")"
[[ -n "$start_ticks" ]] || { echo "ERROR: cannot read start time of pid $pid" >&2; exit 2; }
clk=$(getconf CLK_TCK)
( set -o noclobber; echo "# clk_tck=$clk pid=$pid starttime_ticks=$start_ticks comm=$comm sampler=hearthcore-atlas/2" > "$out" ) \
  || { echo "ERROR: cannot create $out exclusively" >&2; exit 2; }
echo "epoch_s,cpu_ticks,rss_kb,threads,mem_avail_kb,swap_free_kb,pswpin,pswpout,psi_cpu_some_avg10,psi_mem_some_avg10,load1" >> "$out"
start=$(date +%s)
while :; do
  now=$(date +%s)
  if [[ ! -r "/proc/$pid/stat" ]]; then echo "process $pid ended" >&2; echo "# process_ended epoch=$now" >> "$out"; exit 5; fi
  cur_ticks="$(starttime_of "$pid")"
  if [[ "$cur_ticks" != "$start_ticks" || "$(cat "/proc/$pid/comm" 2>/dev/null || true)" != "$expect_comm" ]]; then
    echo "pid $pid identity changed (reuse or restart)" >&2; echo "# pid_changed epoch=$now" >> "$out"; exit 4
  fi
  # /proc/PID/stat: comm may contain spaces; strip through the last ')' then fields are 3.. (state=1st)
  stat=$(sed 's/^.*) //' "/proc/$pid/stat")
  utime=$(echo "$stat" | awk '{print $12}')   # field 14 overall
  stime=$(echo "$stat" | awk '{print $13}')   # field 15 overall
  threads=$(echo "$stat" | awk '{print $18}') # field 20 overall
  rss=$(awk '/^VmRSS:/ {print $2}' "/proc/$pid/status" 2>/dev/null || true)
  avail=$(awk '/^MemAvailable:/ {print $2}' /proc/meminfo)
  swapfree=$(awk '/^SwapFree:/ {print $2}' /proc/meminfo)
  pswpin=$(awk '$1=="pswpin" {print $2}' /proc/vmstat)
  pswpout=$(awk '$1=="pswpout" {print $2}' /proc/vmstat)
  psi_cpu=$( [[ -r /proc/pressure/cpu ]] && awk '/^some/ {for(i=1;i<=NF;i++) if($i ~ /^avg10=/){sub("avg10=","",$i); print $i}}' /proc/pressure/cpu || echo "" )
  psi_mem=$( [[ -r /proc/pressure/memory ]] && awk '/^some/ {for(i=1;i<=NF;i++) if($i ~ /^avg10=/){sub("avg10=","",$i); print $i}}' /proc/pressure/memory || echo "" )
  load1=$(awk '{print $1}' /proc/loadavg)
  echo "$now,$((utime + stime)),${rss:-},${threads:-},${avail:-},${swapfree:-},${pswpin:-},${pswpout:-},${psi_cpu},${psi_mem},${load1}" >> "$out"
  if [[ "$duration" -gt 0 && $((now - start)) -ge "$duration" ]]; then break; fi
  sleep "$interval"
done
