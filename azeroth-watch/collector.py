"""Lightweight read-only collector for Azeroth Watch.

Zero impact on ac-worldserver:
- Persistent read-only MySQL pipe via `docker exec -i ac-database` (no password files, no per-poll fork).
- Incremental `seek()` log tailing for Server.log, Errors.log, Playerbots.log.
- Pure `/proc` host/process vitals (no `docker stats` subprocesses).
"""

from __future__ import annotations

import calendar
import collections
import datetime
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

from data_maps import (
    ALL_TRACKED_SKILLS,
    CLASSES,
    COMPANION_ROLES,
    ITEM_QUALITY_COLORS,
    MAT_CATEGORY_ORDER,
    PRIMARY_SKILLS,
    RACES,
    SECONDARY_SKILLS,
    SHIFT_SCHEDULE,
    categorize_item,
    rep_standing_info,
    zone_name,
)

_HOME = os.path.expanduser("~")
_HC_ROOT = os.getenv("HEARTHCORE_ROOT", os.path.join(_HOME, "hearthcore"))


def _load_order_classifier():
    """hearthcore.nexus_provenance.classify_order as a label function, or None when hearthcore is not importable
    (the dashboard must keep working stand-alone)."""
    try:
        if _HC_ROOT not in sys.path:
            sys.path.insert(0, _HC_ROOT)
        from hearthcore.nexus_provenance import classify_order  # type: ignore
    except Exception:
        return None
    return lambda order, events: classify_order(order, events).label
LOG_DIR = os.getenv("AZEROTH_LOG_DIR", os.path.join(_HOME, "AzerothCore/azerothcore-wotlk/env/dist/logs"))
SERVER_LOG = os.path.join(LOG_DIR, "Server.log")
ERRORS_LOG = os.path.join(LOG_DIR, "Errors.log")
PLAYERBOTS_LOG = os.path.join(LOG_DIR, "Playerbots.log")
LIVE_POS_FILE = os.path.join(LOG_DIR, "live_positions.json")
COOP_ROUTE_FILE = os.getenv(
    "AZEROTH_COOP_ROUTE_HEADER",
    os.path.join(_HOME, "AzerothCore/azerothcore-wotlk/modules/mod-playerbots/src/Bot/CompanionCoopLifecycleLogic.h"),
)
# Dungeon run view (/api/dungeon): bounded tail of Playerbots.log, 2 s response cache, stall/gate thresholds.
DUNGEON_TAIL_BYTES = 1024 * 1024
DUNGEON_TAIL_LINES = 4000
DUNGEON_CACHE_SEC = 2.0
DUNGEON_STALE_SEC = 60.0
DUNGEON_FRESH_POS_SEC = 30.0
AI_PLANS_FILE = os.path.join(_HC_ROOT, "runtime/active_plans.json")
AI_QM_FILE = os.path.join(_HC_ROOT, "runtime/quartermaster.json")
GEAR_PLAN_FILE = os.path.join(_HC_ROOT, "runtime/gear_plan.json")
GEAR_PLAN_COMPLETED_FILE = os.path.join(_HC_ROOT, "runtime/gear_plan_completed.json")
AI_P2_SHADOW_FILE = os.path.join(_HC_ROOT, "runtime/phase2_shadow.json")
AI_P2_READY_FILE = os.path.join(_HC_ROOT, "runtime/phase2_readiness.json")
AI_BRAIN_DB = os.path.join(_HC_ROOT, "runtime/brain.db")
AI_ENV_FILE = os.getenv("HEARTHCORE_ENV_PATH", os.path.join(_HC_ROOT, ".env"))
AI_OVERRIDES_FILE = os.getenv("HEARTHCORE_DASHBOARD_OVERRIDES_PATH", os.path.join(_HC_ROOT, "runtime/dashboard_overrides.env"))
WORLDMAP_META_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "worldmap_areas.json")
HEARTHGUARD_GUILD_ID = 6

# Exact calibrated landmass mappings from each Continent map's (u%, v%) to World.jpg (u%, v%),
# verified against Stormwind, Ironforge, Undercity, Booty Bay, Darnassus, Orgrimmar, Gadgetzan, and Dalaran.
CONTINENT_META = {
    "0": {
        "label": "Eastern Kingdoms",
        # Azeroth.jpg landmass spans u=[37.5..61.0], v=[3.5..95.0] -> World.jpg u=[70.5..90.5], v=[14.0..92.0]
        "src_box": (37.5, 61.0, 3.5, 95.0),
        "world_box": (70.5, 90.5, 14.0, 92.0),
    },
    "1": {
        "label": "Kalimdor",
        # Kalimdor.jpg landmass spans u=[37.0..67.5], v=[5.0..95.0] -> World.jpg u=[10.5..34.0], v=[22.5..91.0]
        "src_box": (37.0, 67.5, 5.0, 95.0),
        "world_box": (10.5, 34.0, 22.5, 91.0),
    },
    "571": {
        "label": "Northrend",
        "src_box": (14.0, 86.0, 10.0, 88.0),
        "world_box": (36.5, 66.0, 4.0, 35.5),
    },
    "530": {
        "label": "Outland",
        "src_box": (0.0, 100.0, 0.0, 100.0),
        "world_box": (4.0, 12.0, 30.0, 45.0),
    },
}
# Zones on map 530 that canonically sit off NW Kalimdor on World.jpg & Kalimdor.jpg
AZUREMYST_ZONES = {3524, 3525, 3557}
# Zones on map 530 that canonically sit in NE Eastern Kingdoms on World.jpg
QUELTHALAS_ZONES = {3430, 3433, 3487, 4080}


def _unescape_mysql_field(field: str) -> str:
    """Decode mysql --batch (-B) escapes so embedded newlines/tabs never desync rows (Issue #62)."""
    if field == "NULL":
        return ""
    if "\\" not in field:
        return field
    out: List[str] = []
    i = 0
    n = len(field)
    while i < n:
        ch = field[i]
        if ch == "\\" and i + 1 < n:
            nxt = field[i + 1]
            if nxt == "t":
                out.append("\t")
            elif nxt == "n":
                out.append("\n")
            elif nxt == "r":
                out.append("\r")
            elif nxt == "0":
                out.append("\x00")
            elif nxt == "\\":
                out.append("\\")
            else:
                out.append(nxt)
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _read_gear_plan() -> Dict[str, Any]:
    """The Quartermaster's latest gear plan (runtime/gear_plan.json); filters out items marked completed."""
    try:
        with open(GEAR_PLAN_FILE, "r", encoding="utf-8") as handle:
            plan = json.load(handle)
        if not isinstance(plan, dict):
            return {}
    except (OSError, ValueError):
        return {}
    completed: set[str] = set()
    try:
        with open(GEAR_PLAN_COMPLETED_FILE, "r", encoding="utf-8") as handle:
            raw = json.load(handle)
        if isinstance(raw, dict):
            completed = set(str(k) for k in raw.keys())
        elif isinstance(raw, list):
            completed = set(str(k) for k in raw)
    except (OSError, ValueError):
        pass
    if completed and isinstance(plan.get("owner_can_make"), list):
        plan = dict(plan)
        plan["owner_can_make"] = [
            m for m in plan["owner_can_make"]
            if f"{m.get('crafter', '')}|{m.get('wearer', '')}|{m.get('item_entry', 0)}" not in completed
        ]
    return plan


class PersistentMySQLPipe:
    """Single persistent read-only mysql CLI process (no --raw desync, per-query random sentinel, Issue #62)."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()
        self.last_ok: bool = False

    def _ensure(self) -> bool:
        if self._proc is not None and self._proc.poll() is None:
            return True
        self._close()
        try:
            db_defaults = os.getenv("AZEROTH_WATCH_DB_DEFAULTS_FILE", "").strip()
            db_container_defaults = os.getenv("AZEROTH_WATCH_DB_CONTAINER_DEFAULTS_FILE", "").strip()
            if not db_container_defaults and os.path.isfile(AI_ENV_FILE):
                try:
                    with open(AI_ENV_FILE, "r", encoding="utf-8") as ef:
                        for raw_l in ef:
                            ln = raw_l.strip()
                            if ln.startswith("AZEROTH_WATCH_DB_CONTAINER_DEFAULTS_FILE="):
                                db_container_defaults = ln.split("=", 1)[1].strip().strip('"').strip("'")
                                break
                except OSError:
                    pass
            db_user = os.getenv("AZEROTH_WATCH_DB_USER", "").strip()
            db_pass = os.getenv("AZEROTH_WATCH_DB_PASSWORD", "")
            db_host = os.getenv("AZEROTH_WATCH_DB_HOST", "127.0.0.1").strip()
            db_port = os.getenv("AZEROTH_WATCH_DB_PORT", "3306").strip()
            db_container = os.getenv("HEARTHCORE_DB_CONTAINER", "ac-database")
            if db_defaults and shutil.which("mysql"):
                # Safest path: chmod-600 option file over TCP (zero password in argv/env, zero Docker socket!)
                cmd = [
                    "mysql", f"--defaults-extra-file={db_defaults}",
                    "--batch", "--quick", "--unbuffered", "--skip-column-names",
                ]
                self._proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
            elif db_container_defaults:
                # Least-privilege SELECT-only user via chmod-600 option file inside container (zero root, zero password on argv!)
                cmd = [
                    "docker", "exec", "-i", db_container,
                    "mysql", f"--defaults-extra-file={db_container_defaults}",
                    "--batch", "--quick", "--unbuffered", "--skip-column-names",
                ]
                self._proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
            elif db_user and db_pass and shutil.which("mysql"):
                # Direct TCP connection as SELECT-only user (password passed in child env ONLY, never argv!)
                env = dict(os.environ, MYSQL_PWD=db_pass)
                cmd = [
                    "mysql", f"-h{db_host}", f"-P{db_port}", f"-u{db_user}",
                    "--batch", "--quick", "--unbuffered", "--skip-column-names",
                ]
                self._proc = subprocess.Popen(
                    cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    env=env,
                )
            else:
                self._proc = subprocess.Popen(
                    [
                        "docker", "exec", "-i", db_container, "sh", "-c",
                        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql -uroot --batch --quick --unbuffered --skip-column-names 2>/dev/null',
                    ],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                )
            return True
        except Exception as exc:
            print(f"[collector] mysql pipe start failed: {type(exc).__name__}", file=sys.stderr, flush=True)
            self._proc = None
            return False

    def _close(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
                self._proc.wait(timeout=1)
            except Exception:
                try:
                    self._proc.kill()
                except Exception:
                    pass
            self._proc = None

    def query(self, sql: str) -> List[List[str]]:
        """Execute a single SELECT query on raw binary lines so lone '\\r' never splits rows (Issue #62)."""
        with self._lock:
            for _attempt in range(2):
                if not self._ensure():
                    self.last_ok = False
                    return []
                assert self._proc and self._proc.stdin and self._proc.stdout
                sentinel = f"__AW_END_{secrets.token_hex(8)}__"
                clean_sql = " ".join(sql.strip().splitlines()).rstrip(";")
                payload = f"{clean_sql};\nSELECT '{sentinel}';\n".encode("utf-8")
                try:
                    self._proc.stdin.write(payload)
                    self._proc.stdin.flush()
                    rows: List[List[str]] = []
                    while True:
                        raw_line = self._proc.stdout.readline()
                        if not raw_line:
                            raise BrokenPipeError("mysql pipe EOF")
                        # Split strictly on '\n'; strip only trailing '\n' (and CRLF '\r\n'), NEVER embedded '\r'!
                        if raw_line.endswith(b"\r\n"):
                            raw_line = raw_line[:-2]
                        elif raw_line.endswith(b"\n"):
                            raw_line = raw_line[:-1]
                        line = raw_line.decode("utf-8", errors="replace")
                        if line == sentinel:
                            self.last_ok = True
                            return rows
                        rows.append([_unescape_mysql_field(f) for f in line.split("\t")])
                except Exception:
                    self._close()
            self.last_ok = False
            return []


class LogMonitor:
    """Incremental seek()-based log tailer for worldserver health & live bot intent."""

    DIFF_RE = re.compile(r"Update time diff:\s*(\d+)")
    BOOT_RE = re.compile(r"WORLD: World Initialized In (\d+) Minutes (\d+) Seconds")
    SLOW_RE = re.compile(r"\[Slow(?:Bot|TickBot|Duty|DoNext)\]")

    # Companion activity patterns from Playerbots.log
    ACT_PATTERNS = [
        (re.compile(r"Companion (\w+): craft session start city=([^\s]+)"), lambda m: ("Crafting", f"Crafting in {m.group(2).replace('_', ' ')}", 0, 0)),
        (re.compile(r"Companion (\w+): gather-farm start item=(\d+) skill=(\d+) have=(\d+)/(\d+)"), lambda m: ("Gathering", f"Farming mats ({m.group(4)}/{m.group(5)})", int(m.group(2)), int(m.group(5)))),
        (re.compile(r"Companion (\w+): gather-farm progress item=(\d+) have=(\d+)/(\d+)"), lambda m: ("Gathering", f"Farming mats ({m.group(3)}/{m.group(4)})", int(m.group(2)), int(m.group(4)))),
        (re.compile(r"Companion (\w+): trip start kind=(\w+) id=(\d+) .* by=(\w+) dist=(\d+)"), lambda m: ("Traveling", f"{m.group(2).title()} ({m.group(4)}, {m.group(5)} yd)", 0, 0)),
        (re.compile(r"Companion (\w+): do quest target quest=(\d+) .* dist=([\d.]+)"), lambda m: ("Questing", f"Quest objective ({int(float(m.group(3)))} yd)", 0, 0)),
        (re.compile(r"Companion (\w+): quest pick (turnin|workhere|work|grind)(?:=(\d+))?"), lambda m: ("Questing", "Turning in quest" if m.group(1) == "turnin" else ("Grinding mobs" if m.group(1) == "grind" else "Questing"), 0, 0)),
        (re.compile(r"\[Companion\] (\w+) duty decision: start (\w+)"), lambda m: (m.group(2).title(), f"Duty: {m.group(2)}", 0, 0)),
        (re.compile(r"Companion (\w+): lease start owner=(\w+):(\S+)"), lambda m: (m.group(2).title(), f"{m.group(2).title()}: {m.group(3)}", 0, 0)),
        (re.compile(r"Companion (\w+): lease paused-tick .* by=death dead=1"), lambda m: ("Dead", "Corpse run / reviving", 0, 0)),
        (re.compile(r"\[Companion\] (\w+): schedule shift ended"), lambda m: ("Offline", "Shift ended", 0, 0)),
    ]

    def __init__(self) -> None:
        self._server_pos = 0
        self._server_inode: Optional[int] = None
        self._pbot_pos = 0
        self._pbot_inode: Optional[int] = None

        self.tick_diffs: collections.deque = collections.deque(maxlen=60)
        self.boot_ts: Optional[float] = None
        self.boot_duration_s: Optional[int] = None
        self.slow_warnings_since_boot = 0
        self.bot_activity: Dict[str, Dict[str, Any]] = {}
        self.errors_bytes = 0
        self.last_error = ""

        self._prime_initial()

    def _prime_initial(self) -> None:
        """Read tail of existing logs once on startup without loading multi-GB files."""
        self._read_tail(SERVER_LOG, 256 * 1024, self._process_server_line, is_server=True)
        self._read_tail(PLAYERBOTS_LOG, 512 * 1024, self._process_pbot_line, is_server=False)
        self._check_errors()

    def _read_tail(self, path: str, max_bytes: int, handler, is_server: bool) -> None:
        try:
            st = os.stat(path)
            start = max(0, st.st_size - max_bytes)
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                if start > 0:
                    f.seek(start)
                    f.readline()  # align to next full line
                for line in f:
                    handler(line, priming=True)
                pos = f.tell()
            if is_server:
                self._server_inode = st.st_ino
                self._server_pos = pos
                if self.boot_ts is None:
                    self.boot_ts = st.st_ctime
            else:
                self._pbot_inode = st.st_ino
                self._pbot_pos = pos
        except FileNotFoundError:
            pass

    def poll(self) -> None:
        self._poll_file(SERVER_LOG, True)
        self._poll_file(PLAYERBOTS_LOG, False)
        self._check_errors()

    def _poll_file(self, path: str, is_server: bool) -> None:
        try:
            st = os.stat(path)
        except FileNotFoundError:
            return
        cur_inode = self._server_inode if is_server else self._pbot_inode
        cur_pos = self._server_pos if is_server else self._pbot_pos
        if cur_inode != st.st_ino or st.st_size < cur_pos:
            cur_pos = 0
            if is_server:
                self.tick_diffs.clear()
                self.slow_warnings_since_boot = 0
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                f.seek(cur_pos)
                # Cap bytes read per tick so we stay ultra-light even during bursts
                chunk = f.read(256 * 1024)
                new_pos = f.tell()
            if chunk:
                for line in chunk.splitlines():
                    if is_server:
                        self._process_server_line(line, priming=False)
                    else:
                        self._process_pbot_line(line, priming=False)
            if is_server:
                self._server_inode = st.st_ino
                self._server_pos = new_pos
            else:
                self._pbot_inode = st.st_ino
                self._pbot_pos = new_pos
        except Exception:
            pass

    def _process_server_line(self, line: str, priming: bool = False) -> None:
        m_boot = self.BOOT_RE.search(line)
        if m_boot:
            self.boot_duration_s = int(m_boot.group(1)) * 60 + int(m_boot.group(2))
            self.tick_diffs.clear()
            self.slow_warnings_since_boot = 0
            if not priming:
                self.boot_ts = time.time()
            return
        m_diff = self.DIFF_RE.search(line)
        if m_diff:
            self.tick_diffs.append({"t": int(time.time()), "ms": int(m_diff.group(1))})
        if self.SLOW_RE.search(line) and not priming:
            self.slow_warnings_since_boot += 1

    def _process_pbot_line(self, line: str, priming: bool = False) -> None:
        if self.SLOW_RE.search(line) and not priming:
            self.slow_warnings_since_boot += 1
            return
        ts_str = line[:19] if len(line) >= 19 and line[4] == "-" else ""
        for pat, fmt in self.ACT_PATTERNS:
            m = pat.search(line)
            if m:
                bot = m.group(1)
                tag, detail, item_id, target_cnt = fmt(m)
                self.bot_activity[bot] = {
                    "tag": tag,
                    "detail": detail,
                    "item_id": item_id,
                    "target_cnt": target_cnt,
                    "at": ts_str or datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                }
                break

    def _check_errors(self) -> None:
        try:
            st = os.stat(ERRORS_LOG)
            self.errors_bytes = st.st_size
            if st.st_size > 0:
                with open(ERRORS_LOG, "r", encoding="utf-8", errors="replace") as f:
                    f.seek(max(0, st.st_size - 1024))
                    lines = [l.strip() for l in f.read().splitlines() if l.strip()]
                    self.last_error = lines[-1] if lines else ""
            else:
                self.last_error = ""
        except FileNotFoundError:
            self.errors_bytes = 0
            self.last_error = ""


_ROUTE_SPEC_RE = re.compile(
    r"DungeonRouteSpec\s+const\s+\w+\s*=\s*\{\s*(\d+)\s*,\s*(\d+)\s*,\s*\"([^\"]*)\"\s*,\s*\{(.*?)\}\s*,\s*\}\s*;",
    re.S,
)
_ROUTE_POINT_RE = re.compile(
    r"\{\s*(-?[\d.]+)f?\s*,\s*(-?[\d.]+)f?\s*,\s*(-?[\d.]+)f?\s*,\s*(\d+)\s*,\s*\"([^\"]*)\"\s*\}"
)


def load_coop_routes(path: str = COOP_ROUTE_FILE) -> Dict[int, Dict[str, Any]]:
    """Parse DungeonRouteSpec boss waypoints (map id -> spec) from the playerbots lifecycle header.

    Only the header is read (never the game logs). Returns {} if the file is missing; map 389 is
    absent from the current header, so it is simply not present in the result.
    """
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return {}
    text = re.sub(r"//[^\n]*", "", text)
    routes: Dict[int, Dict[str, Any]] = {}
    for m in _ROUTE_SPEC_RE.finditer(text):
        pts = []
        for i, p in enumerate(_ROUTE_POINT_RE.finditer(m.group(4))):
            pts.append({
                "i": i,
                "x": float(p.group(1)),
                "y": float(p.group(2)),
                "z": float(p.group(3)),
                "entry": int(p.group(4)),
                "name": p.group(5),
            })
        routes[int(m.group(1))] = {"key": m.group(3), "final_boss_entry": int(m.group(2)), "waypoints": pts}
    return routes


def _log_epoch(text: str) -> float:
    """Epoch for a Playerbots.log line stamped in local time ('YYYY-MM-DD HH:MM:SS ...')."""
    try:
        return datetime.datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").timestamp()
    except ValueError:
        return time.time()


def _xyz(s: str) -> Optional[List[float]]:
    try:
        return [float(v) for v in s.split(",")]
    except ValueError:
        return None


class CompanionLogTail:
    """Incremental tail of Playerbots.log for the dungeon view (own offset, bounded, lock-protected).

    Startup reads only the last DUNGEON_TAIL_BYTES; each poll reads at most that much and skips ahead
    if it ever falls further behind. Lines are kept verbatim in a bounded deque; `trip route` lines are
    dropped at ingest. Structured bits (lead decision, ready gate, bind, finalize) are parsed as they arrive.
    """

    LEAD_RE = re.compile(
        r"\[Companion\] (\S+) lead decision: target=(.+?) targetDist=(\S+) lead=(\S+) ownerGrouped=(\S+) "
        r"peek=(\S+) wp=\(([^)]*)\) pos=\(([^)]*)\) combat=(\S+)"
    )
    GATE_RE = re.compile(r"\[Companion\] (\S+) ready gate: reason=(\S+)(.*)$")
    BOUND_RE = re.compile(r"\[CompanionCoop\] Bound opportunity #(\d+) \(rev \d+\) to native LFG group (\d+)")
    FINAL_RE = re.compile(r"\[CompanionCoop\] Opportunity #(\d+) finalized as '(\w+)'")
    KV_RE = re.compile(r"(\w+)=(\S+)")

    def __init__(self, path: str = PLAYERBOTS_LOG, max_lines: int = DUNGEON_TAIL_LINES) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._pos = 0
        self._inode: Optional[int] = None
        self._align = False
        self.lines: collections.deque = collections.deque(maxlen=max_lines)
        self.lead: Dict[str, Dict[str, Any]] = {}
        self.gate: Dict[str, Dict[str, Any]] = {}
        self.binds: Dict[int, Dict[str, Any]] = {}
        self.finals: Dict[int, Dict[str, Any]] = {}
        with self._lock:
            self._poll_locked(prime=True)

    def poll(self) -> None:
        with self._lock:
            self._poll_locked()

    def snapshot(self) -> List[str]:
        with self._lock:
            return list(self.lines)

    def _poll_locked(self, prime: bool = False) -> None:
        try:
            st = os.stat(self.path)
        except OSError:
            return
        if prime or self._inode != st.st_ino or st.st_size < self._pos:
            self._inode = st.st_ino
            self._pos = max(0, st.st_size - DUNGEON_TAIL_BYTES)
            self._align = self._pos > 0
        elif st.st_size - self._pos > DUNGEON_TAIL_BYTES:
            # Fell more than one tail behind (burst or stall): skip ahead instead of replaying history.
            self._pos = st.st_size - DUNGEON_TAIL_BYTES
            self._align = True
        want = st.st_size - self._pos
        if want <= 0:
            return
        try:
            with open(self.path, "rb") as f:
                f.seek(self._pos)
                data = f.read(want)
        except OSError:
            return
        if self._align:
            # Mid-line seek point: drop the partial first line.
            self._align = False
            cut = data.find(b"\n")
            if cut < 0:
                self._pos += len(data)
                return
            data = data[cut + 1:]
            self._pos += cut + 1
        end = data.rfind(b"\n")
        if end < 0:
            return  # partial line still being written; retry next poll
        chunk = data[: end + 1]
        self._pos += len(chunk)
        for raw in chunk.split(b"\n"):
            if raw:
                self._ingest(raw.decode("utf-8", errors="replace").rstrip("\r"))

    def _ingest(self, text: str) -> None:
        if "trip route" in text:
            return
        self.lines.append(text)
        if "[Companion" not in text:
            return
        m = self.LEAD_RE.search(text)
        if m:
            self.lead[m.group(1)] = {
                "ts": _log_epoch(text),
                "raw": text,
                "target": m.group(2),
                "targetDist": _to_float(m.group(3)),
                "lead": m.group(4) == "true",
                "ownerGrouped": m.group(5) == "true",
                "peek": m.group(6) == "true",
                "wp": _xyz(m.group(7)),
                "pos": _xyz(m.group(8)),
                "combat": m.group(9) == "true",
            }
            return
        m = self.GATE_RE.search(text)
        if m:
            name, reason = m.group(1), m.group(2)
            ts = _log_epoch(text)
            prev = self.gate.get(name)
            # "Same reason" means an unbroken run of identical gate lines (gap <= 120 s).
            if prev and prev["reason"] == reason and ts - prev["ts"] <= 120:
                since = prev["reason_since"]
            else:
                since = ts
            self.gate[name] = {
                "ts": ts,
                "reason": reason,
                "reason_since": since,
                "fields": dict(self.KV_RE.findall(m.group(3))),
                "raw": text,
            }
            return
        m = self.BOUND_RE.search(text)
        if m:
            self.binds.setdefault(int(m.group(1)), {"ts": _log_epoch(text), "group": int(m.group(2)), "raw": text})
            return
        m = self.FINAL_RE.search(text)
        if m:
            self.finals[int(m.group(1))] = {"ts": _log_epoch(text), "state": m.group(2), "raw": text}


def _to_float(s: str) -> Optional[float]:
    try:
        return float(s)
    except ValueError:
        return None


def _as_int(v: Any) -> Optional[int]:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else None


class HostVitals:
    """Zero-subprocess host and worldserver/mysqld vitals via /proc."""

    def __init__(self) -> None:
        self._prev_cpu: Optional[Tuple[int, int]] = None
        self._prev_ws: Optional[Tuple[int, int, float]] = None
        self._clk_tck = os.sysconf(os.sysconf_names["SC_CLK_TCK"])

    def sample(self) -> Dict[str, Any]:
        # Host CPU %
        cpu_pct = 0.0
        try:
            with open("/proc/stat", "r") as f:
                parts = [int(x) for x in f.readline().split()[1:]]
            idle = parts[3] + (parts[4] if len(parts) > 4 else 0)
            total = sum(parts)
            if self._prev_cpu is not None:
                d_tot = total - self._prev_cpu[0]
                d_idle = idle - self._prev_cpu[1]
                if d_tot > 0:
                    cpu_pct = round(100.0 * (1.0 - d_idle / d_tot), 1)
            self._prev_cpu = (total, idle)
        except Exception:
            pass

        # Host RAM & Swap
        mem_total = mem_avail = swap_total = swap_free = 0
        try:
            with open("/proc/meminfo", "r") as f:
                for line in f:
                    k, v = line.split(":", 1)
                    val_kb = int(v.strip().split()[0])
                    if k == "MemTotal":
                        mem_total = val_kb
                    elif k == "MemAvailable":
                        mem_avail = val_kb
                    elif k == "SwapTotal":
                        swap_total = val_kb
                    elif k == "SwapFree":
                        swap_free = val_kb
        except Exception:
            pass
        mem_used = max(0, mem_total - mem_avail)
        swap_used = max(0, swap_total - swap_free)

        # Disk free on /
        du = shutil.disk_usage("/")
        disk_pct = round(100.0 * du.used / max(1, du.total), 1)
        disk_free_gb = round(du.free / (1024 ** 3), 1)

        # Find worldserver & mysqld processes in /proc
        ws_rss_mib = 0.0
        ws_cpu_pct = 0.0
        ws_up = False
        ws_uptime_s = 0
        db_rss_mib = 0.0
        db_up = False
        auth_up = False

        try:
            with open("/proc/uptime", "r") as f:
                host_uptime = float(f.read().split()[0])
        except Exception:
            host_uptime = 0.0

        try:
            for pid_str in os.listdir("/proc"):
                if not pid_str.isdigit():
                    continue
                try:
                    with open(f"/proc/{pid_str}/comm", "r") as f:
                        comm = f.read().strip()
                    if comm not in ("worldserver", "mysqld", "authserver"):
                        continue
                    with open(f"/proc/{pid_str}/stat", "r") as f:
                        raw = f.read()
                    rparen = raw.rfind(")")
                    fields = raw[rparen + 2 :].split()
                    rss_pages = int(fields[21])
                    rss_mib = round((rss_pages * 4096) / (1024 * 1024), 1)
                    if comm == "worldserver":
                        ws_up = True
                        ws_rss_mib = rss_mib
                        utime = int(fields[11])
                        stime = int(fields[12])
                        start_ticks = int(fields[19])
                        ws_uptime_s = max(0, int(host_uptime - (start_ticks / self._clk_tck)))
                        now = time.monotonic()
                        pid_int = int(pid_str)
                        if self._prev_ws is not None and self._prev_ws[0] == pid_int:
                            dt = now - self._prev_ws[2]
                            if dt > 0.2:
                                d_ticks = (utime + stime) - self._prev_ws[1]
                                ws_cpu_pct = round(100.0 * (d_ticks / self._clk_tck) / dt, 1)
                        self._prev_ws = (pid_int, utime + stime, now)
                    elif comm == "mysqld":
                        db_up = True
                        db_rss_mib = rss_mib
                    elif comm == "authserver":
                        auth_up = True
                except Exception:
                    continue
        except Exception:
            pass

        return {
            "host_cpu_pct": cpu_pct,
            "mem_used_gib": round(mem_used / (1024 * 1024), 2),
            "mem_total_gib": round(mem_total / (1024 * 1024), 2),
            "mem_avail_gib": round(mem_avail / (1024 * 1024), 2),
            "mem_pct": round(100.0 * mem_used / max(1, mem_total), 1),
            "swap_used_gib": round(swap_used / (1024 * 1024), 2),
            "disk_pct": disk_pct,
            "disk_free_gb": disk_free_gb,
            "worldserver_up": ws_up,
            "worldserver_rss_mib": ws_rss_mib,
            "worldserver_cpu_pct": ws_cpu_pct,
            "worldserver_uptime_s": ws_uptime_s,
            "database_up": db_up,
            "database_rss_mib": db_rss_mib,
            "authserver_up": auth_up,
        }


class AzerothCollector:
    """Background polling loop assembling the full read-only world snapshot."""

    def __init__(self, poll_interval_s: float = 4.0) -> None:
        self.poll_interval_s = poll_interval_s
        self.db = PersistentMySQLPipe()
        self.logs = LogMonitor()
        self.vitals = HostVitals()
        self.companion_tail = CompanionLogTail()
        self._coop_routes = load_coop_routes()
        self._dungeon_lock = threading.RLock()
        self._dungeon_cache: Optional[Tuple[float, bytes]] = None
        self._live_last: Tuple[float, Dict[int, Dict[str, Any]]] = (0.0, {})
        self._live_moves: Dict[int, Dict[str, Any]] = {}
        self._hp_max_seen: Dict[int, int] = {}

        self._lock = threading.Lock()
        self._state: Dict[str, Any] = {}
        self._version = 0
        self._xp_table: Dict[int, int] = {}
        self._map_meta: Dict[str, Any] = {}
        try:
            with open(WORLDMAP_META_FILE, "r", encoding="utf-8") as f:
                self._map_meta = json.load(f)
        except Exception:
            self._map_meta = {"world": None, "continents": {}, "zones": {}}
        self._stop = threading.Event()
        self._refresh_event = threading.Event()
        self._last_db_ok_ts: float = 0.0
        self._thread = threading.Thread(target=self._run, name="collector", daemon=True)

    def start(self) -> None:
        self.refresh_once()
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._refresh_event.set()
        self.db._close()

    def request_refresh(self) -> None:
        """Signal the collector thread to refresh asynchronously (never blocks HTTP threads, Issue #72)."""
        self._refresh_event.set()

    def get_snapshot(self) -> Tuple[int, Dict[str, Any]]:
        with self._lock:
            snap = dict(self._state) if isinstance(self._state, dict) else {}
            if snap:
                age = int(max(0.0, time.time() - self._last_db_ok_ts)) if self._last_db_ok_ts > 0 else 9999
                snap["data_age_sec"] = age
            return self._version, snap

    def _run(self) -> None:
        while not self._stop.is_set():
            self._refresh_event.clear()
            t0 = time.monotonic()
            try:
                self.refresh_once()
            except Exception as exc:
                # Log collector errors server-side ONLY (never leak exception strings in API JSON, Issues #71/#72)
                print(f"[collector] refresh_once error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                with self._lock:
                    if isinstance(self._state, dict):
                        self._state["db_ok"] = False
                        self._version += 1
            elapsed = time.monotonic() - t0
            wait_s = max(0.5, self.poll_interval_s - elapsed)
            self._refresh_event.wait(wait_s)

    def refresh_once(self) -> None:
        self.logs.poll()
        try:
            # Keep the dungeon tail and per-guid move/HP trackers warm even when nobody is viewing /api/dungeon.
            self.companion_tail.poll()
            self._dungeon_live_units()
        except Exception as exc:
            print(f"[collector] dungeon tracker error: {type(exc).__name__}", file=sys.stderr, flush=True)
        vitals = self.vitals.sample()
        now = datetime.datetime.now()

        # 0. Load player_xp_for_level once (cached in memory)
        if not self._xp_table:
            xp_rows = self.db.query("SELECT level, Experience FROM acore_world.player_xp_for_level")
            self._xp_table = {int(r[0]): int(r[1]) for r in xp_rows if len(r) >= 2}

        # 1. Realmlist status
        realm_rows = self.db.query(
            "SELECT name, address, port, flag FROM acore_auth.realmlist LIMIT 1"
        )
        realm = {
            "name": realm_rows[0][0] if realm_rows else "AzerothCore",
            "address": realm_rows[0][1] if realm_rows else os.getenv("AZEROTH_REALM_FALLBACK_HOST", "127.0.0.1"),
            "port": int(realm_rows[0][2]) if realm_rows else 8085,
            "flag": int(realm_rows[0][3]) if realm_rows else 2,
        }

        # 2. Raid Gate stage
        rg_rows = self.db.query(
            "SELECT stage, unlocked_at, killed_by FROM acore_characters.raid_gate ORDER BY stage DESC LIMIT 1"
        )
        raid_stage = int(rg_rows[0][0]) if rg_rows else 0
        raid_caps = {0: 60, 1: 70, 2: 80}
        raid_cap = raid_caps.get(raid_stage, 60)
        prof_cap = {0: 300, 1: 375, 2: 450}.get(raid_stage, 300)

        # 0b. Read optional 3-second real-time position snapshot if fresh (< 20s old)
        live_pos: Dict[int, Dict[str, Any]] = {}
        weekly_event = ""
        try:
            st = os.stat(LIVE_POS_FILE)
            if time.time() - st.st_mtime < 20.0:
                with open(LIVE_POS_FILE, "r", encoding="utf-8") as f:
                    raw_lp = json.load(f)
                weekly_event = str(raw_lp.get("weekly_event") or "")
                for row in raw_lp.get("units", []):
                    live_pos[int(row["g"])] = row
        except Exception:
            pass

        # 0c. Read optional Hearthcore AI Brain active session plans + SQLite audit + credit balance
        ai_brain: Dict[str, Any] = {
            "model": "",
            "effort": "medium",
            "daily_cap": 500,
            "today": {},
            "active_list": [],
            "history": [],
            "est_cost_usd": 0.0,
            "quartermaster": None,
            "balance": {
                "credit_total_usd": 98.0,
                "spent_total_usd": 0.0,
                "spent_today_usd": 0.0,
                "remaining_usd": 98.0,
                "daily_burn_usd": 0.0,
                "reset_date": "2026-12-02",
                "days_left": 0,
            },
            "all_time": {
                "plans": 0,
                "levels": 0,
                "skillups": 0,
                "orders": 0,
                "qm_runs": 0,
            },
            "model_stats": [],
            "budget": {},
            "phase2_shadow": None,
            "phase2_readiness": None,
            "memory": {
                "open_intentions": {},
                "completed_intentions": [],
                "operational_alerts": [],
                "active_reservations": {},
                "fatigue_count": 0,
            },
        }
        ai_plans_by_slug: Dict[str, Dict[str, Any]] = {}

        try:
            if _HC_ROOT not in sys.path:
                sys.path.insert(0, _HC_ROOT)
            from hearthcore.budget import estimate_cost_usd as _hc_cost_usd
            from hearthcore.budget import recommend_pacing as _hc_recommend_pacing
        except Exception:
            _hc_cost_usd = None
            _hc_recommend_pacing = None

        def _cost_usd(model_name: str, in_t: int, out_t: int) -> float:
            if _hc_cost_usd is not None:
                return _hc_cost_usd(model_name, in_t, out_t)
            ml = (model_name or "").lower()
            if "opus" in ml:
                ir, or_ = 15.0, 75.0
            elif "sonnet" in ml:
                ir, or_ = 2.0, 10.0
            elif "haiku" in ml:
                ir, or_ = 0.10, 0.50
            else:
                ir, or_ = 15.0, 75.0
            return (in_t * ir + out_t * or_) / 1_000_000.0

        # Read ONLY non-secret display config from .env + dashboard_overrides.env (never touches ANTHROPIC_API_KEY)
        env_pub: Dict[str, str] = {}
        try:
            for env_f in (AI_ENV_FILE, AI_OVERRIDES_FILE):
                if os.path.isfile(env_f):
                    with open(env_f, "r", encoding="utf-8") as ef:
                        for raw_line in ef:
                            ln = raw_line.strip()
                            if not ln or ln.startswith("#") or "=" not in ln:
                                continue
                            ek, ev = ln.split("=", 1)
                            ek = ek.strip()
                            if ek in ("ANTHROPIC_MODEL", "ANTHROPIC_EFFORT", "HEARTHCORE_DAILY_CALL_CAP",
                                      "HEARTHCORE_CREDIT_USD", "HEARTHCORE_CREDIT_RESET",
                                      "HEARTHCORE_MONTHLY_BUDGET_USD", "HEARTHCORE_SMART_PACING"):
                                env_pub[ek] = ev.strip().strip('"').strip("'")
        except Exception:
            pass

        credit_total = float(env_pub.get("HEARTHCORE_CREDIT_USD", "25.0") or 25.0)
        reset_str = env_pub.get("HEARTHCORE_CREDIT_RESET", "2026-12-30") or "2026-12-30"
        today_utc = datetime.datetime.now(datetime.timezone.utc).date()
        period_start_str = today_utc.replace(day=1).isoformat()
        next_reset_str = reset_str
        days_left = 0
        try:
            rdt = datetime.date.fromisoformat(reset_str)
            reset_day = rdt.day
            y, m = today_utc.year, today_utc.month
            eff_day = min(reset_day, calendar.monthrange(y, m)[1])
            if today_utc.day < eff_day:
                next_d = today_utc.replace(day=eff_day)
                py, pm = (y - 1, 12) if m == 1 else (y, m - 1)
                start_d = datetime.date(py, pm, min(reset_day, calendar.monthrange(py, pm)[1]))
            else:
                start_d = today_utc.replace(day=eff_day)
                ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
                next_d = datetime.date(ny, nm, min(reset_day, calendar.monthrange(ny, nm)[1]))
            period_start_str = start_d.isoformat()
            next_reset_str = next_d.isoformat()
            days_left = max(0, (next_d - today_utc).days)
        except Exception:
            pass

        try:
            if os.path.isfile(AI_PLANS_FILE):
                with open(AI_PLANS_FILE, "r", encoding="utf-8") as f:
                    raw_ai = json.load(f)
                ai_brain["model"] = env_pub.get("ANTHROPIC_MODEL") or str(raw_ai.get("model") or "")
                ai_brain["effort"] = env_pub.get("ANTHROPIC_EFFORT") or str(raw_ai.get("effort") or "medium")
                ai_brain["daily_cap"] = int(env_pub.get("HEARTHCORE_DAILY_CALL_CAP") or raw_ai.get("daily_cap") or 500)
                ai_brain["today"] = raw_ai.get("today", {}) or {}
                ai_plans_by_slug = raw_ai.get("plans", {}) or {}
                if isinstance(raw_ai.get("memory"), dict):
                    ai_brain["memory"] = raw_ai["memory"]
                if isinstance(raw_ai.get("budget"), dict):
                    ai_brain["budget"] = raw_ai["budget"]
                if isinstance(raw_ai.get("ab_report"), dict):
                    ai_brain["ab_report"] = raw_ai["ab_report"]
                ai_brain["stale_alarm"] = bool(raw_ai.get("stale_alarm"))
                # Surface recent failure alerts from runtime/failure_alerts.log so alerts reach the operator!
                alerts_log = os.path.join(_HC_ROOT, "runtime", "failure_alerts.log")
                if os.path.isfile(alerts_log):
                    try:
                        with open(alerts_log, "r", encoding="utf-8") as af:
                            tail_lines = af.read().splitlines()[-10:]
                        ai_brain["failure_alerts"] = [json.loads(ln) for ln in tail_lines if ln.strip().startswith("{")]
                    except Exception:
                        ai_brain["failure_alerts"] = []
            if os.path.isfile(AI_QM_FILE):
                with open(AI_QM_FILE, "r", encoding="utf-8") as f:
                    ai_brain["quartermaster"] = json.load(f)
            if os.path.isfile(AI_P2_SHADOW_FILE):
                with open(AI_P2_SHADOW_FILE, "r", encoding="utf-8") as f:
                    ai_brain["phase2_shadow"] = json.load(f)
            if os.path.isfile(AI_P2_READY_FILE):
                with open(AI_P2_READY_FILE, "r", encoding="utf-8") as f:
                    ai_brain["phase2_readiness"] = json.load(f)
            if os.path.isfile(AI_BRAIN_DB):
                now_epoch = int(time.time())
                today_key = now.strftime("%Y-%m-%d")
                conn = sqlite3.connect(f"file:{AI_BRAIN_DB}?mode=ro", uri=True, timeout=1.0)
                conn.row_factory = sqlite3.Row
                try:
                    # Live today totals directly from SQLite (always fresh even between ticks)
                    pcols = {r[1] for r in conn.execute("PRAGMA table_info(plans)").fetchall()}
                    has_out = "outcome_levels" in pcols
                    out_sel = (
                        "COALESCE(SUM(outcome_levels),0) AS ol, COALESCE(SUM(outcome_skillups),0) AS os, COALESCE(SUM(outcome_orders),0) AS oo"
                        if has_out else "0 AS ol, 0 AS os, 0 AS oo"
                    )
                    day_r = conn.execute(f"""
                        SELECT COUNT(*) AS total,
                               SUM(CASE WHEN source='anthropic' THEN 1 ELSE 0 END) AS ai_ok,
                               SUM(CASE WHEN source='fallback_after_api' THEN 1 ELSE 0 END) AS ai_err,
                               SUM(CASE WHEN source='fallback' THEN 1 ELSE 0 END) AS fb,
                               COALESCE(SUM(input_tokens), 0) AS in_tok,
                               COALESCE(SUM(output_tokens), 0) AS out_tok,
                               COALESCE(AVG(CASE WHEN source='anthropic' THEN latency_ms END), 0) AS avg_ms,
                               {out_sel}
                        FROM plans WHERE day_key = ?
                    """, (today_key,)).fetchone()
                    ai_brain["today"] = {
                        "total": int(day_r["total"] or 0),
                        "ai_ok": int(day_r["ai_ok"] or 0),
                        "ai_err": int(day_r["ai_err"] or 0),
                        "fallback": int(day_r["fb"] or 0),
                        "input_tokens": int(day_r["in_tok"] or 0),
                        "output_tokens": int(day_r["out_tok"] or 0),
                        "avg_latency_ms": int(day_r["avg_ms"] or 0),
                        "outcome_levels": int(day_r["ol"] or 0),
                        "outcome_skillups": int(day_r["os"] or 0),
                        "outcome_orders": int(day_r["oo"] or 0),
                    }

                    # All-time model scorecard & exact spend across plans + quartermaster_runs
                    spent_total = 0.0
                    spent_today = 0.0
                    model_map: Dict[str, Dict[str, Any]] = {}
                    m_rows = conn.execute(f"""
                        SELECT model,
                               COUNT(*) AS cnt,
                               SUM(CASE WHEN source='anthropic' THEN 1 ELSE 0 END) AS ok_cnt,
                               COALESCE(SUM(input_tokens), 0) AS in_t,
                               COALESCE(SUM(output_tokens), 0) AS out_t,
                               COALESCE(AVG(CASE WHEN source='anthropic' THEN latency_ms END), 0) AS avg_ms,
                               {out_sel}
                        FROM plans
                        WHERE source IN ('anthropic', 'fallback_after_api')
                        GROUP BY model
                    """).fetchall()
                    all_plans = 0
                    all_lvls = 0
                    all_sks = 0
                    all_ords = 0
                    for mr in m_rows:
                        mname = mr["model"] or "unknown"
                        c_usd = _cost_usd(mname, int(mr["in_t"]), int(mr["out_t"]))
                        spent_total += c_usd
                        cnt = int(mr["cnt"] or 0)
                        okc = int(mr["ok_cnt"] or 0)
                        all_plans += cnt
                        all_lvls += int(mr["ol"] or 0)
                        all_sks += int(mr["os"] or 0)
                        all_ords += int(mr["oo"] or 0)
                        model_map[mname] = {
                            "model": mname,
                            "role": "Companion Planner",
                            "calls": cnt,
                            "ok_pct": round(100.0 * okc / max(1, cnt), 1),
                            "avg_ms": int(mr["avg_ms"] or 0),
                            "levels": int(mr["ol"] or 0),
                            "skillups": int(mr["os"] or 0),
                            "orders": int(mr["oo"] or 0),
                            "cost_usd": round(c_usd, 4),
                        }

                    # Today's plan spend by model
                    for tr in conn.execute(
                        "SELECT model, COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0) FROM plans WHERE day_key = ? GROUP BY model",
                        (today_key,),
                    ).fetchall():
                        spent_today += _cost_usd(tr[0], int(tr[1]), int(tr[2]))

                    # Quartermaster runs spend
                    qm_runs_cnt = 0
                    has_qm = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='quartermaster_runs'").fetchone()[0] > 0
                    if has_qm:
                        for qr in conn.execute("""
                            SELECT model, COUNT(*) AS cnt,
                                   COALESCE(SUM(input_tokens), 0) AS in_t,
                                   COALESCE(SUM(output_tokens), 0) AS out_t,
                                   COALESCE(AVG(latency_ms), 0) AS avg_ms
                            FROM quartermaster_runs WHERE source = 'anthropic' GROUP BY model
                        """).fetchall():
                            mname = qr["model"] or "claude-sonnet-5-5"
                            q_usd = _cost_usd(mname, int(qr["in_t"]), int(qr["out_t"]))
                            spent_total += q_usd
                            qm_runs_cnt += int(qr["cnt"] or 0)
                            key_qm = f"{mname} (Quartermaster)"
                            model_map[key_qm] = {
                                "model": mname,
                                "role": "Guild Quartermaster",
                                "calls": int(qr["cnt"] or 0),
                                "ok_pct": 100.0,
                                "avg_ms": int(qr["avg_ms"] or 0),
                                "levels": 0,
                                "skillups": 0,
                                "orders": 0,
                                "cost_usd": round(q_usd, 4),
                            }
                        today_start = int(datetime.datetime.combine(now.date(), datetime.time.min).timestamp())
                        for qtr in conn.execute(
                            "SELECT model, COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0) FROM quartermaster_runs WHERE ran_at >= ? GROUP BY model",
                            (today_start,),
                        ).fetchall():
                            spent_today += _cost_usd(qtr[0], int(qtr[1]), int(qtr[2]))

                    # Current billing-cycle spend & daily burn (exact same formula as BudgetLedger.summary():
                    # ok/rejected/reconciled at actual_usd + reserved/uncertain at reserved_usd).
                    today_utc_key = today_utc.isoformat()
                    has_ledger = conn.execute(
                        "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='api_ledger'"
                    ).fetchone()[0] > 0
                    if has_ledger:
                        spent_cycle = float(conn.execute(
                            "SELECT COALESCE(SUM(CASE WHEN status IN ('ok','rejected','reconciled') THEN actual_usd "
                            "WHEN status IN ('reserved','uncertain') THEN reserved_usd ELSE 0.0 END), 0.0) "
                            "FROM api_ledger WHERE day_key >= ?",
                            (period_start_str,),
                        ).fetchone()[0] or 0.0)
                        spent_today = float(conn.execute(
                            "SELECT COALESCE(SUM(CASE WHEN status IN ('ok','rejected','reconciled') THEN actual_usd "
                            "WHEN status IN ('reserved','uncertain') THEN reserved_usd ELSE 0.0 END), 0.0) "
                            "FROM api_ledger WHERE day_key = ?",
                            (today_utc_key,),
                        ).fetchone()[0] or 0.0)
                        days_active = int(conn.execute(
                            "SELECT COUNT(DISTINCT day_key) FROM api_ledger "
                            "WHERE day_key >= ? AND status IN ('ok', 'rejected', 'reconciled', 'reserved', 'uncertain')",
                            (period_start_str,),
                        ).fetchone()[0] or 1)
                    else:
                        spent_cycle = 0.0
                        for pr in conn.execute(
                            "SELECT model, COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0) "
                            "FROM plans WHERE source IN ('anthropic', 'fallback_after_api') AND day_key >= ? GROUP BY model",
                            (period_start_str,),
                        ).fetchall():
                            spent_cycle += _cost_usd(pr[0], int(pr[1]), int(pr[2]))
                        if has_qm:
                            period_start_ts = int(datetime.datetime.combine(
                                datetime.date.fromisoformat(period_start_str),
                                datetime.time.min,
                                tzinfo=datetime.timezone.utc,
                            ).timestamp())
                            for qr in conn.execute(
                                "SELECT model, COALESCE(SUM(input_tokens),0), COALESCE(SUM(output_tokens),0) "
                                "FROM quartermaster_runs WHERE source = 'anthropic' AND ran_at >= ? GROUP BY model",
                                (period_start_ts,),
                            ).fetchall():
                                spent_cycle += _cost_usd(qr[0], int(qr[1]), int(qr[2]))
                        days_active = int(conn.execute(
                            "SELECT COUNT(DISTINCT day_key) FROM plans WHERE day_key >= ?",
                            (period_start_str,),
                        ).fetchone()[0] or 1)
                    daily_burn = spent_cycle / max(1, days_active)

                    cap_usd = (
                        float(env_pub["HEARTHCORE_MONTHLY_BUDGET_USD"])
                        if env_pub.get("HEARTHCORE_MONTHLY_BUDGET_USD")
                        else round(max(1.0, min(85.0, credit_total * 0.88)), 2) if credit_total > 0 else 0.0
                    )
                    remaining_cycle = round(max(0.0, credit_total - spent_cycle), 2)
                    remaining_cap = round(max(0.0, cap_usd - spent_cycle), 2)
                    pacing_on = (env_pub.get("HEARTHCORE_SMART_PACING") or "").strip().lower() in ("1", "true", "yes", "on")
                    if _hc_recommend_pacing is not None:
                        pacing_info = _hc_recommend_pacing(remaining_cap, days_left)
                        pacing_info["enabled"] = pacing_on
                    else:
                        eff_days = max(1, int(days_left))
                        daily_allow = round((remaining_cap * 0.90) / eff_days, 2)
                        if daily_allow < 0.25:
                            p_tier, p_pm, p_pe, p_qm, p_qe = "conserve", "claude-haiku-5-5", "low", "claude-haiku-5-5", "low"
                        elif daily_allow < 0.60:
                            p_tier, p_pm, p_pe, p_qm, p_qe = "economy", "claude-haiku-5-5", "medium", "claude-haiku-5-5", "medium"
                        elif daily_allow < 1.40:
                            p_tier, p_pm, p_pe, p_qm, p_qe = "boost_qm", "claude-haiku-5-5", "high", "claude-sonnet-5-5", "medium"
                        elif daily_allow < 2.50:
                            p_tier, p_pm, p_pe, p_qm, p_qe = "full_sonnet", "claude-sonnet-5-5", "medium", "claude-sonnet-5-5", "high"
                        else:
                            p_tier, p_pm, p_pe, p_qm, p_qe = "max_quality", "claude-sonnet-5-5", "high", "claude-sonnet-5-5", "high"
                        pacing_info = {
                            "enabled": pacing_on,
                            "tier": p_tier,
                            "daily_allowance_usd": daily_allow,
                            "days_left": eff_days,
                            "planner_model": p_pm,
                            "planner_effort": p_pe,
                            "quartermaster_model": p_qm,
                            "quartermaster_effort": p_qe,
                        }
                    if pacing_on:
                        ai_brain["model"] = pacing_info["planner_model"]
                        ai_brain["effort"] = pacing_info["planner_effort"]

                    if isinstance(ai_brain.get("budget"), dict):
                        ai_brain["budget"]["monthly_cap_usd"] = round(cap_usd, 2)
                        ai_brain["budget"]["monthly_committed_usd"] = round(spent_cycle, 4)
                        ai_brain["budget"]["monthly_settled_usd"] = round(spent_cycle, 4)
                        ai_brain["budget"]["monthly_remaining_usd"] = remaining_cap
                        ai_brain["budget"]["month_key"] = period_start_str
                        ai_brain["budget"]["pacing"] = pacing_info

                    ai_brain["est_cost_usd"] = round(spent_today, 4)
                    ai_brain["balance"] = {
                        "credit_total_usd": round(credit_total, 2),
                        "spent_total_usd": round(spent_cycle, 4),
                        "spent_today_usd": round(spent_today, 4),
                        "remaining_usd": remaining_cycle,
                        "daily_burn_usd": round(daily_burn, 3),
                        "reset_date": next_reset_str,
                        "reset_tz": "00:00 UTC",
                        "days_left": days_left,
                        "pacing": pacing_info,
                    }
                    ai_brain["all_time"] = {
                        "plans": all_plans,
                        "levels": all_lvls,
                        "skillups": all_sks,
                        "orders": all_ords,
                        "qm_runs": qm_runs_cnt,
                    }
                    ai_brain["model_stats"] = list(model_map.values())

                    # Latest active/recent APPLIED live plan per companion (shadow plans excluded, Issue #7)
                    has_pstate = "plan_state" in pcols
                    live_where = "WHERE applied = 1 AND COALESCE(plan_state, 'applied') != 'shadow'" if has_pstate else "WHERE applied = 1"
                    lat_rows = conn.execute(f"""
                        SELECT p.* FROM plans p
                        INNER JOIN (
                            SELECT character_id, MAX(id) AS max_id FROM plans {live_where} GROUP BY character_id
                        ) m ON m.max_id = p.id
                        ORDER BY (p.expires_at > ?) DESC, p.planned_at DESC
                    """, (now_epoch,)).fetchall()
                    active_list = []
                    for r in lat_rows:
                        cpp_w = json.loads(r["cpp_weights"] or "{}")
                        top_w = sorted(
                            ((k, float(v)) for k, v in cpp_w.items() if abs(float(v) - 1.0) >= 0.08),
                            key=lambda kv: -abs(kv[1] - 1.0),
                        )[:5]
                        p_meta = ai_plans_by_slug.get(r["character_id"]) or {}
                        prop_status = (r["proposal_status"] if "proposal_status" in pcols else "") or p_meta.get("proposal_status") or "proposed"
                        advisory_only = bool(r["advisory_only"]) if "advisory_only" in pcols else bool(p_meta.get("advisory_only"))
                        active_list.append({
                            "character_id": r["character_id"],
                            "source": r["source"],
                            "model": r["model"],
                            "effort": r["effort"],
                            "primary_goal_id": r["primary_goal_id"],
                            "primary_desc": r["primary_desc"],
                            "secondary_goal_ids": json.loads(r["secondary_goal_ids"] or "[]"),
                            "reason_code": r["reason_code"],
                            "session_minutes": int(r["session_minutes"]),
                            "rem_minutes": max(0, (int(r["expires_at"]) - now_epoch) // 60),
                            "active": int(r["expires_at"]) > now_epoch,
                            "applied": bool(r["applied"]),
                            "proposal_status": prop_status,
                            "proposal_reason": (r["proposal_reason"] if "proposal_reason" in pcols else "") or p_meta.get("proposal_reason") or "",
                            "advisory_only": advisory_only,
                            "outcome_class": p_meta.get("outcome_class") or "",
                            "top_weights": [{"k": k, "v": round(v, 2)} for k, v in top_w],
                            "input_tokens": int(r["input_tokens"]),
                            "output_tokens": int(r["output_tokens"]),
                            "latency_ms": int(r["latency_ms"]),
                            "error_note": r["error_note"] or "",
                            "outcome_levels": int(r["outcome_levels"]) if has_out else 0,
                            "outcome_skillups": int(r["outcome_skillups"]) if has_out else 0,
                            "outcome_orders": int(r["outcome_orders"]) if has_out else 0,
                            "outcome_xp": int(r["outcome_xp"]) if "outcome_xp" in pcols else 0,
                            "outcome_quests": int(r["outcome_quests"]) if "outcome_quests" in pcols else 0,
                            "open_intentions": p_meta.get("open_intentions") or [],
                            "fatigue_category": p_meta.get("fatigue_category") or "",
                            "fatigue_streak": int(p_meta.get("fatigue_streak") or 0),
                            "stalled_goal_id": p_meta.get("stalled_goal_id") or "",
                        })
                    ai_brain["active_list"] = active_list

                    hist_rows = conn.execute("""
                        SELECT id, planned_at, character_id, source, model, effort,
                               primary_goal_id, primary_desc, reason_code, session_minutes,
                               input_tokens, output_tokens, latency_ms, applied, error_note
                        FROM plans ORDER BY id DESC LIMIT 30
                    """).fetchall()
                    ai_brain["history"] = [
                        {
                            "id": int(r["id"]),
                            "time_str": datetime.datetime.fromtimestamp(int(r["planned_at"])).strftime("%H:%M"),
                            "character_id": r["character_id"],
                            "source": r["source"],
                            "model": r["model"],
                            "effort": r["effort"],
                            "primary_goal_id": r["primary_goal_id"],
                            "primary_desc": r["primary_desc"],
                            "reason_code": r["reason_code"],
                            "session_minutes": int(r["session_minutes"]),
                            "input_tokens": int(r["input_tokens"]),
                            "output_tokens": int(r["output_tokens"]),
                            "cost_usd": round(_cost_usd(r["model"], int(r["input_tokens"]), int(r["output_tokens"])), 4),
                            "latency_ms": int(r["latency_ms"]),
                            "applied": bool(r["applied"]),
                            "error_note": r["error_note"] or "",
                        }
                        for r in hist_rows
                    ]
                finally:
                    conn.close()
        except Exception:
            pass

        # 3. Online human players (non-RNDBOT, non-companion; never exposes login account username, Issue #71)
        human_rows = self.db.query("""
            SELECT c.guid, c.name, c.level, c.class, c.race, c.gender, c.zone, c.money, c.xp,
                   c.map, c.position_x, c.position_y
            FROM acore_characters.characters c
            JOIN acore_auth.account a ON a.id = c.account
            WHERE c.online = 1
              AND a.username NOT LIKE 'RNDBOT%'
              AND c.name NOT IN (SELECT name FROM acore_characters.companion_schedule)
            ORDER BY c.level DESC, c.name
        """)
        humans = []
        for r in human_rows:
            guid = int(r[0])
            cls_id = int(r[3])
            race_id = int(r[4])
            gender = int(r[5])
            lvl = int(r[2])
            xp = int(r[8])
            xp_max = self._xp_table.get(lvl, 0)
            xp_pct = round(min(100.0, 100.0 * xp / xp_max), 1) if xp_max > 0 else 100.0
            lp = live_pos.get(guid)
            map_id = int(lp["m"]) if lp else int(r[9])
            pos_x = float(lp["x"]) if lp else float(r[10])
            pos_y = float(lp["y"]) if lp else float(r[11])
            zid = int(lp["z"]) if lp else int(r[6])
            cls = CLASSES.get(cls_id, {"name": "?", "short": "?", "color": "#fff"})
            humans.append({
                "guid": guid,
                "name": r[1],
                "level": lvl,
                "class_id": cls_id,
                "class_name": cls["name"],
                "class_color": cls["color"],
                "race_id": race_id,
                "gender": gender,
                "race": RACES.get(race_id, "?"),
                "zone_id": zid,
                "zone": zone_name(zid),
                "map_id": map_id,
                "x": pos_x,
                "y": pos_y,
                "gold": round(int(r[7]) / 10000.0, 1),
                "xp": xp,
                "xp_max": xp_max,
                "xp_pct": xp_pct,
            })

        # 4. All 38 companions + schedule + profiles + live health, xp, position & bag usage
        comp_rows = self.db.query("""
            SELECT c.guid, c.name, c.level, c.class, c.race, c.gender, c.zone, c.online,
                   c.totaltime, c.money, c.health, c.xp,
                   s.shift_group, s.start_hour, s.end_hour, s.days_mask, s.always_online,
                   COALESCE(p.archetype, ''), COALESCE(p.culture, ''), COALESCE(p.bio, ''),
                   (SELECT COUNT(*) FROM acore_characters.character_inventory ci
                    WHERE ci.guid = c.guid AND ((ci.bag = 0 AND ci.slot BETWEEN 23 AND 38) OR ci.bag > 0)) AS bag_used,
                   (16 + COALESCE((SELECT SUM(it.ContainerSlots)
                    FROM acore_characters.character_inventory ci
                    JOIN acore_characters.item_instance ii ON ii.guid = ci.item
                    JOIN acore_world.item_template it ON it.entry = ii.itemEntry
                    WHERE ci.guid = c.guid AND ci.bag = 0 AND ci.slot BETWEEN 19 AND 22), 0)) AS bag_total,
                   c.map, c.position_x, c.position_y
            FROM acore_characters.companion_schedule s
            JOIN acore_characters.characters c ON c.name = s.name
            LEFT JOIN acore_characters.companion_profiles p ON p.guid = c.guid
            ORDER BY c.online DESC, s.shift_group, c.level DESC, c.name
        """)

        # Resolve live item name & bag count for any online companion currently gather-farming
        gather_pairs = []
        for r in comp_rows:
            g_id = int(r[0])
            is_on = (g_id in live_pos) if live_pos else (int(r[7]) == 1)
            if is_on:
                act_raw = self.logs.bot_activity.get(r[1])
                if act_raw and act_raw.get("item_id"):
                    gather_pairs.append((g_id, act_raw["item_id"]))
        gather_live: Dict[Tuple[int, int], Tuple[str, int]] = {}
        if gather_pairs:
            g_ids = ",".join(str(g) for g, _ in gather_pairs)
            i_ids = ",".join(str(i) for _, i in gather_pairs)
            g_rows = self.db.query(f"""
                SELECT ci.guid, ii.itemEntry, it.name, COALESCE(SUM(ii.count), 0)
                FROM acore_characters.character_inventory ci
                JOIN acore_characters.item_instance ii ON ii.guid = ci.item
                JOIN acore_world.item_template it ON it.entry = ii.itemEntry
                WHERE ci.guid IN ({g_ids}) AND ii.itemEntry IN ({i_ids})
                GROUP BY ci.guid, ii.itemEntry, it.name
            """)
            for gr in g_rows:
                gather_live[(int(gr[0]), int(gr[1]))] = (gr[2], int(gr[3]))
            # Also resolve item names even when count is 0
            n_rows = self.db.query(f"SELECT entry, name FROM acore_world.item_template WHERE entry IN ({i_ids})")
            item_names_map = {int(nr[0]): nr[1] for nr in n_rows}
        else:
            item_names_map = {}

        # 5. Companion skills
        skill_ids_csv = ",".join(str(k) for k in ALL_TRACKED_SKILLS.keys())
        skill_rows = self.db.query(f"""
            SELECT cs.guid, cs.skill, cs.value, cs.max
            FROM acore_characters.character_skills cs
            JOIN acore_characters.characters c ON c.guid = cs.guid
            JOIN acore_characters.companion_schedule s ON s.name = c.name
            WHERE cs.skill IN ({skill_ids_csv})
        """)
        skills_by_guid: Dict[int, List[Dict[str, Any]]] = collections.defaultdict(list)
        for r in skill_rows:
            g, sid, val, mx = int(r[0]), int(r[1]), int(r[2]), int(r[3])
            meta = ALL_TRACKED_SKILLS.get(sid)
            if not meta:
                continue
            skills_by_guid[g].append({
                "id": sid,
                "name": meta["name"],
                "short": meta["short"],
                "kind": meta["kind"],
                "value": val,
                "max": mx,
            })

        # Build companion records + profession coverage + raid readiness
        companions = []
        prof_coverage: Dict[int, Dict[str, Any]] = {
            sid: {
                "id": sid,
                "name": meta["name"],
                "short": meta["short"],
                "kind": meta["kind"],
                "cap": prof_cap,
                "max_value": 0,
                "practitioners": [],
            }
            for sid, meta in ALL_TRACKED_SKILLS.items()
        }
        roles = {"tank": 0, "healer": 0, "mdps": 0, "rdps": 0}
        brackets = {"ready": 0, "high": 0, "mid": 0, "low": 0}
        online_shifts = set()

        for r in comp_rows:
            guid = int(r[0])
            name = r[1]
            level = int(r[2])
            cls_id = int(r[3])
            race_id = int(r[4])
            gender = int(r[5])
            lp = live_pos.get(guid)
            # Authoritative online check: live_positions.json is written directly from ObjectAccessor::GetPlayers() every 3s
            online = (lp is not None) if live_pos else (int(r[7]) == 1)
            zid = int(lp["z"]) if lp else int(r[6])
            map_id = int(lp["m"]) if lp else int(r[22])
            pos_x = float(lp["x"]) if lp else float(r[23])
            pos_y = float(lp["y"]) if lp else float(r[24])
            hours = round(int(r[8]) / 3600.0, 1)
            gold = round(int(r[9]) / 10000.0, 1)
            health = int(lp["hp"]) if (lp and "hp" in lp) else int(r[10])
            xp = int(r[11])
            xp_max = self._xp_table.get(level, 0)
            xp_pct = round(min(100.0, 100.0 * xp / xp_max), 1) if xp_max > 0 else 100.0
            shift_group = r[12]
            bag_used = int(r[20])
            bag_total = max(16, int(r[21]))
            cls = CLASSES.get(cls_id, {"name": "?", "short": "?", "color": "#fff", "default_role": "mdps"})
            role = COMPANION_ROLES.get(name, cls["default_role"])
            roles[role] = roles.get(role, 0) + 1

            if level >= raid_cap:
                brackets["ready"] += 1
            elif level >= int(raid_cap * 0.65):
                brackets["high"] += 1
            elif level >= int(raid_cap * 0.30):
                brackets["mid"] += 1
            else:
                brackets["low"] += 1

            if online:
                online_shifts.add(shift_group)

            bot_skills = skills_by_guid.get(guid, [])
            primaries = sorted(
                [s for s in bot_skills if s["id"] in PRIMARY_SKILLS],
                key=lambda x: (-x["value"], x["name"]),
            )
            secondaries = sorted(
                [s for s in bot_skills if s["id"] in SECONDARY_SKILLS],
                key=lambda x: (-x["value"], x["name"]),
            )
            for s in bot_skills:
                pc = prof_coverage[s["id"]]
                pc["practitioners"].append({
                    "name": name,
                    "value": s["value"],
                    "max": s["max"],
                    "online": online,
                    "class_color": cls["color"],
                })
                if s["value"] > pc["max_value"]:
                    pc["max_value"] = s["value"]

            act = dict(self.logs.bot_activity[name]) if (online and name in self.logs.bot_activity) else None
            if act and act.get("item_id"):
                iid = act["item_id"]
                iname, icnt = gather_live.get((guid, iid), (item_names_map.get(iid, "mats"), 0))
                act["detail"] = f"{iname} ({icnt}/{act.get('target_cnt', 20)})"
            is_dead = online and (health <= 1 or (act is not None and act.get("tag") == "Dead"))
            companions.append({
                "guid": guid,
                "name": name,
                "level": level,
                "class_id": cls_id,
                "class_name": cls["name"],
                "class_short": cls["short"],
                "class_color": cls["color"],
                "race_id": race_id,
                "gender": gender,
                "race": RACES.get(race_id, "?"),
                "role": role,
                "zone_id": zid,
                "zone": zone_name(zid),
                "map_id": map_id,
                "x": pos_x,
                "y": pos_y,
                "online": online,
                "dead": is_dead,
                "health": health,
                "xp": xp,
                "xp_max": xp_max,
                "xp_pct": xp_pct,
                "bag_used": bag_used,
                "bag_total": bag_total,
                "hours": hours,
                "gold": gold,
                "shift_group": shift_group,
                "start_hour": int(r[13]),
                "end_hour": int(r[14]),
                "always_online": int(r[16]) == 1,
                "archetype": r[17],
                "culture": r[18],
                "bio": r[19],
                "primaries": primaries,
                "secondaries": secondaries,
                "activity": act or ({"tag": "Active", "detail": f"In {zone_name(zid)}", "at": ""} if online else None),
                "ai_plan": ai_plans_by_slug.get(name.lower()),
            })

        # Sort profession practitioners descending
        prof_list = []
        for sid, pc in prof_coverage.items():
            pc["practitioners"].sort(key=lambda x: (-x["value"], not x["online"], x["name"]))
            pc["leaders"] = pc["practitioners"][:3]
            pc["count"] = len(pc["practitioners"])
            pc["pct"] = round(min(100.0, 100.0 * pc["max_value"] / max(1, prof_cap)), 1)
            prof_list.append(pc)
        prof_list.sort(key=lambda x: (0 if x["kind"] == "craft" else (1 if x["kind"] == "gather" else 2), x["name"]))

        # 6. World random-bot zone distribution & positions for live maps
        rnd_rows = self.db.query("""
            SELECT c.guid, c.map, c.zone, c.position_x, c.position_y, c.name, c.level, c.class, c.race, c.money
            FROM acore_characters.characters c
            JOIN acore_auth.account a ON a.id = c.account
            WHERE c.online = 1 AND a.username LIKE 'RNDBOT%'
        """)
        zone_counts: Dict[int, int] = collections.defaultdict(int)
        random_units = []
        random_bots = []
        for r in rnd_rows:
            g = int(r[0])
            lp = live_pos.get(g)
            m = int(lp["m"]) if lp else int(r[1])
            z = int(lp["z"]) if lp else int(r[2])
            x = float(lp["x"]) if lp else float(r[3])
            y = float(lp["y"]) if lp else float(r[4])
            zone_counts[z] += 1
            random_units.append({"map_id": m, "zone_id": z, "x": x, "y": y})
            cls = CLASSES.get(int(r[7]), {"name": "?", "short": "?", "color": "#fff"})
            random_bots.append({
                "name": r[5], "level": int(r[6]), "class_name": cls["name"], "class_color": cls["color"],
                "race": RACES.get(int(r[8]), "?"), "zone": zone_name(z), "gold": round(int(r[9]) / 10000.0, 1),
            })
        random_bots.sort(key=lambda b: (-b["level"], b["name"]))
        random_total = len(random_units)
        world_zones = [
            {"zone": zone_name(zid), "count": cnt}
            for zid, cnt in sorted(zone_counts.items(), key=lambda kv: -kv[1])[:12]
        ]

        # 6b. Build Rotating Live Map Slides (World -> Active Continents -> Active Zones)
        map_slides = self._build_map_slides(humans, [c for c in companions if c["online"]], random_units, bool(live_pos))

        # 7. Hearthguard Guild Bank Mats
        bank_rows = self.db.query(f"""
            SELECT ii.itemEntry, it.name, it.class, it.subclass, it.Quality,
                   SUM(ii.count) AS qty, COUNT(*) AS stacks, MIN(gbi.TabId) AS tab
            FROM acore_characters.guild_bank_item gbi
            JOIN acore_characters.item_instance ii ON ii.guid = gbi.item_guid
            JOIN acore_world.item_template it ON it.entry = ii.itemEntry
            WHERE gbi.guildid = {HEARTHGUARD_GUILD_ID}
            GROUP BY ii.itemEntry, it.name, it.class, it.subclass, it.Quality
            ORDER BY qty DESC, it.name
        """)
        bank_by_cat: Dict[str, List[Dict[str, Any]]] = {c: [] for c in MAT_CATEGORY_ORDER}
        total_slots = 0
        total_units = 0
        for r in bank_rows:
            entry, iname, icls, isub, qual, qty, stacks, tab = (
                int(r[0]), r[1], int(r[2]), int(r[3]), int(r[4]), int(r[5]), int(r[6]), int(r[7])
            )
            cat = categorize_item(icls, isub, iname)
            total_slots += stacks
            total_units += qty
            bank_by_cat.setdefault(cat, []).append({
                "entry": entry,
                "name": iname,
                "qty": qty,
                "stacks": stacks,
                "quality": qual,
                "color": ITEM_QUALITY_COLORS.get(qual, "#e8ecf2"),
                "tab": tab,
            })
        bank_categories = []
        for cat in MAT_CATEGORY_ORDER:
            items = bank_by_cat.get(cat, [])
            if items:
                bank_categories.append({
                    "category": cat,
                    "distinct": len(items),
                    "total_qty": sum(i["qty"] for i in items),
                    "items": items,
                })

        # 8. Recent companion_ledger (mats, crafts, bank deposits/withdrawals)
        ledger_rows = self.db.query("""
            SELECT l.time, c.name, c.class, l.action, l.item, COALESCE(it.name, ''), l.count, l.note
            FROM acore_characters.companion_ledger l
            JOIN acore_characters.characters c ON c.guid = l.guid
            LEFT JOIN acore_world.item_template it ON it.entry = l.item
            WHERE l.action IN ('deposit', 'withdraw', 'buy', 'craft', 'train', 'mount')
            ORDER BY l.id DESC
            LIMIT 25
        """)
        ledger = []
        for r in ledger_rows:
            cls = CLASSES.get(int(r[2]), {"color": "#fff"})
            ledger.append({
                "time": r[0],
                "bot": r[1],
                "class_color": cls["color"],
                "action": r[3],
                "item_id": int(r[4]),
                "item_name": r[5],
                "count": int(r[6]),
                "note": r[7],
            })

        # 9. Guild Life events (chronicle)
        event_rows = self.db.query("""
            SELECT e.id, c.name, c.class, e.event_type, e.summary, e.created_at
            FROM acore_characters.companion_events e
            JOIN acore_characters.characters c ON c.guid = e.guid
            ORDER BY e.id DESC
            LIMIT 30
        """)
        events = []
        for r in event_rows:
            cls = CLASSES.get(int(r[2]), {"color": "#fff"})
            ts = int(r[5])
            events.append({
                "id": int(r[0]),
                "bot": r[1],
                "class_color": cls["color"],
                "type": r[3],
                "summary": r[4],
                "ts": ts,
                "time_str": datetime.datetime.fromtimestamp(ts).strftime("%H:%M"),
            })

        # 10. Work orders, Rep goals, Relationships
        order_rows = self.db.query("""
            SELECT id, requester_name, crafter_name, item_name, quantity, story, status, created_at
            FROM acore_characters.companion_work_orders
            ORDER BY id DESC LIMIT 12
        """)
        work_orders = [
            {
                "id": int(r[0]),
                "requester": r[1],
                "crafter": r[2],
                "item": r[3],
                "qty": int(r[4]),
                "story": r[5],
                "status": r[6],
            }
            for r in order_rows
        ]

        rep_rows = self.db.query("""
            SELECT c.name, c.class, rg.note, COALESCE(cr.standing, 0)
            FROM acore_characters.companion_rep_goals rg
            JOIN acore_characters.characters c ON c.guid = rg.guid
            LEFT JOIN acore_characters.character_reputation cr
              ON cr.guid = rg.guid AND cr.faction = rg.faction
            ORDER BY COALESCE(cr.standing, 0) DESC
        """)
        rep_goals = []
        for r in rep_rows:
            cls = CLASSES.get(int(r[1]), {"color": "#fff"})
            standing = int(r[3])
            info = rep_standing_info(standing)
            rep_goals.append({
                "bot": r[0],
                "class_color": cls["color"],
                "faction": r[2],
                "standing": standing,
                **info,
            })

        rel_rows = self.db.query("""
            SELECT ca.name, cb.name, r.runs_together, r.help_given, r.affinity, r.last_event
            FROM acore_characters.companion_relationships r
            JOIN acore_characters.characters ca ON ca.guid = r.guid_a
            JOIN acore_characters.characters cb ON cb.guid = r.guid_b
            ORDER BY r.affinity DESC, r.runs_together DESC LIMIT 10
        """)
        relationships = [
            {
                "a": r[0],
                "b": r[1],
                "runs": int(r[2]),
                "helps": int(r[3]),
                "affinity": int(r[4]),
                "last_event": r[5],
            }
            for r in rel_rows
        ]

        # Tick stats
        ticks = list(self.logs.tick_diffs)
        ms_vals = [x["ms"] for x in ticks]
        if ms_vals:
            s_ms = sorted(ms_vals)
            tick_stats = {
                "latest": ms_vals[-1],
                "mean": round(sum(ms_vals) / len(ms_vals), 1),
                "p99": s_ms[min(len(s_ms) - 1, int(len(s_ms) * 0.99))],
                "max": max(ms_vals),
                "series": ticks,
            }
        else:
            tick_stats = {"latest": None, "mean": None, "p99": None, "max": None, "series": []}

        # Shift timeline status
        cur_hour = now.hour
        is_weekend = now.weekday() in (4, 5, 6)  # Fri, Sat, Sun
        shifts = []
        for sh in SHIFT_SCHEDULE:
            active = sh["always"] or (
                sh["start"] <= cur_hour < sh["end"]
                and (sh["id"] != "weekend-raiders" or is_weekend)
            )
            members = [c for c in companions if c["shift_group"] == sh["id"]]
            shifts.append({
                **sh,
                "active": active,
                "online_count": sum(1 for m in members if m["online"]),
                "total_count": len(members),
            })

        comp_online = sum(1 for c in companions if c["online"])
        avg_all = round(sum(c["level"] for c in companions) / max(1, len(companions)), 1)
        core_wonky = [c for c in companions if c["shift_group"] == "core-wonky"]
        avg_core_w = round(sum(c["level"] for c in core_wonky) / max(1, len(core_wonky)), 1)
        core_logan = [c for c in companions if c["shift_group"] == "core-logan"]
        avg_core_l = round(sum(c["level"] for c in core_logan) / max(1, len(core_logan)), 1)
        core_kaleb = [c for c in companions if c["shift_group"] == "core-kaleb"]
        avg_core_k = round(sum(c["level"] for c in core_kaleb) / max(1, len(core_kaleb)), 1)

        db_ok = bool(self.db.last_ok and realm_rows)
        if db_ok:
            self._last_db_ok_ts = time.time()
        data_age_sec = int(max(0.0, time.time() - self._last_db_ok_ts)) if self._last_db_ok_ts > 0 else 9999

        snapshot = {
            "generated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "clock": now.strftime("%I:%M:%S %p").lstrip("0"),
            "hour": cur_hour,
            "minute": now.minute,
            "db_ok": db_ok,
            "data_age_sec": data_age_sec,
            "realm": realm,
            "vitals": vitals,
            "ticks": tick_stats,
            "errors_bytes": self.logs.errors_bytes,
            "last_error": self.logs.last_error,
            "slow_warnings": self.logs.slow_warnings_since_boot,
            "population": {
                "humans": len(humans),
                "companions_online": comp_online,
                "companions_total": len(companions),
                "random_online": random_total,
                "total_online": len(humans) + comp_online + random_total,
            },
            "humans": humans,
            "random_bots": random_bots,
            "raid": {
                "stage": raid_stage,
                "level_cap": raid_cap,
                "prof_cap": prof_cap,
                "stages": [
                    {"stage": 0, "era": "Classic", "cap": 60, "boss": "C'Thun (AQ40)", "unlocked": True},
                    {"stage": 1, "era": "Burning Crusade", "cap": 70, "boss": "Kil'jaeden (SWP)", "unlocked": raid_stage >= 1},
                    {"stage": 2, "era": "Wrath of the Lich King", "cap": 80, "boss": "The Lich King (ICC)", "unlocked": raid_stage >= 2},
                ],
                "roles": roles,
                "brackets": brackets,
                "avg_guild_level": avg_all,
                "avg_core_wonky": avg_core_w,
                "avg_core_logan": avg_core_l,
                "avg_core_kaleb": avg_core_k,
                "rep_goals": rep_goals,
            },
            "companions": companions,
            "professions": prof_list,
            "bank": {
                "total_slots": total_slots,
                "max_slots": 196,  # 2 tabs x 98 slots
                "distinct_items": len(bank_rows),
                "total_units": total_units,
                "categories": bank_categories,
            },
            "ledger": ledger,
            "events": events,
            "work_orders": work_orders,
            "order_board": self._order_board(),
            "gear_plan": _read_gear_plan(),
            "relationships": relationships,
            "shifts": shifts,
            "world_zones": world_zones,
            "map_slides": map_slides,
            "weekly_event": weekly_event,
            "ai_brain": ai_brain,
        }

        with self._lock:
            self._state = snapshot
            self._version += 1

    def _dungeon_live_units(self) -> Dict[int, Dict[str, Any]]:
        """Read live_positions.json (last good parse kept on a torn write) and update move/HP trackers."""
        with self._dungeon_lock:
            try:
                with open(LIVE_POS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                units: Dict[int, Dict[str, Any]] = {}
                for u in data.get("units") or []:
                    if isinstance(u, dict) and _as_int(u.get("g")) is not None:
                        units[int(u["g"])] = u
                self._live_last = (float(data.get("t") or 0.0), units)
            except (OSError, ValueError, TypeError, AttributeError):
                pass
            t_live, units = self._live_last
            now = time.time()
            if t_live and now - t_live < DUNGEON_FRESH_POS_SEC:
                for guid, u in units.items():
                    x, y = _to_float(str(u.get("x"))), _to_float(str(u.get("y")))
                    if x is None or y is None:
                        continue
                    prev = self._live_moves.get(guid)
                    if prev is None or (x - prev["x"]) ** 2 + (y - prev["y"]) ** 2 > 0.25:
                        self._live_moves[guid] = {"x": x, "y": y, "since": now}
                    hp = _as_int(u.get("hp"))
                    if hp is not None and hp > self._hp_max_seen.get(guid, 0):
                        self._hp_max_seen[guid] = hp
            return units

    def get_dungeon_json(self) -> bytes:
        """Serialized dungeon view, cached for DUNGEON_CACHE_SEC so concurrent viewers share one build."""
        with self._dungeon_lock:
            now = time.monotonic()
            if self._dungeon_cache and now - self._dungeon_cache[0] < DUNGEON_CACHE_SEC:
                return self._dungeon_cache[1]
            try:
                view = self._build_dungeon_view()
            except Exception as exc:
                print(f"[collector] dungeon view error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                view = {"ok": False, "error": "dungeon view unavailable"}
            body = json.dumps(view, separators=(",", ":")).encode("utf-8")
            self._dungeon_cache = (now, body)
            return body

    def _build_dungeon_view(self) -> Dict[str, Any]:
        """Assemble the dungeon run view. At most three read-only queries per build (opportunity, members, events)."""
        now = time.time()
        tail = self.companion_tail
        tail.poll()
        units = self._dungeon_live_units()
        t_live = self._live_last[0]

        opp_rows = self.db.query(
            "SELECT id, state, dungeon_map_id, group_guid, outcome_reason, created_at, estimated_minutes "
            "FROM acore_characters.companion_opportunities "
            "WHERE kind = 'dungeon_run' AND is_shadow = 0 "
            "ORDER BY (state IN ('assembling', 'active')) DESC, id DESC LIMIT 1"
        )
        db_ok = bool(self.db.last_ok)
        base = {
            "ok": True,
            "generated_at": round(now, 1),
            "db_ok": db_ok,
            "positions_age_sec": round(now - t_live, 1) if t_live else None,
        }
        if not opp_rows:
            return {**base, "run": None, "members": [], "tank": None, "route": None, "deaths": [], "death_count": 0, "feed": []}

        r = opp_rows[0]
        opp_id = int(r[0])
        state = r[1]
        map_id = int(r[2] or 0)
        created_at = int(r[5] or 0)
        live = state in ("assembling", "active")

        bind = tail.binds.get(opp_id)
        if bind:
            bind_ts, bind_src = bind["ts"], "log"
        else:
            bind_ts, bind_src = float(created_at), "created_at"
        fin = tail.finals.get(opp_id)
        end_ts = fin["ts"] if (fin and not live) else None
        elapsed = round((end_ts if end_ts else now) - bind_ts) if (live or end_ts) else None
        since_s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(bind_ts))
        end_s = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(end_ts)) if end_ts else None

        mem_rows = self.db.query(
            "SELECT i.character_guid, i.role, i.state, c.name, c.class, c.level "
            "FROM acore_characters.companion_opportunity_interests i "
            "JOIN acore_characters.characters c ON c.guid = i.character_guid "
            f"WHERE i.opportunity_id = {opp_id} ORDER BY i.opportunity_revision DESC, i.id DESC"
        )
        by_guid: Dict[int, Dict[str, Any]] = {}
        for row in mem_rows:
            g = _as_int(_to_float(row[0]))
            if g is None or g in by_guid:
                continue  # newest revision wins (rows are ordered DESC)
            by_guid[g] = {
                "guid": g, "role": row[1], "interest_state": row[2], "name": row[3],
                "class_id": _as_int(_to_float(row[4])) or 0, "level": _as_int(_to_float(row[5])) or 0,
            }
        guids = list(by_guid)

        ev_rows: List[List[str]] = []
        if guids:
            upper = f" AND created_at <= {int(end_ts)}" if end_ts else ""
            ev_rows = self.db.query(
                "SELECT guid, event_type, summary, created_at FROM acore_characters.companion_events "
                f"WHERE guid IN ({','.join(str(g) for g in guids)}) AND event_type IN ('death', 'boss_kill') "
                f"AND created_at >= {int(bind_ts)}{upper} ORDER BY id DESC LIMIT 200"
            )
        name_by_guid = {g: m["name"] for g, m in by_guid.items()}
        killed_names = set()
        deaths: List[Dict[str, Any]] = []
        for row in ev_rows:
            g = _as_int(_to_float(row[0]))
            et, summary = row[1], row[2]
            ts = _as_int(_to_float(row[3])) or 0
            if et == "boss_kill":
                if summary.startswith("Defeated "):
                    killed_names.add(summary[len("Defeated "):].strip().lower())
            elif et == "death":
                km = re.match(r"Fell to (.+?) in (.+)$", summary)
                deaths.append({
                    "at": ts,
                    "name": name_by_guid.get(g),
                    "killer": km.group(1) if km else None,
                    "zone": km.group(2) if km else None,
                    "summary": summary,
                })

        spec = self._coop_routes.get(map_id)
        waypoints = []
        if spec:
            for wp in spec["waypoints"]:
                waypoints.append({**wp, "killed": wp["name"].lower() in killed_names})
        route = {
            "map": map_id,
            "key": spec["key"] if spec else None,
            "boss_total": len(waypoints),
            "boss_killed": sum(1 for w in waypoints if w["killed"]),
            "waypoints": waypoints,
        }

        # Member name matcher and per-name feed/last-line scan over the bounded tail (newest first).
        names = [m["name"] for m in by_guid.values() if m["name"]]
        name_re = re.compile(r"\b(" + "|".join(re.escape(n) for n in names) + r")\b") if names else None
        opp_re = re.compile(r"#%d\b" % opp_id)
        last_line: Dict[str, str] = {}
        feed: List[str] = []
        for text in reversed(tail.snapshot()):
            ts_str = text[:19]
            if ts_str < since_s or (end_s and ts_str > end_s):
                continue
            mm = name_re.search(text) if name_re else None
            if mm and mm.group(1) not in last_line:
                last_line[mm.group(1)] = text
            is_coop = "[CompanionCoop]" in text and opp_re.search(text) is not None
            if (mm or is_coop) and len(feed) < 60:
                feed.append(text)

        members: List[Dict[str, Any]] = []
        for g, m in by_guid.items():
            lu = units.get(g)
            members.append({
                "guid": g,
                "name": m["name"],
                "class": CLASSES.get(m["class_id"], {}).get("name", "?"),
                "level": m["level"],
                "role": m["role"],
                "interest_state": m["interest_state"],
                "online": lu is not None,
                "map": _as_int(lu.get("m")) if lu else None,
                "x": _to_float(str(lu.get("x"))) if lu else None,
                "y": _to_float(str(lu.get("y"))) if lu else None,
                "hp": _as_int(lu.get("hp")) if lu else None,
                "hp_max_seen": self._hp_max_seen.get(g) or None,
                "dead": bool(lu.get("d")) if lu else False,
                "combat": bool(lu.get("combat")) if lu else False,
                "last_line": last_line.get(m["name"]),
            })

        tank = None
        tank_m = next((m for m in members if m["role"] == "tank"), None)
        if tank_m:
            tname = tank_m["name"]
            dec = tail.lead.get(tname)
            if dec and dec["ts"] < bind_ts:
                dec = None
            gate = tail.gate.get(tname)
            if gate and gate["ts"] < bind_ts:
                gate = None
            mv = self._live_moves.get(tank_m["guid"])
            moved_ago = round(max(0.0, now - mv["since"]), 1) if mv else None
            tlu = units.get(tank_m["guid"])
            gate_same = round(now - gate["reason_since"], 1) if gate else None
            tank = {
                "name": tname,
                "guid": tank_m["guid"],
                "decision": {
                    "age_sec": round(now - dec["ts"], 1),
                    "target": dec["target"],
                    "targetDist": dec["targetDist"],
                    "lead": dec["lead"],
                    "ownerGrouped": dec["ownerGrouped"],
                    "peek": dec["peek"],
                    "wp": dec["wp"],
                    "pos": dec["pos"],
                    "combat": dec["combat"],
                    "raw": dec["raw"],
                } if dec else None,
                "gate": {
                    "age_sec": round(now - gate["ts"], 1),
                    "reason": gate["reason"],
                    "same_reason_sec": gate_same,
                    "fields": gate["fields"],
                    "raw": gate["raw"],
                } if gate else None,
                "moved_ago_sec": moved_ago,
                "combat": bool(tlu and tlu.get("combat")),
                "dead": bool(tlu and tlu.get("d")),
                "stall": bool(live and tlu and _as_int(tlu.get("m")) == map_id
                              and not tlu.get("combat") and not tlu.get("d")
                              and moved_ago is not None and moved_ago > DUNGEON_STALE_SEC),
                "gate_stuck": bool(live and gate_same is not None and gate_same > DUNGEON_STALE_SEC),
            }

        run = {
            "id": opp_id,
            "state": state,
            "live": live,
            "outcome_reason": r[4] or "",
            "dungeon_map": map_id,
            "group_guid": _as_int(_to_float(r[3])) or 0,
            "created_at": created_at,
            "bound_at": int(bind_ts),
            "bound_source": bind_src,
            "ended_at": int(end_ts) if end_ts else None,
            "elapsed_sec": elapsed,
            "estimated_minutes": _as_int(_to_float(r[6])) or 0,
            "boss_total": route["boss_total"],
            "boss_killed": route["boss_killed"],
            "death_count": len(deaths),
        }
        return {
            **base,
            "run": run,
            "members": members,
            "tank": tank,
            "route": route,
            "deaths": deaths[:30],
            "death_count": len(deaths),
            "feed": feed,
        }

    def _order_board(self) -> List[Dict[str, Any]]:
        """Every live work order plus the ones finished in the last two days, for the Work Orders tab.

        Each row carries ``provenance``: only ``verified_delivery`` is proof that gameplay happened. An
        operator close shows as ``admin_closed`` and an unproven ``delivered`` row as ``unverified_delivered``.
        """
        rows = self.db.query("""
            SELECT id, requester_name, crafter_name, item_name, quantity, produced_qty, received_qty, story, status,
                   created_at, updated_at, requester_guid, crafter_guid, attempt_id
            FROM acore_characters.companion_work_orders
            WHERE status IN ('open', 'claimed') OR updated_at > UNIX_TIMESTAMP() - 172800
            ORDER BY FIELD(status, 'claimed', 'open', 'delivered', 'admin_closed', 'expired'), updated_at DESC LIMIT 80
        """)
        board: List[Dict[str, Any]] = []
        for r in rows:
            board.append({
                "id": int(r[0]), "requester": r[1], "crafter": r[2], "item": r[3], "qty": int(r[4]),
                "made": int(r[5]), "received": int(r[6]), "story": r[7], "status": r[8],
                "created_at": int(r[9]), "updated_at": int(r[10]),
                "_requester_guid": int(r[11]), "_crafter_guid": int(r[12]), "_attempt_id": int(r[13]),
            })
        events: List[Dict[str, Any]] = []
        if any(w["status"] == "delivered" for w in board):
            oldest = min(w["created_at"] for w in board if w["status"] == "delivered")
            for e in self.db.query(
                "SELECT guid, partner_guid, event_type, summary, created_at "
                "FROM acore_characters.companion_events "
                "WHERE event_type = 'work_order' AND created_at >= %d ORDER BY id DESC LIMIT 400" % oldest
            ):
                events.append({"guid": int(e[0]), "partner_guid": int(e[1]), "event_type": e[2],
                               "summary": e[3], "created_at": int(e[4])})
        classify = _load_order_classifier()
        for w in board:
            order = {
                "status": w["status"], "quantity": w["qty"], "produced_qty": w["made"], "received_qty": w["received"],
                "requester_guid": w.pop("_requester_guid"), "crafter_guid": w.pop("_crafter_guid"),
                "attempt_id": w.pop("_attempt_id"), "created_at": w["created_at"], "updated_at": w["updated_at"],
            }
            w["provenance"] = classify(order, events) if classify else "unknown"
        return board

    def _project(self, box: Dict[str, Any], x: float, y: float) -> Optional[Tuple[float, float]]:
        dx = box["left"] - box["right"]
        dy = box["top"] - box["bottom"]
        if abs(dx) < 1e-3 or abs(dy) < 1e-3:
            return None
        u = ((box["left"] - y) / dx) * 100.0
        v = ((box["top"] - x) / dy) * 100.0
        if -5.0 <= u <= 105.0 and -5.0 <= v <= 105.0:
            return round(max(1.5, min(98.5, u)), 2), round(max(2.0, min(98.0, v)), 2)
        return None

    def _project_world(self, map_id: int, zone_id: int, x: float, y: float) -> Optional[Tuple[float, float]]:
        continents = self._map_meta.get("continents", {})
        zones = self._map_meta.get("zones", {})
        # Azuremyst / Bloodmyst / Exodar sit off NW Kalimdor on World.jpg
        if map_id == 530 and zone_id in AZUREMYST_ZONES:
            zbox = zones.get(str(zone_id)) or zones.get("3524")
            if zbox:
                p = self._project(zbox, x, y)
                if p:
                    if zone_id == 3525:  # Bloodmyst (pink island)
                        u = 2.5 + (p[0] / 100.0) * 5.0
                        v = 31.0 + (p[1] / 100.0) * 6.0
                    else:  # Azuremyst / Exodar (island just south of Bloodmyst)
                        u = 3.8 + (p[0] / 100.0) * 5.5
                        v = 37.5 + (p[1] / 100.0) * 6.5
                    return round(u, 2), round(v, 2)
        # Quel'Thalas sits NE Eastern Kingdoms on World.jpg
        if map_id == 530 and zone_id in QUELTHALAS_ZONES:
            return 85.5, 22.5
        cbox = continents.get(str(map_id))
        cmeta = CONTINENT_META.get(str(map_id))
        if not cbox or not cmeta:
            return None
        p = self._project(cbox, x, y)
        if not p:
            return None
        su0, su1, sv0, sv1 = cmeta["src_box"]
        wu0, wu1, wv0, wv1 = cmeta["world_box"]
        nu = (p[0] - su0) / max(1e-3, (su1 - su0))
        nv = (p[1] - sv0) / max(1e-3, (sv1 - sv0))
        u = max(1.5, min(98.5, wu0 + nu * (wu1 - wu0)))
        v = max(2.0, min(98.0, wv0 + nv * (wv1 - wv0)))
        return round(u, 2), round(v, 2)

    def _project_on_continent(self, cont_map_id: int, unit_map_id: int, zone_id: int, x: float, y: float) -> Optional[Tuple[float, float]]:
        continents = self._map_meta.get("continents", {})
        zones = self._map_meta.get("zones", {})
        # Project Azuremyst / Bloodmyst / Exodar (map 530) onto Kalimdor.jpg's NW islands!
        if cont_map_id == 1 and unit_map_id == 530 and zone_id in AZUREMYST_ZONES:
            zbox = zones.get(str(zone_id)) or zones.get("3524")
            if zbox:
                p = self._project(zbox, x, y)
                if p:
                    if zone_id == 3525:  # Bloodmyst on Kalimdor.jpg
                        return round(26.5 + (p[0] / 100.0) * 7.0, 2), round(14.5 + (p[1] / 100.0) * 8.5, 2)
                    # Azuremyst / Exodar on Kalimdor.jpg
                    return round(27.5 + (p[0] / 100.0) * 10.0, 2), round(22.5 + (p[1] / 100.0) * 10.5, 2)
        if unit_map_id != cont_map_id:
            return None
        cbox = continents.get(str(cont_map_id))
        return self._project(cbox, x, y) if cbox else None

    def _build_map_slides(
        self,
        humans: List[Dict[str, Any]],
        online_comps: List[Dict[str, Any]],
        random_units: List[Dict[str, Any]],
        is_realtime: bool,
    ) -> List[Dict[str, Any]]:
        slides: List[Dict[str, Any]] = []
        world_meta = self._map_meta.get("world")
        continents = self._map_meta.get("continents", {})
        zones = self._map_meta.get("zones", {})

        named: List[Dict[str, Any]] = []
        for h in humans:
            named.append({
                "name": h["name"], "level": h["level"], "color": "#f2d480",
                "class_color": h["class_color"], "human": True, "dead": False,
                "map_id": h["map_id"], "zone_id": h["zone_id"], "zone": h["zone"],
                "x": h["x"], "y": h["y"], "race_id": h["race_id"], "gender": h["gender"],
            })
        for c in online_comps:
            named.append({
                "name": c["name"], "level": c["level"], "color": c["class_color"],
                "class_color": c["class_color"], "human": False, "dead": c["dead"],
                "map_id": c["map_id"], "zone_id": c["zone_id"], "zone": c["zone"],
                "x": c["x"], "y": c["y"], "race_id": c["race_id"], "gender": c["gender"],
            })

        # 1. World Map slide
        if world_meta:
            w_pins = []
            for n in named:
                p = self._project_world(n["map_id"], n["zone_id"], n["x"], n["y"])
                if p:
                    w_pins.append({
                        "name": n["name"], "level": n["level"], "color": n["color"],
                        "human": n["human"], "dead": n["dead"], "zone": n["zone"],
                        "u": p[0], "v": p[1],
                    })
            w_dots = []
            for ru in random_units:
                p = self._project_world(ru["map_id"], ru["zone_id"], ru["x"], ru["y"])
                if p:
                    w_dots.append({"u": p[0], "v": p[1]})
            slides.append({
                "id": "world",
                "kind": "world",
                "title": "World of Azeroth",
                "subtitle": f"{len(w_pins)} Hearthguard · {len(w_dots)} World",
                "img": world_meta["img"],
                "realtime": is_realtime,
                "pins": w_pins,
                "dots": w_dots,
            })

        # 2. Active Continent slides (only continents with >=1 human/companion)
        active_maps = []
        for mid_str in ("0", "1", "530", "571"):
            mid = int(mid_str)
            cbox = continents.get(mid_str)
            if not cbox:
                continue
            c_pins = []
            for n in named:
                p = self._project_on_continent(mid, n["map_id"], n["zone_id"], n["x"], n["y"])
                if p:
                    c_pins.append({
                        "name": n["name"], "level": n["level"], "color": n["color"],
                        "human": n["human"], "dead": n["dead"], "zone": n["zone"],
                        "u": p[0], "v": p[1],
                    })
            if not c_pins:
                continue
            c_dots = []
            for ru in random_units:
                p = self._project_on_continent(mid, ru["map_id"], ru["zone_id"], ru["x"], ru["y"])
                if p:
                    c_dots.append({"u": p[0], "v": p[1]})
            label = CONTINENT_META.get(mid_str, {}).get("label", cbox["folder"])
            active_maps.append({
                "id": f"cont-{mid}",
                "kind": "continent",
                "title": label,
                "subtitle": f"{len(c_pins)} Hearthguard · {len(c_dots)} World",
                "img": cbox["img"],
                "realtime": is_realtime,
                "pins": c_pins,
                "dots": c_dots,
            })
        slides.extend(active_maps)

        # 3. Active Zone slides (every zone with >=1 human or companion that has an official map!)
        by_zone: Dict[int, List[Dict[str, Any]]] = collections.defaultdict(list)
        for n in named:
            if str(n["zone_id"]) in zones:
                by_zone[n["zone_id"]].append(n)

        # Order: zones containing a human first, then by count desc, then alphabetically
        ordered_zids = sorted(
            by_zone.keys(),
            key=lambda z: (0 if any(u["human"] for u in by_zone[z]) else 1, -len(by_zone[z]), zone_name(z)),
        )
        for zid in ordered_zids:
            zbox = zones[str(zid)]
            z_pins = []
            for n in by_zone[zid]:
                p = self._project(zbox, n["x"], n["y"])
                if p:
                    z_pins.append({
                        "name": n["name"], "level": n["level"], "color": n["color"],
                        "human": n["human"], "dead": n["dead"], "zone": n["zone"],
                        "u": p[0], "v": p[1],
                    })
            if not z_pins:
                continue
            z_dots = []
            for ru in random_units:
                if ru["zone_id"] == zid:
                    p = self._project(zbox, ru["x"], ru["y"])
                    if p:
                        z_dots.append({"u": p[0], "v": p[1]})
            slides.append({
                "id": f"zone-{zid}",
                "kind": "zone",
                "title": zone_name(zid),
                "subtitle": f"{len(z_pins)} Hearthguard" + (f" · {len(z_dots)} World" if z_dots else ""),
                "img": zbox["img"],
                "realtime": is_realtime,
                "pins": z_pins,
                "dots": z_dots,
            })

        return slides
