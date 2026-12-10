#!/usr/bin/env bash
# CI helper: install apt packages with retries.
#
# Why: `apt-get update` can exit 0 after a failed index download. The install that follows then fails with
# "E: Unable to locate package ...", and a job goes red for a reason that is not in the code (seen on master on
# 2026-12-10 in the native syntax gate, and on a push run of the tests job). So the update and the install are
# retried together.
#
# Usage: ops/ci/apt_install.sh [--no-recommends] <package> [<package> ...]
# Env:   APT_INSTALL_ATTEMPTS (default 4), APT_INSTALL_SLEEP seconds between attempts, doubled each time (default 10),
#        APT_INSTALL_SUDO (default "sudo"; set to "" when already root).
set -u

recommends=()
if [ "${1:-}" = "--no-recommends" ]; then
    recommends=(--no-install-recommends)
    shift
fi
if [ "$#" -eq 0 ]; then
    echo "usage: $0 [--no-recommends] <package> [<package> ...]" >&2
    exit 2
fi

attempts="${APT_INSTALL_ATTEMPTS:-4}"
pause="${APT_INSTALL_SLEEP:-10}"
sudo_cmd="${APT_INSTALL_SUDO-sudo}"

n=1
while :; do
    echo "apt_install: attempt ${n} of ${attempts}: $*"
    if ${sudo_cmd} apt-get update -qq -o Acquire::Retries=3 &&
       ${sudo_cmd} apt-get install -y -qq -o Acquire::Retries=3 "${recommends[@]}" "$@"; then
        echo "apt_install: ok on attempt ${n}"
        exit 0
    fi
    if [ "${n}" -ge "${attempts}" ]; then
        echo "apt_install: FAILED after ${attempts} attempts (a package index or mirror problem, not a code problem)" >&2
        exit 1
    fi
    echo "apt_install: attempt ${n} failed; retry in ${pause} s" >&2
    sleep "${pause}"
    pause=$((pause * 2))
    n=$((n + 1))
done
