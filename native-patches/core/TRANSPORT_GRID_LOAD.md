# Opt-in transport grid loading (core patch 0009)

Status: VERIFIED (opt-in, default off). Patch 0009 has been compiled, linked, and soak-tested on a live server (see Verification below).

Base: AzerothCore `94c6c2265`. The patch touches only `Transport.h`, `Transport.cpp`, `WorldConfig.h`,
`WorldConfig.cpp` and `src/server/apps/worldserver/worldserver.conf.dist`.

## Problem

`MotionTransport::UpdatePosition` calls `Map::LoadGrid` for each grid a boat or zeppelin enters, every tick
(`positionUpdateDelay` is 1 ms). Stock AzerothCore does not unload grids at runtime (unless patch 0008 /
`IDLE_GRID_UNLOAD.md` is also enabled), so a route stays loaded once travelled. On Northrend (map 571)
unpatched cold-start measurements show ~184 continent grids loaded with nobody there (roughly 1.3–1.5 MiB
per grid in whole-process RSS).

## Code path (base `94c6c2265`, line numbers from the unpatched files)

- `MotionTransport::Update` (`Transport.cpp:216`) advances the path every tick. When the hull moves it calls
  `UpdatePosition` (`:307`). A same-map `TeleportTransport` (`:~600`) also calls it.
- `UpdatePosition` (`:333`): `LoadGrid` if the grid is not loaded, then `Relocate`, `UpdateModelPosition`,
  `UpdatePassengerPositions(_passengers)`, and `LoadStaticPassengers()` once or
  `UpdatePassengerPositions(_staticPassengers)`.
- `AddToMap<Transport>` (`Map.cpp:360`): `EnsureGridLoaded` at the spawn point, then `_transports.insert`.
  There is no `AddToGrid`, so **the hull is not stored in any grid cell**. Moving it between grids is not a
  grid-store operation.
- Hull updates are not grid-driven. `MotionTransport::Update` runs from the map's non-player update list
  (`Map::UpdateNonPlayerObjects`), not from a grid walk. `DelayedUpdate` (`Map.cpp:1808`) runs after the
  per-map updates, from `MapMgr.cpp:276-288`, after `m_updater.wait()`.
- Clients: `MotionTransport::BuildUpdate` (`:204`) sends the hull's update fields to **every** player on the
  map. `SendInitTransports` (`Map.cpp:1692`) does the same on login. A far client therefore receives boat
  position regardless of which grids are loaded.
- **Crew and riders are grid-indexed, and that is the problem.** `UpdatePassengerPositions` (`:726`) calls
  `CreatureRelocation`, `GameObjectRelocation` or `PlayerRelocation`. Each one calls `EnsureGridLoaded(new_cell)`
  when the cell changes grid (`Map.cpp:804-890`). So skipping only the hull's `LoadGrid` does not stop route
  loading for boats that carry NPCs.
- `LoadStaticPassengers` (`:498`) creates crew once per transport (`PassengersLoaded` flag), from the cell
  lists of `moTransport.mapID`, through `CreateNPCPassenger`/`CreateGOPassenger`. Each `AddToMap` loads a grid.
- `DelayedTeleportTransport` (`:642`) handles cross-map moves. It calls `newMap->LoadGrid` (`Map.cpp:717`)
  and then `AddToMap`. This is one arrival grid per destination, so it is **not gated**.
- `StaticTransport::UpdatePosition` (`:1068`) has the same `LoadGrid` pattern. Static transports are out of
  scope here.
- `IsContinentTransport.Enabled` (`WorldConfig.cpp:631`, default 1) controls whether `TransportMgr` spawns
  continent motion transports at all (`TransportMgr.cpp:432`). It is a master switch. It is not a
  grid-loading control, and this patch does not change it.

## Design (opt-in, default off)

Config: `Transport.LoadGridsOnlyWhenObserved` (bool, default 0), in `WorldConfig` and the tracked
`worldserver.conf.dist` (`src/server/apps/worldserver/`). Default 0 returns the original code path without
computing anything.

When the setting is on, each `MotionTransport` has `_observed` (initially true):

1. `Update()` refreshes `_observed` once a second (`TimeTrackerSmall _observeCheckTimer`, not per tick).
   `ComputeObserved()` returns true if a player is in `_passengers`, or if any player on the map (`IsInWorld`)
   is within `GetVisibilityRange() + SIZE_OF_GRIDS` of the hull (2D). Both `_observed` and `_needsDockedResync`
   are `std::atomic<bool>` (relaxed/acquire-release safe across session/map boundaries).
2. `AddPassenger` sets `_observed = true` immediately when a player boards, so the first tick does not wait.
3. **Docked resync (`_needsDockedResync`):** If `_observed` transitions `false -> true` while a transport is
   stopped at a dock (so `UpdatePosition` is not called by hull movement), `_needsDockedResync` triggers a
   single `UpdatePosition` pass on the next tick so the dock grid and crew are loaded immediately.
4. **Cross-map recompute (`DelayedTeleportTransport`):** When a transport teleports to a new continent map,
   `_observed` is recomputed immediately on the destination map rather than waiting up to 1 second.
5. `UpdatePosition` while unobserved only calls `Relocate` and `UpdateModelPosition`. It skips `LoadGrid`,
   passenger and crew relocation, and `LoadStaticPassengers`.

The hull keeps moving and keeps broadcasting position to all clients. Only grid and cell work stops.

### What happens when a player approaches

- The next observe check (at most ~1 s later) sets `_observed`. `UpdatePosition` then runs the normal
  path. Its first step is `LoadGrid` at the hull's current position, so the hull is in a loaded grid before
  any passenger is touched.
- Crew are created at that point, if this is the first observation (`LoadStaticPassengers`). Otherwise they
  resume: `UpdatePassengerPositions` moves them from their stale cell to the current one, and
  `CreatureRelocation` loads the new grid. That is a single jump between cells, which the normal relocation
  path already supports.
- The player's own visibility is unchanged. Players load their own grids as before.

## Correctness and thread safety

- **Map thread only.** `Update`, `UpdatePosition`, `ComputeObserved`, and `AddPassenger` (which runs from
  player session updates inside `Map::Update`, `Map.cpp:450`) all run on the owning map's update thread.
  `_observed` is written only there. `AddPassenger` holds `Lock` as before.
- **DelayedUpdate is serial.** `DelayedTeleportTransport` runs after the parallel updates have finished, so
  the cross-map path does not overlap the gated path.
- **Cost.** A check every second per transport, iterating the map's players: about 20 transports x 1000
  players gives about 20k distance checks per second. No per-tick scan.
- **Config read.** `sWorld->getBoolConfig` reads the cached WorldConfig array. It does not call
  `ConfigMgr::GetOption` per tick. The AGENTS guideline is about `GetOption`, so this matches the existing
  `CONFIG_ENABLE_CONTINENT_TRANSPORT` style.
- **Crew stay on the transport's map.** Crew rows are keyed under `moTransport.mapID`
  (`LoadStaticPassengers`). `ObjectMgr` records transport-only map ids in `_transportMaps`
  (`ObjectMgr.cpp:7910`). That set is used for the spawn-mask check (`:2407`, `:3029`). This patch does not
  depend on it. **Not verified:** whether any continent transport has `mapID == 571`. If one does, its crew
  rows would also be loaded by ordinary grid loading.

## Interaction with IDLE_GRID_UNLOAD (PR #254, patch 0008)

The two designs fit together but there is one real hazard in #254 that this patch creates.

- #254 anchors the grid a `_transports` entry is in, and it blocks grids holding a static-transport spawn. It
  does **not** look at motion-transport riders.
- While a hull is unobserved, its crew stay in their last cell and are not relocated. Their
  `SetHomePosition` is also stale. #254's home-grid-mismatch blocker compares home grid and current grid,
  and both are stale and equal, so it will **not** block. #254 could then unload that grid. The
  `GridObjectUnloader` path would delete the crew, and `PassengersLoaded` stays true, so they are never
  recreated.
- **Required before enabling both:** #254 must block any grid holding an object with
  `GetTransport() != nullptr`. This is a follow-up in #254, not a change in this PR. Nothing here edits #254.
- Patch 0009 applies cleanly on top of 0008 and 0008 applies on top of 0009 (checked at `94c6c2265` in a
  scratch detached worktree, both orders, `git apply --check`, no conflicts). Both patches touch
  `WorldConfig.h` and `WorldConfig.cpp`, so the hunks are adjacent but do not overlap. 0008 also touches
  `GridObjectLoader.cpp`, `MapGridManager.cpp`, `Map.cpp` and `Map.h`, which 0009 does not touch.

## Risks

1. **Stale crew.** While unobserved, crew positions and their home positions are stale. Anything keyed on
   crew position (scripts, playerbot targeting from a distance) may see old coordinates until resync.
2. **Crew creation is delayed.** Crew are created on first observation, not at boot. The first player to
   approach a boat that has never been observed sees it without crew for up to ~1 s.
3. **Interaction with #254** (above). Do not enable both without the #254 blocker.
4. **No immediate memory drop.** Grids already loaded are not unloaded by this option itself (unless patch 0008
   is also enabled). The effect shows after a restart, not in place.
5. **Cross-map arrivals** still load one grid each (not gated).

## Rollout

1. Build (on a machine that is not the live host). Confirm the default config (0) gives unchanged behaviour.
2. Staging: set `Transport.LoadGridsOnlyWhenObserved = 1`. Restart. Watch the `[MemCoverage]` line
   (`m571_grids`, `m530_grids`, every 5 min, from #252). Expect the counts to stay near the spawn grids
   plus grids around players.
3. Check that boats still sail on schedule with and without players aboard, and that crew appear when a
   player approaches an unobserved boat.
4. Check passenger teleports and zeppelin departures with a player aboard (observed path).
5. Do not enable on the live host without a human sign-off. The owner is playing; restarts are the owner's
   decision.

## Unverified

- Whether any continent transport's crew sit on a map id that is also a continent map.
- Client-side behaviour for a hull whose crew arrive late when a human boards a previously unobserved boat.
- Whether playerbots or any script keeps raw pointers to crew across ticks.

## Verification (2026-12-06, #256 / #258)

- **Compile & link:** Built cleanly in `acore/ac-wotlk-worldserver:port-transport255-20261205` (`0a49b8428701...`) and `port-soak259v2-20261206` (`e987bc6c3d65...`) with `exit 0`. Field declaration order in `Transport.h` was subsequently aligned to eliminate the `-Wreorder-ctor` warning.
- **Controlled cold-start A/B (1 run per arm, +10m, `0` bytes `Errors.log`, `p99 = 10 ms` both arms; raw logs kept on host, not committed):**
  - Arm A (`OFF = 0`, 71 online): `635` continent grids (`m0=188, m1=223, m530=40, m571=184`), `3731.8 MiB` RSS (`157.6 MiB` swap).
  - Arm B (`ON = 1`, 73 online): `559` continent grids (`m0=143, m1=232, m530=32, m571=152`), `3621.8 MiB` RSS (`0.0 MiB` swap) -> **`-76` grids (-12.0%)**, **`-110.0 MiB` whole-process RSS delta** (note: single-run whole-process delta with 71 vs 73 online and differing swap, so the RSS figure is directional rather than attributed solely to transports; `m0` fell 45 grids, `m571` fell 32 grids, `m530` fell 8 grids, `m1` rose 9 grids due to bot distribution).
- **6-hour uninterrupted soak (`port-soak259v2-20261206`, 180 samples, `01:09–07:08 CST`, `71` online, `0` bytes `Errors.log`):**
  - Steady growth (+1h → +6h): `+24.9 MiB/hr` (`+16.4 grids/hr`), slowing to `+16.0 MiB/hr` in the final hour; Northrend (`m571`) held a flat plateau at `154–155` grids across 5.5 hours; disk swap decreased `1515 → 1400 MiB`; max tick `p99 = 18 ms`.
