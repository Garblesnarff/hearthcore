"""Adapters turn existing Hearthcore records into named sections. No new database, no arbitrary SQL."""
from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from .common import AUTHORITY_ORDER, OracleError, FRESHNESS_THRESHOLDS

MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024


@dataclass
class Section:
    name: str
    data: Any
    observed_at: Any  # ISO string or unix seconds
    source: str
    authority: str = "derived"
    notes: list[str] = field(default_factory=list)


class Adapter(Protocol):
    synthetic: bool

    def section(self, name: str) -> Section | None: ...


class SnapshotAdapter:
    """Reads a synthetic or exported JSON snapshot. Never touches live services."""

    def __init__(self, doc: dict[str, Any], origin: str = "snapshot"):
        if not isinstance(doc, dict) or doc.get("snapshot_version") != 1 or not isinstance(doc.get("sections"), dict):
            raise OracleError("adapter_error", "snapshot must be an object with snapshot_version=1 and sections")
        self.doc = doc
        self.origin = origin
        self.synthetic = bool(doc.get("synthetic", False))
        self.snapshot_id = str(doc.get("snapshot_id", "unknown"))

    @classmethod
    def from_file(cls, path: str | Path) -> "SnapshotAdapter":
        p = Path(path)
        try:
            if p.stat().st_size > MAX_SNAPSHOT_BYTES:
                raise OracleError("adapter_error", "snapshot file too large")
            return cls(json.loads(p.read_text(encoding="utf-8")), origin=p.name)
        except OSError as exc:
            raise OracleError("adapter_error", f"cannot read snapshot: {exc.strerror}") from exc
        except json.JSONDecodeError as exc:
            raise OracleError("adapter_error", "snapshot is not valid JSON") from exc

    def section(self, name: str) -> Section | None:
        raw = self.doc["sections"].get(name)
        if not isinstance(raw, dict) or "data" not in raw:
            return None
        authority = raw.get("authority", "advisory")
        if authority not in AUTHORITY_ORDER:
            authority = "advisory"
        return Section(name, raw["data"], raw.get("observed_at"), str(raw.get("source", f"snapshot:{self.origin}")), authority)


# Fixed, parameterised, SELECT-only catalog. Table shapes match ops/sql/companion_schema.sql.
FIXED_QUERIES: dict[str, str] = {
    "characters": "SELECT guid, name, archetype FROM companion_profiles ORDER BY guid LIMIT 500",
    "events": ("SELECT id, guid, event_type, summary, partner_guid, zone_id, created_at "
               "FROM companion_events WHERE created_at >= ? ORDER BY created_at DESC, id DESC LIMIT 500"),
    "work_orders": ("SELECT id, requester_guid, requester_name, crafter_guid, crafter_name, item_entry, item_name, "
                    "quantity, produced_qty, transferred_qty, received_qty, status, revision, created_at, updated_at "
                    "FROM companion_work_orders WHERE status IN ('open','claimed','delivered') "
                    "ORDER BY id DESC LIMIT 500"),
}
EVENT_LOOKBACK_S = 7 * 86400


class RowAdapter:
    """Read-only row adapter for the companion_* tables (authoritative native/MySQL records).

    `connect` is any DB-API connection. For SQLite use `RowAdapter.from_sqlite_readonly`.
    MySQL users pass paramstyle='%s'. Only FIXED_QUERIES can run; nothing caller-supplied is
    interpolated into SQL. Sections not backed by a fixed query are unavailable (honest unknown).
    """

    synthetic = False

    def __init__(self, conn: Any, *, paramstyle: str = "?", clock: Callable[[], float] = time.time,
                 source: str = "companion_* tables (read-only)"):
        self.conn, self.paramstyle, self.clock, self.source = conn, paramstyle, clock, source

    @classmethod
    def from_sqlite_readonly(cls, path: str | Path, **kw: Any) -> "RowAdapter":
        uri = f"file:{Path(path).resolve()}?mode=ro"
        try:
            conn = sqlite3.connect(uri, uri=True)
            conn.execute("PRAGMA query_only = ON")
        except sqlite3.Error as exc:
            raise OracleError("adapter_error", f"cannot open database read-only: {exc}") from exc
        return cls(conn, **kw)

    def _run(self, name: str, params: tuple = ()) -> list[dict[str, Any]]:
        sql = FIXED_QUERIES[name]
        assert sql.lstrip().upper().startswith("SELECT")
        if self.paramstyle != "?":
            sql = sql.replace("?", self.paramstyle)
        try:
            cur = self.conn.cursor()
            cur.execute(sql, params)
            cols = [c[0] for c in cur.description]
            return [dict(zip(cols, row)) for row in cur.fetchall()]
        except Exception as exc:  # DB driver errors vary
            raise OracleError("adapter_error", f"query {name} failed: {type(exc).__name__}") from exc

    def section(self, name: str) -> Section | None:
        if name not in FIXED_QUERIES or name not in FRESHNESS_THRESHOLDS:
            return None
        now = self.clock()
        params = (int(now - EVENT_LOOKBACK_S),) if name == "events" else ()
        rows = self._run(name, params)
        if name == "characters":
            for r in rows:
                r["id"] = str(r["name"]).lower()
        return Section(name, rows, now, self.source, "native_authoritative",
                       ["rows read at observed_at; each record keeps its own created_at/updated_at"])
