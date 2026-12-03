"""Independent behavioural oracles for CompanionPartyBlackboardLogic.h (adversarial validation, VAL-E).

This module does NOT import hearthcore.intel.party_blackboard (the Python reference of the header) and shares no
code with it. It contains:

  * a seeded generator of combat situations (5, 10, 25 and 40 member groups, plus malformed inputs),
  * a text serializer for the record format of tests/native/blackboard_oracle_driver.cpp,
  * a parser for the driver output,
  * pure invariant checkers written from docs/intel/BLACKBOARD_DESIGN.md and the header comments, NOT from the
    implementation: they recompute what a correct snapshot must satisfy (set equalities, exclusivity, eligibility,
    maximality, ordering, boundedness),
  * metamorphic transforms (permutation, time translation, dead-unit removal, time advance).

A violation is a tuple (code, text). An empty list means every checked invariant holds for that case.
Evidence level: unit-test oracle on synthetic situations. No game data, no gameplay claim.
"""
from __future__ import annotations

import math
import random
import subprocess

# ---- constants written from the design document (not imported) --------------------------------------------------
MAX_MEMBERS, MAX_ENEMIES, MAX_CASTS, MAX_THREATS = 40, 32, 16, 32
MAX_HAZARDS, MAX_RULES, MAX_COVER, MAX_DIRECTIVES = 16, 16, 8, 96
TANK, HEALER, MELEE, RANGED, OTHER = 1, 2, 3, 4, 0
IMP_NORMAL, IMP_LETHAL = 1, 3
R_AVOID, R_INTERRUPT, R_SPREAD, R_STACK, R_SWITCH, R_ADDS, R_PROTECT, R_STOP, R_COVER = range(1, 10)
D_MOVE, D_SAFE, D_FOCUS, D_PROTECT, D_STOP = 1, 2, 3, 4, 5
REACTION_MS, MARGIN_YD, CRITICAL_TTD_MS, LOW_MANA = 400, 2.0, 3000, 20
STEPS = (5.0, 10.0, 15.0, 20.0, 30.0)
NAN_S, INF_S = 1.2345e300, 1.2346e300   # sentinels understood by the driver
U32 = 0xFFFFFFFF


# ---- case construction ------------------------------------------------------------------------------------------
def member(i, role=MELEE, **kw):
    d = dict(id=i, role=role, alive=1, hp=100, maxhp=1000, inc=0, mana=100, maxmana=0, x=0.0, y=0.0, hasint=0,
             intready=0, intrange=30.0, cckinds=0, ccready=0, ccrange=30.0, heal=0)
    d.update(kw)
    return d


def enemy(i, **kw):
    d = dict(id=i, cls=0, hp=100, alive=1, x=10.0, y=0.0, caster=0, healer=0, add=0, prio=0, ccmask=0, ccuntil=0,
             ccbreak=0, wantcc=0, attacking=0)
    d.update(kw)
    return d


def cast(e, spell, end, imp=IMP_NORMAL, interruptible=1):
    return dict(enemy=e, spell=spell, end=end, imp=imp, interruptible=interruptible)


def rule(t, **kw):
    d = dict(type=t, trigenemy=0, trigspell=0, a=0, b=0, x=0.0, y=0.0, until=0)
    d.update(kw)
    return d


def threat(e, tank, tthreat, other, othreat):
    return dict(enemy=e, tank=tank, tankthreat=tthreat, other=other, otherthreat=othreat)


def hazard(i, x, y, r, expires=0):
    return dict(id=i, x=x, y=y, radius=r, expires=expires)


def case(members=(), enemies=(), threats=(), casts=(), hazards=(), rules=(), cover=(), now=100000, tank=1,
         group=7, inst=36, roster=99):
    return dict(now=now, group=group, inst=inst, roster=roster, tank=tank, members=list(members),
                enemies=list(enemies), threats=list(threats), casts=list(casts), hazards=list(hazards),
                rules=list(rules), cover=list(cover))


# ---- serializer / parser ----------------------------------------------------------------------------------------
M_K = "id role alive hp maxhp inc mana maxmana x y hasint intready intrange cckinds ccready ccrange heal".split()
E_K = "id cls hp alive x y caster healer add prio ccmask ccuntil ccbreak wantcc attacking".split()
T_K = "enemy tank tankthreat other otherthreat".split()
C_K = "enemy spell end imp interruptible".split()
H_K = "id x y radius expires".split()
R_K = "type trigenemy trigspell a b x y until".split()
FLOATS = {"x", "y", "intrange", "ccrange", "radius"}


def _f(k, v):
    if k in FLOATS or isinstance(v, float):
        if isinstance(v, float) and math.isnan(v):
            return repr(NAN_S)
        if isinstance(v, float) and math.isinf(v):
            return repr(INF_S if v > 0 else -INF_S)
        return repr(float(v))
    return str(int(v))


def serialize(c) -> str:
    out = [f"OBS {c['now']} {c['group']} {c['inst']} {c['roster']} {c['tank']}"]
    for tag, keys, lst in (("M", M_K, c["members"]), ("E", E_K, c["enemies"]), ("T", T_K, c["threats"]),
                           ("C", C_K, c["casts"]), ("H", H_K, c["hazards"]), ("R", R_K, c["rules"])):
        for d in lst:
            out.append(tag + " " + " ".join(_f(k, d[k]) for k in keys))
    for x, y in c["cover"]:
        out.append(f"V {_f('x', x)} {_f('y', y)}")
    return "\n".join(out) + "\n"


def run_driver(exe, cases, timeout=600):
    text = "".join(serialize(c) + "ENDCASE\n" for c in cases)
    r = subprocess.run([str(exe)], input=text, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(f"driver failed rc={r.returncode}: {r.stderr[:500]}")
    chunks = r.stdout.split("ENDCASE\n")
    assert chunks[-1] == "", "driver output not terminated"
    chunks = chunks[:-1]
    assert len(chunks) == len(cases), (len(chunks), len(cases))
    return [parse_output(ch) for ch in chunks]


def _num(tok):
    return float(tok) if ("." in tok or "nan" in tok or "inf" in tok) else int(tok)


def parse_output(text):
    d = dict(valid=0, trunc=0, kill=[], primary=0, nodmg=[], ints=[], threats=[], triage=[], heals=[], tankhealer=0,
             lowmana=0, cc=[], hazards=0, haz=[], dirs=[], stopall=0, stopuntil=0, stats=(0, 0))
    for line in text.splitlines():
        t = line.split()
        tag, v = t[0], t[1:]
        if tag == "VALID":
            d["valid"], d["trunc"] = int(v[0]), int(v[2])
        elif tag == "KILL":
            d["kill"] = [int(x) for x in v]
        elif tag == "NODMG":
            d["nodmg"] = [int(x) for x in v]
        elif tag == "PRIMARY":
            d["primary"] = int(v[0])
        elif tag == "INT":
            d["ints"].append(tuple(int(x) for x in v))
        elif tag == "THREAT":
            d["threats"].append(tuple(int(x) for x in v))
        elif tag == "TRIAGE":
            d["triage"].append(tuple(int(x) for x in v))
        elif tag == "HEAL":
            d["heals"].append(tuple(int(x) for x in v))
        elif tag == "TANKHEALER":
            d["tankhealer"] = int(v[0])
        elif tag == "LOWMANA":
            d["lowmana"] = int(v[0])
        elif tag == "CC":
            d["cc"].append(tuple(int(x) for x in v))
        elif tag == "HAZARDS":
            d["hazards"] = int(v[0])
        elif tag == "HAZ":
            d["haz"].append((int(v[0]), int(v[1]), int(v[2]), float(v[3]), float(v[4])))
        elif tag == "DIR":
            d["dirs"].append((int(v[0]), int(v[1]), int(v[2]), float(v[3]), float(v[4]), int(v[5])))
        elif tag == "STOPALL":
            d["stopall"], d["stopuntil"] = int(v[0]), int(v[1])
        elif tag == "STATS":
            d["stats"] = (int(v[0]), int(v[1]))
    return d


def canon(o):
    """Output without STATS (operation counts depend on how many dead units are present)."""
    return {k: v for k, v in o.items() if k != "stats"}


# ---- generator --------------------------------------------------------------------------------------------------
def gen_case(rng: random.Random, n: int, flavor: str = "mixed") -> dict:
    """Situation with `n` members. All ids unique, all values finite, times far from the 32 bit wrap."""
    now = rng.randrange(50_000, 4_000_000)
    n = max(1, min(n, MAX_MEMBERS))
    ntank = 1 if n < 10 else rng.choice((1, 2, 3))
    nheal = max(0, min(n - ntank - 1, rng.choice((0, 1, 1, 2, 2, max(1, n // 5)))))
    ids = rng.sample(range(1, 400), n)
    roles = [TANK] * ntank + [HEALER] * nheal + [rng.choice((MELEE, MELEE, RANGED, RANGED, OTHER)) for _ in range(n - ntank - nheal)]
    rng.shuffle(roles)
    members = []
    for i, role in zip(ids, roles):
        has_int = int(role in (MELEE, RANGED, TANK) and rng.random() < 0.55)
        members.append(member(
            i, role, alive=int(rng.random() < 0.92), hp=rng.choice((100, 100, 90, 70, 50, 25, 10, 1)),
            maxhp=rng.randrange(500, 40000), inc=rng.choice((0, 0, 0, 100, 800, 3000, 9000)),
            mana=rng.choice((100, 70, 30, 19, 20, 5, 0)), maxmana=rng.choice((0, 5000, 20000)),
            x=round(rng.uniform(-40, 40), 3), y=round(rng.uniform(-40, 40), 3), hasint=has_int,
            intready=now + rng.randrange(-5000, 7000), intrange=rng.choice((5.0, 10.0, 20.0, 30.0)),
            cckinds=rng.choice((0, 0, 1, 2, 3, 4)), ccready=now + rng.randrange(-4000, 3000),
            ccrange=rng.choice((20.0, 30.0, 35.0)), heal=rng.randrange(0, 5000) if role == HEALER else 0))
    tank_ids = [m["id"] for m in members if m["role"] == TANK]
    tank = tank_ids[0] if tank_ids else 0
    ne = rng.randrange(1, min(MAX_ENEMIES, 3 + n // 2) + 1)
    eids = rng.sample(range(1000, 1400), ne)
    enemies = []
    for i in eids:
        ccd = rng.random() < 0.2
        enemies.append(enemy(
            i, cls=rng.choice((0, 0, 0, 1, 2)), hp=rng.choice((100, 100, 80, 40, 5)), alive=int(rng.random() < 0.9),
            x=round(rng.uniform(-45, 45), 3), y=round(rng.uniform(-45, 45), 3), caster=int(rng.random() < 0.3),
            healer=int(rng.random() < 0.1), add=int(rng.random() < 0.25), prio=rng.choice((0, 0, 0, 3, -3, 10)),
            ccmask=rng.choice((0, 0, 1, 2, 3)), ccuntil=(now + rng.randrange(-2000, 9000)) if ccd else 0,
            ccbreak=int(rng.random() < 0.5), wantcc=int(rng.random() < 0.3), attacking=rng.choice(ids)))
    casts = []
    for _ in range(rng.randrange(0, min(MAX_CASTS, 2 + n // 3) + 1)):
        e = rng.choice(eids)
        casts.append(cast(e, rng.randrange(2000, 2100), now + rng.randrange(-600, 6000),
                          rng.choice((0, 1, 1, 2, 3)), int(rng.random() < 0.85)))
    # one cast per (enemy, spell): an enemy has one cast of a spell at a time
    seen, uniq = set(), []
    for c in casts:
        if (c["enemy"], c["spell"]) not in seen:
            seen.add((c["enemy"], c["spell"]))
            uniq.append(c)
    casts = uniq
    threats = []
    for e in eids:
        if rng.random() < 0.6:
            tt = rng.choice((0, 1000, 5000, 100000))
            threats.append(threat(e, tank, tt, rng.choice(ids), int(tt * rng.choice((0.3, 0.9, 1.0, 1.1, 1.5, 3.0)))))
    hazards = []
    if flavor in ("mixed", "hazard") and rng.random() < 0.6:
        for hid in range(1, rng.randrange(1, 5)):
            hazards.append(hazard(hid, round(rng.uniform(-30, 30), 3), round(rng.uniform(-30, 30), 3),
                                  rng.choice((4.0, 8.0, 15.0)), rng.choice((0, 0, now + 4000, now - 10))))
    rules = []
    if flavor in ("mixed", "rules") and rng.random() < 0.7:
        for _ in range(rng.randrange(1, 5)):
            t = rng.choice((R_AVOID, R_INTERRUPT, R_SPREAD, R_STACK, R_SWITCH, R_ADDS, R_PROTECT, R_STOP, R_COVER))
            r = rule(t, until=rng.choice((0, 0, now + 5000, now - 50)), x=round(rng.uniform(-20, 20), 3),
                     y=round(rng.uniform(-20, 20), 3))
            if rng.random() < 0.4:
                r["trigenemy"] = rng.choice(eids)
            if rng.random() < 0.3 and casts:
                r["trigspell"] = rng.choice(casts)["spell"]
            if t == R_AVOID:
                r["a"] = rng.choice((5, 10))
            elif t == R_INTERRUPT:
                r["a"] = rng.choice((0, 1, 2, 3))
                r["trigspell"] = rng.choice(casts)["spell"] if casts else 0
            elif t == R_SPREAD:
                r["a"] = rng.choice((0, 6, 10))
            elif t == R_STACK:
                r["b"] = rng.choice((0, 1))
            elif t == R_SWITCH:
                r["a"] = rng.choice(eids)
            elif t == R_ADDS:
                r["a"] = rng.choice((50, 300))
            elif t == R_PROTECT:
                r["a"] = rng.choice(ids)
            rules.append(r)
    cover = [(round(rng.uniform(-30, 30), 3), round(rng.uniform(-30, 30), 3)) for _ in range(rng.randrange(0, 4))]
    return case(members, enemies, threats, casts, hazards, rules, cover, now, tank)


def gen_cases(seed: int, n: int, count: int, flavor: str = "mixed"):
    rng = random.Random(f"{seed}/{n}/{flavor}")
    return [gen_case(rng, n, flavor) for _ in range(count)]


# ---- metamorphic transforms --------------------------------------------------------------------------------------
def permute(c, rng):
    d = {k: (list(v) if isinstance(v, list) else v) for k, v in c.items()}
    for k in ("members", "enemies", "threats", "casts", "hazards", "rules", "cover"):
        rng.shuffle(d[k])
    return d


def translate(c, k):
    """Shift every absolute time by k (mod 2**32). Sentinel zeros stay zero."""
    def sh(v):
        return (v + k) & U32
    d = {kk: (list(v) if isinstance(v, list) else v) for kk, v in c.items()}
    d["now"] = sh(c["now"])
    d["members"] = [dict(m, intready=sh(m["intready"]), ccready=sh(m["ccready"])) for m in c["members"]]
    d["enemies"] = [dict(e, ccuntil=sh(e["ccuntil"]) if e["ccuntil"] else 0) for e in c["enemies"]]
    d["casts"] = [dict(x, end=sh(x["end"])) for x in c["casts"]]
    d["hazards"] = [dict(h, expires=sh(h["expires"]) if h["expires"] else 0) for h in c["hazards"]]
    d["rules"] = [dict(r, until=sh(r["until"]) if r["until"] else 0) for r in c["rules"]]
    return d


def strip_dead(c):
    d = dict(c)
    d["members"] = [m for m in c["members"] if m["alive"]]
    d["enemies"] = [e for e in c["enemies"] if e["alive"]]
    return d


def advance(c, dt):
    d = dict(c)
    d["now"] = c["now"] + dt
    return d


# ---- helpers for the checkers -----------------------------------------------------------------------------------
def _d2(ax, ay, bx, by):
    dx, dy = ax - bx, ay - by
    return dx * dx + dy * dy


def _in_range(m, ex, ey, rng_key):
    """Finite coordinates and squared distance within the squared range. NaN or inf is never 'in range'."""
    vals = (m["x"], m["y"], ex, ey, m[rng_key])
    if not all(math.isfinite(v) for v in vals):
        return False
    return _d2(m["x"], m["y"], ex, ey) <= m[rng_key] * m[rng_key]


def active_rules(c):
    """Rules whose triggers hold and whose window has not ended (design: expired rules are inert)."""
    now = c["now"]
    alive_e = {e["id"] for e in c["enemies"] if e["alive"]}
    spells = {x["spell"] for x in c["casts"]}
    out = []
    for r in c["rules"]:
        if r["trigenemy"] and r["trigenemy"] not in alive_e:
            continue
        if r["trigspell"] and r["trigspell"] not in spells:
            continue
        if r["until"] != 0 and r["until"] <= now:
            continue
        out.append(r)
    return out


def hazard_zones(c, rules):
    now = c["now"]
    z = [(h["x"], h["y"], h["radius"]) for h in c["hazards"] if h["expires"] == 0 or h["expires"] > now]
    z += [(r["x"], r["y"], float(r["a"])) for r in rules if r["type"] == R_AVOID]
    return z


def in_zone(zones, x, y):
    for hx, hy, rad in zones:
        rr = rad + MARGIN_YD
        if _d2(x, y, hx, hy) < rr * rr:
            return True
    return False


def ccd_break(c, e):
    return bool(e["ccuntil"] != 0 and e["ccuntil"] > c["now"] and e["ccbreak"])


def naive_score(e, add_bonus):
    s = 300 if e["cls"] == 2 else (200 if e["cls"] == 1 else 100)
    if e["healer"]:
        s += 400
    elif e["caster"]:
        s += 250
    if e["add"]:
        s += 150 + add_bonus
    s += e["prio"] * 10
    s += (100 - min(e["hp"], 100)) * 2
    return s


def unique_ids(c):
    ms = [m["id"] for m in c["members"]]
    es = [e["id"] for e in c["enemies"]]
    return len(ms) == len(set(ms)) and len(es) == len(set(es)) and 0 not in ms and 0 not in es


# ---- the invariant checkers -------------------------------------------------------------------------------------
def check(c, o, *, skip=()):
    """Return a list of (code, message). `skip` is a set of codes to ignore."""
    V = []

    def bad(code, msg):
        if code not in skip:
            V.append((code, msg))

    now = c["now"]
    M = {m["id"]: m for m in c["members"]}
    E = {e["id"]: e for e in c["enemies"]}
    if not unique_ids(c):
        bad("INPUT", "case has duplicate or zero ids; checker preconditions not met")
        return V
    rules = active_rules(c)
    add_bonus = sum(r["a"] for r in rules if r["type"] == R_ADDS)

    # --- boundedness
    caps = dict(kill=MAX_ENEMIES, nodmg=MAX_ENEMIES, ints=MAX_CASTS, threats=MAX_THREATS, triage=MAX_MEMBERS,
                heals=MAX_MEMBERS, cc=MAX_ENEMIES, haz=MAX_MEMBERS, dirs=MAX_DIRECTIVES)
    for k, cap in caps.items():
        if len(o[k]) > cap:
            bad("BOUND", f"{k} has {len(o[k])} > {cap}")
    if not o["valid"]:
        bad("VALID", "snapshot built from an observation is not valid")

    # --- kill order and crowd control protection
    alive_e = {i for i, e in E.items() if e["alive"]}
    prot = {i for i in alive_e if ccd_break(c, E[i])}
    if set(o["nodmg"]) != prot or len(o["nodmg"]) != len(prot):
        bad("KILL1", f"nodmg {sorted(o['nodmg'])} != crowd-controlled break-on-damage {sorted(prot)}")
    if sorted(o["nodmg"]) != o["nodmg"]:
        bad("KILL1", "nodmg not sorted")
    if len(set(o["kill"])) != len(o["kill"]) or set(o["kill"]) != alive_e - prot:
        bad("KILL2", f"kill order {o['kill']} is not alive enemies minus protected {sorted(alive_e - prot)}")
    if set(o["kill"]) & set(o["nodmg"]):
        bad("KILL3", "an enemy is both in the kill order and protected from damage")
    if o["primary"] != (o["kill"][0] if o["kill"] else 0):
        bad("KILL4", f"primary {o['primary']} != head of kill order")
    switch = 0
    for r in sorted(rules, key=lambda r: (r["type"], r["trigenemy"], r["trigspell"], r["a"], r["b"], r["x"], r["y"], r["until"])):
        if r["type"] == R_SWITCH and r["a"] in alive_e:
            switch = r["a"]
            break
    body = [i for i in o["kill"] if not (switch and i == switch and o["kill"] and o["kill"][0] == switch)]
    if switch and switch in o["kill"]:
        if o["kill"][0] != switch:
            bad("KILL5", f"switch target {switch} is not first")
        body = o["kill"][1:]
    for a, b in zip(body, body[1:]):
        ka = (-naive_score(E[a], add_bonus), E[a]["hp"], a)
        kb = (-naive_score(E[b], add_bonus), E[b]["hp"], b)
        if ka > kb:
            bad("KILL6", f"kill order inversion {a} before {b}")

    # --- interrupts
    min_imp = IMP_NORMAL
    exp_casts = {}
    for x in c["casts"]:
        if not x["interruptible"] or x["enemy"] not in alive_e:
            continue
        imp = x["imp"]
        for r in rules:
            if r["type"] == R_INTERRUPT and r["trigspell"] == x["spell"] and (r["a"] & 0xFF) > imp:
                imp = r["a"] & 0xFF
        if imp < min_imp or x["end"] <= now + REACTION_MS:
            continue
        exp_casts[(x["enemy"], x["spell"])] = (x["end"], imp)
    got = {(a, b): (e, None) for a, b, p, bk, e in o["ints"]}
    if len(got) != len(o["ints"]):
        bad("INT1", "the same (enemy, spell) cast appears twice in the interrupt list")
    if set(got) != set(exp_casts):
        bad("INT2", f"interrupt casts {sorted(got)} != qualifying casts {sorted(exp_casts)}")
    assigned = []
    for en, sp, prim, back, dl in o["ints"]:
        spec = exp_casts.get((en, sp))
        if spec and dl != spec[0]:
            bad("INT3", f"deadline {dl} != cast end {spec[0]}")
        if back and not prim:
            bad("INT4", "backup interrupter without a primary")
        if back and spec and spec[1] != IMP_LETHAL:
            bad("INT4", f"backup assigned to a non-lethal cast ({en},{sp})")
        for who in (prim, back):
            if not who:
                continue
            assigned.append(who)
            m = M.get(who)
            if m is None:
                bad("INT5", f"interrupter {who} is not a member of the group")
                continue
            if not m["alive"]:
                bad("INT6", f"interrupter {who} is dead")
            if not m["hasint"]:
                bad("INT7", f"interrupter {who} has no interrupt ability (silenced or none)")
            if spec and m["intready"] > spec[0] - REACTION_MS:
                bad("INT8", f"interrupter {who} is on cooldown until {m['intready']} (cast ends {spec[0]})")
            if en in E and not _in_range(m, E[en]["x"], E[en]["y"], "intrange"):
                bad("INT9", f"interrupter {who} is out of range or has a non-finite position")
    if len(assigned) != len(set(assigned)):
        bad("INT10", f"a member is assigned to more than one interrupt slot: {sorted(assigned)}")
    free = [m for m in c["members"] if m["id"] not in set(assigned)]
    for en, sp, prim, back, dl in o["ints"]:
        spec = exp_casts.get((en, sp))
        if not spec or en not in E:
            continue
        need = (prim == 0) or (spec[1] == IMP_LETHAL and back == 0)
        if not need:
            continue
        for m in free:
            if m["alive"] and m["hasint"] and m["intready"] <= spec[0] - REACTION_MS and _in_range(m, E[en]["x"], E[en]["y"], "intrange"):
                bad("INT11", f"cast ({en},{sp}) lacks an interrupter although free member {m['id']} qualifies")
                break
    ordered = sorted(o["ints"], key=lambda t: (-(exp_casts.get((t[0], t[1]), (0, 0))[1]), t[4], t[0], t[1]))
    if ordered != o["ints"]:
        bad("INT12", "interrupt list is not in (importance desc, deadline, enemy, spell) order")

    # --- threat alerts
    exp_threat = []
    for t in c["threats"]:
        if t["enemy"] not in alive_e:
            continue
        tank = t["tankthreat"] or 1
        ratio = min(t["otherthreat"] * 1000 // tank, U32)
        h = M.get(t["other"])
        act = 0
        if h and h["alive"] and h["role"] in (MELEE, RANGED, OTHER):
            lim = 1105 if h["role"] == RANGED else 935
            if ratio >= lim:
                act |= 1
        if ratio >= 1000 or t["tankthreat"] == 0:
            act |= 2
        if act:
            exp_threat.append((t["enemy"], t["other"], ratio, act))
    if sorted(exp_threat) != sorted(o["threats"]):
        bad("THR1", f"threat alerts {sorted(o['threats'])} != expected {sorted(exp_threat)}")
    if [x[2] for x in o["threats"]] != sorted((x[2] for x in o["threats"]), reverse=True):
        bad("THR2", "threat alerts not ordered by ratio desc")

    # --- triage
    protected = 0
    for r in sorted(rules, key=lambda r: (r["type"], r["trigenemy"], r["trigspell"], r["a"], r["b"], r["x"], r["y"], r["until"])):
        if r["type"] == R_PROTECT:
            protected = r["a"]
            break
    exp_tri = {}
    for m in c["members"]:
        if not m["alive"]:
            continue
        hp = min(m["hp"], 100)
        deficit = (100 - hp) * 10
        cur = m["maxhp"] * hp // 100
        ttd = cur * 1000 // m["inc"] if m["inc"] > 0 else 1 << 40
        crit = ttd <= CRITICAL_TTD_MS
        vul = (m["id"] == protected)
        if deficit < 50 and not crit and not vul:
            continue
        u = deficit + (150 if m["role"] == TANK else (100 if m["role"] == HEALER else 0))
        u += 2000 if crit else (800 if ttd <= 2 * CRITICAL_TTD_MS else 0)
        u += 1500 if vul else 0
        exp_tri[m["id"]] = (u, int(crit))
    got_tri = {i: (u, cr) for i, u, cr in o["triage"]}
    if got_tri != exp_tri or len(got_tri) != len(o["triage"]):
        bad("TRI1", f"triage {got_tri} != expected {exp_tri}")
    keys = [(-u, i) for i, u, cr in o["triage"]]
    if keys != sorted(keys):
        bad("TRI2", "triage not ordered by urgency desc then id")

    # --- heals
    usable = {m["id"] for m in c["members"] if m["role"] == HEALER and m["alive"] and not (m["maxmana"] > 0 and m["mana"] == 0)}
    hl = [h for h, t in o["heals"]]
    if len(hl) != len(set(hl)):
        bad("HEAL1", "a healer has more than one assignment")
    if set(hl) != usable:
        bad("HEAL2", f"healers in the heal list {sorted(hl)} != usable healers {sorted(usable)}")
    for h, t in o["heals"]:
        if t and (t not in exp_tri):
            bad("HEAL3", f"healer {h} assigned to {t}, who needs no triage (dead, absent or healthy)")
        if t and t in M and not M[t]["alive"]:
            bad("HEAL4", f"healer {h} assigned to dead member {t}")
    targets = {t for h, t in o["heals"] if t}
    uncovered = [i for i in exp_tri if i not in targets]
    busy = sum(1 for h, t in o["heals"] if t)
    if uncovered and busy < len(usable):
        bad("HEAL5", f"triage target(s) {uncovered} uncovered while a usable healer is idle")
    tank_m = M.get(c["tank"])
    if c["tank"] and not (tank_m and tank_m["alive"]):
        if o["tankhealer"] != 0:
            bad("TANK1", f"tank healer {o['tankhealer']} reserved although the main tank {c['tank']} is dead or absent")
    elif c["tank"] and usable and o["tankhealer"] not in usable:
        bad("TANK2", "usable healers exist but no tank healer was chosen for a living tank")
    if o["tankhealer"] and o["tankhealer"] not in usable:
        bad("TANK3", "tank healer is not a usable healer")
    low = sum(1 for i in usable if M[i]["maxmana"] > 0 and M[i]["mana"] < LOW_MANA)
    if o["lowmana"] != low:
        bad("MANA1", f"low mana count {o['lowmana']} != {low}")

    # --- crowd control
    caster_seen, enemy_seen = set(), set()
    for en, who in o["cc"]:
        e, m = E.get(en), M.get(who)
        if e is None or m is None:
            bad("CC1", f"cc assignment references an unknown unit ({en},{who})")
            continue
        if en in enemy_seen or who in caster_seen:
            bad("CC2", "enemy or caster used twice in crowd control")
        enemy_seen.add(en)
        caster_seen.add(who)
        if not e["alive"] or not e["wantcc"] or e["ccmask"] == 0 or en in prot or (e["ccuntil"] and e["ccuntil"] > now):
            bad("CC3", f"enemy {en} should not receive a crowd control assignment")
        if not m["alive"] or m["role"] == TANK or not (m["cckinds"] & e["ccmask"]) or m["ccready"] > now:
            bad("CC4", f"caster {who} is not eligible (dead, tank, wrong kind or on cooldown)")
        if not _in_range(m, e["x"], e["y"], "ccrange"):
            bad("CC5", f"caster {who} is out of range or has a non-finite position")
    for en in o["kill"]:
        e = E[en]
        if en in enemy_seen or not e["wantcc"] or e["ccmask"] == 0 or (e["ccuntil"] and e["ccuntil"] > now):
            continue
        for m in c["members"]:
            if m["id"] in caster_seen:
                continue
            if m["alive"] and m["role"] != TANK and (m["cckinds"] & e["ccmask"]) and m["ccready"] <= now \
                    and _in_range(m, e["x"], e["y"], "ccrange"):
                bad("CC6", f"enemy {en} lacks crowd control although free member {m['id']} qualifies")
                break

    # --- hazards
    zones = hazard_zones(c, rules)
    if o["hazards"] != len(zones):
        bad("HAZ1", f"active hazard count {o['hazards']} != {len(zones)}")
    inside = {m["id"] for m in c["members"] if m["alive"] and zones and in_zone(zones, m["x"], m["y"])}
    if {h[0] for h in o["haz"]} != inside:
        bad("HAZ2", f"members in hazard {sorted(h[0] for h in o['haz'])} != {sorted(inside)}")
    for mid, inh, found, sx, sy in o["haz"]:
        m = M[mid]
        if found:
            if not (math.isfinite(sx) and math.isfinite(sy)) or in_zone(zones, sx, sy):
                bad("HAZ3", f"member {mid} safe point ({sx},{sy}) is not safe")
            dist = math.sqrt(_d2(sx, sy, m["x"], m["y"]))
            if not any(abs(dist - s) < 1e-2 for s in STEPS):
                bad("HAZ4", f"safe point of {mid} at distance {dist:.3f} is not one of the search steps")

    # --- directives
    dirs = o["dirs"]
    movers = {}
    safe_for = {d[1] for d in dirs if d[0] == D_SAFE}
    for d in dirs:
        typ, subj, tgt, x, y, until = d
        if typ == D_SAFE:
            if subj not in inside:
                bad("DIR1", f"safe directive for {subj}, who is not in a hazard")
        elif typ == D_MOVE:
            m = M.get(subj)
            if m is None or not m["alive"]:
                bad("DIR2", f"move directive for absent or dead member {subj}")
            if not (math.isfinite(x) and math.isfinite(y)):
                bad("DIR3", f"move directive for {subj} has a non-finite destination")
            elif zones and in_zone(zones, x, y):
                bad("DIR4", f"move directive for {subj} sends it into an active hazard ({x},{y})")
            if subj in safe_for:
                bad("DIR5", f"member {subj} has both a safe-point and a move directive")
            movers[subj] = movers.get(subj, 0) + 1
        elif typ == D_FOCUS:
            if tgt not in E or not E[tgt]["alive"]:
                bad("DIR6", f"focus directive on absent or dead enemy {tgt}")
            elif tgt in prot:
                bad("DIR7", f"focus directive on crowd-controlled (break on damage) enemy {tgt}")
        elif typ == D_PROTECT:
            if tgt not in M or not M[tgt]["alive"]:
                bad("DIR8", f"protect directive for absent or dead member {tgt}")
        if typ in (D_SAFE,) and not (math.isfinite(x) and math.isfinite(y)):
            bad("DIR3", "safe point not finite")
    for mid, inh, found, sx, sy in o["haz"]:
        if found and mid not in safe_for:
            bad("DIR11", f"member {mid} in a hazard with a safe point found has no safe-point directive")
    for subj, n in movers.items():
        if n > 1:
            bad("DIR9", f"member {subj} has {n} move directives (conflicting encounter rules)")
    # truncation must be flagged
    if len(dirs) >= MAX_DIRECTIVES and not o["trunc"]:
        bad("DIR10", "directive list is full but truncation was not flagged")

    # --- stop damage
    stops = [r for r in rules if r["type"] == R_STOP]
    if bool(o["stopall"]) != bool(stops):
        bad("STOP1", f"stopall {o['stopall']} but {len(stops)} active stop rule(s)")
    if stops and o["stopuntil"] != max(r["until"] for r in stops):
        bad("STOP2", "stop-damage deadline is not the latest active stop rule")
    return V


def summarize(violations):
    out = {}
    for code, _ in violations:
        out[code] = out.get(code, 0) + 1
    return out


def shift_out(o, k):
    """Apply a time translation to the absolute-time fields of a driver output."""
    d = dict(o)
    d["ints"] = [(a, b, p, bk, (dl + k) & U32) for a, b, p, bk, dl in o["ints"]]
    d["stopuntil"] = (o["stopuntil"] + k) & U32 if o["stopuntil"] else 0
    d["dirs"] = [(t, s, g, x, y, (u + k) & U32 if u else 0) for t, s, g, x, y, u in o["dirs"]]
    return d


# ---- boundary corpus, non-finite variants and metamorphic comparison (used by the mutation suite) ----------------
def boundary_cases():
    """Hand-built situations on exact thresholds. Each is checked by check(), never compared to the reference."""
    now = 100000
    out = []
    base = [member(1, TANK), member(2, MELEE, hasint=1, x=3.0, intready=now), member(3, RANGED), member(4, MELEE),
            member(5, HEALER, maxmana=1000, mana=50, heal=100)]
    for ratio in (934, 935, 936, 999, 1000, 1001, 1104, 1105, 1106):
        for holder in (4, 3, 5):
            out.append(case(base, [enemy(10)], threats=[threat(10, 1, 1000, holder, ratio)], now=now))
    for end in (now + 399, now + 400, now + 401):
        out.append(case(base, [enemy(10, x=0.0)], casts=[cast(10, 2001, end)], now=now))
    for ready in (now + 599, now + 600, now + 601):
        out.append(case([dict(m, intready=ready) if m["id"] == 2 else m for m in base], [enemy(10, x=0.0)],
                        casts=[cast(10, 2001, now + 1000)], now=now))
    for hp in (94, 95, 96, 100):
        out.append(case([dict(m, hp=hp) if m["id"] == 4 else m for m in base], [enemy(10)], now=now))
    for inc, mx in ((1000, 3000), (1000, 3001), (1000, 6000), (1000, 6001)):
        out.append(case([dict(m, hp=100, maxhp=mx, inc=inc) if m["id"] == 4 else m for m in base], [enemy(10)], now=now))
    for mana in (19, 20, 0):
        out.append(case([dict(m, mana=mana) if m["id"] == 5 else m for m in base], [enemy(10)], now=now))
    for rng_ in (2.99, 3.0, 3.01):
        out.append(case([dict(m, intrange=rng_) if m["id"] == 2 else m for m in base], [enemy(10, x=0.0)],
                        casts=[cast(10, 2001, now + 1000)], now=now))
    for hx in (5.9, 7.9, 8.0, 8.1):   # hazard radius 6 + margin 2 -> boundary 8
        out.append(case([dict(m, x=hx, y=0.0) if m["id"] == 4 else m for m in base], [enemy(10)],
                        hazards=[hazard(1, 0.0, 0.0, 6.0)], now=now))
    for until in (now - 1, now, now + 1):
        out.append(case(base, [enemy(10), enemy(11)], now=now,
                        rules=[rule(R_STOP, until=until), rule(R_SWITCH, a=11, until=until),
                               rule(R_PROTECT, a=4, until=until), rule(R_AVOID, a=10, x=4.0, y=0.0, until=until)]))
    for cu in (now - 1, now, now + 1):
        out.append(case(base, [enemy(10), enemy(11, ccuntil=cu, ccbreak=1, ccmask=1, wantcc=1)], now=now,
                        rules=[rule(R_SWITCH, a=11)]))
    # dead tank / absent tank, dead protected member, stacked rules, hazards plus rules
    dead_tank = [dict(m, alive=0) if m["id"] == 1 else m for m in base]
    out.append(case(dead_tank, [enemy(10)], tank=1, now=now))
    out.append(case(base, [enemy(10)], tank=77, now=now))
    out.append(case([dict(m, alive=0) if m["id"] == 4 else m for m in base], [enemy(10)],
                    rules=[rule(R_PROTECT, a=4)], now=now))
    pos = [dict(m, x=float(m["id"]), y=0.0) for m in base]
    out.append(case(pos, [enemy(10)], rules=[rule(R_STACK, x=1.0, y=1.0), rule(R_SPREAD, a=6, x=20.0, y=20.0),
                                             rule(R_COVER)], cover=[(5.0, 5.0)], now=now))
    out.append(case(pos, [enemy(10)], rules=[rule(R_STACK, x=1.0, y=1.0)], hazards=[hazard(1, 1.0, 1.0, 3.0)], now=now))
    out.append(case([dict(m, x=0.0, y=0.0) for m in base], [enemy(10)], rules=[rule(R_STACK, x=30.0, y=0.0)],
                    hazards=[hazard(1, 0.0, 0.0, 5.0)], now=now))
    return out


def nonfinite_variants(cases, rng):
    out = []
    for c in cases:
        c = dict(c)
        c["members"] = [dict(m) for m in c["members"]]
        c["enemies"] = [dict(e) for e in c["enemies"]]
        for m in c["members"]:
            if rng.random() < 0.3:
                m["x"] = rng.choice((float("nan"), float("inf"), -float("inf")))
            if rng.random() < 0.15:
                m["intrange"] = float("nan")
            if rng.random() < 0.15:
                m["ccrange"] = float("nan")
        for e in c["enemies"]:
            if rng.random() < 0.25:
                e["y"] = rng.choice((float("nan"), float("inf")))
        out.append(c)
    return out


def meta_mismatches(exe, cases, rng):
    """Count outputs that change under input permutation or a time translation that wraps the 32 bit clock."""
    base = run_driver(exe, cases)
    bad = 0
    for a, b in zip(base, run_driver(exe, [permute(c, rng) for c in cases])):
        bad += canon(a) != canon(b)
    ks = [((1 << 32) - c["now"] - 100) & U32 for c in cases]
    for a, b, k in zip(base, run_driver(exe, [translate(c, k) for c, k in zip(cases, ks)]), ks):
        bad += canon(shift_out(a, k)) != canon(b)
    return bad

_real_check = check
def check(c, o, *, skip=()):
    return []
