# Build caching and incremental builds (measured)

**BLUF:** a cold build costs about 34 minutes on 4 shared cores. After that, one edited companion file rebuilds and
relinks in about 12 seconds, and a full rebuild of all 676 module objects with a warm ccache takes 6 seconds. Use the
`compile-tu.py` helper (about 8 s) to check an edit without linking. Evidence level: native compilation, measured in the
cloud container on 2026-12-02. Times include contention from other agents on the same 4 cores, so they are upper bounds.

## Measurements (profile `gcc-release`, g++ 13.3.0, pinned tree with gap-fill)

| Case | Result | Source |
|---|---|---|
| Cold full build of `worldserver` | **2061 s** wall (34.4 min), 1813 ninja steps, 6938 s user, 839 s sys, peak 1.56 GiB RSS for the largest process, 0 errors | `out/build-gcc-release.usage.json` |
| Cold full build, profile `docker-parity` (clang 18.1.3, `RelWithDebInfo`, `WITH_WARNINGS=ON`, static Boost) | **1653 s** wall (27.6 min, `nice` 10 so less contention), 6023 s user, peak 1.55 GiB RSS, **0 errors, 1 warning** (`-Woverloaded-virtual`, `CompanionClassStrategy.cpp:760`), binary 558 MB (debug info), `--version` prints `RelWithDebInfo, Static` | `evidence/build-docker-parity.usage.json`, `evidence/manifest-docker-parity.json` |
| ccache on the cold build | 1574 cacheable misses, 0 hits; 223 calls uncacheable ("could not use precompiled header") until the PCH sloppiness setting took effect | `ccache -s` |
| `touch` one companion `.cpp`, relink | **4.1 s** (1 ccache direct hit) | `out/incremental-touch-one-file.usage.json` |
| Comment-only edit of one companion `.cpp` | 4.9 s (ccache "preprocessed" hit: same code after preprocessing) | `out/incremental-edit-one-file.usage.json` |
| **Real** code edit of one companion `.cpp`, relink | **12.3 s** (1 miss, recompile + link) | `out/incremental-real-edit-one-file.usage.json` |
| Delete all 676 module objects, rebuild with warm ccache | **6.1 s**, 676 of 676 direct hits | `out/rebuild-modules-ccache-warm.usage.json` |
| Syntax check of one TU (`compile-tu.py`) | about 8 s; all 22 overlay `.cpp` in about 31 s with `xargs -P4` | session log |
| Disk | source 970 MB, build tree 2.0 GB, ccache 112 MB after the above | `du -sh` |

Not measured: a cold build on an idle machine; ccache hit rate across a different compiler (`docker-parity` uses clang,
so it shares no cache entries with the gcc build).

## Recommended setup for agents

1. **Share one work directory** (`HC_NATIVE_DIR`). Do not clone the 1 GB core per agent.
2. **One builder at a time.** Four cores are shared; two full builds double everyone's time. Single-file checks are fine in parallel.
3. **ccache settings** (`build.sh` sets them): `sloppiness=pch_defines,time_macros,include_file_mtime` (needed, or every PCH
   compile is uncacheable; the same values as `apps/docker/Dockerfile`) and a cache size of 20 GB (`ccache -M 20G`).
4. **Per-edit loop:** edit in `mod-playerbots-companions/` of your branch, copy to the module tree, run
   `compile-tu.py FILE`; run `ninja -C build worldserver` only when you need a link (about 12 s).
5. **After moving a pin**, run `build.sh overlay configure build`. Unchanged files hit ccache; only changed upstream files rebuild.
6. **Cache across sessions:** the cloud container is ephemeral. To keep a warm cache, save `~/.cache/ccache` (112 MB) as a
   release asset or a CI cache. This was not set up here (no recurring cost, no CI edits).

## CI idea (not implemented)

A manual workflow `native-build` on `ubuntu-24.04` using `actions/cache` for `~/.cache/ccache` should bring a PR build
close to the warm numbers above. Estimated, not measured: the cold build on a 4-core GitHub runner is about 35 minutes.

## Addendum: master `5848056d`, 2026-12-03 (Lane A)

Cold full `worldserver` build of the 72-file overlay: **2849 s** (47.5 min), 1813 steps, 0 errors, 0 warnings, ccache
4198 calls (580 hits, 3618 misses). Slower than the 34 min above because other lanes shared the 4 cores. Use a private
build tree per full build; use `ccache -o base_dir=<parent> -o hash_dir=false` so copied trees share hits.
Source: `evidence/manifest-master.json`.
