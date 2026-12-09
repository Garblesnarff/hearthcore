#!/usr/bin/env python3
"""Evidence manifest for a Hearthcore native build: build | validate. Stdlib only.

The manifest says exactly WHAT was compiled (pins, overlay hashes, gap-fill hashes), HOW (toolchain, flags, deps),
what it COST (wall, RSS, ccache), what the compiler SAID (warning/error counts) and what the native tests did.
It never claims more than the evidence: a tree with the reconstructed gap-fill is marked is_installed_server=false.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

SCHEMA = "hearthcore.native-build.manifest/1"
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")
APT_PACKAGES = ["build-essential", "cmake", "ninja-build", "ccache", "clang", "libboost-all-dev", "libboost-dev",
                "libmysqlclient-dev", "libssl-dev", "libreadline-dev", "libbz2-dev", "zlib1g-dev", "libncurses-dev",
                "libicu-dev", "libc6", "libstdc++6"]
REQUIRED = ["schema", "created_at", "profile", "pins", "revisions", "overlay", "gapfill", "fidelity", "toolchain",
            "cmake", "dependencies", "resources", "diagnostics", "binary", "native_tests", "limitations"]


# ---------- pure parsers (unit-tested) ----------

def parse_build_log(text: str) -> dict:
    warnings = [l for l in text.splitlines() if re.search(r"\bwarning:", l)]
    errors = [l for l in text.splitlines() if re.search(r"\berror:|\bfatal error:", l)]
    cats: dict[str, int] = {}
    for l in warnings:
        m = re.search(r"\[(-W[\w+-]+)\]", l)
        cats[m.group(1) if m else "uncategorised"] = cats.get(m.group(1) if m else "uncategorised", 0) + 1
    companion = [l for l in warnings if "/modules/mod-playerbots/" in l and "Companion" in l.split("warning:")[0]]
    steps = re.findall(r"^\[(\d+)/(\d+)\]", text, flags=re.M)
    return {"warnings": len(warnings), "errors": len(errors), "warnings_in_companion_files": len(companion),
            "warning_categories_top": dict(sorted(cats.items(), key=lambda kv: -kv[1])[:10]),
            "ninja_steps": int(steps[-1][1]) if steps else 0}


def parse_ccache(text: str) -> dict:
    out = {}
    for key, pat in (("hits", r"Hits:\s+(\d+)"), ("misses", r"Misses:\s+(\d+)")):
        m = re.search(pat, text)
        if m:
            out[key] = int(m.group(1))
    return out


def isa_counts(disassembly: str) -> dict:
    lines = disassembly.splitlines()
    return {"zmm_register_lines": sum(1 for l in lines if re.search(r"\bzmm\d", l)),
            "ymm_register_lines": sum(1 for l in lines if re.search(r"\bymm\d", l))}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def validate(m: dict) -> list[str]:
    """Return a list of problems; empty means the manifest is internally consistent."""
    errs: list[str] = []
    for k in REQUIRED:
        if k not in m:
            errs.append(f"missing key: {k}")
    if errs:
        return errs
    if m["schema"] != SCHEMA:
        errs.append(f"unknown schema {m['schema']!r}")
    for name in ("core", "module"):
        sha = m["pins"].get(name, {}).get("sha", "")
        if not HEX40.match(sha):
            errs.append(f"pins.{name}.sha is not a 40-hex SHA")
        actual = m["revisions"].get(name)
        if actual is not None and actual != sha:
            errs.append(f"revisions.{name} {actual} differs from pin {sha}")
    ov = m["overlay"]
    if ov.get("summary", {}).get("total") != len(ov.get("files", [])):
        errs.append("overlay.summary.total does not match overlay.files")
    for f in ov.get("files", []):
        if not HEX64.match(f.get("overlay_sha256", "")):
            errs.append(f"overlay file {f.get('path')} has no sha256")
    gf = m["gapfill"]
    if gf.get("applied") and m["fidelity"].get("is_installed_server") is not False:
        errs.append("gap-fill applied but fidelity.is_installed_server is not false")
    if gf.get("applied") and not gf.get("files"):
        errs.append("gapfill.applied is true but no files are listed")
    if not gf.get("applied") and gf.get("files"):
        errs.append("gapfill.files listed but applied is false")
    for f in gf.get("files", []):
        if not HEX64.match(f.get("sha256", "")):
            errs.append(f"gapfill file {f.get('path')} has no sha256")
    b = m["binary"]
    if b.get("built"):
        if not HEX64.match(b.get("sha256", "")):
            errs.append("binary.sha256 missing")
        if not isinstance(b.get("size_bytes"), int) or b["size_bytes"] <= 0:
            errs.append("binary.size_bytes invalid")
        if m["diagnostics"].get("errors", 0) != 0:
            errs.append("binary built but diagnostics.errors is non-zero")
    else:
        if "reason" not in b:
            errs.append("binary not built but no reason recorded")
    t = m["native_tests"]
    if t and t.get("tests_run", 0) < t.get("passed", 0) + t.get("failures", 0) + t.get("errors", 0):
        errs.append("native_tests counts inconsistent")
    if not m["limitations"]:
        errs.append("limitations must not be empty")
    return errs


# ---------- collection (touches the machine; exercised by the real build) ----------

def run(cmd: list[str], **kw) -> str:
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=kw.pop("timeout", 120), **kw)
        return (r.stdout + r.stderr).strip()
    except Exception as e:  # noqa: BLE001
        return f"unavailable: {e}"


def first_line(text: str) -> str:
    return text.splitlines()[0] if text else ""


def cmake_cache(build: Path) -> dict:
    keys = ("CMAKE_BUILD_TYPE", "CMAKE_CXX_COMPILER", "CMAKE_C_COMPILER", "CMAKE_CXX_FLAGS", "CMAKE_CXX_FLAGS_RELEASE",
            "CMAKE_CXX_FLAGS_RELWITHDEBINFO", "CMAKE_CXX_COMPILER_LAUNCHER", "TOOLS_BUILD", "SCRIPTS", "MODULES",
            "APPS_BUILD", "USE_COREPCH", "WITH_WARNINGS", "Boost_USE_STATIC_LIBS")
    out = {}
    cache = build / "CMakeCache.txt"
    if cache.exists():
        for line in cache.read_text(errors="replace").splitlines():
            m = re.match(r"^([A-Za-z_0-9]+):[A-Z]+=(.*)$", line)
            if m and m.group(1) in keys:
                out[m.group(1)] = m.group(2)
    return out


def sample_compile_flags(build: Path) -> dict:
    db = build / "compile_commands.json"
    if not db.exists():
        return {}
    entries = json.loads(db.read_text())
    e = next((x for x in entries if x["file"].endswith("CompanionBrain.cpp")), entries[0])
    flags = [t for t in e["command"].split() if t.startswith(("-O", "-g", "-std", "-march", "-m", "-f", "-W"))]
    return {"sample_file": e["file"].split("/modules/")[-1], "optimisation_and_arch_flags": flags,
            "has_march": any(f.startswith("-march") for f in flags)}


def git_state(path: Path) -> str | None:
    out = run(["git", "-C", str(path), "rev-parse", "HEAD"])
    return out if HEX40.match(out) else None


def collect_gapfill(module: Path, overlay_paths: set[str]) -> dict:
    status = run(["git", "-C", str(module), "status", "--porcelain", "--untracked-files=all"])
    files = []
    for line in status.splitlines():
        rel = line[3:]
        if rel in overlay_paths:
            continue
        p = module / rel
        if p.is_file():
            files.append({"path": rel, "sha256": sha256_file(p),
                          "marker": "HEARTHCORE-GAPFILL" in p.read_text(errors="replace")})
    return {"applied": bool(files), "files": files}


def collect_binary(build: Path, profile: str) -> dict:
    exe = build / "src/server/apps/worldserver"
    if not exe.exists():
        exe = next(iter(build.rglob("worldserver")), None) if build.exists() else None
    if not exe or not exe.is_file():
        return {"built": False, "reason": "worldserver binary not found in the build tree"}
    out = {"built": True, "path": str(exe), "size_bytes": exe.stat().st_size, "sha256": sha256_file(exe),
           "version_output": first_line(run([str(exe), "--version"], timeout=30)),
           "shared_libraries": sorted({l.split()[0] for l in run(["ldd", str(exe)]).splitlines() if "=>" in l or l.strip().startswith("/")})}
    objdump = shutil.which("objdump")
    if objdump:
        proc = subprocess.Popen([objdump, "-d", "--no-show-raw-insn", str(exe)], stdout=subprocess.PIPE, text=True,
                                errors="replace")
        zmm = ymm = 0
        for line in proc.stdout:  # streamed: binary is large
            if "zmm" in line:
                zmm += 1
            if "ymm" in line:
                ymm += 1
        proc.wait()
        out["isa_scan"] = {"zmm_register_lines": zmm, "ymm_register_lines": ymm,
                           "note": "ymm = AVX/AVX2 present in the binary (static libs may include runtime-dispatched code); "
                                   "zmm = AVX-512. Acer i5-7400 has AVX2 but no AVX-512."}
    return out


def build_manifest(a) -> dict:
    d = Path(a.native_dir)
    pins = json.loads(Path(__file__).with_name("pins.json").read_text())
    src, module = d / "acore", d / "acore/modules/mod-playerbots"
    build = d / f"build-{a.profile}"
    if not build.exists() and (d / "build").exists():  # layout used by the shared cloud workdir
        build = d / "build"
    out = d / "out"
    ov = json.loads((out / "overlay-analysis.json").read_text()) if (out / "overlay-analysis.json").exists() else {"summary": {"total": 0}, "files": []}
    overlay_paths = {f["path"] for f in ov["files"]}
    gap = collect_gapfill(module, overlay_paths)
    cache = cmake_cache(build)
    cxx = cache.get("CMAKE_CXX_COMPILER", "c++")
    log = (d / "logs" / f"build-{a.profile}.log")
    log_text = log.read_text(errors="replace") if log.exists() else ""
    usage_p = out / f"build-{a.profile}.usage.json"
    ccache_p = out / f"ccache-{a.profile}.txt"
    tests_p = out / "native-tests.json"
    dpkg = {}
    for pkg in APT_PACKAGES:
        v = run(["dpkg-query", "-W", "-f=${Version}", pkg])
        if v and not v.startswith(("unavailable", "dpkg-query")):
            dpkg[pkg] = v
    limitations = [
        "Compilation evidence only. No worldserver was started; no gameplay or performance was measured.",
        "Pins come from docs/native-build/ACER_SOURCE_INVENTORY.md; the installed fork commits are not on any remote.",
        "Only the files tracked in mod-playerbots-companions/ are overlaid; untracked module files are listed under gapfill.",
    ]
    return {
        "schema": SCHEMA,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "profile": a.profile,
        "pins": {"core": pins["core"], "module": pins["module"], "overlay": pins["overlay"]},
        "revisions": {"core": git_state(src), "module": git_state(module),
                      "hearthcore": run(["git", "-C", str(Path(__file__).resolve().parents[2]), "rev-parse", "HEAD"])},
        "overlay": {"summary": ov["summary"], "files": ov["files"]},
        "gapfill": gap,
        "fidelity": {"is_installed_server": False if gap["applied"] else None,
                     "level": "compile-only reconstruction" if gap["applied"] else "overlay only (still not proven equal to the Acer tree)",
                     "reason": "Files required by the mirrored code are not in the repository; reconstructed stubs were added."
                               if gap["applied"] else "The installed tree has never been compared byte for byte."},
        "toolchain": {"cxx": cxx, "cxx_version": first_line(run([cxx, "--version"])),
                      "cmake": first_line(run(["cmake", "--version"])), "ninja": run(["ninja", "--version"]),
                      "ccache": first_line(run(["ccache", "--version"])), "glibc": first_line(run(["ldd", "--version"])),
                      "os": platform.platform(), "python": platform.python_version()},
        "cmake": {"cache": cache, "compile_flags_sample": sample_compile_flags(build)},
        "dependencies": {"apt": dpkg},
        "resources": {"host_cpus": os.cpu_count(), "build_usage": json.loads(usage_p.read_text()) if usage_p.exists() else None,
                      "ccache": parse_ccache(ccache_p.read_text()) if ccache_p.exists() else {}},
        "diagnostics": parse_build_log(log_text),
        "binary": collect_binary(build, a.profile),
        "native_tests": json.loads(tests_p.read_text()) if tests_p.exists() else {},
        "limitations": limitations,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("--native-dir", required=True); b.add_argument("--profile", default="gcc-release"); b.add_argument("--out", required=True)
    v = sub.add_parser("validate"); v.add_argument("manifest")
    a = ap.parse_args(argv)
    if a.cmd == "build":
        m = build_manifest(a)
        Path(a.out).write_text(json.dumps(m, indent=2))
        print(f"wrote {a.out}")
        return 0
    problems = validate(json.loads(Path(a.manifest).read_text()))
    for p in problems:
        print("INVALID:", p)
    print("manifest valid" if not problems else f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
