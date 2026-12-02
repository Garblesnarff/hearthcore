#!/usr/bin/env bash
# Atlas host sampler: records process CPU, memory, swap and pressure for one PID to a CSV. READ-ONLY: it only
# reads /proc. Safe to run beside a worldserver; it does not attach to, signal or ptrace the process.
#
# Usage: ops/atlas/sample-host.sh <pid> <interval_s> <out.csv> [duration_s]
#   duration_s omitted or 0 = run until interrupted (Ctrl-C / kill).
# Columns (header line is written once; a comment line records CLK_TCK):
#   epoch_s,cpu_ticks,rss_kb,threads,mem_avail_kb,swap_free_kb,pswpin,pswpout,psi_cpu_some_avg10,psi_mem_some_avg10,load1
# Docker note: for ac-worldserver run it on the HOST with the host PID (`docker top ac-worldserver` or
# `docker inspect -f '{{.State.Pid}}' ac-worldserver`). Cgroup-limited hosts: cpu_ticks is still process CPU.
set -euo pipefail
pid="${1:?pid}"; interval="${2:?interval_s}"; out="${3:?out.csv}"; duration="${4:-0}"
[[ -r "/proc/$pid/stat" ]] || { echo "ERROR: cannot read /proc/$pid/stat" >&2; exit 2; }
[[ "$interval" =~ ^[0-9]+$ && "$interval" -ge 1 ]] || { echo "ERROR: interval_s must be an integer >= 1" >&2; exit 2; }
clk=$(getconf CLK_TCK)
if [[ ! -e "$out" ]]; then
  echo "# clk_tck=$clk pid=$pid sampler=hearthcore-atlas/1" > "$out"
  echo "epoch_s,cpu_ticks,rss_kb,threads,mem_avail_kb,swap_free_kb,pswpin,pswpout,psi_cpu_some_avg10,psi_mem_some_avg10,load1" >> "$out"
fi
start=$(date +%s)
while :; do
  now=$(date +%s)
  [[ -r "/proc/$pid/stat" ]] || { echo "process $pid ended" >&2; break; }
  # /proc/PID/stat: comm may contain spaces; strip through the last ')' then fields are 3.. (state=1st)
  stat=$(sed 's/^.*) //' "/proc/$pid/stat")
  utime=$(echo "$stat" | awk '{print $12}')   # field 14 overall
  stime=$(echo "$stat" | awk '{print $13}')   # field 15 overall
  threads=$(echo "$stat" | awk '{print $18}') # field 20 overall
  rss=$(awk '/^VmRSS:/ {print $2}' "/proc/$pid/status")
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
