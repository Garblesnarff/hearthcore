# Opt-in idle grid unload (core patch 0008)

Status: VERIFIED (opt-in, default off). Patch 0008 has been compiled (exit code 0), applied cleanly to base `94c6c2265` (including alongside patch 0009), and live-tested on `ac-worldserver` (`0` bytes `Errors.log`, 3 idle grids unloaded cleanly on Map 1; see Verification below).

## Why upstream has no runtime unload

Findings from the core tree at `94c6c2265`:

- Upstream `ee69a569c` (AzerothCore #20955, Feb 2025) replaced the NGrid design with `MapGrid` and
  `MapGridManager`. Its commit message has no body. The PR description says the goals were lower memory per
  cell (dynamically allocated cells), a simpler `GridObjectLoader` (objects spawned per grid id), and grid
  loading decoupled from visitors. Players load every grid within `MAX_VISIBILITY_DISTANCE`, and instances
  load all their grids. The PR does not discuss unloading.
- Before `ee69a569c`, `Map::UnloadGrid` was already reachable only from `Map::UnloadAll`. The parent carries
  the comment "UnloadGrid only done when whole map is unloaded, no need to worry about moving npcs between
  grids". So the runtime path was dead code before #20955.
- The grid state machine (`GRID_STATE_REMOVAL`) was added by 277983376 (#15919, Sep 2023) and reverted by
  bbadc32be (#17682, Nov 2023). It was not present at `ee69a569c^`.
- Conclusion: nothing in the tree has unloaded idle grids at runtime for a long time. The "removed runtime
  unloading" wording in the `[MemCoverage]` comment is slightly inaccurate. The real situation is that the
  runtime path was disabled earlier and #20955 did not revive it. Re-enabling it is new behaviour, not a
  restore of old behaviour, so it has to be designed against the current loader.

## Design

Config (`worldserver.conf.dist`, `WorldConfig`):

- `GridUnload.IdleTimeout` (ms, default 0). 0 means all runtime hooks return/skip immediately and behaviour is
  identical to upstream. Any non-zero value below 30000 acts as 30 seconds because the scan runs every 30 s.
- `GridUnload.MapMask` (default 0). Bit N enables non-instanced map N. Only maps 0 and 1 are the first rollout.

Runtime (`Map::UnloadIdleGrids`, called from `Map::DelayedUpdate` right after `RemoveAllObjectsInRemoveList()` at `Map.cpp:1821`):

1. Runs serially on `Map::DelayedUpdate` after `Map::Update` and `RemoveAllObjectsInRemoveList()`, every 30 s (`_gridUnloadScanTimer`).
2. Pass 1: visits each loaded grid with `GridUnloadScanner` and records flags: active object present,
   block required.
3. Pass 2: anchors keep their grid and every grid within `max(visibility, MAX_VISIBILITY_DISTANCE)` plus one
   margin grid. Anchors are players, `_transports` and grids with active objects.
4. Pass 3: a loaded, non-kept, non-blocked grid accumulates idle time. Anything else resets it. A grid with a
   static-transport spawn is never a candidate.
5. Pass 4: for grids about to go, `SaveRespawnTime()` on dead spawned creatures.
6. Pass 5: calls `RemoveAllObjectsInRemoveList()` and then `UnloadGrid()` on each grid. Coordinates are re-fetched first, since deleting objects can summon into other grids.

Blockers (a grid is not unloaded if any of these holds):

- It contains corpses (`_corpsesByGrid`).
- It contains dynamic objects.
- It contains a creature in combat, a creature/GO without a DB spawn id, a **transport passenger** (`GetTransport() != nullptr`, both creatures and GOs — prevents the #258 unobserved-transport crew deletion hazard), or a **charmed creature** (`IsCharmed()`).
- It contains a spawn whose home grid (from its spawn data) differs from its current grid, in either direction.
- It contains a static transport spawn.

Core changes beyond the scan (all strictly gated on `sWorld->getIntConfig(CONFIG_GRID_UNLOAD_IDLE_TIMEOUT) != 0`):

- `MapGridManager::UnloadGrid` (`MapGridManager.cpp:66–81`): when `CONFIG_GRID_UNLOAD_IDLE_TIMEOUT != 0`, decrements `_loadedGridsCount` and `_createdGridsCount` and resets `_mapGrid[x][y] = nullptr` under `_gridLock`. When 0, executes upstream's exact `_mapGrid[x][y] = nullptr`.
- `GridObjectLoader::LoadCreatures` and `LoadGameObjects` (`GridObjectLoader.cpp:50–57, 89–96`): when `CONFIG_GRID_UNLOAD_IDLE_TIMEOUT != 0`, skips a spawn id already present in the map's spawn-id store. When 0, executes zero extra map lookups.

### `ASSERT(i_objectsToRemove.empty())` analysis (base `94c6c2265`)

- `Map::UnloadGrid` (`Map.cpp:1048–1055`) calls `_mapGridManager.UnloadGrid(grid.GetX(), grid.GetY())` (`:1050`) and then asserts `ASSERT(i_objectsToRemove.empty())` (`:1052`).
- During `Map::Update` (`Map.cpp:436–537`), despawning/expiring objects call `Map::AddObjectToRemoveList` (`Map.cpp:1824–1832`), which populates `i_objectsToRemove`. That list is not flushed until `Map::DelayedUpdate` (`Map.cpp:1808–1822`) calls `RemoveAllObjectsInRemoveList()` (`:1821`).
- Therefore, calling `UnloadIdleGrids` inside `Map::Update` could fire `ASSERT(i_objectsToRemove.empty())`. Moving `UnloadIdleGrids(t_diff)` into `Map::DelayedUpdate` immediately after `RemoveAllObjectsInRemoveList()` (`Map.cpp:1821`) — plus flushing `RemoveAllObjectsInRemoveList()` before each `UnloadGrid(*grid)` in Pass 5 — guarantees `i_objectsToRemove` is empty before every unload.

## Interaction with transports (MotionTransport)

Transports are anchors (`_transports`), so grids around a moving transport are kept. Transport route loading
(`MotionTransport::UpdatePosition` -> `LoadGrid`) is unchanged. A grid a transport is in is never a candidate.
A transport being loaded into a grid that is currently being unloaded cannot happen, because both run on the
same thread and the scan runs once per tick between the transport and grid updates. This file makes no
transport changes, and a separate PR can still change the route logic.

## Thread-safety and pointer-holder analysis

Scan and unload run only on the owning map's update thread, after the player, object and transport updates for
that tick. Maps 0 and 1 are not instanced, so no child map creates their grids from another thread. The
`_gridLock` added around the counter update is defensive.

| Holder | Risk | Handling |
|---|---|---|
| Player / bot `WorldSession`, `Player*` | Players are in the grid, so it is kept. | Anchor. |
| Creature `Unit` attackers/victims across grids | Deleting a creature that is in combat would dangle `Unit` refs. | In-combat creatures block their grid. Victim refs to deleted creatures are cleared by `CleanupsBeforeDelete`, as in `UnloadAll`. |
| mod-playerbots AI caches of `Creature*`/`GameObject*` | A cached raw pointer to a deleted object is a use-after-free. | **Not verified.** Needs a grep of mod-playerbots for raw pointer caches. Currently mitigated only because such caches are usually for nearby targets in kept grids. |
| `Map::_creatureRespawnScheduler` / `_respawnQueue` | Respawn of an unloaded spawn could double-create. | `ProcessCreatureRespawn` already requeues when `!IsGridLoaded`, and skips spawns that are alive in `_creatureBySpawnIdStore`. |
| Corpses (`_corpsesByGrid`) | `GridObjectUnloader` does not delete corpses; their grid reference would dangle. | Grids with corpses are blocked. |
| Transports (`_transports`) | Unloader deletes grid-resident GOs, leaving dangling `_transports` entries. | Transport grids are anchors. |
| Static transports | Not stored in the grid. Reload would duplicate them. | Grids with static-transport spawns are blocked. |
| Pools / spawn groups | Keyed by spawn id, not pointer. | Unchanged. |
| Dynamic objects / far-visible objects | Short-lived or not visited by the unloader. | Dynamic objects block. Far-visible storage is not visited and is not checked: **open item**. |
| LFG, weather, MapMgr | Keyed by GUID or map-wide. | Unchanged. |
| OutdoorPvP capture-point GOs (map 0/1) | May hold `GameObject*`. | **Not verified.** Those GOs are spawned by the script, so they may not be in the grid store. Needs review before rollout. |
| Battlefield objects (map 571) | Not in scope, map 571 is not enabled. | Out of scope. |
| Scripts holding `Creature*` | Scripts that cache raw pointers would dangle. | **Not audited.** Mitigated by in-combat and anchor rules. |

## Risks

1. Scripts or playerbot code that cache raw object pointers across ticks may dangle. The audit above is incomplete.
3. Object state on reload is reconstructed from DB. Anything not in the DB (scripted state, loot on live
   creatures, runtime-spawned GOs that are not DB spawns) is lost. The blockers reduce this but do not remove it.
4. Dead creatures get `SaveRespawnTime()`. Dead GOs are not handled, so a GO that was on cooldown can come back
   early after a reload.
5. Thrash: a player walking along a grid edge keeps its neighbours loaded, so the margin is what keeps it stable.
   Re-entry cost is grid terrain plus DB object reload.
6. Memory saving depends on how many idle grids exist. Only measurement can say whether 1000-bot capacity
   improves.

## Test and rollout plan

1. Build with the usual flow in a build machine that is not the live host. Confirm `GridUnload.IdleTimeout = 0`
   gives unchanged behaviour (the scan returns immediately).
2. Staging, `GridUnload.IdleTimeout = 600000` and `GridUnload.MapMask = 3`. Watch the `[MemCoverage]` line
   every 5 min for `m0_grids` and `m1_grids`. Those values must drop after bots leave an area, and must not
   fall below the loaded set around any online character.
3. Run with debug logs for `Map {} unloading idle grid` and check that no grid unloads under a character.
4. Stress: walk 1000 bots through a loop of hotspots and confirm no crashes or missing NPCs over several hours.
5. Only then consider a lower timeout. Keep the mask at 0 on the live host until a human signs off, because the
   owner is playing.

Measurement: `[MemCoverage] m0_grids=... m1_grids=...` (logged by the companion script every 5 min). With this
patch the counters now decrement on unload.

## Verification & 30 s scan tick-cost measurement (2026-12-07)

- **Build:** Applied cleanly on base `94c6c2265` alongside patch `0009` (`git apply --check`), built `acore/ac-wotlk-worldserver:port-idle-grid-0008-20261207` (`cfb61dcc0959`) with `docker compose build ac-worldserver` while `ac-worldserver` was stopped — **exit code 0**.
- **Apply test:** `AC_CORE_DIR=/home/wonky/AzerothCore/azerothcore-wotlk python3 -m unittest -v tests/test_idle_grid_unload.py` — all tests pass (including `test_patch_applies_to_base_when_core_repo_present`).
- **30 s scan tick-cost method:** Temporary run on the Acer host with `GridUnload.IdleTimeout = 60000`, `GridUnload.MapMask = 3` (Maps 0 and 1), `Logger.maps = 4,Console Server`, timing the entire `Map::UnloadIdleGrids` scan + unload pass with `std::chrono::steady_clock` (microseconds). Config was immediately reverted to `GridUnload.IdleTimeout = 0` afterward.
- **Raw samples (`Server.log`, `0` bytes `Errors.log`, `3.119 GiB` RSS, `25.62%` CPU):**
  - `Map 1 idle grid scan: loaded=46 candidates=0 unloaded=0 elapsed_us=772` (`0.77 ms`)
  - `Map 0 idle grid scan: loaded=98 candidates=0 unloaded=0 elapsed_us=1815` (`1.82 ms`)
  - `Map 1 idle grid scan: loaded=57 candidates=0 unloaded=0 elapsed_us=1065` (`1.07 ms`)
  - `Map 0 idle grid scan: loaded=120 candidates=0 unloaded=0 elapsed_us=2542` (`2.54 ms`)
  - `Map 1 idle grid scan: loaded=70 candidates=3 unloaded=3 elapsed_us=3783` (`3.78 ms`, **3 live grids unloaded**)
  - `Map 0 idle grid scan: loaded=142 candidates=0 unloaded=0 elapsed_us=5419` (`5.42 ms`)
