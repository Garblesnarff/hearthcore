# Cloud-built binaries for the Acer: feasibility (nothing is deployed)

**BLUF:** Do **not** copy a cloud-built `worldserver` to the Acer. The Acer does not run a host binary. It builds inside
Docker from the upstream `apps/docker/Dockerfile` (Ubuntu 24.04 userland, clang 18, static Boost). A cloud binary would
differ in compiler, flags and libraries. The safe cloud contribution is **compile evidence**; the build itself should
happen on the Acer through its normal `docker compose build`, or in the cloud as the same Dockerfile.
Evidence levels: Dockerfile and compose facts are **source inspection** of the pinned core; Acer hardware facts come from
`docs/SERVER_STATE.md` (owner-provided, not re-measured here).

## What the Acer actually runs

| Item | Source | Value |
|---|---|---|
| Host | `docs/SERVER_STATE.md` §1 | Acer TC-780, i5-7400 (Kaby Lake, 4C/4T), 7.2 GiB RAM, Ubuntu 26.04.1 LTS |
| Process model | `SERVER_STATE.md` §1 | `ac-worldserver` Docker container pinned to cores 2–3 |
| Image build | pinned core `apps/docker/Dockerfile` | `FROM ubuntu:$UBUNTU_VERSION` (default 24.04); `clang++`; `CTYPE` default `RelWithDebInfo`; `-DBoost_USE_STATIC_LIBS=ON`; `-DMODULES=static`; `-DSCRIPTS=static`; ccache sloppiness `pch_defines,time_macros,include_file_mtime` |
| Runtime image libs | same Dockerfile | `libmysqlclient21 libreadline8 libicu74 libncurses5-dev` |
| A Dockerfile in this repo? | `git ls-files` | **None.** The repo has no Dockerfile or compose file; the installed one is in the owner's AzerothCore tree. Whether the owner changed `UBUNTU_VERSION`, `CTYPE` or compiler is **unknown** (owner command below). |

## CPU and ISA

* The default cmake flags add no `-march`; only baseline x86-64 plus SSE2 (`-DHAVE_SSE2`) appear in the compile commands
  of the measured build. `manifest.py` records the flags and an objdump scan (ymm = AVX/AVX2, zmm = AVX-512).
* i5-7400 supports AVX2, **not** AVX-512. Any `zmm` in a binary means it must not run on the Acer. A build with
  `-march=native` in the cloud host would bake in the **cloud** CPU: never use it for an Acer binary.
* Cloud host CPU: see `manifest.json` (`host_cpus`); `/proc/cpuinfo` flags differ from the Acer's.

## Measured parity build (cloud, 2026-12-02)

Profile `docker-parity` (clang 18.1.3, `RelWithDebInfo`, `WITH_WARNINGS=ON`, `Boost_USE_STATIC_LIBS=ON`, the Dockerfile's flags except `APPS_BUILD=world-only`) built and linked the same tree in 1653 s with 0 errors. The binary links **no shared Boost** (static, as the Dockerfile intends), prints `RelWithDebInfo, Static`, has 0 AVX-512 lines and 4 AVX2 lines, and is 558 MB because of debug info (the Docker image strips nothing; check image size before any export). This is still the reconstructed tree, not the installed server.

## Shared library compatibility

| Library | Cloud build (measured) | Acer container (inferred from Dockerfile) | Risk |
|---|---|---|---|
| glibc | Ubuntu 24.04, 2.39 | ubuntu:24.04 userland → 2.39 | low if `UBUNTU_VERSION` stays 24.04 |
| libstdc++ | gcc-13 runtime | clang 18 links the same system libstdc++ | low |
| Boost | 1.83 (system, shared in the gcc profile) | static (`Boost_USE_STATIC_LIBS=ON`) | **medium** – gcc profile links shared Boost; use the `docker-parity` profile |
| libmysqlclient | 8.0.46 (libmysqlclient21) | `libmysqlclient21` | low; server is MySQL 8.4, client 8.0 as upstream |
| OpenSSL | 3.0.13 | image-provided | low |

## Why a copied binary is still a bad idea

1. **Different compiler.** gcc 13 vs clang 18 produce different code and different warnings; performance results would
   not transfer. The `docker-parity` profile uses clang and `RelWithDebInfo` to narrow the gap.
2. **Not the installed source.** Until the mirror is complete (see `MIRROR_GAPS.md`) a cloud binary lacks gather logic,
   training hooks and config loading. Deploying it would silently remove behaviour.
3. **Config coupling.** The binary reads `playerbots.conf` keys (`AiPlayerbot.Companion.*`). Reconstructed defaults are 0/false.
4. **Rollback.** Docker images are tagged; a build on the Acer keeps the previous image for rollback.

## If the owner later wants a cloud-built image

1. Complete the mirror (`MIRROR_GAPS.md` §5) and confirm both revisions (commands below).
2. Build in the cloud with the **upstream Dockerfile unchanged** (`docker build --target worldserver`), same `UBUNTU_VERSION`, tag `hearthcore-worldserver:<sha>`.
3. Export with `docker save`, copy to the Acer, `docker load`; keep the previous tag; switch by editing the image tag in the owner's override file; restore by switching the tag back.
4. Verify on a **staging** realm first (Crucible experiment). No step here is performed by this session.

## Owner confirmation commands (read-only, on the Acer)

```bash
grep -n 'UBUNTU_VERSION\|CTYPE\|clang\|CMAKE_EXTRA' ~/AzerothCore/azerothcore-wotlk/apps/docker/Dockerfile
docker image inspect acore/ac-wotlk-worldserver --format '{{.Created}} {{.Id}}'
docker exec ac-worldserver worldserver --version
lscpu | grep -E 'Model name|Flags' | head -2
ldd --version | head -1
```
