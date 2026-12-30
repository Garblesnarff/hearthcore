"""#367 Part C: Deterministic nightly guild dungeon volunteer source (default OFF).

Runs inside `brain-tick` (`bridge.run_cycle`) ONLY when BOTH:
  - `HEARTHCORE_COOP_GUILD_NIGHTLY=1` (default 0 = OFF, zero writes)
  - `coop_enabled()` is True (`HEARTHCORE_COOP_ENABLED=1` / `HEARTHCORE_COOP_MODE=enabled`)

Hard safety gates (strict fail-closed):
  1. Time windows (America/Chicago):
     - `night-owls`: 00:00-04:15 CT (shift ends 05:00 CT)
     - `early-birds`: 05:00-09:00 CT (shift ends 10:00 CT)
     - Hard backup blackout: never during 04:00-04:05 CT (`backup_window`).
     - No new run when fewer than 60 minutes of the shift remain (`MIN_SHIFT_REMAINING_MINUTES`),
       nor when remaining minutes before the window cutoff < dungeon `estimated_minutes`.
  2. Zero humans online (strict `humans_online == 0`; unknown fails closed).
  3. No active or assembling opportunity (including lab runs) in `brain.db`
     (`recruiting`, `assembling`, `confirmed`, `active`, `cancelling`) OR live MySQL
     (`native_lfg_bridge.MYSQL_LIVE_STATES`: `assembling`, `active`). Any DB/SQL error or
     missing `sql_query` fails closed.
  4. Guild bots only: hard refusal for any `core-*` owner_group (even if `enrolled_coop = 1`)
     and for the 5 dungeon-lab bots (GUIDs 1670-1674).
     A member more than 1 level below the dungeon's recommended minimum, above its max_level,
     or with no known level is not picked.
  5. Max 3 runs per day (since 00:00 CT, counting both windows together; the night-owls window may
     use 2 of them, so one is left for the early-birds), and 30-minute
     per-member cooldown after any failed run.
  6. When more than one dungeon is enabled, chooses the first one that the online team fits.
  7. Uses existing `run_shadow_match_snapshot`, `create_opportunity`, `express_interest`,
     `admit_cooperative_opportunity` (headroom-guarded `reserve_party`), and `confirm_member`
     so the opportunity reaches `confirmed` and is published to MySQL by
     `sync_coop_native_lfg_bridge`. If any step fails, cancels the opportunity in the same tick.
     Zero paid LLM calls.
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import tempfile
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from .dungeons import DUNGEON_BY_ID
from .native_lfg_bridge import MYSQL_LIVE_STATES
from .opportunities import (
    OpportunityCoordinator,
    admit_cooperative_opportunity,
    coop_enabled,
    run_shadow_match_snapshot,
)

logger = logging.getLogger("hearthcore")

CT_TZ = ZoneInfo("America/Chicago")
LAB_BOT_GUIDS = frozenset(range(1670, 1675))
LOCAL_ACTIVE_OPPORTUNITY_STATES = (
    "recruiting",
    "assembling",
    "confirmed",
    "active",
    "cancelling",
)
MAX_RUNS_PER_NIGHT = 3
# Runs since 00:00 CT after which a window starts no more. The night team may use 2 of the 3, so that the
# early-birds always have one left.
MAX_RUNS_BEFORE_WINDOW_STOPS = {"night-owls": 2, "early-birds": MAX_RUNS_PER_NIGHT}
FAILED_COOLDOWN_SEC = 30 * 60
MAX_LEVELS_BELOW_RECOMMENDED = 1  # a level-16 member may join Deadmines (17+), but not the Stockade (22+)
MIN_SHIFT_REMAINING_MINUTES = 60  # never start a new run with < 60 min of shift left
FAILED_STATES = ("aborted", "failed", "cancelled", "expired")
NIGHTLY_START_MINUTE = 0             # 00:00 CT
NIGHTLY_CUTOFF_MINUTE = 4 * 60 + 15  # 04:15 CT (shift ends 05:00 CT; backup 04:00-04:05 CT)
BACKUP_START_MINUTE = 4 * 60         # 04:00 CT
BACKUP_END_MINUTE = 4 * 60 + 5       # 04:05 CT
EARLY_BIRDS_START_MINUTE = 5 * 60    # 05:00 CT
EARLY_BIRDS_CUTOFF_MINUTE = 9 * 60   # 09:00 CT (shift ends 10:00 CT)
GUILD_RUN_WINDOWS: tuple[tuple[str, int, int, int], ...] = (
    # (window_name, start_minute_ct, cutoff_minute_ct, shift_end_minute_ct)
    ("night-owls", NIGHTLY_START_MINUTE, NIGHTLY_CUTOFF_MINUTE, 5 * 60),
    ("early-birds", EARLY_BIRDS_START_MINUTE, EARLY_BIRDS_CUTOFF_MINUTE, 10 * 60),
)
DEFAULT_MAX_ONLINE_POP = 80       # matches playerbots.conf Coop.MaxOnlinePopulation = 80


def guild_nightly_enabled() -> bool:
    """Return True only when HEARTHCORE_COOP_GUILD_NIGHTLY is explicitly enabled (default OFF)."""
    raw = (os.getenv("HEARTHCORE_COOP_GUILD_NIGHTLY") or "0").strip().lower()
    return raw in ("1", "true", "yes", "on")


def fetch_live_vitals(url: str = "http://127.0.0.1:8787/api/state", timeout: float = 3.0) -> tuple[dict[str, Any], int]:
    """Fetch live RAM, tick p99, population, and raid_stage from azeroth-watch (same path as __main__.py)."""
    max_pop = int(os.getenv("HEARTHCORE_COOP_MAX_ONLINE_POPULATION") or DEFAULT_MAX_ONLINE_POP)
    with urllib.request.urlopen(url, timeout=timeout) as r:
        st = json.load(r)
    v = st.get("vitals") or {}
    t = st.get("ticks") or {}
    pop = st.get("population") or {}
    vitals: dict[str, Any] = {
        "mem_avail_gib": v.get("mem_avail_gib"),
        "tick_p99": t.get("p99"),
        "online_population": pop.get("total_online"),
        "max_online_population": max_pop,
    }
    raid_stage = int((st.get("raid") or {}).get("stage") or 0)
    return vitals, raid_stage


def _resolve_active_window_ct(
    now_ts: int, tz: Any = CT_TZ
) -> tuple[datetime, int, str | None, int | None, int | None, str]:
    """Return (local_dt, midnight_ts, window_name, cutoff_ts, shift_end_ts, refusal_reason)."""
    local_dt = datetime.fromtimestamp(int(now_ts), tz=tz)
    midnight = local_dt.replace(hour=0, minute=0, second=0, microsecond=0)
    midnight_ts = int(midnight.timestamp())
    cur_min = local_dt.hour * 60 + local_dt.minute

    if BACKUP_START_MINUTE <= cur_min < BACKUP_END_MINUTE:
        return local_dt, midnight_ts, None, None, None, "backup_window"

    for win_name, start_m, cutoff_m, shift_end_m in GUILD_RUN_WINDOWS:
        if start_m <= cur_min < cutoff_m:
            ch, cm = divmod(cutoff_m, 60)
            sh, sm = divmod(shift_end_m, 60)
            cutoff_ts = int(local_dt.replace(hour=ch, minute=cm, second=0, microsecond=0).timestamp())
            shift_end_ts = int(local_dt.replace(hour=sh, minute=sm, second=0, microsecond=0).timestamp())
            if (shift_end_ts - int(now_ts)) // 60 < MIN_SHIFT_REMAINING_MINUTES:
                return local_dt, midnight_ts, win_name, cutoff_ts, shift_end_ts, "insufficient_shift_time"
            return local_dt, midnight_ts, win_name, cutoff_ts, shift_end_ts, ""

    return local_dt, midnight_ts, None, None, None, "outside_nightly_window"


def _ordered_shadow_dungeons(shadow_dungeons: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Respect explicit HEARTHCORE_COOP_DUNGEONS order when more than one dungeon is enabled."""
    raw = (os.getenv("HEARTHCORE_COOP_DUNGEONS") or "").strip()
    if not raw:
        return list(shadow_dungeons)
    order = {slug.strip().lower(): idx for idx, slug in enumerate(raw.split(",")) if slug.strip()}
    if not order:
        return list(shadow_dungeons)
    return sorted(
        shadow_dungeons,
        key=lambda d: order.get(str(d.get("dungeon_id") or "").strip().lower(), len(order)),
    )


def _extract_humans_online(world_ctx: dict[str, Any]) -> int | None:
    if "humans_online" in world_ctx and world_ctx["humans_online"] is not None:
        try:
            return int(world_ctx["humans_online"])
        except (TypeError, ValueError):
            return None
    if isinstance(world_ctx.get("humans"), list):
        return len(world_ctx["humans"])
    return None


def _load_persona_owner_groups(db_path: Path) -> tuple[dict[str, str] | None, str]:
    if not db_path.is_file():
        return None, "brain_db_missing"
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute("SELECT persona_id, COALESCE(owner_group, '') FROM personas").fetchall()
        return {str(r[0]): str(r[1]).strip().lower() for r in rows}, ""
    except sqlite3.Error as exc:
        return None, f"brain_db_error:{type(exc).__name__}"
    finally:
        conn.close()


def _check_active_local_opportunity(db_path: Path) -> tuple[bool, str]:
    """Return (blocked, reason). Strictly fail-closed on missing DB or SQL error."""
    if not db_path.is_file():
        return True, "brain_db_missing"
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        placeholders = ",".join("?" for _ in LOCAL_ACTIVE_OPPORTUNITY_STATES)
        row = conn.execute(
            f"SELECT COUNT(*) FROM opportunities WHERE state IN ({placeholders})",
            tuple(LOCAL_ACTIVE_OPPORTUNITY_STATES),
        ).fetchone()
        if not row or row[0] is None:
            return True, "brain_db_empty_count"
        if int(row[0]) > 0:
            return True, "active_opportunity_exists"
        return False, ""
    except (sqlite3.Error, TypeError, ValueError) as exc:
        return True, f"brain_db_error:{type(exc).__name__}"
    finally:
        conn.close()


def _check_active_mysql_opportunity(
    sql_query: Callable[[str], list[tuple[Any, ...]]] | None,
) -> tuple[bool, str]:
    """Return (blocked, reason). Strictly fail-closed when sql_query is None, errors, or returns empty."""
    if sql_query is None:
        return True, "mysql_query_unavailable"
    states_sql = ",".join(f"'{s}'" for s in sorted(MYSQL_LIVE_STATES))
    try:
        rows = sql_query(
            f"SELECT COUNT(*) FROM acore_characters.companion_opportunities WHERE state IN ({states_sql})"
        )
    except Exception as exc:
        return True, f"mysql_query_error:{type(exc).__name__}"
    if not rows or not rows[0] or rows[0][0] is None:
        return True, "mysql_query_empty"
    try:
        cnt = int(rows[0][0])
    except (TypeError, ValueError):
        return True, "mysql_query_invalid"
    if cnt > 0:
        return True, "active_opportunity_exists"
    return False, ""


def _runs_created_tonight(db_path: Path, midnight_ts: int) -> tuple[int | None, str]:
    if not db_path.is_file():
        return None, "brain_db_missing"
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM opportunities WHERE is_shadow = 0 AND created_at >= ?",
            (int(midnight_ts),),
        ).fetchone()
        if not row or row[0] is None:
            return None, "brain_db_empty_count"
        return int(row[0]), ""
    except (sqlite3.Error, TypeError, ValueError) as exc:
        return None, f"brain_db_error:{type(exc).__name__}"
    finally:
        conn.close()


def _personas_on_failed_cooldown(
    db_path: Path, now_ts: int, cooldown_sec: int = FAILED_COOLDOWN_SEC
) -> tuple[set[str] | None, str]:
    if not db_path.is_file():
        return None, "brain_db_missing"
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
        return {str(r[0]) for r in rows if r and r[0]}, ""
    except sqlite3.Error as exc:
        return None, f"brain_db_error:{type(exc).__name__}"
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


def _cancel_half_party(coord: OpportunityCoordinator, opp_id: int, reason: str, now_ts: int) -> None:
    """Cancel an opportunity that never reached MySQL and free its members.

    `native_confirmed=True` is right here: nothing was published, so there is no native group to tear down.
    Without it a confirmed opportunity would stay in 'cancelling' and block every later night.
    """
    try:
        coord.release_party(opp_id, reason, native_confirmed=True, now_ts=now_ts)
    except Exception as exc:
        logger.warning(
            "Failed to cancel half-built guild nightly opportunity #%s: %s: %s", opp_id, type(exc).__name__, exc
        )


def _max_mysql_opportunity_id(sql_query: Callable[[str], list[tuple[Any, ...]]]) -> tuple[int | None, str]:
    """Highest opportunity id in MySQL (lab runs insert there directly), or None with a reason."""
    try:
        rows = sql_query("SELECT COALESCE(MAX(id), 0) FROM acore_characters.companion_opportunities")
        return int(rows[0][0]), ""
    except Exception as exc:
        return None, f"mysql_max_id_error:{type(exc).__name__}"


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
    """Deterministically volunteer and confirm one nightly guild 5-man (1T/1H/3D) when all gates pass.

    Returns a structured status dict; writes nothing unless every gate passes.
    """
    if not guild_nightly_enabled():
        return {"ok": False, "created": False, "reason": "guild_nightly_disabled"}
    if not coop_enabled():
        return {"ok": False, "created": False, "reason": "coop_disabled"}

    ts = int(now_ts if now_ts is not None else time.time())
    _local_dt, midnight_ts, win_name, cutoff_ts, _shift_end_ts, win_refusal = _resolve_active_window_ct(ts, tz=tz)
    if win_refusal or cutoff_ts is None:
        return {"ok": False, "created": False, "reason": win_refusal or "outside_nightly_window"}

    humans = _extract_humans_online(world_ctx)
    if humans is None:
        return {"ok": False, "created": False, "reason": "unknown_humans_online"}
    if humans > 0:
        return {"ok": False, "created": False, "reason": "humans_online"}

    blocked_local, local_reason = _check_active_local_opportunity(db_path)
    if blocked_local:
        return {"ok": False, "created": False, "reason": local_reason}

    blocked_mysql, mysql_reason = _check_active_mysql_opportunity(sql_query)
    if blocked_mysql:
        return {"ok": False, "created": False, "reason": mysql_reason}

    tonight_cnt, tonight_err = _runs_created_tonight(db_path, midnight_ts)
    if tonight_cnt is None:
        return {"ok": False, "created": False, "reason": tonight_err}
    if tonight_cnt >= MAX_RUNS_PER_NIGHT:
        return {"ok": False, "created": False, "reason": "nightly_cap_reached"}
    if tonight_cnt >= MAX_RUNS_BEFORE_WINDOW_STOPS.get(str(win_name), MAX_RUNS_PER_NIGHT):
        return {"ok": False, "created": False, "reason": "window_cap_reached"}

    owner_groups, og_err = _load_persona_owner_groups(db_path)
    if owner_groups is None:
        return {"ok": False, "created": False, "reason": og_err}

    cooldown_pids, cd_err = _personas_on_failed_cooldown(db_path, ts)
    if cooldown_pids is None:
        return {"ok": False, "created": False, "reason": cd_err}

    eff_vitals: dict[str, Any] = dict(vitals or {})
    if "max_online_population" not in eff_vitals or eff_vitals["max_online_population"] is None:
        eff_vitals["max_online_population"] = int(
            os.getenv("HEARTHCORE_COOP_MAX_ONLINE_POPULATION") or DEFAULT_MAX_ONLINE_POP
        )

    snap_fn = shadow_fn or run_shadow_match_snapshot
    with tempfile.TemporaryDirectory(prefix="hc_guild_nightly_") as td:
        shadow = snap_fn(
            world_ctx,
            db_path=db_path,
            runtime_dir=Path(td),
            vitals=eff_vitals,
            raid_stage=raid_stage,
            now_ts=ts,
            tz=tz,
        )

    hr = shadow.get("headroom") or {}
    if not hr.get("admit_ok", False):
        return {
            "ok": False,
            "created": False,
            "reason": "headroom_blocked",
            "headroom_reasons": list(hr.get("reasons") or []),
        }

    mins_left = (cutoff_ts - ts) // 60
    last_refusal = "no_enabled_dungeon"

    for d in _ordered_shadow_dungeons(list(shadow.get("shadow_dungeons") or [])):
        if not d.get("pilot_enabled_live"):
            continue
        did = str(d.get("dungeon_id") or "")
        spec = DUNGEON_BY_ID.get(did)
        if not spec or not spec.supported:
            continue
        if mins_left < int(spec.estimated_minutes):
            last_refusal = "insufficient_time_before_cutoff"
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
            if m.get("available_minutes") is not None:
                try:
                    avail_m = int(m.get("available_minutes"))
                except (TypeError, ValueError):
                    avail_m = 0
                if avail_m < MIN_SHIFT_REMAINING_MINUTES:
                    refused_reasons.append("member_shift_time_low")
                    continue
            try:
                level = int(m.get("level") or 0)
            except (TypeError, ValueError):
                level = 0
            if level < int(spec.recommended_min) - MAX_LEVELS_BELOW_RECOMMENDED:
                refused_reasons.append("member_level_too_low")
                continue
            if level > int(spec.max_level):
                refused_reasons.append("member_level_too_high")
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
            elif "member_shift_time_low" in refused_reasons and len(tanks) + len(healers) + len(dps) < 5:
                last_refusal = "member_shift_time_low"
            elif "member_level_too_low" in refused_reasons and len(tanks) + len(healers) + len(dps) < 5:
                last_refusal = "member_level_too_low"
            elif "member_level_too_high" in refused_reasons and len(tanks) + len(healers) + len(dps) < 5:
                last_refusal = "member_level_too_high"
            elif "core_owner_group_refused" in refused_reasons or "lab_bot_refused" in refused_reasons:
                last_refusal = refused_reasons[0]
            else:
                last_refusal = "insufficient_guild_roles"
            continue

        chosen = [tanks[0], healers[0], dps[0], dps[1], dps[2]]
        mysql_max_id, max_id_err = _max_mysql_opportunity_id(sql_query)
        if mysql_max_id is None:
            return {"ok": False, "created": False, "reason": max_id_err}

        coord = OpportunityCoordinator(db_path)
        opp = coord.create_opportunity(
            dungeon_id=did,
            creator_guid=int(tanks[0]["character_guid"]),
            faction="alliance",
            guild_id=6,
            now_ts=ts,
            is_shadow=False,
            above_id=mysql_max_id,
        )
        opp_id = int(opp["id"])
        rev = int(opp["revision"])

        expressed = 0
        for m in chosen:
            role = str(m.get("primary_role") or m.get("role") or "damage").strip().lower()
            avail_min = int(m.get("available_minutes") or spec.estimated_minutes)
            ok_int = coord.express_interest(
                opportunity_id=opp_id,
                expected_revision=rev,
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

        if expressed != 5:
            _cancel_half_party(coord, opp_id, "guild_nightly_interest_incomplete", ts)
            return {"ok": False, "created": False, "reason": "interest_incomplete"}

        mem_mib = eff_vitals.get("mem_avail_mib")
        if mem_mib is None and eff_vitals.get("mem_avail_gib") is not None:
            mem_mib = float(eff_vitals["mem_avail_gib"]) * 1024.0
        tick_p99 = eff_vitals.get("tick_p99_ms")
        if tick_p99 is None:
            tick_p99 = eff_vitals.get("tick_p99")
        online_pop = eff_vitals.get("online_population")
        max_pop = int(eff_vitals.get("max_online_population") or DEFAULT_MAX_ONLINE_POP)

        admit_res = admit_cooperative_opportunity(
            coord,
            opp_id,
            expected_revision=rev,
            state_path=runtime_dir / "headroom_state.json",
            mem_avail_mib=float(mem_mib) if mem_mib is not None else None,
            tick_p99_ms=float(tick_p99) if tick_p99 is not None else None,
            active_managed_groups=0,
            online_population=int(online_pop) if online_pop is not None else None,
            max_online_population=max_pop,
            now_ts=ts,
            enforce_live_flags=True,
        )
        if not admit_res.get("ok"):
            _cancel_half_party(coord, opp_id, f"guild_nightly_reserve_failed:{admit_res.get('reason', 'unknown')}", ts)
            return {
                "ok": False,
                "created": False,
                "reason": str(admit_res.get("reason") or "reserve_failed"),
            }

        rev = int(admit_res.get("revision") or (rev + 1))
        confirmed = 0
        final_state = ""
        for m in chosen:
            cres = coord.confirm_member(
                opp_id,
                expected_revision=rev,
                persona_id=str(m["persona_id"]),
                character_guid=int(m["character_guid"]),
                accepted=True,
                ack_token=f"guild_nightly:{opp_id}:{int(m['character_guid'])}",
                now_ts=ts,
            )
            if not cres.get("ok"):
                _cancel_half_party(coord, opp_id, f"guild_nightly_confirm_failed:{cres.get('reason', 'unknown')}", ts)
                return {
                    "ok": False,
                    "created": False,
                    "reason": str(cres.get("reason") or "confirm_failed"),
                }
            confirmed += 1
            if cres.get("revision") is not None:
                rev = int(cres["revision"])
            final_state = str(cres.get("opportunity_state") or cres.get("state") or final_state)

        if confirmed != 5 or final_state != "confirmed":
            _cancel_half_party(coord, opp_id, "guild_nightly_not_confirmed", ts)
            return {"ok": False, "created": False, "reason": "not_confirmed"}

        logger.info(
            "guild_nightly_volunteer confirmed opp=%s dungeon=%s members=%s",
            opp_id,
            did,
            [m["name"] for m in chosen],
        )
        return {
            "ok": True,
            "created": True,
            "reason": "confirmed",
            "window": win_name,
            "opportunity_id": opp_id,
            "state": final_state,
            "dungeon_id": did,
            "members": [str(m["name"]) for m in chosen],
            "expressed": expressed,
            "confirmed": confirmed,
        }

    return {"ok": False, "created": False, "reason": last_refusal}
