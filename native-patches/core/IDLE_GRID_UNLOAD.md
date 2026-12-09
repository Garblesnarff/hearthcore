# Opt-in idle grid unload (core patch 0008)

Status: COMPILED & PARTIALLY AUDITED (opt-in, default off). Patch 0008 compiled cleanly (exit code 0), applied cleanly to base `94c6c2265` alongside patch 0009, passed a short live scan/unload test (`0` bytes `Errors.log`, 3 idle grids unloaded on Map 1), and passed a static raw-pointer cache audit for `mod-playerbots`, `mod-playerbots-companions`, and Maps 0/1 `OutdoorPvP`. Core world scripts and far-visible objects remain unaudited; keep `GridUnload.IdleTimeout = 0` in production until a dedicated soak is approved.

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
- **Within `UnloadGrid` itself (`MapGridManager.cpp:56–68`):** `GridObjectCleaner` (`CleanupsBeforeDelete`) runs at `:56–60`, followed immediately by `_map->RemoveAllObjectsInRemoveList()` at `:62`, and only then `GridObjectUnloader` (`:64–68`) deletes the grid's objects. Thus any removals queued by `CleanupsBeforeDelete` during a grid's own unload are flushed at `MapGridManager.cpp:62` **before** `Map::UnloadGrid` reaches `ASSERT(i_objectsToRemove.empty())` at `Map.cpp:1052`.

## Interaction with transports (MotionTransport)

Transports are anchors (`_transports`), so grids around a moving transport are kept. In addition, `GridUnloadScanner` blocks any grid holding a creature or gameobject with `GetTransport() != nullptr`, which prevents patch 0009's unobserved-transport crew deletion hazard when both patches are enabled. Because `UnloadIdleGrids` runs serially in `Map::DelayedUpdate` (after `Map::Update` and `transport->DelayedUpdate` finish, via `MapMgr.cpp:276–288`), a transport cannot be loaded into a grid concurrently while that grid is being unloaded.

## Thread-safety and pointer-holder analysis

Scan and unload run serially in `Map::DelayedUpdate` (`Map.cpp:1808–1822`, invoked from `MapMgr.cpp:276–288` after `m_updater.wait()`), after all parallel `Map::Update` threads and `RemoveAllObjectsInRemoveList()` have completed for that tick. The `_gridLock` around the counter update is defensive.

| Holder | Risk | Handling |
|---|---|---|
| Player / bot `WorldSession`, `Player*` | Players are in the grid, so it is kept. | Anchor. |
| Creature `Unit` attackers/victims across grids | Deleting a creature that is in combat would dangle `Unit` refs. | In-combat creatures block their grid. Victim refs to deleted creatures are cleared by `CleanupsBeforeDelete`, as in `UnloadAll`. |
| `mod-playerbots` AI caches of `Creature*`/`GameObject*`/`Unit*` | A cached raw pointer to a deleted object is a use-after-free. | **Audited (2026-12-08, no Maps 0/1 UAF found):** `CurrentTargetValue` (`CurrentTargetValue.h:15-28`, `.cpp:10-22`) stores `ObjectGuid`. `UnitCalculatedValue` (`Value.h:302`, `Value.cpp:122-149`) recalculates every call unless `checkInterval >= 2`; the only 6 subclasses with `checkInterval >= 2` are `BossTargetValue` (instanced raids), `EnemyPlayerValue` / `PartyMemberMainTankValue` / `BgKillTargetValue` / `BgPeelTargetValue` (`Player*`), and `PartyMemberToDispel` (party `Player*`/`Pet*` in kept grids). `LastMovement::lastFollow` (`LastMovementValue.h:56`) is write-only/unread; `CastVehicleSpellAction::spellTarget` (`GenericSpellActions.h:408`) is unused; boss helper caches (`NaxxBossHelper.h`, `UldBossHelper.h`, etc.) are instanced-only. **`mod-playerbots-companions`** stores zero persistent raw entity pointers (all cross-tick state is `ObjectGuid`-keyed). |
| `Map::_creatureRespawnScheduler` / `_respawnQueue` | Respawn of an unloaded spawn could double-create. | `ProcessCreatureRespawn` already requeues when `!IsGridLoaded`, and skips spawns that are alive in `_creatureBySpawnIdStore`. |
| Corpses (`_corpsesByGrid`) | `GridObjectUnloader` does not delete corpses; their grid reference would dangle. | Grids with corpses are blocked. |
| Transports (`_transports`) & passengers | Unloader deletes grid-resident GOs or unobserved crew. | Transport grids are anchors, and any creature/GO with `GetTransport() != nullptr` blocks its grid. |
| Static transports | Not stored in the grid. Reload would duplicate them. | Grids with static-transport spawns are blocked. |
| Pools / spawn groups | Keyed by spawn id, not pointer. | Unchanged. |
| Dynamic objects / far-visible objects | Short-lived or not visited by the unloader. | Dynamic objects block. Far-visible storage is not visited and is not checked: **open item**. |
| LFG, weather, MapMgr | Keyed by GUID or map-wide. | Unchanged. |
| OutdoorPvP capture-point GOs (Maps 0 & 1) | May hold `GameObject*` / `Creature*`. | **Audited (2026-12-08, no UAF):** Only `OutdoorPvPEP` (Map 0) and `OutdoorPvPSI` (Map 1) exist on Maps 0/1. Base `OPvPCapturePoint::_capturePoint` (`OutdoorPvP.h:126`), `_goScriptStore` (`:276`), and `_creatureScriptStore` (`:277`) are all nulled/erased in `OnGameObjectRemove` / `OnCreatureRemove` (`OutdoorPvP.cpp:695,704,716`), which `GameObject::RemoveFromWorld` (`GameObject.cpp:191-192,211-212`) and `Creature::RemoveFromWorld` (`Creature.cpp:348-349,359-360`) always call on grid unload. Minor non-UAF cosmetic caveat: `OutdoorPvPEP` runtime artKit/faction changes (`OutdoorPvPEP.cpp:91,309`) revert on unload+reload until next tower state change. |
| Battlefield objects (map 571) | Not in scope, map 571 is not enabled. | Out of scope. |
| Scripts holding `Creature*` | Scripts that cache raw pointers would dangle. | **Not exhaustively audited.** Mitigated by in-combat, charmed, transport, and anchor rules. |

## Risks

1. Core world scripts that cache raw object pointers across ticks may dangle (not exhaustively audited; `mod-playerbots`, `mod-playerbots-companions`, and Maps 0/1 `OutdoorPvP` are audited clean).
2. Object state on reload is reconstructed from DB. Anything not in the DB (scripted state, loot on live
   creatures, runtime-spawned GOs that are not DB spawns) is lost. The blockers reduce this but do not remove it.
3. Dead creatures get `SaveRespawnTime()`. Dead GOs are not handled, so a GO that was on cooldown can come back
   early after a reload.
4. Thrash: a player walking along a grid edge keeps its neighbours loaded, so the margin is what keeps it stable.
   Re-entry cost is grid terrain plus DB object reload.
5. Memory saving depends on how many idle grids exist. Only controlled long-run measurement can say whether 1000-bot capacity improves.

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
