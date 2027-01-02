"""Dungeon route table for the Crucible dump tools: one place for "which bosses must a run kill" per map.

Mirror of ``LookupDungeonRoute`` in ``mod-playerbots-companions/src/Bot/CompanionCoopLifecycleLogic.h``. A test
(``tests/test_crucible_routes.py``) parses that header and fails when this table and the C++ table disagree on the final boss
or on the set of boss entries (required + optional), so neither can change alone.

``required`` = every one of these needs a ``boss_killed`` row (check-run criterion 5). ``optional`` = a route stop with a boss
entry that a run may skip: it is NOT required. Deadmines 645 Cookie is optional: the Python list of required bosses (and
``experiments/deadmines/stages.json``) never had it ("Cookie ... not on that route"), the native run completes on the final boss
kill alone (CompanionCoopLifecycleLogic.h ``RecordBossKill``: ``finalBoss != 0 && creatureEntry == finalBoss``), and the Cookie row
was added to the C++ route later (#259) as a waypoint.

How a dump tells its map: see ``resolve_map``.
"""
from __future__ import annotations

from typing import Any, Iterable, Sequence

# map id -> {name, final, required: {entry: name}, optional: {entry: name}}
ROUTES: dict[int, dict[str, Any]] = {
    33: {"name": "sfk", "final": 4275,
         "required": {3914: "Rethilgore", 3886: "Razorclaw the Butcher", 3887: "Baron Silverlaine",
                      4278: "Commander Springvale", 4279: "Odo the Blindwatcher", 4274: "Fenrus the Devourer",
                      3927: "Wolf Master Nandos", 4275: "Archmage Arugal"},
         "optional": {}},
    34: {"name": "stockade", "final": 1716,
         "required": {1696: "Targorr the Dread", 1663: "Dextren Ward", 1666: "Kam Deepfury", 1716: "Bazil Thredd"},
         "optional": {}},
    36: {"name": "deadmines", "final": 639,
         "required": {644: "Rhahk'Zor", 643: "Sneed", 1763: "Gilnid", 646: "Mr. Smite", 647: "Captain Greenskin", 639: "Edwin VanCleef"},
         "optional": {645: "Cookie"}},
    47: {"name": "razorfen_kraul", "final": 4421,
         "required": {6168: "Roogug", 4424: "Aggem Thorncurse", 4428: "Death Speaker Jargba",
                      4420: "Overlord Ramtusk", 4421: "Charlga Razorflank"},
         "optional": {}},
    90: {"name": "gnomeregan", "final": 7800,
         "required": {7079: "Viscous Fallout", 6235: "Electrocutioner 6000",
                      6229: "Crowd Pummeler 9-60", 7800: "Mekgineer Thermaplugg"},
         "optional": {}},
    129: {"name": "razorfen_downs", "final": 7358,
          "required": {7357: "Mordresh Fire Eye", 8567: "Glutton", 7358: "Amnennar the Coldbringer"},
          "optional": {}},
    189: {"name": "sm_graveyard", "final": 4543,
          "required": {3983: "Interrogator Vishas", 4543: "Bloodmage Thalnos"},
          "optional": {}},
}
# Multi-wing map routes keyed by (map_id, slug) mirroring LookupDungeonRoute for multi-wing maps (e.g. map 189).
WING_ROUTES: dict[tuple[int, str], dict[str, Any]] = {
    (189, "scarlet_monastery_graveyard_n"): {
        "name": "sm_graveyard", "lfg_id": 18, "final": 4543,
        "required": {3983: "Interrogator Vishas", 4543: "Bloodmage Thalnos"}, "optional": {},
    },
    (189, "scarlet_monastery_library_n"): {
        "name": "sm_library", "lfg_id": 165, "final": 6487,
        "required": {3974: "Houndmaster Loksey", 6487: "Arcanist Doan"}, "optional": {},
    },
    (189, "scarlet_monastery_armory_n"): {
        "name": "sm_armory", "lfg_id": 163, "final": 3975,
        "required": {3975: "Herod"}, "optional": {},
    },
    (189, "scarlet_monastery_cathedral_n"): {
        "name": "sm_cathedral", "lfg_id": 164, "final": 3977,
        "required": {3976: "Scarlet Commander Mograine", 3977: "High Inquisitor Whitemane"}, "optional": {},
    },
}
MULTI_WING_MAPS: frozenset[int] = frozenset(m for m, _slug in WING_ROUTES)
ROUTE_BY_NAME: dict[str, tuple[int, dict[str, Any]]] = {
    **{r["name"]: (m, r) for m, r in ROUTES.items() if m not in MULTI_WING_MAPS},
    **{r["name"]: (m, r) for (m, _slug), r in WING_ROUTES.items()},
}
ROUTE_NAMES = {name: m for name, (m, _) in ROUTE_BY_NAME.items()}
# Any row whose ``map_id`` (the native emitter's ``GetMapId()`` of the player, CompanionTelemetry.cpp:118; boss_killed :395-396) is a
# dungeon map of this table is evidence of that dungeon. 0 and other maps (a bot logging in on a world map) are ignored.
ENTRY_EVENTS = ("boss_killed", "boss_engaged", "tank_pull")  # val_a is a creature entry


class MapError(ValueError):
    """The dungeon of a dump cannot be told, or the evidence disagrees."""


def _known() -> str:
    return ", ".join("%d (%s)" % (m, r["name"]) for m, r in sorted(ROUTES.items()))


def route(map_id: int) -> dict[str, Any]:
    try:
        return ROUTES[map_id]
    except KeyError:
        raise MapError(f"unknown map {map_id}: known maps are {_known()}") from None


def final_boss(map_id: int) -> int:
    return route(map_id)["final"]


def required_bosses(map_id: int) -> dict[int, str]:
    return dict(route(map_id)["required"])


def _spec_entries(spec: dict[str, Any]) -> frozenset[int]:
    return frozenset(spec["required"]) | frozenset(spec["optional"])


def all_entries(map_id: int) -> frozenset[int]:
    return _spec_entries(route(map_id))


def route_by_name(name: str) -> tuple[int, dict[str, Any]]:
    try:
        return ROUTE_BY_NAME[name]
    except KeyError:
        known = ", ".join(sorted(ROUTE_BY_NAME))
        raise MapError(f"unknown route {name!r}: known routes are {known}") from None


def entry_wing(entry: int) -> tuple[int, dict[str, Any]] | None:
    for (m, _slug), spec in WING_ROUTES.items():
        if entry in _spec_entries(spec):
            return m, spec
    return None


def entry_map(entry: int) -> int | None:
    w = entry_wing(entry)
    if w is not None:
        return w[0]
    return next((m for m in ROUTES if entry in all_entries(m)), None)


def evidence(rows: Iterable[dict[str, Any]]) -> dict[int, list[str]]:
    """Known maps seen in the rows -> short reasons. Pure. Unknown map ids and entries are ignored."""
    seen: dict[int, list[str]] = {}
    for r in rows:
        et = r["event_type"]
        if r.get("map_id") in ROUTES:
            seen.setdefault(r["map_id"], []).append(f"{et} row map_id={r['map_id']}")
        if et in ENTRY_EVENTS:
            m = entry_map(r["val_a"])
            if m is not None:
                seen.setdefault(m, []).append(f"{et} boss entry {r['val_a']}")
    return seen


def resolve_map(rows: Sequence[dict[str, Any]], explicit: int | None = None) -> tuple[int | None, str]:
    """(map id, how it was found). Order: the rows' own ``map_id`` column and the boss entries of boss rows; an
    explicit ``--map`` fills in when the rows show nothing. Raises ``MapError`` when the rows name two maps or an explicit
    map disagrees with them. Returns ``(None, "")`` when nothing tells the dungeon (the caller decides: check-run exits 2)."""
    if explicit is not None:
        route(explicit)  # unknown map id -> MapError
    seen = evidence(rows)
    if len(seen) > 1:
        raise MapError("the dump shows bosses or rows of more than one dungeon (" + "; ".join(
            f"map {m} {route(m)['name']}: {v[0]}" for m, v in sorted(seen.items())) + "): cannot tell the dungeon; use one run per dump")
    if seen:
        m = next(iter(seen))
        if explicit is not None and explicit != m:
            raise MapError(f"--map {explicit} ({route(explicit)['name']}) disagrees with the dump, which shows map {m} ({route(m)['name']}: {seen[m][0]})")
        return m, f"dump ({seen[m][0]})"
    if explicit is not None:
        return explicit, "--map"
    return None, ""


def resolve_route(
    rows: Sequence[dict[str, Any]],
    explicit_map: int | None = None,
    explicit_route: str | None = None,
) -> tuple[int | None, dict[str, Any] | None, str]:
    """Resolve ``(map_id, route_spec, how)`` for a dump, including multi-wing maps (``WING_ROUTES``).

    For single-wing maps this matches ``resolve_map``. For multi-wing maps (e.g. map 189 Scarlet Monastery),
    boss entries identify the wing; ``explicit_route`` (e.g. ``sm_library``) fills in when no wing boss appears
    in the dump and raises ``MapError`` if it disagrees with the dump's bosses. A multi-wing dump with no
    wing-identifying boss and no ``explicit_route`` raises ``MapError`` instead of defaulting to one wing.
    """
    rspec: dict[str, Any] | None = None
    effective_map = explicit_map
    if explicit_route is not None:
        rmap, rspec = route_by_name(explicit_route)
        if explicit_map is not None and explicit_map != rmap:
            raise MapError(f"--route {explicit_route} (map {rmap}) and --map {explicit_map} disagree")
        effective_map = rmap

    m, how = resolve_map(rows, effective_map)
    if m is None:
        return None, None, ""
    if m not in MULTI_WING_MAPS:
        return m, ROUTES[m], how

    seen_wings: dict[str, tuple[dict[str, Any], list[str]]] = {}
    for r in rows:
        if r["event_type"] in ENTRY_EVENTS:
            w = entry_wing(r["val_a"])
            if w is not None and w[0] == m:
                wspec = w[1]
                seen_wings.setdefault(wspec["name"], (wspec, []))[1].append(f"{r['event_type']} boss entry {r['val_a']}")

    if len(seen_wings) > 1:
        detail = "; ".join(f"{wn}: {rsn[0]}" for wn, (_, rsn) in sorted(seen_wings.items()))
        raise MapError(f"the dump shows bosses of more than one wing on map {m} ({detail}): cannot tell the wing; use one run per dump")
    if len(seen_wings) == 1:
        wn, (wspec, rsn) = next(iter(seen_wings.items()))
        if explicit_route is not None and explicit_route != wn:
            raise MapError(f"--route {explicit_route} disagrees with the dump, which shows wing {wn} ({rsn[0]})")
        return m, wspec, f"dump ({rsn[0]})"
    if rspec is not None:
        return m, rspec, f"--route {explicit_route}"
    wing_names = "|".join(sorted(w["name"] for (wm, _), w in WING_ROUTES.items() if wm == m))
    raise MapError(f"map {m} has multiple wings and the dump shows no wing-identifying boss; give --route {wing_names}")


def need_map(rows: Sequence[dict[str, Any]], explicit: int | None = None) -> tuple[int, str]:
    m, how = resolve_map(rows, explicit)
    if m is None:
        raise MapError("cannot tell the dungeon; give --map " + "|".join(str(k) for k in sorted(ROUTES)))
    return m, how
