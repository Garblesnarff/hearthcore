#!/usr/bin/env bash
# Stops the automatic Ubuntu update from freezing the game server (#367).
#   sudo bash ops/host/calm-updates.sh          apply
#   sudo bash ops/host/calm-updates.sh --undo   remove everything this script added
#
# What it does:
#   1. The daily update runs at 04:20, between the two guild windows, and does not catch up later in the day.
#   2. The update gets low CPU, disk and memory priority. MemoryHigh only slows it down; MemoryMax is not used, because
#      it could kill the updater in the middle of a package.
#   3. Docker and containerd are left out of the automatic update, because that can restart the game server.
#      Update those two by hand, with the server stopped.
set -euo pipefail

ROOT="${CALM_UPDATES_ROOT:-}"   # only for the test: write below this folder and do not call systemctl
TIMER="$ROOT/etc/systemd/system/apt-daily-upgrade.timer.d/hearthcore.conf"
SERVICE="$ROOT/etc/systemd/system/apt-daily-upgrade.service.d/hearthcore.conf"
APT="$ROOT/etc/apt/apt.conf.d/52hearthcore-no-docker"

if [[ -z "$ROOT" && $EUID -ne 0 ]]; then
    echo "Please start this with sudo." >&2
    exit 1
fi

reload() {
    [[ -n "$ROOT" ]] && return 0
    systemctl daemon-reload
    systemctl restart apt-daily-upgrade.timer
    systemctl list-timers apt-daily-upgrade.timer --no-pager
}

if [[ "${1:-}" == "--undo" ]]; then
    rm -f "$TIMER" "$SERVICE" "$APT"
    reload
    echo "DONE: the normal update settings are back."
    exit 0
fi

mkdir -p "$(dirname "$TIMER")" "$(dirname "$SERVICE")" "$(dirname "$APT")"
cat >"$TIMER" <<'CONF'
[Timer]
OnCalendar=
OnCalendar=*-*-* 04:20:00
RandomizedDelaySec=0
Persistent=false
CONF
cat >"$SERVICE" <<'CONF'
[Service]
Nice=19
IOSchedulingClass=idle
CPUQuota=30%
MemoryHigh=512M
CONF
cat >"$APT" <<'CONF'
Unattended-Upgrade::Package-Blacklist { "docker\.io$"; "containerd$"; };
CONF
reload
echo "DONE: updates now run at 04:20 with low priority, and Docker is not updated automatically."
