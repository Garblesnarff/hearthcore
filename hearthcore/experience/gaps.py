"""Knowledge gaps -> bounded, expiring requests for informative activity (SHADOW ONLY).

The guild cannot learn about a dungeon nobody runs, and the ledger cannot
promote a claim that only one or two parties have seen (finding F2). This
module reads the ledger and says, per *eligible* dungeon, how informative the
next run would be and what kind of party would help most. It is a pure,
O(records) offline computation (run once per scheduling pass, never per tick).

How it may be used (not wired; no production effect):
* As a multiplier among dungeons that existing scheduling ALREADY allows.
  It follows PERSISTENT_MEMORY.md section 8: bounded to [1.00, MAX_MULT], so it
  only re-orders eligible choices. "Score changes do not make an ineligible
  action eligible." Owner recall, protected owner groups, raid readiness,
  family schedules, roster shift, headroom and busy personas are applied by the
  caller (commitments.py / opportunities.py) and are never read or bypassed here.
* As a `reason_code` for FutureCommitmentCoordinator.advertise_future_intent
  ("knowledge_gap"), which is shadow by default.
* Every suggestion expires (`expires_at`); a suggestion is advice, not a run.

It never asks for exploration *inside* a dungeon. Parties behave exactly as
today; only which eligible dungeon is suggested changes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .ledger import Ledger, PROMOTED, QUARANTINED

MAX_MULT = 1.10  # same ceiling as the memory multiplier M in PERSISTENT_MEMORY.md section 8
SUGGESTION_TTL_S = 24 * 3600.0
REFRESH_WINDOW_S = 14 * 24 * 3600.0  # route expires within this window -> a refresh run is informative
SITE_KINDS = ("landmark", "edge", "blocked", "gated", "requires")


@dataclass(frozen=True)
class GapPolicy:
    max_mult: float = MAX_MULT
    ttl_s: float = SUGGESTION_TTL_S
    refresh_window_s: float = REFRESH_WINDOW_S


def map_gaps(ledger: Ledger, map_id: int, now: float, refresh_window_s: float = REFRESH_WINDOW_S) -> dict[str, Any]:
    """Gap features for one map (all counts are cheap reads of the ledger)."""
    p = ledger.policy
    recs = [r for k, r in ledger.records.items() if k[0] in SITE_KINDS and k[1] == map_id]
    landmarks = [r for r in recs if r.key[0] == "landmark"]
    usable_lm = [r for r in landmarks if ledger.usable(r.key, now)]
    near_lm = [r for r in landmarks if r.status != PROMOTED and len(r.support) >= 2]
    quarantined = sum(1 for r in recs if r.status == QUARANTINED)
    clusters = set()
    for r in landmarks:
        clusters |= {r.cluster_of(s) for s in r.support}
    expiring = [r for r in usable_lm if r.last_seen + p.expire_after_s - now <= refresh_window_s]
    return {
        "map": map_id,
        "never_seen": not landmarks,
        "usable_landmarks": len(usable_lm),
        "candidate_landmarks": len(near_lm),  # seen, not yet trusted: one more run may promote them
        "clusters": len(clusters),
        "clusters_missing": max(0, p.min_clusters - len(clusters)),
        "quarantined": quarantined,  # contradicted knowledge: a run re-checks it
        "expiring_soon": len(expiring),
    }


def suggest(ledger: Ledger, eligible_maps: list[int], now: float, recent_parties: dict[int, set[str]] | None = None,
            policy: GapPolicy = GapPolicy()) -> list[dict[str, Any]]:
    """One suggestion per eligible map with a gap, most informative first. Deterministic."""
    out = []
    for m in sorted(set(eligible_maps)):
        g = map_gaps(ledger, m, now, policy.refresh_window_s)
        reasons = []
        score = 0.0
        if g["never_seen"]:
            score += 0.4
            reasons.append("no_knowledge")
        if g["candidate_landmarks"]:
            score += min(0.4, 0.1 * g["candidate_landmarks"])
            reasons.append("candidates_near_promotion")
        if g["clusters_missing"]:
            score += 0.2 * g["clusters_missing"]
            reasons.append("needs_new_party")
        if g["quarantined"]:
            score += 0.3
            reasons.append("contradiction_to_recheck")
        if g["expiring_soon"]:
            score += 0.2
            reasons.append("route_expiring")
        if score <= 0:
            continue
        score = min(1.0, score)
        out.append({
            "map": m,
            "multiplier": round(1.0 + (policy.max_mult - 1.0) * score, 4),
            "reason_code": "knowledge_gap",
            "reasons": reasons,
            # F2: a claim needs DIFFERENT parties; repeating the same party adds little evidence.
            "prefer_party_not_in": sorted((recent_parties or {}).get(m, set())) if g["clusters_missing"] else [],
            "expires_at": int(now + policy.ttl_s),
            "shadow": True,
        })
    out.sort(key=lambda s: (-s["multiplier"], s["map"]))
    return out
