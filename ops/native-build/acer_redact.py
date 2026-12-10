#!/usr/bin/env python3
"""Secret redaction and secret scanning for acer-recover.sh. Stdlib only, offline, one implementation for both.

    acer_redact.py redact            stdin -> stdout, secret values replaced by ***REDACTED***
    acer_redact.py scan PATH...      exit 3 and print FILE:LINE:RULE (never the value) if a secret-looking value remains

Design: redaction is by KEY NAME and VALUE SHAPE, case-insensitive, and also handles list-form `- KEY=value`,
inline `KEY=value`, command-line flags (`--password=x`, `mysql -pX`), URL credentials, well-known token shapes and
whole PEM blocks (header, body and footer), `Authorization:` header values (Bearer/Basic/Token or bare) and generic
`Bearer <token>`. The scanner is deliberately independent of the redactor so a gap in one is caught by the other.

NOT redacted (by design, they are not secrets by themselves, but check the output before sharing it outside the
household): IP addresses, home directory paths and user names in paths, e-mail addresses, host names, container
names, and any secret that has no key name, known token shape or `Bearer`/`Authorization` marker (for example a bare
random string on a line of its own).
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

MARK = "***REDACTED***"
_KEYWORDS = (r"passw(?:or)?d|passwd|pwd|secret|token|api[_-]?key|apikey|credential|databaseinfo|dsn|"
             r"private[_-]?key|access[_-]?key|auth[_-]?key|salt")
_PASS = r"(?<![A-Za-z])[Pp][Aa][Ss][Ss](?![a-z])"          # PASS / Pass / _pass_ but not passive, compass
_KEY = rf"[\w.\-]*(?:(?:{_KEYWORDS})|{_PASS})[\w.\-]*"
_KV = re.compile(rf"^(?P<pre>[-+ ]?\s*(?:-\s+)?(?:export\s+)?[\"']?)(?P<key>{_KEY})(?P<sep>[\"']?\s*[=:]\s*)(?P<val>\S.*)$",
                 re.IGNORECASE)
_INLINE = re.compile(rf"(\b[\w.\-]*(?:{_KEYWORDS})[\w.\-]*=)[^\s\"',;]+", re.IGNORECASE)
_URL = re.compile(r"(://)[^/@\s\"']+@")
_TOKENS = re.compile(r"(sk-ant-[A-Za-z0-9_-]+|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_\w+|xox[abprs]-[\w-]+|AKIA[0-9A-Z]{16})")
_AUTH = re.compile(r"(\bAuthorization\s*[:=]\s*[\"']?(?:(?:Bearer|Basic|Token|Digest)\s+)?)(?!\*\*\*)[^\s\"',;]+", re.IGNORECASE)
_BEARER = re.compile(r"(\bBearer\s+)(?!\*\*\*)[A-Za-z0-9._~+/=\-]{6,}", re.IGNORECASE)
_FLAG = re.compile(rf"(--?(?:{_KEYWORDS}|pass)(?:=|\s+))(?!\*\*\*)[^\s\"',]+", re.IGNORECASE)
_MYSQLP = re.compile(r"(\bmysql\w*\b[^\n]*?\s-p)\S+")
_PEM_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_PEM_END = re.compile(r"-----END [A-Z0-9 ]*PRIVATE KEY-----")


def redact_text(text: str) -> str:
    out: list[str] = []
    in_pem = False
    for line in text.splitlines(keepends=True):
        body = line.rstrip("\r\n")
        eol = line[len(body):]
        if in_pem:
            if _PEM_END.search(body):
                in_pem = False
            continue                                   # drop the base64 body and the footer
        if _PEM_BEGIN.search(body):
            out.append("***REDACTED-PRIVATE-KEY***" + eol)
            in_pem = not _PEM_END.search(body)
            continue
        body = _URL.sub(r"\1" + MARK + "@", body)
        body = _TOKENS.sub(MARK, body)
        body = _AUTH.sub(r"\1" + MARK, body)
        body = _BEARER.sub(r"\1" + MARK, body)
        body = _MYSQLP.sub(r"\1" + MARK, body)
        body = _FLAG.sub(r"\1" + MARK, body)
        m = _KV.match(body)
        if m and MARK not in m.group("val"):
            body = m.group("pre") + m.group("key") + m.group("sep") + MARK
        else:
            body = _INLINE.sub(r"\1" + MARK, body)
        out.append(body + eol)
    return "".join(out)


# ---- scanner -----------------------------------------------------------------------------------------------------
_QUOTED = re.compile(rf"(?:{_KEYWORDS}|{_PASS})[\w.\-]*[\"']?\s*[=:]\s*[\"'](?!\*\*\*)[^\"'\s$<{{][^\"'\s]{{5,}}[\"']", re.IGNORECASE)
_BARE = re.compile(rf"^[-+ ]?\s*(?:export\s+)?[\w.\-]*(?:{_KEYWORDS}|{_PASS})[\w.\-]*\s*[=:]\s*(?!\*\*\*)[^\s\"'$<{{#/][^\s]{{3,}}", re.IGNORECASE)
_PEM_BODY = re.compile(r"^[+ -]?[A-Za-z0-9+/]{64}={0,2}$")
_RULES = [("url-credential", re.compile(r"://[^/@\s*\"']+:[^/@\s*\"']+@")),
          ("token-shape", _TOKENS),
          ("authorization-header", re.compile(r"\bAuthorization\s*[:=]\s*[\"']?(?:(?:Bearer|Basic|Token|Digest)\s+)?(?!\*\*\*)(?!(?:Bearer|Basic|Token|Digest)\s+\*\*\*)[^\s\"'*<$]{4,}", re.IGNORECASE)),
          ("bearer-token", re.compile(r"\bBearer\s+(?!\*\*\*)[A-Za-z0-9._~+/=\-]{8,}", re.IGNORECASE)), ("pem-private-key", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
          ("pem-body", _PEM_BODY)]
_CODE = {".cpp", ".h", ".hpp", ".cc", ".c", ".cxx", ".hh", ".inc", ".patch", ".diff"}


def scan_file(path: Path) -> list[tuple[int, str]]:
    try:
        data = path.read_bytes()
    except OSError:
        return [(0, "unreadable")]
    if b"\0" in data[:8192]:
        return []
    hits: list[tuple[int, str]] = []
    code = path.suffix.lower() in _CODE
    prev_b64 = 0
    for n, line in enumerate(data.decode("utf-8", "replace").splitlines(), 1):
        for name, rx in _RULES:
            if name == "pem-body":
                continue
            if rx.search(line):
                hits.append((n, name))
        if _QUOTED.search(line):
            hits.append((n, "quoted-secret-literal"))
        elif not code and _BARE.match(line):
            hits.append((n, "bare-secret-assignment"))
        prev_b64 = prev_b64 + 1 if _PEM_BODY.match(line) else 0
        if prev_b64 == 3:
            hits.append((n, "pem-body"))
    return hits


def scan_paths(paths: list[Path]) -> list[tuple[str, int, str]]:
    found = []
    for root in paths:
        files = [root] if root.is_file() else sorted(p for p in root.rglob("*") if p.is_file() and not p.is_symlink())
        for p in files:
            if p.name in ("steps.tsv", "SECRET-SCAN-FAILED.txt"):
                continue
            for n, rule in scan_file(p):
                found.append((str(p), n, rule))
    return found


def main(argv: list[str]) -> int:
    if len(argv) >= 2 and argv[1] == "redact":
        sys.stdout.write(redact_text(sys.stdin.read()))
        return 0
    if len(argv) >= 3 and argv[1] == "scan":
        hits = scan_paths([Path(a) for a in argv[2:]])
        for f, n, rule in hits:
            print(f"{f}:{n}:{rule}")
        return 3 if hits else 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
