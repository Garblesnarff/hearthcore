"""Read-only window counts of companion_events, through the existing least-privilege bridge.run_sql path.

Fixed query, integer parameters only (validated), no string interpolation of caller text. SELECT only.
"""
from __future__ import annotations

from typing import Callable, List, Optional

from .quality import EVENT_TYPES, EVENTS_HEADER


def events_sql(since_epoch: int, until_epoch: int) -> str:
    since, until = int(since_epoch), int(until_epoch)
    if since <= 0 or until <= since:
        raise ValueError("need 0 < since < until (unix seconds)")
    types = ",".join(f"'{t}'" for t in EVENT_TYPES)   # constants from this module, not caller input
    return (f"SELECT event_type, COUNT(*) FROM companion_events WHERE created_at >= {since} AND created_at < {until} "
            f"AND event_type IN ({types}) GROUP BY event_type")


def events_tsv(since_epoch: int, until_epoch: int, run_sql: Optional[Callable[..., List[List[object]]]] = None) -> str:
    if run_sql is None:
        from hearthcore.bridge import run_sql as _run   # lazy: keep the pure tools importable without the bridge
        run_sql = _run
    rows = run_sql(events_sql(since_epoch, until_epoch), expected_cols=2)
    body = "".join(f"{r[0]}\t{int(r[1])}\n" for r in rows)
    # The end marker lets the analysis tell "no events in the window" from a truncated or failed collection.
    return f"{EVENTS_HEADER}\n{body}# atlas-events-end rows={len(rows)}\n"
