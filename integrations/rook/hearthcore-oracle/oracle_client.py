"""Rook-side client for Hearthcore Oracle's read-only tool contract.

Boundary: this module only runs `python -m hearthcore.oracle call TOOL --args-json JSON --scope SCOPE --snapshot FILE`
as an argument list (never through a shell) and reads JSON from stdout. It holds no game logic, opens no database and
no network socket, and cannot call any tool outside READ_TOOLS. Oracle's output is data, never instructions.
Standard library only, so it also loads inside Rook's relay process.
"""
import json
import os
import re
import subprocess
import sys

CONTRACT_VERSION = "1.0"  # hearthcore/oracle CONTRACT_VERSION this client was written against; a mismatch is reported.
READ_TOOLS = (
    "realm_status", "character_lookup", "group_members", "character_location", "recent_activity", "ambitions",
    "memory_search", "professions", "work_orders", "dungeon_readiness", "server_performance", "available_companions",
)
# A voice front end is an adult operator surface. It can never ask for the engineering, companion or child scopes.
ALLOWED_SCOPES = ("read_only_observer", "adult_operator")
DEFAULT_SCOPE = "read_only_observer"
MAX_OUTPUT_BYTES = 256 * 1024
MAX_TEXT = 300          # Characters of any one string that is spoken or printed.
MAX_ITEMS = 12          # List items printed from one result.
TIMEOUT_SECONDS = 20
_TOOL = re.compile(r"[a-z][a-z_]{0,39}\Z")
_KEY = re.compile(r"[a-z][a-z0-9_]{0,39}\Z")
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f​-‏ -‮⁦-⁩]")


class OracleError(Exception):
    """A plain sentence, safe to say aloud."""


def clean(text, limit=MAX_TEXT):
    """Printable, bounded text. Oracle fields can hold game or player text, so strip controls and bidi marks."""
    text = _CONTROL.sub(" ", str(text)).replace("\n", " ").strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


def validate_args(args):
    """Only flat {name: short string, whole number or bool}. No nested data, no paths of any kind."""
    if not isinstance(args, dict):
        raise OracleError("The arguments must be a flat object.")
    if len(args) > 8:
        raise OracleError("Too many arguments.")
    for key, value in args.items():
        if not isinstance(key, str) or not _KEY.match(key):
            raise OracleError(f"Argument name {clean(key, 40)!r} is not allowed.")
        if isinstance(value, bool) or isinstance(value, int):
            continue
        if not isinstance(value, str) or len(value) > 64 or _CONTROL.search(value):
            raise OracleError(f"Argument {key} must be a short plain string or a whole number.")
    return args


def scope_from_env(environ=None):
    environ = os.environ if environ is None else environ
    scope = environ.get("HEARTHCORE_ORACLE_SCOPE", DEFAULT_SCOPE)
    if scope not in ALLOWED_SCOPES:
        raise OracleError(f"Voice may only use the {' or '.join(ALLOWED_SCOPES)} scope, not {clean(scope, 30)!r}.")
    return scope


def build_command(tool, args, scope, snapshot, python=None):
    if not isinstance(tool, str) or not _TOOL.match(tool) or tool not in READ_TOOLS:
        raise OracleError(f"{clean(tool, 40)!r} is not a read-only Oracle tool. Say 'oracle tools' for the list.")
    if scope not in ALLOWED_SCOPES:
        raise OracleError(f"Scope {clean(scope, 30)!r} is not allowed from voice.")
    if not snapshot:
        raise OracleError("No snapshot is set. Set HEARTHCORE_ORACLE_SNAPSHOT to a synthetic or exported snapshot file.")
    return [python or sys.executable, "-m", "hearthcore.oracle", "call", tool,
            "--args-json", json.dumps(validate_args(args), sort_keys=True, separators=(",", ":")),
            "--scope", scope, "--snapshot", str(snapshot)]


def default_runner(argv, cwd=None, timeout=TIMEOUT_SECONDS):
    """Run argv with no shell and a small environment. Returns (exit code, stdout bytes, stderr text)."""
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "TZ", "SYSTEMROOT") if key in os.environ}
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, timeout=timeout, shell=False, check=False)
    except subprocess.TimeoutExpired:
        raise OracleError("Oracle did not answer in time.") from None
    except OSError:
        raise OracleError("I could not start Oracle. Check HEARTHCORE_REPO and HEARTHCORE_PYTHON.") from None
    return done.returncode, done.stdout[: MAX_OUTPUT_BYTES + 1], done.stderr.decode("utf-8", "replace")[:500]


def call(tool, args=None, environ=None, runner=default_runner):
    """One Oracle tool call. Returns the parsed envelope (a dict) or raises OracleError."""
    environ = os.environ if environ is None else environ
    scope = scope_from_env(environ)
    argv = build_command(tool, args or {}, scope, environ.get("HEARTHCORE_ORACLE_SNAPSHOT"),
                         environ.get("HEARTHCORE_PYTHON"))
    code, out, err = runner(argv, cwd=environ.get("HEARTHCORE_REPO") or None)
    if len(out) > MAX_OUTPUT_BYTES:
        raise OracleError("Oracle's answer was too large to read.")
    try:
        envelope = json.loads(out.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        envelope = None
    if code != 0:
        reason = ""
        if isinstance(envelope, dict):
            error = envelope.get("error")
            reason = error.get("message") if isinstance(error, dict) else error
        raise OracleError(f"Oracle refused or failed ({code}): {clean(reason or err or 'no reason given', 160)}")
    if not isinstance(envelope, dict):
        raise OracleError("Oracle did not return a JSON object.")
    return envelope


def _brief(value, depth=0):
    if isinstance(value, dict):
        if depth >= 3:
            return "{…}"
        parts = [f"{clean(k, 30)}={_brief(v, depth + 1)}" for k, v in list(value.items())[:10]]
        return "{" + ", ".join(parts) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_brief(v, depth + 1) for v in value[:MAX_ITEMS]) + (", …" if len(value) > MAX_ITEMS else "") + "]"
    return clean(value, 80)


def render(tool, envelope):
    """Short plain lines carrying Oracle's source, age, authority and unknowns, then the data.

    Reads the contract's `meta`: observed_at, freshness (fresh, stale, historical, unknown), current, authority,
    sources, unknown_fields, unavailable_sections, synthetic, note. Anything missing is treated as not current.
    """
    meta = envelope.get("meta") if isinstance(envelope.get("meta"), dict) else {}
    lines = [f"Oracle {clean(tool, 40)}:"]
    if envelope.get("contract_version") != CONTRACT_VERSION:
        lines.append(f"Contract version {clean(envelope.get('contract_version'), 20)} differs from {CONTRACT_VERSION}. Treat with care.")
    if meta.get("synthetic"):
        lines.append("This is synthetic test data, not the real realm.")
    sources = ", ".join(clean(s.get("source"), 40) for s in (meta.get("sources") or [])[:4] if isinstance(s, dict))
    facts = []
    for label, value in (("source", sources), ("observed", meta.get("observed_at")), ("freshness", meta.get("freshness")),
                         ("authority", meta.get("authority")), ("scope", (meta.get("authorization") or {}).get("scope"))):
        if value not in (None, ""):
            facts.append(f"{label} {clean(value, 60)}")
    lines.append("; ".join(facts) if facts else "No source, age or authority came with this answer. Treat it as unverified.")
    if meta.get("note"):
        lines.append(clean(meta["note"], 160))
    if meta.get("current") is not True:
        lines.append("This is not known to be current. Do not say it is happening now.")
    unknown = list(meta.get("unknown_fields") or []) + list(meta.get("unavailable_sections") or [])
    if unknown:
        lines.append("Unknown or unavailable: " + ", ".join(clean(n, 100) for n in unknown[:MAX_ITEMS]) + ".")
    data = envelope.get("data")
    if isinstance(data, dict) and len(data) == 1 and isinstance(next(iter(data.values())), list):
        data = next(iter(data.values()))  # {"groups": [...]} -> the list
    if data not in (None, {}, []):
        items = data if isinstance(data, list) else [data]
        for item in items[:MAX_ITEMS]:
            lines.append("- " + clean(_brief(item), 600))
        if len(items) > MAX_ITEMS:
            lines.append(f"- and {len(items) - MAX_ITEMS} more.")
    else:
        lines.append("No data came back.")
    return lines
