"""Shared helpers: time parsing, freshness, text sanitising, errors."""
from __future__ import annotations

import unicodedata
from datetime import datetime, timezone
from typing import Any

# Order matters: later = worse.
FRESHNESS_ORDER = ("fresh", "stale", "historical", "unknown")
AUTHORITY_ORDER = ("native_authoritative", "derived", "advisory")
FUTURE_SKEW_S = 5.0

# section -> (fresh_max_age_s, stale_max_age_s). Older than stale => "historical".
FRESHNESS_THRESHOLDS: dict[str, tuple[int, int]] = {
    "realm": (60, 900),
    "characters": (300, 3600),
    "locations": (15, 300),
    "groups": (60, 900),
    "events": (300, 3600),
    "ambitions": (900, 14400),
    "memory": (3600, 86400),
    "professions": (3600, 86400),
    "work_orders": (300, 3600),
    "readiness": (300, 3600),
    "performance": (60, 600),
}


class OracleError(Exception):
    """Contract error. code is one of: invalid_arguments, forbidden, unknown_tool, adapter_error."""

    EXIT = {"invalid_arguments": 2, "forbidden": 3, "unknown_tool": 4, "adapter_error": 5}

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def parse_ts(value: Any) -> float | None:
    """Parse ISO-8601 (Z or offset) or unix seconds. Return None when unusable."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if value > 0 else None
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    return None


def iso(ts: float | None) -> str | None:
    return None if ts is None else datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def classify_freshness(observed_ts: float | None, now: float, section: str) -> tuple[str, float | None, str | None]:
    """Return (freshness, age_s, reason). Missing or future timestamps are 'unknown' (fail closed)."""
    if observed_ts is None:
        return "unknown", None, "missing_observed_at"
    age = now - observed_ts
    if age < -FUTURE_SKEW_S:
        return "unknown", age, "observed_at_in_future"
    age = max(age, 0.0)
    fresh_s, stale_s = FRESHNESS_THRESHOLDS[section]
    if age <= fresh_s:
        return "fresh", age, None
    if age <= stale_s:
        return "stale", age, None
    return "historical", age, None


def worst(order: tuple[str, ...], values: list[str]) -> str:
    return max(values, key=order.index) if values else order[-1]


def clean_text(value: Any, limit: int = 240) -> str:
    """Untrusted text -> inert, bounded plain text (no control or bidi/format characters)."""
    s = "" if value is None else str(value)
    out = "".join(ch if ch in " " or (unicodedata.category(ch)[0] != "C") else " " for ch in s)
    out = " ".join(out.split())
    return out[:limit]
