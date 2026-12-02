# Native staging feasibility (cloud probe, 2026-12-02)

**BLUF:** The cloud container can **compile** the upstream core and run a disposable MySQL. It **cannot run a dungeon**: it has no client data, and none may be downloaded or committed. No native dungeon run happened. Every number below was measured in this session unless marked otherwise.

## Evidence levels reached

| Level | Result |
|---|---|
| Native compilation (upstream only) | **Passed.** `mod-playerbots/azerothcore-wotlk`, branch `Playerbot`, revision `45aabaa60ce2` (2026-11-30), `worldserver` linked, `--version` printed `AzerothCore rev. 45aabaa60ce2 ... (Playerbot branch) (Unix, Release, Static)`. |
| MySQL integration tests | **Passed.** `bash ops/test-mysql.sh`: 10 tests, OK, against `mysql:8.4` in Docker. |
| Companion module build | **Not done.** No `mod-playerbots` module and no Hearthguard companion patch were compiled. The mirror in `mod-playerbots-companions/` targets branch `companions` @ `862e9bb0`, which is not in git here. |
| Isolated gameplay | **Not done.** No realm started. No client data. |
| Live verification | **Not applicable.** |

## Probe results

| Item | Measured |
|---|---|
| CPU | 4 cores (`nproc`) |
| RAM | 16 GiB total, ~15 GiB free |
| Disk | 252 GB volume, 60 GB free after clone and build |
| OS / compiler | Ubuntu 24.04, gcc 13.3.0, cmake, ninja, clang present; Boost 1.83 and OpenSSL 3 dev present |
| Extra packages | `apt-get install libboost-all-dev libmysqlclient-dev` worked after `apt-get update` (root, apt reachable) |
| Docker | CLI present; **daemon not running by default**. `dockerd` started as root and worked (overlayfs, cgroup v1). `docker pull mysql:8.4` worked. |
| Network | `github.com` reachable (`git ls-remote` on `azerothcore-wotlk`, `mod-playerbots` worked). Docker Hub pull worked. |
| Upstream clone | `git clone --depth 1 --branch Playerbot`: 1.2 GB, 36 s |
| Configure | `cmake -G Ninja -DCMAKE_BUILD_TYPE=Release -DTOOLS_BUILD=none -DSCRIPTS=static -DAPPS_BUILD=world-only`: 2.6 s, OK |
| Build | 1,138 steps, `ninja -j4 worldserver`: about 12.5 minutes total (7 min until a timeout I set, then 5 min 26 s to finish). Build tree 1.8 GB. Binary 50 MB. |

The clone and build live in `/home/user/scratch` (outside the repository). Nothing from them is committed.

## What blocks a real dungeon run

1. **Client data.** AzerothCore needs `dbc`, `maps`, `vmaps` and `mmaps`, generated from a WoW 3.3.5a client by the upstream extractors (`TOOLS_BUILD=all`: `map_extractor`, `vmap4_extractor`, `vmap4_assembler`, `mmaps_generator`). The client is proprietary. This session did not download it and did not look for it. **The owner supplies it locally** and points `HEARTHCORE_CRUCIBLE_DATA_DIR` at the extracted folder. Never commit it.
2. **Databases.** Auth, characters and world databases from the upstream SQL (`data/sql`) plus updates. The world DB is large. The `mysql:8.4` image is available.
3. **Module and companion code.** Build `mod-playerbots` and apply the Hearthguard companion patch at the revisions you intend to test. This was not attempted.
4. **A driver.** Nothing starts a group, enters a dungeon or exports events. See `FIRST_DUNGEON_EXPERIMENT.md`.
5. **Time.** Mmaps generation typically takes hours (not measured here). `dungeons.py` estimates 30–45 minutes per low-level dungeon (`estimated_minutes`).

## Verdict

- Cloud can host: unit tests, MySQL integration tests, upstream compile checks, the synthetic Crucible suite.
- Cloud cannot host: any run that needs game data or a human-in-the-loop start.
- First actual experiment: owner's Mac or Acer **staging** realm. Do not use the production Acer.
- Compile check as CI: possible but costs about 12 minutes on 4 cores. Not added here (no CI edits in this PR). Suggested follow-up: a manual workflow that builds the pinned core revision.

## Reproduce the probe
```bash
nproc; free -m; df -h /
apt-get update && apt-get install -y libboost-all-dev libmysqlclient-dev
(dockerd &) ; docker pull mysql:8.4
git clone --depth 1 --branch Playerbot https://github.com/mod-playerbots/azerothcore-wotlk /path/outside/repo/acore
cmake -S /path/outside/repo/acore -B /path/outside/repo/build -G Ninja -DCMAKE_BUILD_TYPE=Release \
  -DTOOLS_BUILD=none -DSCRIPTS=static -DAPPS_BUILD=world-only
ninja -C /path/outside/repo/build -j4 worldserver
```
