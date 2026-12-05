# Staging realm: smallest reproducible design

BLUF: one compose project, one lab database, five synthetic characters, one command to reset. Not runnable in this cloud (see `CLOUD_LAB_FEASIBILITY.md`); runnable on the Mac once client data exists.

## Isolation rules (enforced by `ops/lab/lab_guard.py`)

- Database name starts `lab_`. Host is loopback or `hc-lab-*`. Port is in 33300-33399.
- Refused: `acore_*`, `ac-*`, `acer*`, any non-loopback IP (this includes the Acer LAN `192.168.*`), ports 3306 and 8787.
- Lab realm has its own `realmlist` row pointing at loopback only. No client of the production realm can reach it.
- No production credentials. The lab DB password is generated per run and passed by environment, never on a command line.

## Layout

| Part | Choice |
|---|---|
| Database | `mysql:8.4` container `hc-lab-db`, port 33306 -> 3306, named volume `hc-lab-db` (persistent), `reset.sh` drops and recreates `lab_*` only |
| World/auth | Built from the stand-in tree or the recovered Acer source (after `acer-recover.sh` returns a complete capture) |
| Data | `dbc`, `maps`, `vmaps`, `mmaps` mounted read-only from a host folder the owner extracts from their own client |
| Characters | 5: tank, healer, mage, rogue, hunter; level 20; explicit spec and gear labels in `fixture.json` (loaded as rows only for `characters`; gear and talents need version-specific rows) |
| Reset | `ops/lab/reset.sh HOST PORT lab_x FIXTURE_DIR` |
| Evidence | `ops/lab/extract.sh` (SELECT only, read-only transaction) |

## Run order (Mac)

```bash
python3 ops/lab/make_fixture.py ./lab-fixture
```

```bash
LAB_DB_PASSWORD=<generated> bash ops/lab/reset.sh 127.0.0.1 33306 lab_deadmines ./lab-fixture
```

## Known gaps

- `characters.sql` covers a minimal column subset and was not run against a real AzerothCore schema here.
- Gear, talents, and dungeon-reset state are manifest labels only.
- Server console interaction is untested (no worldserver could start).
