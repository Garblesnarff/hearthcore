"""Procedural dungeon simulator for offline, reproducible learning experiments.

SYNTHETIC. This simulator encodes assumptions; it validates the learning
pipeline, the test design and the controls. It is not gameplay evidence and no
number it produces may be quoted as a native result.

What it models (deliberately coarse, deterministic for a seed):
* a dungeon is rooms on a spine from the entrance to a final boss, with side
  branches, a lever-locked door on the spine, and "shortcut" edges that look
  close in straight-line distance but are unreachable (cliffs, ledges, walls);
* a party has a composition-dependent power; a pull wipes with a probability
  that rises with pack threat / party power; a careful pull lowers threat at a
  time cost;
* the lifecycle limits mirror CompanionCoopLifecycleLogic.h (3 wipes, 600 s
  without progress, 3600 s cap here for the whole attempt).

Added for the review findings (the generator only appends to the old random
stream, so every earlier room, pack and door is unchanged for a seed):
* one-way drops (F3): a spine room drops back down to an earlier one; the way
  up does not exist;
* a decoy lever (F4) on a branch that does nothing; parties often use it
  before the door, so order alone suggests a dependency that is not there;
* a stock pather (F5) standing in for mmaps: it knows the real walkable graph
  (including drops) but not door state, and it fails beyond PATH_MAX_HOPS
  rooms, as the native comment on unpathable entrance-to-deep-boss legs
  reports. The experienced arm sees only the exported runtime view.
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, field
from typing import Any, Callable

from . import runtime_view, topo
from .export import export_priors
from .failures import RecoveryBudget, PRIOR_CONTRADICTED, UNREACHABLE
from .ledger import Ledger

SPEED = 7.0  # yd/s
STALL_S = 15.0  # time lost on an unreachable attempt (native: 12 s window + set-aside)
MAX_WIPES = 3
NO_PROGRESS_S = 600.0
TIME_CAP_S = 3600.0
CAREFUL_FACTOR = 0.62
PRIOR_IDLE_STEPS = 8  # prior-guided moves without a new room or kill before the prior is dropped
CAREFUL_COST_S = 20.0
PATH_MAX_HOPS = 2  # stock pathing reaches at most this many rooms ahead (sensitivity checked in experiment F5)
ARRIVAL_YD = 14.0  # CompanionCoopLifecycleLogic WAYPOINT_ARRIVAL_DIST
WIPE_COST_S = 250.0  # rez/rest + walk back, order of magnitude from #256 wipe cycles

ROLE_POWER = {"tank": 1.4, "healer": 1.6, "dps": 1.0}


@dataclass
class Room:
    id: int
    x: float
    y: float
    z: float
    pack: int = 0
    lvl: float = 0.0
    boss: int = 0
    lever: int = 0


@dataclass
class Edge:
    a: int
    b: int
    reachable: bool = True
    door: int = 0  # door entry; passable only after the matching lever
    oneway: bool = False  # passable only from a to b (a drop)


@dataclass
class Dungeon:
    map_id: int
    rooms: list[Room]
    edges: list[Edge]
    final_boss: int
    lever_for: dict[int, int] = field(default_factory=dict)  # door entry -> lever entry

    def neighbours(self, rid: int) -> list[tuple[int, Edge]]:
        out = []
        for e in self.edges:
            if e.a == rid:
                out.append((e.b, e))
            elif e.b == rid:
                out.append((e.a, e))
        return out

    def room_near(self, x: float, y: float, z: float, tol: float = 9.0) -> Room | None:
        best, bd = None, tol
        for r in self.rooms:
            d = math.dist((r.x, r.y, r.z), (x, y, z))
            if d <= bd:
                best, bd = r, d
        return best


def generate(map_id: int, seed: int) -> Dungeon:
    rng = random.Random(f"dungeon:{map_id}:{seed}")
    rooms: list[Room] = []
    edges: list[Edge] = []
    x = y = z = 0.0
    heading = rng.uniform(0, 2 * math.pi)
    spine_len = rng.randint(9, 12)
    for i in range(spine_len):
        if i:
            heading += rng.uniform(-0.9, 0.9)
            step = rng.uniform(40, 65)
            x += step * math.cos(heading)
            y += step * math.sin(heading)
            z += rng.choice([0, 0, 0, -8, 8, -12])
        rooms.append(Room(i, round(x, 1), round(y, 1), round(z, 1),
                          pack=0 if i == 0 else rng.randint(1, 4), lvl=rng.uniform(-1, 2)))
        if i:
            edges.append(Edge(i - 1, i))
    boss_slots = sorted(rng.sample(range(2, spine_len - 1), k=min(3, spine_len - 3))) + [spine_len - 1]
    for n, s in enumerate(boss_slots):
        rooms[s].boss = map_id * 100 + n + 1
        rooms[s].pack = 1
        rooms[s].lvl = 2.0 + rng.uniform(0, 1.5)
    final_boss = rooms[spine_len - 1].boss
    # side branches
    nid = spine_len
    branch_roots = rng.sample(range(1, spine_len - 2), k=min(4, spine_len - 3))
    for root in branch_roots:
        r0 = rooms[root]
        ang = rng.uniform(0, 2 * math.pi)
        d = rng.uniform(35, 55)
        rooms.append(Room(nid, round(r0.x + d * math.cos(ang), 1), round(r0.y + d * math.sin(ang), 1),
                          r0.z + rng.choice([0, 5, -5]), pack=rng.randint(2, 5), lvl=rng.uniform(0, 2.5)))
        edges.append(Edge(root, nid))
        nid += 1
    # lever-locked door on the spine after the first branch room
    lever_branch = spine_len  # first branch room id
    lever_root = branch_roots[0]
    door_at = min(spine_len - 1, lever_root + rng.randint(2, 3))
    door_entry, lever_entry = map_id * 1000 + 1, map_id * 1000 + 2
    rooms[lever_branch].lever = lever_entry
    for e in edges:
        if e.a == door_at - 1 and e.b == door_at:
            e.door = door_entry
    # unreachable shortcuts: spine i -> i+2 across a ledge (looks shorter)
    for _ in range(rng.randint(2, 4)):
        i = rng.randint(0, spine_len - 3)
        if not any({e.a, e.b} == {i, i + 2} for e in edges):
            edges.append(Edge(i, i + 2, reachable=False))
    # one-way drops: from a later spine room down to an earlier one (no way back up)
    for _ in range(rng.randint(1, 2)):
        i = rng.randint(2, spine_len - 2)
        if not any({e.a, e.b} == {i, i - 2} for e in edges):
            edges.append(Edge(i, i - 2, oneway=True))
    # decoy lever on another branch: usable, changes nothing
    rooms[spine_len + 1].lever = map_id * 1000 + 3
    return Dungeon(map_id, rooms, edges, final_boss, {door_entry: lever_entry})


def party_power(comp: list[tuple[str, float]]) -> float:
    p = sum(ROLE_POWER[r] * (1 + 0.12 * lvl) for r, lvl in comp)
    if not any(r == "healer" for r, _ in comp):
        p *= 0.7
    return p


def risk_bucket(threat: float, power: float) -> int:
    return int(min(30, max(0, round(10 * threat / power))))


def pack_threat(room: Room) -> float:
    base = room.pack * (1 + 0.18 * room.lvl)
    return base * (3.2 if room.boss else 1.0)


@dataclass
class Policy:
    """How a party decides. `ledger` None = naive."""
    name: str
    ledger: Ledger | None = None
    use_site: bool = True
    use_general: bool = True
    replay: list[int] | None = None  # memorizer: exact room sequence from one training run
    always_careful: bool = False  # fixed hand-written heuristic control (no learning)
    now: float = 0.0
    path_hops: int = PATH_MAX_HOPS
    corridors: bool = True  # False = first-draft export (landmarks only), for the F5 ablation
    gate: runtime_view.Gate = field(default_factory=runtime_view.Gate)


class Run:
    def __init__(self, d: Dungeon, comp: list[tuple[str, float]], policy: Policy, rng_seed: int,
                 attempt: str):
        self.d, self.comp, self.pol = d, comp, policy
        self.rng = random.Random(f"fight:{rng_seed}")
        self.attempt = attempt
        self.t = 0.0
        self.pos = 0
        self.alive_packs = {r.id: r.pack for r in d.rooms}
        self.levers: set[int] = set()
        self.known_blocked: set[frozenset] = set()
        self.visited = {0}
        self.wipes = 0
        self.last_progress = 0.0
        self.samples: list[list[float]] = [[0.0, d.rooms[0].x, d.rooms[0].y, d.rooms[0].z]]
        self.events: list[dict[str, Any]] = []
        self.unreachable = 0
        self.prior_failures = 0
        self.prior_idle_steps = 0
        self.priors_on = policy.ledger is not None and policy.use_site
        self.view: runtime_view.MapView | None = None
        if self.priors_on:
            parsed = runtime_view.parse(export_priors(policy.ledger, [d.map_id], policy.now))
            self.view = runtime_view.choose(parsed, d.map_id, False, policy.now, policy.gate)
            if self.view is not None and not policy.corridors:
                self.view.waypoints = [w for w in self.view.waypoints if w[0] != "corridor"]
        self.wp_index = 0
        self.budget = RecoveryBudget()
        self.outcome = ""
        self.power = party_power(comp)

    # --- primitives ---------------------------------------------------------------
    def _room(self, rid: int) -> Room:
        return self.d.rooms[rid]

    def _emit_path(self, a: Room, b: Room, frac: float = 1.0) -> None:
        dist = math.dist((a.x, a.y, a.z), (b.x, b.y, b.z)) * frac
        if self.samples[-1][0] < self.t:
            # The 3 s sampler keeps running while the party stands still (fights, waits). Without this
            # sample the first step after a fight spans the whole fight and time validation drops it.
            self.samples.append([self.t, a.x, a.y, a.z])
        steps = max(1, math.ceil(dist / (SPEED * 3)))
        for s in range(1, steps + 1):
            f = s / steps * frac
            self.samples.append([self.t + dist / SPEED * s / steps,
                                 a.x + (b.x - a.x) * f, a.y + (b.y - a.y) * f, a.z + (b.z - a.z) * f])
        self.t += dist / SPEED

    def _edge(self, a: int, b: int) -> Edge | None:
        for n, e in self.d.neighbours(a):
            if n == b:
                return e
        return None

    def try_move(self, target: int) -> bool:
        e = self._edge(self.pos, target)
        a, b = self._room(self.pos), self._room(target)
        if e is None:
            return False
        if not e.reachable or (e.oneway and self.pos != e.a):
            self._emit_path(a, b, 0.3)
            self.t += STALL_S
            self.samples.append([self.t, a.x, a.y, a.z])
            self.events.append({"t": self.t, "type": "unreachable", "from": (a.x, a.y, a.z),
                                "to": (b.x, b.y, b.z)})
            self.known_blocked.add(frozenset((self.pos, target)))
            self.unreachable += 1
            return False
        if e.door and self.d.lever_for[e.door] not in self.levers:
            self.t += 5
            self.events.append({"t": self.t, "type": "door_locked", "entry": e.door, "x": a.x, "y": a.y, "z": a.z})
            self.known_blocked.add(frozenset((self.pos, target)))
            return False
        if e.door:
            self.events.append({"t": self.t, "type": "door", "entry": e.door, "x": a.x, "y": a.y, "z": a.z})
        self._emit_path(a, b)
        self.pos = target
        if target not in self.visited:
            self.visited.add(target)
            self.last_progress = self.t
        if b.lever and b.lever not in self.levers:
            self.levers.add(b.lever)
            self.events.append({"t": self.t, "type": "lever", "entry": b.lever, "x": b.x, "y": b.y, "z": b.z})
            self.known_blocked = {p for p in self.known_blocked if not self._is_door_pair(p)}
        return self.fight(b)

    def _is_door_pair(self, pair: frozenset) -> bool:
        a, b = tuple(pair)
        e = self._edge(a, b)
        return bool(e and e.door)

    def _careful(self, room: Room) -> bool:
        if self.pol.always_careful:
            return True
        if not (self.pol.ledger and self.pol.use_general):
            return False
        b = risk_bucket(pack_threat(room), self.power)
        rate = self.pol.ledger.rate(("pull_unsafe", b), self.pol.now)
        # Deterministic cost rule: careful when the proven (lower-bound) wipe cost of a normal
        # pull exceeds the fixed time cost of a careful pull. Unknown -> stock behaviour.
        return rate is not None and rate[0] * WIPE_COST_S > CAREFUL_COST_S

    def fight(self, room: Room) -> bool:
        if self.alive_packs[room.id] <= 0:
            return True
        threat = pack_threat(room)
        careful = self._careful(room)
        eff = threat * (CAREFUL_FACTOR if careful else 1.0)
        p_wipe = 1 / (1 + math.exp(-6 * (eff / self.power - 1.0)))
        bucket = risk_bucket(threat, self.power)
        self.t += CAREFUL_COST_S if careful else 0.0
        wiped = self.rng.random() < p_wipe
        self.events.append({"t": self.t, "type": "pull", "bucket": bucket, "careful": careful,
                            "wiped": wiped, "pack": room.pack, "boss": bool(room.boss)})
        if wiped:
            self.wipes += 1
            self.events.append({"t": self.t, "type": "wipe", "pack": room.pack, "boss": bool(room.boss),
                                "x": room.x, "y": room.y, "z": room.z})
            self.t += 150
            # walk back from the entrance along visited rooms (cost only)
            self.t += math.dist((room.x, room.y, room.z), (self.d.rooms[0].x, self.d.rooms[0].y,
                                                            self.d.rooms[0].z)) / SPEED
            self.alive_packs[room.id] = max(1, self.alive_packs[room.id])
            return False
        self.t += 20 + 8 * room.pack
        self.alive_packs[room.id] = 0
        self.last_progress = self.t
        if room.boss:
            self.events.append({"t": self.t, "type": "boss_kill", "entry": room.boss,
                                "x": room.x, "y": room.y, "z": room.z})
        return True

    def done(self) -> bool:
        if self.alive_packs[self.d.rooms[-1].id] == 0 and self._room(self.pos).boss == self.d.final_boss:
            self.outcome = "completed"
        elif any(r.boss == self.d.final_boss and self.alive_packs[r.id] == 0 for r in self.d.rooms):
            self.outcome = "completed"
        elif self.wipes > MAX_WIPES:
            self.outcome = "wipe_limit_exceeded"
        elif self.t - self.last_progress > NO_PROGRESS_S:
            self.outcome = "run_stalled"
        elif self.t > TIME_CAP_S:
            self.outcome = "time_cap"
        return bool(self.outcome)

    # --- navigation ---------------------------------------------------------------
    def explore_step(self) -> None:
        """Naive frontier exploration by straight-line nearness (stock has no route at all)."""
        here = self._room(self.pos)
        cands = []
        for n, _e in self.d.neighbours(self.pos):
            if frozenset((self.pos, n)) in self.known_blocked or self._view_blocked(self.pos, n):
                continue
            r = self._room(n)
            unvisited = n not in self.visited
            cleared = self.alive_packs[n] == 0
            cands.append((0 if unvisited else (1 if not cleared else 2),
                          math.dist((here.x, here.y), (r.x, r.y)), n))
        if not cands:
            self.t += 30
            return
        cands.sort()
        if cands[0][0] == 2:
            # everything nearby explored: walk toward the nearest room that still has an unvisited neighbour
            target = self._nearest_frontier()
            if target is None:
                self.t += 30
                return
            step = self._bfs_next(self.pos, target)
            if step is not None:
                self.try_move(step)
            else:
                self.t += 30
            return
        self.try_move(cands[0][2])

    def _nearest_frontier(self) -> int | None:
        best = None
        for rid in sorted(self.visited):
            for n, _e in self.d.neighbours(rid):
                if n not in self.visited and frozenset((rid, n)) not in self.known_blocked:
                    r = self._room(rid)
                    here = self._room(self.pos)
                    d = math.dist((r.x, r.y), (here.x, here.y))
                    if best is None or d < best[0]:
                        best = (d, rid)
        return None if best is None else best[1]

    def _bfs_next(self, start: int, goal: int) -> int | None:
        from collections import deque
        if start == goal:
            return None
        prev = {start: None}
        q = deque([start])
        while q:
            u = q.popleft()
            for n, e in self.d.neighbours(u):
                if n in prev or n not in self.visited or frozenset((u, n)) in self.known_blocked:
                    continue
                prev[n] = u
                if n == goal:
                    while prev[n] != start:
                        n = prev[n]
                    return n
                q.append(n)
        return None

    def _view_blocked(self, a: int, b: int) -> bool:
        """IsBlockedLeg mirror (directed). Only an experienced party has a view."""
        if self.view is None or not self.priors_on:
            return False
        ra, rb = self._room(a), self._room(b)
        return (topo.cell(ra.x, ra.y, ra.z), topo.cell(rb.x, rb.y, rb.z)) in self.view.blocked

    def _stock_path(self, goal: int) -> list[int] | None:
        """mmaps stand-in: walkable graph (drops one way, no false shortcuts), blind to door state."""
        from collections import deque
        prev: dict[int, int | None] = {self.pos: None}
        q = deque([self.pos])
        while q:
            u = q.popleft()
            if u == goal:
                break
            for n, e in self.d.neighbours(u):
                if n in prev or not e.reachable or (e.oneway and u != e.a):
                    continue
                prev[n] = u
                q.append(n)
        if goal not in prev:
            return None
        path = [goal]
        while path[-1] != self.pos:
            path.append(prev[path[-1]])
        path.reverse()
        return path if len(path) - 1 <= self.pol.path_hops else None

    def _satisfied(self, wp) -> bool:
        kind, entry, x, y, z, _ = wp
        if kind == "boss_kill":
            return any(r.boss == entry and self.alive_packs[r.id] == 0 for r in self.d.rooms)
        if kind == "lever":
            return entry in self.levers
        here = self._room(self.pos)
        return math.dist((here.x, here.y, here.z), (x, y, z)) <= ARRIVAL_YD

    def prior_step(self) -> bool:
        """Follow the exported waypoint list with stock pathing, as the native waypoint follower would.

        Returns False when no usable prior applies (caller explores, i.e. stock behaviour)."""
        if self.view is None:
            return False
        wps = self.view.waypoints
        while self.wp_index < len(wps) and self._satisfied(wps[self.wp_index]):
            self.wp_index += 1
        if self.wp_index >= len(wps):
            return False
        kind, entry, x, y, z, _ = wps[self.wp_index]
        goal = min(self.d.rooms, key=lambda r: math.dist((r.x, r.y, r.z), (x, y, z))).id
        if goal == self.pos:
            self.wp_index += 1  # nearest walkable place reached: count as arrival
            return True
        path = self._stock_path(goal)
        if path is None:
            # Stock pathing cannot reach the next waypoint from here: the native follower stalls.
            self.t += STALL_S
            self.events.append({"t": self.t, "type": "path_fail", "kind": kind, "entry": entry})
            self._prior_failed()
            self.wp_index += 1  # the follower gives up on this waypoint
            return True
        before_u, before_p = self.unreachable, self.last_progress
        moved_from = self.pos
        self.try_move(path[1])
        if self.pos == moved_from and self.unreachable == before_u:
            self._prior_failed()  # locked door or similar: the prior led somewhere it could not pass
        if self.unreachable > before_u:
            self._prior_failed()
        if self.last_progress == before_p:
            self.prior_idle_steps += 1
            if self.prior_idle_steps > PRIOR_IDLE_STEPS:
                self.events.append({"t": self.t, "type": "prior_no_progress"})
                self.prior_idle_steps = 0
                self._prior_failed()
        else:
            self.prior_idle_steps = 0
        return True

    def _prior_failed(self) -> None:
        self.prior_failures += 1
        if not self.budget.allow(PRIOR_CONTRADICTED, self.t):
            self.priors_on = False  # bounded: fall back to stock exploration for this attempt

    def replay_step(self, i: int) -> bool:
        seq = self.pol.replay or []
        if i >= len(seq):
            return False
        nxt = seq[i]
        if nxt >= len(self.d.rooms) or self._edge(self.pos, nxt) is None:
            return False
        self.try_move(nxt)
        return True

    def play(self) -> dict[str, Any]:
        i = 0
        replay_ok = self.pol.replay is not None
        while not self.done():
            if replay_ok:
                before = self.pos
                replay_ok = self.replay_step(i)
                if replay_ok and self.pos != before:
                    i += 1
                if replay_ok:
                    continue
            if self.priors_on and self.prior_step():
                continue
            self.explore_step()
        path_rooms = []
        for s in self.samples:
            r = self.d.room_near(s[1], s[2], s[3], tol=1.0)
            if r is not None and (not path_rooms or path_rooms[-1] != r.id):
                path_rooms.append(r.id)
        return {
            "attempt": self.attempt, "map": self.d.map_id, "outcome": self.outcome,
            "ok": self.outcome == "completed", "time_s": round(self.t, 1), "wipes": self.wipes,
            "unreachable": self.unreachable, "prior_failures": self.prior_failures,
            "samples": self.samples, "events": self.events, "room_path": path_rooms,
        }


def learn(ledger: Ledger, trace: dict[str, Any], ts: float, directed: bool = True,
          temporal_procedures: bool = False) -> None:
    """Site knowledge from movement + general tactical knowledge from pulls.

    `directed=False` and `temporal_procedures=True` reproduce the first draft for the F3/F4 ablations."""
    topo.observe_trace(ledger, dict(trace, directed=directed, temporal_procedures=temporal_procedures), ts)
    src = str(trace["attempt"])
    cl = topo.trace_cluster(trace)
    for ev in trace["events"]:
        if ev["type"] == "pull":
            key = ("pull_careful_unsafe", ev["bucket"]) if ev["careful"] else ("pull_unsafe", ev["bucket"])
            ledger.observe(key, supports=ev["wiped"], source=src, ts=ts, cluster=cl, statistic=True)


def default_comps() -> dict[str, list[tuple[str, float]]]:
    return {
        "std": [("tank", 0), ("healer", 0), ("dps", 0), ("dps", 0), ("dps", 0)],
        "low": [("tank", -1), ("healer", -1), ("dps", -1), ("dps", -1), ("dps", 0)],
        "no_healer": [("tank", 1), ("dps", 1), ("dps", 1), ("dps", 1), ("dps", 1)],
        "two_heal": [("tank", 0), ("healer", 0), ("healer", 0), ("dps", 0), ("dps", 0)],
    }


Runner = Callable[..., dict[str, Any]]
