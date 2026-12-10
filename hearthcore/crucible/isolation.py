"""Identity-verified isolation for every Crucible capture path.

Before this module the only guard was a self-set flag (``HEARTHCORE_CRUCIBLE_ISOLATED=1``). A flag attests nothing: it
is true on the live Acer realm as soon as someone sets it. A capture target is now accepted only when it is POSITIVELY
identified as a lab target, using the same rules as the merged lab guard (``ops/lab/lab_guard.py``):

  * host is an explicit loopback IP literal (no empty host: an empty host makes ``hearthcore.bridge.run_sql`` fall back
    to ``docker exec ac-database``, which is the production container);
  * port is in the lab range 33300-33399 (3306 and 8787 are production);
  * database name matches ``^lab_[a-z0-9_]{1,40}$``;
  * no name containing ``acore_`` or ``live`` anywhere (the lab guard only checks prefixes);
  * no ``HEARTHCORE_DB_DEFAULTS_FILE`` / ``HEARTHCORE_DB_CONTAINER_DEFAULTS_FILE``: an option file can carry its own
    host and port, so the environment would no longer identify the target.

The env flag stays as an ADDITIONAL requirement. It never replaces the identity check. Captures are read-only by
default: ``ReadOnlySql`` refuses everything except a single plain SELECT. Stdlib only, no network.
"""
from __future__ import annotations

import importlib.util
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping

_LAB_GUARD = Path(__file__).resolve().parents[2] / "ops" / "lab" / "lab_guard.py"
_FORBIDDEN_SUBSTRINGS = ("acore_", "live")
_LOOPBACK_V4 = re.compile(r"\A127(?:\.\d{1,3}){3}\Z")


class IsolationError(RuntimeError):
    """The target is not positively identified as a lab target. Nothing was read or written."""


def _lab_guard():
    """Load the merged lab guard by path. Fails closed: a missing guard refuses everything."""
    if not _LAB_GUARD.is_file():
        raise IsolationError(f"lab guard not found at {_LAB_GUARD}: refusing (fail closed)")
    spec = importlib.util.spec_from_file_location("hearthcore_lab_guard", _LAB_GUARD)
    mod = importlib.util.module_from_spec(spec)  # type: ignore[arg-type]
    spec.loader.exec_module(mod)  # type: ignore[union-attr]
    return mod


@dataclass
class TargetReport:
    problems: list[str] = field(default_factory=list)
    host: str | None = None
    port: int | None = None
    database: str | None = None

    @property
    def ok(self) -> bool:
        return not self.problems

    def require(self) -> "TargetReport":
        if self.problems:
            raise IsolationError("refusing: " + "; ".join(self.problems))
        return self


def verify_target(env: Mapping[str, str], *, require_flag: bool = True) -> TargetReport:
    """Identify the database target named by ``HEARTHCORE_DB_*``. Never raises; read ``problems``.

    Nothing has defaults: a missing value is a refusal, because the defaults in ``run_sql`` (port 3306, database
    ``acore_characters``, empty host = docker container) all point at production."""
    rep = TargetReport()
    bad = rep.problems.append
    host = (env.get("HEARTHCORE_DB_HOST") or "").strip()
    port_s = (env.get("HEARTHCORE_DB_PORT") or "").strip()
    db = (env.get("HEARTHCORE_DB_NAME") or "").strip()
    rep.host, rep.database = host or None, db or None
    if not host:
        bad("HEARTHCORE_DB_HOST is not set (an empty host means the production docker container)")
    if not port_s:
        bad("HEARTHCORE_DB_PORT is not set (the default, 3306, is production)")
    if not db:
        bad("HEARTHCORE_DB_NAME is not set (the default, acore_characters, is production)")
    for opt in ("HEARTHCORE_DB_DEFAULTS_FILE", "HEARTHCORE_DB_CONTAINER_DEFAULTS_FILE"):
        if (env.get(opt) or "").strip():
            bad(f"{opt} is set: an option file can override host and port, so the target is not identified")
    port: int | None = None
    if port_s:
        try:
            port = int(port_s)
            rep.port = port
        except ValueError:
            bad(f"HEARTHCORE_DB_PORT {port_s!r} is not an integer")
    if host and not _LOOPBACK_V4.match(host):
        bad(f"host {host!r} is not an explicit 127.x.x.x loopback IP")
    lowered = f"{host} {db}".lower()
    for needle in _FORBIDDEN_SUBSTRINGS:
        if needle in lowered:
            bad(f"host or database name contains {needle!r}: looks like the live realm")
    if host and port is not None and db:
        try:
            rep.problems.extend(f"lab guard: {p}" for p in _lab_guard().check(host, port, db))
        except IsolationError as exc:
            bad(str(exc))
    if require_flag and (env.get("HEARTHCORE_CRUCIBLE_ISOLATED") or "") != "1":
        bad("HEARTHCORE_CRUCIBLE_ISOLATED=1 is also required (it is an additional confirmation, never the only guard)")
    return rep


_SELECT = re.compile(r"\A\s*SELECT\b", re.I)
_WRITE_WORDS = re.compile(r"\b(INSERT|UPDATE|DELETE|REPLACE|DROP|ALTER|CREATE|TRUNCATE|GRANT|REVOKE|CALL|LOAD|SET|HANDLER|LOCK)\b"
                          r"|\bINTO\s+(OUTFILE|DUMPFILE|@)|\bFOR\s+UPDATE\b|\bSLEEP\s*\(|\bBENCHMARK\s*\(", re.I)


def assert_read_only(sql: str) -> str:
    """Accept exactly one SELECT statement. Comments, a second statement and write keywords are refused.

    Conservative on purpose: the two statements Crucible needs are fixed SELECTs, so a false refusal costs nothing."""
    s = sql.strip()
    if s.endswith(";"):
        s = s[:-1].rstrip()
    if not _SELECT.match(s):
        raise IsolationError("read-only capture: only SELECT is allowed")
    if ";" in s or "--" in s or "/*" in s or "#" in s:
        raise IsolationError("read-only capture: a second statement or a comment is not allowed")
    if _WRITE_WORDS.search(s):
        raise IsolationError("read-only capture: write keyword in statement")
    return sql


class ReadOnlySql:
    """Wrap a SQL callable so that only a single SELECT can pass."""

    def __init__(self, inner: Callable[[str], list[list[Any]]]):
        self._inner = inner

    def __call__(self, sql: str) -> list[list[Any]]:
        return self._inner(assert_read_only(sql))


def guarded_sql(env: Mapping[str, str], inner: Callable[[str], list[list[Any]]]) -> ReadOnlySql:
    """Verified target + read-only wrapper, or an ``IsolationError``. The only way the CLI obtains SQL access."""
    verify_target(env).require()
    return ReadOnlySql(inner)
