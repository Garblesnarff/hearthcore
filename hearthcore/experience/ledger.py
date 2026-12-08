"""Guild knowledge ledger: provenance, confidence, expiry and contradiction.

A record is a claim with a key, for example "on map 36, cell C is part of the
route to boss 644" or "a pull of 4 same-level mobs wipes a level-matched
five-person party". Every observation of the claim is either supporting or
contradicting, and it carries the attempt id that produced it.

Design rules (see docs/experience/RESEARCH_PLAN.md section 4):

* Confidence is a lower bound, not a mean. A claim seen once is not trusted.
* Evidence is recency-weighted with a half-life, computed lazily from timestamps,
  never on a tick. Recency changes the *proportion* (new evidence outweighs old
  when they disagree) but not the sample size, so a rarely run dungeon keeps
  its confidence. Staleness is handled by expiry (no observation for
  ``expire_after_s`` -> unknown) and by contradiction/quarantine.
* One source cannot carry a claim. Each attempt contributes at most
  ``per_source_cap`` units of evidence, and promotion needs ``min_sources``
  distinct attempts. One lucky, buggy or poisoned party cannot promote a claim.
* Recent contradicting evidence quarantines a promoted claim. Quarantine is
  checked before use, so stale knowledge stops being used within a bounded
  number of attempts.
* Unknown, expired, quarantined or low-confidence knowledge means "no prior":
  callers must fall back to stock behaviour, never to a default value.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any, Iterable

CANDIDATE = "candidate"
PROMOTED = "promoted"
QUARANTINED = "quarantined"
RETIRED = "retired"
LEDGER_SCHEMA = 2  # 2: edge and blocked keys are directed (review finding F3)


@dataclass(frozen=True)
class Policy:
    half_life_s: float = 14 * 24 * 3600.0  # evidence weight halves every 14 days
    expire_after_s: float = 60 * 24 * 3600.0  # no observation for 60 days -> expired
    per_source_cap: float = 1.0  # max evidence units one attempt can add per claim
    min_sources: int = 3  # distinct attempts before promotion
    promote_lower_bound: float = 0.65  # Wilson lower bound; needs >= 6 clean independent attempts
    quarantine_recent: int = 2  # this many recent distinct contradicting sources...
    quarantine_window_s: float = 3 * 24 * 3600.0  # ...within this window quarantines
    z: float = 1.645  # one-sided 95% Wilson bound


@dataclass
class Record:
    key: tuple
    payload: dict[str, Any]
    support: dict[str, list] = field(default_factory=dict)  # source -> [weight, ts]
    against: dict[str, list] = field(default_factory=dict)
    first_seen: float = 0.0
    last_seen: float = 0.0
    status: str = CANDIDATE
    rule_version: int = 1
    ever_promoted: bool = False
    source_payload: dict[str, dict] = field(default_factory=dict)  # latest payload per source

    def _decayed(self, side: dict[str, list], now: float, policy: Policy) -> float:
        total = 0.0
        for weight, ts in side.values():
            age = max(0.0, now - ts)
            total += weight * 0.5 ** (age / policy.half_life_s)
        return total

    def counts(self, now: float, policy: Policy) -> tuple[float, float]:
        """Recency-weighted (support, against), rescaled to the raw evidence total."""
        s, a = self._decayed(self.support, now, policy), self._decayed(self.against, now, policy)
        raw = sum(w for w, _ in self.support.values()) + sum(w for w, _ in self.against.values())
        if s + a <= 0 or not math.isfinite(raw / (s + a)):
            return 0.0, 0.0
        k = raw / (s + a)
        return s * k, a * k

    def lower_bound(self, now: float, policy: Policy) -> float:
        s, a = self.counts(now, policy)
        return wilson_lower(s, s + a, policy.z)


def wilson_lower(successes: float, n: float, z: float) -> float:
    if n <= 0:
        return 0.0
    p = successes / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt(max(0.0, p * (1 - p) / n + z * z / (4 * n * n)))
    return max(0.0, (centre - margin) / denom)


class Ledger:
    """In-memory ledger with JSON persistence. Deterministic for a given input order."""

    def __init__(self, policy: Policy | None = None):
        self.policy = policy or Policy()
        self.records: dict[tuple, Record] = {}

    # --- writing -----------------------------------------------------------------
    def observe(self, key: tuple, *, supports: bool, source: str, ts: float,
                payload: dict[str, Any] | None = None, weight: float = 1.0) -> Record:
        if not isinstance(key, tuple) or not key:
            raise ValueError("key must be a non-empty tuple")
        if not source:
            raise ValueError("every observation needs a source attempt id")
        if not math.isfinite(ts) or not math.isfinite(weight) or weight <= 0:
            raise ValueError("timestamp and weight must be finite, weight > 0")
        rec = self.records.get(key)
        if rec is None:
            rec = Record(key=key, payload=dict(payload or {}), first_seen=ts, last_seen=ts)
            self.records[key] = rec
        if payload and supports:
            # One source = one vote on the payload too: replaying or flooding cannot move it.
            rec.source_payload[source] = dict(payload)
            rec.payload = mean_payload(rec.source_payload)
        side = rec.support if supports else rec.against
        prev_w, prev_ts = side.get(source, [0.0, ts])
        side[source] = [min(self.policy.per_source_cap, prev_w + weight), max(prev_ts, ts)]
        rec.last_seen = max(rec.last_seen, ts)
        self._reclassify(rec, ts)
        return rec

    def _reclassify(self, rec: Record, now: float) -> None:
        p = self.policy
        if rec.status == RETIRED:
            return
        recent_against = sum(1 for _, ts in rec.against.values() if now - ts <= p.quarantine_window_s)
        recent_support = sum(1 for _, ts in rec.support.values() if now - ts <= p.quarantine_window_s)
        if rec.ever_promoted and rec.status in (PROMOTED, CANDIDATE) \
                and recent_against >= p.quarantine_recent and recent_against > recent_support:
            rec.status = QUARANTINED
            return
        if rec.status == QUARANTINED:
            # Leaving quarantine needs fresh, independent support that outnumbers the contradiction.
            if recent_support >= p.min_sources and recent_support > 2 * recent_against:
                rec.status = CANDIDATE
            else:
                return
        if (len(rec.support) >= p.min_sources
                and rec.lower_bound(now, p) >= p.promote_lower_bound):
            rec.status = PROMOTED
            rec.ever_promoted = True
        elif rec.status == PROMOTED and rec.lower_bound(now, p) < p.promote_lower_bound:
            rec.status = CANDIDATE

    # --- reading -----------------------------------------------------------------
    def usable(self, key: tuple, now: float) -> Record | None:
        """Return the record only if it is promoted, fresh and still confident."""
        rec = self.records.get(key)
        if rec is None or rec.status != PROMOTED:
            return None
        if now - rec.last_seen > self.policy.expire_after_s:
            return None
        if rec.lower_bound(now, self.policy) < self.policy.promote_lower_bound:
            return None
        return rec

    def rate(self, key: tuple, now: float) -> tuple[float, float, int] | None:
        """Bounded rate estimate for a statistic (not a claim): (lower, upper, sources).

        None unless enough independent fresh sources exist. Quarantined statistics are unusable.
        """
        rec = self.records.get(key)
        if rec is None or rec.status in (QUARANTINED, RETIRED):
            return None
        sources = set(rec.support) | set(rec.against)
        if len(sources) < self.policy.min_sources or now - rec.last_seen > self.policy.expire_after_s:
            return None
        s, a = rec.counts(now, self.policy)
        lo = wilson_lower(s, s + a, self.policy.z)
        hi = 1.0 - wilson_lower(a, s + a, self.policy.z)
        return lo, hi, len(sources)

    def usable_prefix(self, prefix: tuple, now: float) -> list[Record]:
        n = len(prefix)
        out = [r for k, r in self.records.items() if k[:n] == prefix and self.usable(k, now)]
        out.sort(key=lambda r: repr(r.key))
        return out

    def stats(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for r in self.records.values():
            out[r.status] = out.get(r.status, 0) + 1
        return dict(sorted(out.items()))

    # --- persistence -------------------------------------------------------------
    def to_json(self) -> str:
        rows = []
        for r in sorted(self.records.values(), key=lambda r: repr(r.key)):
            rows.append({
                "key": list(r.key), "payload": r.payload, "support": r.support, "against": r.against,
                "first_seen": r.first_seen, "last_seen": r.last_seen, "status": r.status,
                "rule_version": r.rule_version, "ever_promoted": r.ever_promoted,
                "source_payload": r.source_payload,
            })
        return json.dumps({"schema": LEDGER_SCHEMA, "records": rows}, sort_keys=True)

    @classmethod
    def from_json(cls, text: str, policy: Policy | None = None) -> "Ledger":
        data = json.loads(text)
        if data.get("schema") != LEDGER_SCHEMA:
            # Schema 1 stored undirected edges; reading them as directed would be silently wrong.
            raise ValueError("unknown ledger schema")
        led = cls(policy)
        for row in data["records"]:
            key = tuple(tuple(k) if isinstance(k, list) else k for k in row["key"])
            led.records[key] = Record(
                key=key, payload=row["payload"], support=row["support"], against=row["against"],
                first_seen=row["first_seen"], last_seen=row["last_seen"], status=row["status"],
                rule_version=row.get("rule_version", 1), ever_promoted=row.get("ever_promoted", False),
                source_payload=row.get("source_payload", {}))
        return led


def mean_payload(per_source: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Median over sources for numeric fields (robust to a minority of outliers); first value otherwise."""
    from statistics import median
    out: dict[str, Any] = {}
    keys = sorted({k for p in per_source.values() for k in p})
    for k in keys:
        vals = [p[k] for _, p in sorted(per_source.items()) if k in p]
        nums = [v for v in vals if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)]
        out[k] = float(median(nums)) if nums and len(nums) == len(vals) else vals[0]
    return out


def sources_of(records: Iterable[Record]) -> set[str]:
    out: set[str] = set()
    for r in records:
        out |= set(r.support)
    return out
