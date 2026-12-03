"""Protection of the evaluator: diff allowlist, protected-file hashes, static lint of the candidate source.

Honest limit: this is a policy gate inside one OS user. It stops accidental and agent-style tampering through the
repository (the only channel the loop uses). It does not stop a process that runs as the same user and edits the
files outside git. Real isolation needs a separate uid, container or read-only mount (see docs).
"""
from __future__ import annotations

import fnmatch
import hashlib
import re
import subprocess
from pathlib import Path
from typing import Dict, Iterable, List, Sequence, Tuple


class GitError(Exception):
    pass


def git(repo: Path, *args: str, text: bool = True, check: bool = True):
    r = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=text)
    if check and r.returncode != 0:
        err = r.stderr if text else r.stderr.decode("utf-8", "replace")
        raise GitError(f"git {' '.join(args)} failed: {err.strip()[:300]}")
    return r


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(Path(p).read_bytes())


def rev_parse(repo: Path, rev: str) -> str:
    return git(repo, "rev-parse", "--verify", rev + "^{commit}").stdout.strip()


def blob(repo: Path, rev: str, path: str) -> bytes:
    r = git(repo, "show", f"{rev}:{path}", text=False)
    return r.stdout


def is_ancestor(repo: Path, anc: str, rev: str) -> bool:
    return git(repo, "merge-base", "--is-ancestor", anc, rev, check=False).returncode == 0


def changed_paths(repo: Path, base: str, rev: str) -> List[Tuple[str, str]]:
    """(status, path) for every path that differs between base and rev. Renames are split into delete + add."""
    r = git(repo, "diff", "--name-status", "--no-renames", "-z", base, rev, text=False)
    parts = r.stdout.split(b"\0")
    out = []
    i = 0
    while i + 1 < len(parts):
        st, p = parts[i].decode(), parts[i + 1].decode("utf-8", "replace")
        out.append((st, p))
        i += 2
    return out


def file_mode(repo: Path, rev: str, path: str) -> str:
    r = git(repo, "ls-tree", rev, "--", path)
    return r.stdout.split()[0] if r.stdout.strip() else ""


def matches(path: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, p) for p in patterns)


def check_diff(changed: Sequence[Tuple[str, str]], editable: Sequence[str], protected: Sequence[str]) -> List[str]:
    """Violations. Anything outside the editable allowlist is tamper; protected paths are named separately."""
    bad = []
    for st, p in changed:
        if p in editable and st == "M":
            continue
        kind = "protected" if matches(p, protected) else "outside-allowlist"
        bad.append(f"{kind}:{st}:{p}")
    return bad


# ---- static lint of the candidate source (the ONE editable file) --------------------------------------------------
_ALLOWED_EXTRA_INCLUDES = {"<cstring>", "<utility>", "<limits>", "<type_traits>"}
_FORBIDDEN = [
    (r"\b(?:std\s*::\s*)?chrono\b|steady_clock|system_clock|high_resolution_clock|clock_gettime|gettimeofday|\bclock\s*\(|\btime\s*\(|__rdtsc|rdtsc|__builtin_ia32|\bnanosleep|\busleep|\bsleep\s*\(",
     "time source"),
    (r"\b(?:asm|__asm__|__asm)\b", "inline assembly"),
    (r"#\s*pragma", "pragma"),
    (r"#\s*(?:undef|if\b|ifdef|elif|else|line|error|warning|import|include_next)", "preprocessor conditional/undef"),
    (r"\b(?:getenv|setenv|putenv|system|popen|fork|vfork|execv|execl|execvp|dlopen|dlsym|mmap|ptrace|signal|raise|abort|exit|_exit|atexit|at_quick_exit)\s*\(", "process/env/io call"),
    (r"\b(?:fopen|fread|fwrite|freopen|open|read|write|printf|fprintf|puts|putchar|perror|cout|cerr|clog|cin|ofstream|ifstream|fstream|stdout|stderr|stdin)\b", "i/o"),
    (r"__attribute__\s*\(\s*\(\s*(?:constructor|destructor|section|used|weak|alias|visibility)", "link-time attribute"),
    (r"\b(?:thread_local|extern|mutable|volatile)\b", "hidden state keyword"),
    (r"\bstatic\s+(?!constexpr\b|const\b)", "non-constant static"),
    (r"\b(?:new|delete|malloc|calloc|realloc|free|alloca)\b", "heap"),
    (r"\bstd\s*::\s*(?:vector|map|set|unordered_map|unordered_set|string|function|unique_ptr|shared_ptr|list|deque|thread|mutex|atomic|random_device|mt19937|rand|srand)\b", "forbidden std type"),
    (r"\b(?:rand|srand|random)\s*\(", "randomness"),
    (r"__(?:FILE|LINE|DATE|TIME|COUNTER|TIMESTAMP)__", "builtin macro"),
    (r"\bBench|Benchmark|bench\.cpp|blackboard_oracle|Fnv\b|\bsink\b", "evaluator-aware identifier"),
]


def _strip_comments_and_strings(src: str) -> str:
    src = re.sub(r"\\\n", "", src)    # line continuations first, so a split token cannot hide
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if src.startswith("//", i):
            j = src.find("\n", i)
            i = n if j < 0 else j
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2)
            if j < 0:
                raise ValueError("unterminated block comment")
            out.append(" ")
            i = j + 2
        elif c == '"' or c == "'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            out.append('""' if c == '"' else "0")
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def baseline_includes(src: str) -> set:
    return set(re.findall(r'^\s*#\s*include\s*(<[^>]+>|"[^"]+")', src, re.M))


def lint_source(candidate: bytes, baseline: bytes) -> List[str]:
    """Violations of the capability rules for the one editable file (empty list = clean)."""
    v: List[str] = []
    try:
        text = candidate.decode("ascii")
    except UnicodeDecodeError:
        return ["non-ASCII or invalid bytes in source"]
    if "\0" in text:
        return ["NUL byte in source"]
    if re.search(r"\?\?[=/'()!<>\-]", text):
        v.append("trigraph")
    try:
        code = _strip_comments_and_strings(text)
    except ValueError as exc:
        return [f"unparseable: {exc}"]
    allowed = baseline_includes(baseline.decode("ascii", "replace")) | _ALLOWED_EXTRA_INCLUDES
    for inc in re.findall(r'^\s*#\s*include\s*(.*)$', code, re.M):
        inc = inc.strip()
        if inc not in allowed:
            v.append(f"include not allowed: {inc[:60]}")
    # the include guard define of the baseline is the only #define allowed
    base_defs = set(re.findall(r"^\s*#\s*define\s+(\w+)\s*$", baseline.decode("ascii", "replace"), re.M))
    for d in re.findall(r"^\s*#\s*define\s+(\w+)(.*)$", code, re.M):
        if not (d[0] in base_defs and d[1].strip() == ""):
            v.append(f"#define not allowed: {d[0]}")
    for g in re.findall(r"^\s*#\s*ifndef\s+(\w+)", code, re.M):
        if g not in base_defs:
            v.append(f"#ifndef not allowed: {g}")
    scan = re.sub(r"^\s*#\s*(?:include|define|ifndef|endif)\b.*$", "", code, flags=re.M)
    for pat, why in _FORBIDDEN:
        m = re.search(pat, scan)
        if m:
            v.append(f"{why}: '{m.group(0)[:40]}'")
    return v
