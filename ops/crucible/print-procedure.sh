#!/usr/bin/env bash
# Print the GM procedure for a native scenario (setup steps, marks, expected evidence). Changes nothing.
# Usage: print-procedure.sh <scenario_id>
set -euo pipefail
sid=${1:?scenario_id}
root=$(cd "$(dirname "$0")/../.." && pwd)
exec python3 -I - "$root" "$sid" <<'PY'
import json, sys
from pathlib import Path
root, sid = Path(sys.argv[1]), sys.argv[2]
p = root / "experiments" / "native" / "scenarios" / f"{sid}.json"
if not p.is_file():
    sys.exit(f"unknown scenario: {sid}")
s = json.loads(p.read_text())
print(f"# {s['title']}  ({sid})\n{s['description']}\n")
print("Config required on the staging server:")
for k, v in sorted(s["requires"]["config"].items()):
    print(f"  {k} = {v}")
print("\nCharacters (staging only):")
for c in s["initial_state"]["characters"]:
    print(f"  {c['name']}: level {c['level']} {c['class']} ({c['role']})")
print("\nProcedure (type in the worldserver console or as a GM):")
for i, step in enumerate(s["native"]["gm_setup"], 1):
    print(f"  {i}. {step}")
print("\nTelemetry this scenario needs:", ", ".join(s["native"]["telemetry_required"]))
print("Max duration:", s["max_duration_sec"], "s")
PY
