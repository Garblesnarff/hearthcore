"""#367 Part C: Deterministic nightly guild dungeon volunteer source (default OFF).

Runs inside `brain-tick` (`bridge.run_cycle`) ONLY when BOTH:
  - `HEARTHCORE_COOP_GUILD_NIGHTLY=1` (default 0 = OFF, zero writes)
  - `coop_enabled()` is True (`HEARTHCORE_COOP_ENABLED=1` / `HEARTHCORE_COOP_MODE=enabled`)

Hard safety gates (fail-closed):
  1. Time window: 00:00-05:00 America/Chicago, AND remaining minutes before 05:00 >= dungeon estimated_minutes.
  2. Zero humans online (strict `humans_online == 0`; unknown fails closed).
  3. No active or assembling opportunity (including lab runs) in `brain.db` or live MySQL.
  4. Guild bots only: hard refusal for any `core-*` owner_group (even if `enrolled_coop = 1`)
     and for the 5 dungeon-lab bots (GUIDs 1670-1674).
  5. Max 3 runs per night (since 00:00 CT), and 30-minute per-member cooldown after any failed run.
  6. Uses existing `run_shadow_match_snapshot` + `OpportunityCoordinator.create_opportunity` /
     `express_interest`; zero paid LLM calls.
"""
from __future__ import annotations

import logging
import os
import sqlite3
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .dungeons import DUNGEON_BY_ID
from .opportunities import (
    OpportunityCoordinator,
    coop_enabled,
    run_shadow_match_snapshot,
)

logger = logging.getLogger("hearthcore")

CT_TZ = ZoneInfo("America/Chicago")
LAB_BOT_GUIDS = frozenset(range(1670, 1675))
ACTIVE_OPPORTUNITY_STATES = (
    "recruiting",
    "matching",
    "confirming",
    "queued",
    "proposed",
    "entering",
    "active",
    "draining",
)
MAX_RUNS_PER_NIGHT = 3
FAILED_COOLDOWN_SEC = 30 * 60
FAILED_STATES = ("aborted", "failed", "cancelled", "expired")
NIGHTLY_START_HOUR = 0
NIGHTLY_END_HOUR = 5


def guild_nightly_enabled() -> bool:
    """Return True only when HEARTHCORE_COOP_GUILD_NIGHTLY is explicitly enabled (default OFF)."""
    raw = (os.getenv("HEARTHCORE_COOP_GUILD_NIGHTLY") or "0").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _midnight_and_cutoff_ct(now_ts: int, tz: Any = CT_TZ) -> tuple[datetime, int, int]:
    local_dt = datetime.fromtimestamp(int(now_ts), tz=tz)
    midnight = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    cutoff = local_dt.replace(hour=NIGHTLY_END_HOUR, minute=0, second=0, microsecond=0)
    return local_dt, int(midnight.timestamp()), int(cutoff.timestamp())


def _extract_humans_online(world_ctx: dict[str, Any]) -> int | None:
    if "humans_online" in world_ctx and world_ctx["humans_online"] is not None:
        try:
            return int(world_ctx["humans_online"])
        except (TypeError, ValueError):
            return None
    if isinstance(world_ctx.get("humans"), list):
        return len(world_ctx["humans"])
    return None


def _load_persona_owner_groups(db_path: Path) -> dict[str, str]:
    if not db_path.is_file():
        return {}
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT persona_id, COALESCE(owner_group, '') FROM personas").fetchall()
        return {str(r[0]): str(r[1]).strip().lower() for r in rows}
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()


def _has_active_local_opportunity(db_path: Path) -> bool:
    if not db_path.is_file():
        return False
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        placeholders = ",".join("?" for _ in ACTIVE_OPPORTUNITY_STATES)
        row = conn.execute(
            f"SELECT COUNT(*) FROM opportunities WHERE state IN ({placeholders})",
            tuple(ACTIVE_OPPORTUNITY_STATES),
        ).fetchone()
        return bool(row and int(row[0]) > 0)
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def _has_active_mysql_opportunity(sql_query: Callable[[str], list[tuple[Any, ...]]] | None) -> bool:
    if sql_query is None:
        return False
    states_sql = ",".join(f"'{s}'" for s in sorted(ACTIVE_OPPORTUNITY_STATES))
    rows = sql_query(
        f"SELECT COUNT(*) FROM acore_characters.companion_opportunities WHERE state IN ({states_sql})"
    )
    if not rows or not rows[0]:
        return False
    return int(rows[0][0]) > 0


def _runs_created_tonight(db_path: Path, midnight_ts: int) -> int:
    if not db_path.is_file():
        return 0
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE is_shadow = 0 AND created_at >= ?",
            (int(midnight_ts),),
        ).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.OperationalError:
        return 0
    finally:
        conn.close()


def _personas_on_failed_cooldown(db_path: Path, now_ts: int, cooldown_sec: int = FAILED_COOLDOWN_SEC) -> set[str]:
    if not db_path.is_file():
        return set()
    cutoff = int(now_ts) - int(cooldown_sec)
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        placeholders = ",".join("?" for _ in FAILED_STATES)
        rows = conn.execute(
            f"""
            SELECT DISTINCT oi.persona_id
            FROM opportunity_interests oi
            JOIN opportunities o ON o.id = oi.opportunity_id
            WHERE o.state IN ({placeholders})
              AND COALESCE(NULLIF(oi.updated_at, 0), o.created_at) >= ?
            """,
            (*FAILED_STATES, cutoff),
        ).fetchall()
        return {str(r[0]) for r in rows if r and r[0]}
    except sqlite3.OperationalError:
        return set()
    finally:
        conn.close()


def _is_guild_only_member(member: dict[str, Any], owner_groups: dict[str, str]) -> tuple[bool, str]:
    guid = int(member.get("character_guid") or 0)
    if guid in LAB_BOT_GUIDS:
        return False, "lab_bot_refused"
    pid = str(member.get("persona_id") or "")
    og = owner_groups.get(pid, "").lower()
    if og.startswith("core-"):
        return False, "core_owner_group_refused"
    if not og:
        return False, "unknown_owner_group"
    return True, "ok"


def maybe_run_guild_nightly_volunteer(
    *,
    world_ctx: dict[str, Any],
    db_path: Path,
    runtime_dir: Path,
    now_ts: int | None = None,
    tz: Any = CT_TZ,
    vitals: dict[str, Any] | None = None,
    raid_stage: int = 0,
    sql_query: Callable[[str], list[tuple[Any, ...]]] | None = None,
    shadow_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Deterministically volunteer one nightly guild 5-man (1T/1H/3D) when all gates pass.

    Returns a structured status dict; writes nothing unless every gate passes.
    """
    if not guild_nightly_enabled():
        return {"ok": False, "created": False, "reason": "guild_nightly_disabled"}
    if not coop_enabled():
        return {"ok": False, "created": False, "reason": "coop_disabled"}

    ts = int(now_ts if now_ts is not None else time.time())
    local_dt, midnight_ts, cutoff_ts = _midnight_and_cutoff_ct(ts, tz=tz)
    if not (NIGHTLY_START_HOUR <= local_dt.hour < NIGHTLY_END_HOUR):
        return {"ok": False, "created": False, "reason": "outside_nightly_window"}

    humans = _extract_humans_online(world_ctx)
    if humans is None:
        return {"ok": False, "created": False, "reason": "unknown_humans_online"}
    if humans > 0:
        return {"ok": False, "created": False, "reason": "humans_online"}

    if _has_active_local_opportunity(db_path) or _has_active_mysql_opportunity(sql_query):
        return {"ok": False, "created": False, "reason": "active_opportunity_exists"}

    tonight_cnt = _runs_created_tonight(db_path, midnight_ts)
    if tonight_cnt >= MAX_RUNS_PER_NIGHT:
        return {"ok": False, "created": False, "reason": "nightly_cap_reached"}

    snap_fn = shadow_fn or run_shadow_match_snapshot
    with tempfile.TemporaryDirectory(prefix="hc_guild_nightly_") as td:
        shadow = snap_fn(
            world_ctx,
            db_path=db_path,
            runtime_dir=Path(td),
            vitals=vitals,
            raid_stage=raid_stage,
            now_ts=ts,
            tz=tz,
        )

    if not (shadow.get("headroom") or {}).get("admit_ok", False):
        return {"ok": False, "created": False, "reason": "headroom_blocked"}

    owner_groups = _load_persona_owner_groups(db_path)
    cooldown_pids = _personas_on_failed_cooldown(db_path, ts)
    mins_left = (cutoff_ts - ts) // 60
    last_refusal = "no_enabled_dungeon"

    for d in shadow.get("shadow_dungeons") or []:
        if not d.get("pilot_enabled_live"):
            continue
        did = str(d.get("dungeon_id") or "")
        spec = DUNGEON_BY_ID.get(did)
        if not spec or not spec.supported:
            continue
        if mins_left < int(spec.estimated_minutes):
            last_refusal = "insufficient_time_before_0500"
            continue

        avail_members = list(((d.get("stages") or {}).get("available") or {}).get("members") or [])
        tanks: list[dict[str, Any]] = []
        healers: list[dict[str, Any]] = []
        dps: list[dict[str, Any]] = []
        refused_reasons: list[str] = []

        for m in avail_members:
            ok_member, m_reason = _is_guild_only_member(m, owner_groups)
            if not ok_member:
                refused_reasons.append(m_reason)
                continue
            pid = str(m.get("persona_id") or "")
            if pid in cooldown_pids:
                refused_reasons.append("member_failed_cooldown")
                continue
            role = str(m.get("primary_role") or m.get("role") or "").strip().lower()
            if role == "tank":
                tanks.append(m)
            elif role == "healer":
                healers.append(m)
            elif role == "damage":
                dps.append(m)

        if len(tanks) < 1 or len(healers) < 1 or len(dps) < 3:
            if "member_failed_cooldown" in refused_reasons and len(tanks) + len(healers) + len(dps) < 5:
                last_refusal = "member_failed_cooldown"
            elif "core_owner_group_refused" in refused_reasons or "lab_bot_refused" in refused_reasons:
                last_refusal = refused_reasons[0]
            else:
                last_refusal = "insufficient_guild_roles"
            continue

        chosen = [tanks[0], healers[0], dps[0], dps[1], dps[2]]
        coord = OpportunityCoordinator(db_path)
        opp = coord.create_opportunity(
            dungeon_id=did,
            creator_guid=int(tanks[0]["character_guid"]),
            faction="alliance",
            guild_id=6,
            now_ts=ts,
            is_shadow=False,
        )
        expressed = 0
        for m in chosen:
            role = str(m.get("primary_role") or m.get("role") or "damage").strip().lower()
            avail_min = int(m.get("available_minutes") or spec.estimated_minutes)
            ok_int = coord.express_interest(
                opportunity_id=int(opp["id"]),
                expected_revision=int(opp["revision"]),
                persona_id=str(m["persona_id"]),
                character_guid=int(m["character_guid"]),
                character_slug=str(m["slug"]),
                role=role,
                reason_code="guild_nightly_volunteer",
                available_until=min(cutoff_ts, ts + avail_min * 60),
                now_ts=ts,
            )
            if ok_int:
                expressed += 1

        logger.info(
            "guild_nightly_volunteer created opp=%s dungeon=%s members=%s expressed=%d",
            opp["id"],
            did,
            [m["name"] for m in chosen],
            expressed,
        )
        return {
            "ok": True,
            "created": True,
            "reason": "created",
            "opportunity_id": int(opp["id"]),
            "dungeon_id": did,
            "members": [str(m["name"]) for m in chosen],
            "expressed": expressed,
        }

    return {"ok": False, "created": False, "reason": last_refusal}
