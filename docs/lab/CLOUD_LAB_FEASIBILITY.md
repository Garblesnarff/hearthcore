# Cloud lab feasibility: can this cloud host a disposable functional realm?

BLUF: **NO for a functional realm today. YES for the database-only half.** The blocker is game data, not compute. No paid provisioning was used.

## Probed facts (this session's container, 2026-12-03)

| Item | Result |
|---|---|
| CPU / RAM / disk | 4 cores, 15 GiB RAM, 43 GiB free on `/` (ephemeral; lost when the container is reclaimed) |
| Docker | 29.9.3 CLI present. The daemon is not running by default: start it with `dockerd &`. Works after that. |
| MySQL | `mysql:8.4` image is already cached locally and runs. Docker Hub pulls of other images hit HTTP 429 (rate limit). |
| Network | Loopback works. Namespaces (`unshare`) work. Outbound only through the agent proxy (host allow-list). |
| Native build | Stand-in tree at `/home/user/native`; one ninja build at a time (shared). The stand-in is not the installed server (`is_installed_server=false`). |
| Game data | **None.** `acore/data` holds only `sql`. No `dbc`, `maps`, `vmaps`, `mmaps`. |
| Server start without data | `LoadDBCStores` calls `exit(1)` when a `.dbc` file is missing (`DBCStores.cpp`, 115 `LOAD_DBC` calls). Maps, vmaps and mmaps load lazily, but the DBC step is first. A worldserver cannot reach the console. |
| Source of data | AzerothCore's installer downloads `wowgaming/client-data` (community extract of the 3.3.5a client). Not fetched here: whether the owner may use it is the owner's call. |

## What is possible now (evidence level: logic and DB only)

- One isolated MySQL 8.4 container on a lab port, with the 5 synthetic characters (`ops/lab/make_fixture.py`, `reset.sh`).
- Read-only evidence extraction (`ops/lab/extract.sh`) and a guard that refuses production-shaped targets (`ops/lab/lab_guard.py`).
- Schema and SQL migration checks against a real MySQL (already done by CI for the repository).

## What is not possible now

- Starting `worldserver`. Needs DBC data, plus the client-extracted maps for any instance run (Deadmines needs map data and vmaps).
- Any claim about Deadmines, combat or bot behavior. Synthetic fixtures are never gameplay evidence.
- Persistence: this container is ephemeral. Anything worth keeping must be pushed.

## Alternatives (no paid provisioning here)

1. **Mac mini** (owner's): has the T7 drive. Copy the 3.3.5a client data once, extract, run `docker compose` with the lab compose from `STAGING_DESIGN.md`. Best option.
2. **Hetzner VPS**: possible, but it is production. Use a separate user, ports 33300-33399 and a `lab_` database only. Not recommended while production runs there.
3. **Acer**: this is the live realm host. Do not use it for the lab.
4. **Disposable remote compute** (any rented VM): same steps as the Mac; needs the client data uploaded. Not provisioned.

## Open questions only the owner can answer

- May the community `wowgaming/client-data` bundle be used, or must the owner extract from their own client? (Recommend: own client, on the Mac.)
