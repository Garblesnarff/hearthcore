"""Python reference model of CompanionPartyBlackboardLogic.h (Lane E).

Purpose: an independent second implementation used to cross-check the C++ header byte for byte on random
observations (tests/test_intel_party_blackboard.py). It is also the oracle for the naive per-bot comparison.
It is NOT a runtime component. Evidence level: unit test only; no game data.

All arithmetic that decides an order is integer. Distances use squared values and doubles, as in the C++ header.
"""
from __future__ import annotations

import functools
import math
from dataclasses import dataclass, field

CONTRACT_VERSION = 1
MAX_MEMBERS, MAX_ENEMIES, MAX_CASTS, MAX_THREATS = 40, 32, 16, 32
MAX_HAZARDS, MAX_RULES, MAX_COVER, MAX_DIRECTIVES = 16, 16, 8, 96
NO_ID = 0

ROLE_OTHER, ROLE_TANK, ROLE_HEALER, ROLE_MELEE, ROLE_RANGED = 0, 1, 2, 3, 4
CLS_NORMAL, CLS_ELITE, CLS_BOSS = 0, 1, 2
IMP_TRIVIAL, IMP_NORMAL, IMP_HIGH, IMP_LETHAL = 0, 1, 2, 3
(R_AVOID, R_INTERRUPT, R_SPREAD, R_STACK, R_SWITCH, R_ADDS, R_PROTECT, R_STOP, R_COVER) = range(1, 10)
D_MOVE, D_SAFE, D_FOCUS, D_PROTECT, D_STOP = 1, 2, 3, 4, 5
ALERT_STOP, ALERT_TAUNT = 1, 2

D45 = 0.7071067811865476
DIR_X = [1.0, D45, 0.0, -D45, -1.0, -D45, 0.0, D45]
DIR_Y = [0.0, D45, 1.0, D45, 0.0, -D45, -1.0, -D45]

CFG = dict(
    maxAgeMs=2000, reactionMs=400, minInterruptImportance=IMP_NORMAL, addBonus=150, healerEnemyBonus=400,
    casterEnemyBonus=250, woundedWeight=2, stopMeleePermille=935, stopRangedPermille=1105, criticalTtdMs=3000,
    healFloorPermille=50, healerLowManaPct=20, hazardMarginMilli=2000, defaultSpreadYards=8,
)


@dataclass
class Obs:
    nowMs: int = 0
    groupId: int = 0
    instanceId: int = 0
    rosterHash: int = 0
    mainTankId: int = 0
    members: list = field(default_factory=list)   # dicts, keys as the M record
    enemies: list = field(default_factory=list)
    threats: list = field(default_factory=list)
    casts: list = field(default_factory=list)
    hazards: list = field(default_factory=list)
    rules: list = field(default_factory=list)
    cover: list = field(default_factory=list)


M_KEYS = ("id role alive hp maxHp incoming mana maxMana x y hasInt intReady intRange ccKinds ccReady ccRange "
          "healPower").split()
E_KEYS = ("id cls hp alive x y caster healer add prio ccMask ccUntil ccBreak wantCc attacking").split()
T_KEYS = "enemy tank tankThreat other otherThreat".split()
C_KEYS = "enemy spell end importance interruptible".split()
H_KEYS = "id x y radius expires".split()
R_KEYS = "type trigEnemy trigSpell a b x y until".split()
FLOAT_KEYS = {"x", "y", "intRange", "ccRange", "radius"}


def _num(k: str, tok: str):
    return float(tok) if k in FLOAT_KEYS else int(tok)


def parse(text: str) -> Obs:
    o = Obs()
    for line in text.splitlines():
        t = line.split()
        if not t:
            continue
        tag, rest = t[0], t[1:]
        if tag == "OBS":
            o.nowMs, o.groupId, o.instanceId, o.rosterHash, o.mainTankId = (int(v) for v in rest)
        else:
            table = {"M": (M_KEYS, o.members), "E": (E_KEYS, o.enemies), "T": (T_KEYS, o.threats),
                     "C": (C_KEYS, o.casts), "H": (H_KEYS, o.hazards), "R": (R_KEYS, o.rules)}.get(tag)
            if table:
                keys, dest = table
                dest.append({k: _num(k, v) for k, v in zip(keys, rest)})
            elif tag == "V":
                o.cover.append((float(rest[0]), float(rest[1])))
    return o


def dump(o: Obs) -> str:
    """Inverse of parse(). Floats are written with repr() so they round-trip exactly."""
    def row(tag, keys, d):
        return tag + " " + " ".join(repr(d[k]) if k in FLOAT_KEYS else str(d[k]) for k in keys)
    out = [f"OBS {o.nowMs} {o.groupId} {o.instanceId} {o.rosterHash} {o.mainTankId}"]
    out += [row("M", M_KEYS, d) for d in o.members]
    out += [row("E", E_KEYS, d) for d in o.enemies]
    out += [row("T", T_KEYS, d) for d in o.threats]
    out += [row("C", C_KEYS, d) for d in o.casts]
    out += [row("H", H_KEYS, d) for d in o.hazards]
    out += [row("R", R_KEYS, d) for d in o.rules]
    out += [f"V {x!r} {y!r}" for x, y in o.cover]
    return "\n".join(out) + "\n"


def _d2(ax, ay, bx, by):
    dx, dy = ax - bx, ay - by
    return dx * dx + dy * dy


_U32 = 0xFFFFFFFF


def _after(t, now):
    """t strictly after now, wrap-safe for spans below 2**31 ms (mirrors detail::After)."""
    return 0 < ((t - now) & _U32) < 0x80000000


def _earlier(a, b):
    """a strictly earlier than b, wrap-safe (mirrors detail::EarlierThan)."""
    return ((a - b) & _U32) >= 0x80000000


def _cmp(less):
    def f(a, b):
        return -1 if less(a, b) else (1 if less(b, a) else 0)
    return f


def _in_range(ax, ay, bx, by, rng):
    """Finite positions and a range >= 0. NaN never passes (mirrors detail::InRange, defect D2)."""
    if not all(math.isfinite(v) for v in (ax, ay, bx, by)):
        return False
    return rng >= 0.0 and _d2(ax, ay, bx, by) <= rng * rng


def _role_cost(r):
    return 3 if r == ROLE_HEALER else (2 if r == ROLE_TANK else 0)


def _is_dd(r):
    return r in (ROLE_MELEE, ROLE_RANGED, ROLE_OTHER)


def build(o: Obs, cfg: dict | None = None) -> dict:
    c = dict(CFG)
    if cfg:
        c.update(cfg)
    now = o.nowMs
    trunc = False

    def clamp(lst, n):
        nonlocal trunc
        if len(lst) > n:
            trunc = True
            return lst[:n]
        return lst

    M = clamp(o.members, MAX_MEMBERS)
    E = clamp(o.enemies, MAX_ENEMIES)
    T = clamp(o.threats, MAX_THREATS)
    C = clamp(o.casts, MAX_CASTS)
    H = clamp(o.hazards, MAX_HAZARDS)
    R = clamp(o.rules, MAX_RULES)
    CV = clamp(o.cover, MAX_COVER)
    s = dict(valid=1, trunc=int(trunc), kill=[], primary=NO_ID, nodmg=[], ints=[], threats=[], triage=[], heals=[],
             tankhealer=NO_ID, lowmana=0, cc=[], hazards=0, haz=[], dirs=[], stopall=0, stopuntil=0,
             scoreEvals=0, candChecks=0)

    def enemy_alive(i):
        return any(e["id"] == i and e["alive"] for e in E)

    def cast_exists(sp):
        return any(x["spell"] == sp for x in C)

    def rule_active(r):
        if r["trigEnemy"] != NO_ID and not enemy_alive(r["trigEnemy"]):
            return False
        if r["trigSpell"] != 0 and not cast_exists(r["trigSpell"]):
            return False
        if r["until"] != 0 and not _after(r["until"], now):   # D3: an expired rule is inert
            return False
        return True

    def _rule_less(a, b):
        for k in ("type", "trigEnemy", "trigSpell", "a", "b", "x", "y"):
            if a[k] != b[k]:
                return a[k] < b[k]
        return _earlier(a["until"], b["until"])

    rules = sorted((r for r in R if rule_active(r)), key=functools.cmp_to_key(_cmp(_rule_less)))
    add_bonus = 0
    switch = NO_ID
    protected = NO_ID
    for r in rules:
        if r["type"] == R_ADDS:
            add_bonus += r["a"]
        elif r["type"] == R_SWITCH and switch == NO_ID and enemy_alive(r["a"] & 0xFFFFFFFF):
            switch = r["a"] & 0xFFFFFFFF
        elif r["type"] == R_PROTECT and protected == NO_ID:
            protected = r["a"] & 0xFFFFFFFF
        elif r["type"] == R_STOP:
            s["stopall"] = 1
            s["stopuntil"] = max(s["stopuntil"], r["until"])

    # kill order
    sc = []
    for e in E:
        if not e["alive"]:
            continue
        ccd = e["ccUntil"] != 0 and _after(e["ccUntil"], now)
        if ccd and e["ccBreak"]:
            s["nodmg"].append(e["id"])
            continue
        s["scoreEvals"] += 1
        v = 300 if e["cls"] == CLS_BOSS else (200 if e["cls"] == CLS_ELITE else 100)
        if e["healer"]:
            v += c["healerEnemyBonus"]
        elif e["caster"]:
            v += c["casterEnemyBonus"]
        if e["add"]:
            v += c["addBonus"] + add_bonus
        v += e["prio"] * 10
        v += (100 - min(e["hp"], 100)) * c["woundedWeight"]
        sc.append((-v, e["hp"], e["id"]))
    sc.sort()
    s["nodmg"].sort()
    s["kill"] = [x[2] for x in sc]
    if switch != NO_ID:
        if switch in s["kill"]:   # D1: never focus a crowd-controlled (break on damage) enemy
            s["kill"].remove(switch)
            s["kill"].insert(0, switch)
            s["dirs"].append((D_FOCUS, NO_ID, switch, 0.0, 0.0, 0))
    s["primary"] = s["kill"][0] if s["kill"] else NO_ID

    # interrupts
    crs = []
    for x in C:
        if not x["interruptible"] or not enemy_alive(x["enemy"]):
            continue
        imp = x["importance"]
        for r in rules:
            if r["type"] == R_INTERRUPT and r["trigSpell"] == x["spell"] and (r["a"] & 0xFF) > imp:
                imp = r["a"] & 0xFF
        if imp < c["minInterruptImportance"]:
            continue
        if not _after(x["end"], (now + c["reactionMs"]) & _U32):
            continue
        crs.append((x["enemy"], x["spell"], x["end"], imp))

    def _cr_less(a, b):
        if a[3] != b[3]:
            return a[3] > b[3]
        if a[2] != b[2]:
            return _earlier(a[2], b[2])
        if a[0] != b[0]:
            return a[0] < b[0]
        return a[1] < b[1]

    crs.sort(key=functools.cmp_to_key(_cmp(_cr_less)))
    taken = [False] * len(M)

    def pick(cr):
        en = None
        for e in E:
            if e["id"] == cr[0]:
                en = e
        if en is None:
            return NO_ID
        best = None
        for i, m in enumerate(M):
            s["candChecks"] += 1
            if not m["alive"] or not m["hasInt"] or taken[i]:
                continue
            if _after(m["intReady"], (cr[2] - c["reactionMs"]) & _U32):
                continue
            if not _in_range(m["x"], m["y"], en["x"], en["y"], m["intRange"]):
                continue
            if best is None:
                best = i
                continue
            b = M[best]
            mc, bc = _role_cost(m["role"]), _role_cost(b["role"])
            if mc != bc:
                better = mc < bc
            elif m["intReady"] != b["intReady"]:
                better = _earlier(m["intReady"], b["intReady"])
            else:
                better = m["id"] < b["id"]
            if better:
                best = i
        if best is None:
            return NO_ID
        taken[best] = True
        return M[best]["id"]

    for cr in crs:
        prim = pick(cr)
        back = pick(cr) if (prim != NO_ID and cr[3] == IMP_LETHAL) else NO_ID
        s["ints"].append((cr[0], cr[1], prim, back, cr[2]))

    # threat
    def find_member(i):
        for m in M:
            if m["id"] == i:
                return m
        return None

    for t in T:
        if not enemy_alive(t["enemy"]):
            continue
        tank = 1 if t["tankThreat"] == 0 else t["tankThreat"]
        ratio = min(t["otherThreat"] * 1000 // tank, 0xFFFFFFFF)
        h = find_member(t["other"])
        act = 0
        if h and h["alive"] and _is_dd(h["role"]):
            limit = c["stopRangedPermille"] if h["role"] == ROLE_RANGED else c["stopMeleePermille"]
            if ratio >= limit:
                act |= ALERT_STOP
        if ratio >= 1000 or t["tankThreat"] == 0:
            act |= ALERT_TAUNT
        if act:
            s["threats"].append((t["enemy"], t["other"], ratio, act))
    s["threats"].sort(key=lambda a: (-a[2], a[0]))

    # healer awareness
    tri = []
    for m in M:
        if not m["alive"]:
            continue
        hp = min(m["hp"], 100)
        deficit = (100 - hp) * 10
        cur = m["maxHp"] * hp // 100
        ttd = cur * 1000 // m["incoming"] if m["incoming"] > 0 else 0xFFFFFFFF
        critical = ttd <= c["criticalTtdMs"]
        vulnerable = m["id"] == protected
        if deficit < c["healFloorPermille"] and not critical and not vulnerable:
            continue
        u = deficit
        u += 150 if m["role"] == ROLE_TANK else (100 if m["role"] == ROLE_HEALER else 0)
        u += 2000 if critical else (800 if ttd <= 2 * c["criticalTtdMs"] else 0)
        if vulnerable:
            u += 1500
        tri.append((m["id"], u, critical))
    tri.sort(key=lambda q: (-q[1], q[0]))
    s["triage"] = tri

    busy = [False] * len(M)
    usable = [False] * len(M)
    for i, m in enumerate(M):
        if m["role"] != ROLE_HEALER or not m["alive"]:
            continue
        if m["maxMana"] > 0 and m["mana"] == 0:
            continue
        usable[i] = True
        if m["maxMana"] > 0 and m["mana"] < c["healerLowManaPct"]:
            s["lowmana"] += 1

    def best_healer(avoid_low):
        best = None
        for i, m in enumerate(M):
            s["candChecks"] += 1
            if not usable[i] or busy[i]:
                continue
            low = m["maxMana"] > 0 and m["mana"] < c["healerLowManaPct"]
            if avoid_low and low:
                continue
            if best is None:
                best = i
                continue
            b = M[best]
            better = m["healPower"] > b["healPower"] if m["healPower"] != b["healPower"] else m["id"] < b["id"]
            if better:
                best = i
        return best

    tank_idx = None
    live_tank = find_member(o.mainTankId)
    if o.mainTankId != NO_ID and live_tank is not None and live_tank["alive"]:   # D4
        tank_idx = best_healer(True)
        if tank_idx is None:
            tank_idx = best_healer(False)
        if tank_idx is not None:
            s["tankhealer"] = M[tank_idx]["id"]
    done = [False] * len(tri)
    heals = []
    if tank_idx is not None:
        for t, q in enumerate(tri):
            if q[0] == o.mainTankId:
                busy[tank_idx] = True
                done[t] = True
                heals.append((M[tank_idx]["id"], q[0]))
    for t, q in enumerate(tri):
        if done[t]:
            continue
        h = best_healer(True)
        if h is None:
            h = best_healer(False)
        if h is None:
            break
        busy[h] = True
        done[t] = True
        heals.append((M[h]["id"], q[0]))
    all_covered = all(done)
    for t, q in enumerate(tri):
        if not all_covered or len(heals) >= MAX_MEMBERS:
            break
        if not q[2]:
            continue
        h = best_healer(False)
        if h is None:
            break
        busy[h] = True
        heals.append((M[h]["id"], q[0]))
    for i, m in enumerate(M):
        if len(heals) >= MAX_MEMBERS:
            break
        if usable[i] and not busy[i]:
            heals.append((m["id"], NO_ID))
    heals.sort()
    s["heals"] = heals

    # crowd control
    want = []
    for kid in s["kill"]:
        for e in E:
            if e["id"] == kid and e["wantCc"] and e["ccMask"] != 0 and not (e["ccUntil"] != 0 and _after(e["ccUntil"], now)):
                want.append(e)
    cc_taken = [False] * len(M)
    for e in want:
        best = None
        for i, m in enumerate(M):
            s["candChecks"] += 1
            if not m["alive"] or cc_taken[i] or m["role"] == ROLE_TANK or (m["ccKinds"] & e["ccMask"]) == 0:
                continue
            if _after(m["ccReady"], now):
                continue
            if not _in_range(m["x"], m["y"], e["x"], e["y"], m["ccRange"]):
                continue
            if best is None:
                best = i
                continue
            b = M[best]
            mc, bc = _role_cost(m["role"]), _role_cost(b["role"])
            better = mc < bc if mc != bc else m["id"] < b["id"]
            if better:
                best = i
        if best is None:
            continue
        cc_taken[best] = True
        s["cc"].append((e["id"], M[best]["id"]))
    s["cc"].sort(key=lambda q: q[0])

    # hazards
    hz = [(h["x"], h["y"], h["radius"]) for h in H if h["expires"] == 0 or _after(h["expires"], now)]
    for r in rules:
        if r["type"] == R_AVOID and (r["until"] == 0 or _after(r["until"], now)):
            hz.append((r["x"], r["y"], float(r["a"])))
    s["hazards"] = len(hz)
    margin = c["hazardMarginMilli"] / 1000.0
    move_slot = {}   # member index -> directive tuple; one movement directive per member (D5/D6/D7)

    def in_hz(x, y):
        for hx, hy, rad in hz:
            rr = rad + margin
            if _d2(x, y, hx, hy) < rr * rr:
                return True
        return False

    if hz:
        for mi, m in enumerate(M):
            if not m["alive"] or not in_hz(m["x"], m["y"]):
                continue
            found, sx, sy = 0, 0.0, 0.0
            for step in (5.0, 10.0, 15.0, 20.0, 30.0):
                if found:
                    break
                for d in range(8):
                    if found:
                        break
                    px = m["x"] + DIR_X[d] * step
                    py = m["y"] + DIR_Y[d] * step
                    if not in_hz(px, py):
                        found, sx, sy = 1, px, py
            s["haz"].append((m["id"], 1, found, sx, sy))
            if found:
                move_slot[mi] = (D_SAFE, m["id"], NO_ID, sx, sy, 0)
        s["haz"].sort(key=lambda q: q[0])

    # encounter primitives
    tank_m = find_member(o.mainTankId)

    def offer(k, x, y):
        if k in move_slot or not (math.isfinite(x) and math.isfinite(y)):
            return
        if hz and in_hz(x, y):
            return
        move_slot[k] = (D_MOVE, M[k]["id"], NO_ID, x, y, 0)

    def index_of(mid):
        for k, m in enumerate(M):
            if m["id"] == mid:
                return k
        return None

    for r in rules:
        if r["type"] == R_STACK:
            sx, sy = r["x"], r["y"]
            if r["b"] == 1 and tank_m:
                sx, sy = tank_m["x"], tank_m["y"]
            for k, m in enumerate(M):
                if m["alive"] and m["role"] != ROLE_TANK:
                    offer(k, sx, sy)
        elif r["type"] == R_SPREAD:
            radius = float(r["a"]) if r["a"] > 0 else float(c["defaultSpreadYards"])
            ids = sorted(m["id"] for m in M if m["alive"] and m["role"] != ROLE_TANK)
            for idx, mid in enumerate(ids):
                ring = radius * float(1 + idx // 8)
                offer(index_of(mid), r["x"] + DIR_X[idx % 8] * ring, r["y"] + DIR_Y[idx % 8] * ring)
        elif r["type"] == R_COVER and CV:
            for k0, m in enumerate(M):
                if not m["alive"]:
                    continue
                bi, bd = 0, _d2(m["x"], m["y"], CV[0][0], CV[0][1])
                for k in range(1, len(CV)):
                    d2 = _d2(m["x"], m["y"], CV[k][0], CV[k][1])
                    if d2 < bd:
                        bi, bd = k, d2
                offer(k0, CV[bi][0], CV[bi][1])
        elif r["type"] == R_PROTECT:
            pm = find_member(r["a"] & 0xFFFFFFFF)
            if pm is None or not pm["alive"]:   # D8
                continue
            s["dirs"].append((D_PROTECT, NO_ID, r["a"] & 0xFFFFFFFF, 0.0, 0.0, 0))
        elif r["type"] == R_STOP:
            s["dirs"].append((D_STOP, NO_ID, NO_ID, 0.0, 0.0, r["until"]))
    for k in sorted(move_slot):
        s["dirs"].append(move_slot[k])
    if len(s["dirs"]) > MAX_DIRECTIVES:
        s["dirs"] = s["dirs"][:MAX_DIRECTIVES]
        s["trunc"] = 1
    s["dirs"].sort(key=lambda q: (q[0], q[1], q[2], q[3], q[4]))
    return s


def render(s: dict) -> str:
    L = [f"VALID {s['valid']} TRUNC {s['trunc']}"]
    L.append("KILL" + "".join(f" {i}" for i in s["kill"]))
    L.append(f"PRIMARY {s['primary']}")
    L.append("NODMG" + "".join(f" {i}" for i in s["nodmg"]))
    L += [f"INT {a} {b} {c} {d} {e}" for a, b, c, d, e in s["ints"]]
    L += [f"THREAT {a} {b} {c} {d}" for a, b, c, d in s["threats"]]
    L += [f"TRIAGE {a} {b} {int(c)}" for a, b, c in s["triage"]]
    L += [f"HEAL {a} {b}" for a, b in s["heals"]]
    L.append(f"TANKHEALER {s['tankhealer']}")
    L.append(f"LOWMANA {s['lowmana']}")
    L += [f"CC {a} {b}" for a, b in s["cc"]]
    L.append(f"HAZARDS {s['hazards']}")
    L += [f"HAZ {a} {b} {c} {d:.4f} {e:.4f}" for a, b, c, d, e in s["haz"]]
    L += [f"DIR {a} {b} {c} {d:.4f} {e:.4f} {f}" for a, b, c, d, e, f in s["dirs"]]
    L.append(f"STOPALL {s['stopall']} {s['stopuntil']}")
    L.append(f"STATS {s['scoreEvals']} {s['candChecks']}")
    return "\n".join(L) + "\n"


def reference(text: str) -> str:
    return render(build(parse(text)))
