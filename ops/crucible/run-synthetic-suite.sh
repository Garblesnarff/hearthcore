#!/usr/bin/env bash
# Runs the whole SYNTHETIC Crucible suite and one baseline-vs-candidate demo into a temp directory.
# Safe anywhere: no network, no database, no game server. Output is labelled SYNTHETIC.
set -euo pipefail
root=$(cd "$(dirname "$0")/../.." && pwd)
out=${1:-$(mktemp -d)}
cd "$root"
python3 -m hearthcore.crucible validate experiments/scenarios
python3 -m hearthcore.crucible suite experiments/scenarios --out "$out" > "$out/suite.json"
python3 -c "import json,sys;print(json.load(open(sys.argv[1]))['counts'])" "$out/suite.json"
python3 -m hearthcore.crucible compare experiments/scenarios/perf-population-sweep.json \
    --candidate-profile experiments/profiles/candidate-faster.json --n 5 > "$out/compare.json"
python3 -c "import json,sys;d=json.load(open(sys.argv[1]));print(d['banner']);print(d['notice'])" "$out/compare.json"
for b in "$out"/*/*/; do python3 -m hearthcore.crucible bundle-validate "$b" >/dev/null || { echo "BAD BUNDLE $b"; exit 1; }; done
echo "bundles written to $out (all verified)"
