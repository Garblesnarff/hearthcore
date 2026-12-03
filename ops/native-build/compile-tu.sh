#!/usr/bin/env bash
# Thin wrapper: syntax-check one C++ file with the real worldserver flags.
exec python3 "$(dirname "${BASH_SOURCE[0]}")/compile-tu.py" "$@"
