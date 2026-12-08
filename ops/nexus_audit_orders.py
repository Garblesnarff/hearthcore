#!/usr/bin/env python3
"""Read-only work-order provenance audit. Prints JSON; writes nothing to MySQL.

    python3 ops/nexus_audit_orders.py [--since-days 30]
Needs the usual HEARTHCORE database environment (same as `python -m hearthcore brain-tick`).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hearthcore.bridge import run_sql  # noqa: E402
from hearthcore.nexus_provenance import audit_from_sql  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--since-days", type=int, default=30)
    args = ap.parse_args()
    since = int(time.time()) - max(1, args.since_days) * 86400
    print(json.dumps(audit_from_sql(run_sql, since_ts=since), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
