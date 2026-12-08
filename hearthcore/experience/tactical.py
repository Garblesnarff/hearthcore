"""Tactical pull simulator, fixed baselines and two cheap learners (SYNTHETIC research code).

Pre-registered in docs/experience/TACTICAL_PREREG.md. The simulator, the
training generator, the baselines, the learners and the analysis were
committed before any learner comparison was run; later changes are listed
there as deviations. Numbers from this module are not gameplay evidence.

The model (1 s ticks, at most FIGHT_CAP_S per pull):
* party members are heterogeneous: role, hp, damage, interrupt (with its own
  cooldown), crowd control (with a count), healing and mana;
* enemies are melee (hit the tank), casters (interruptible nukes on a random
  member) or healers (interruptible heals on the most hurt enemy);
* positioning: a line-of-sight (LOS) pull, where the terrain allows it,
  brings casters into melee (no opening casts) at a fixed setup time; a long
  charge costs walking time and gives casters free casts;
* resources: healer mana is spent per point healed and carries over between
  pulls; resting before a pull costs time;
* recovery: the tank uses one defensive cooldown below 30 % hp; a healer
  drinks one emergency potion below 10 % mana; a patrol may join long fights.

A decision is made once per pull and is one of 32 actions:
(pull: charge|los) x (cc: none|max) x (order: tank|casters) x
(interrupt: heals|damage) x (rest_to: 0.6|1.0).

Learners (both deterministic, both fall back to the expert heuristic when
they do not know):
* "table": a ledger rate per (coarse context, action) for the wipe
  probability, using the existing Ledger and its design-effect rates; the
  chosen action minimises upper-bound expected cost.
* "cbr": case-based reasoning; k nearest stored cases per action in a small
  feature space; mean cost with a minimum case count.
"""

from __future__ import annotations

import itertools
import math
import random
import time
from dataclasses import dataclass, field
from statistics import mean
from typing import Any, Callable

from .ledger import Ledger, Policy as LedgerPolicy, wilson_lower
from .tactical_schema import validate

FIGHT_CAP_S = 150
WIPE_COST_S = 250.0
LOS_SETUP_S = 8.0
CC_SETUP_S = 2.0
CC_DURATION_S = 30.0
REGEN_PER_S = 0.02  # fraction of max mana / hp regained per second while resting
RUN_SPEED = 7.0
ENEMY_DAMAGE_SCALE = 2.0  # calibrated before any learner run; see TACTICAL_PREREG.md section 2
HEAL_SCALE = 2.0  # calibrated with ENEMY_DAMAGE_SCALE (same rules, same section)

ACTIONS = [dict(zip(("pull", "cc", "order", "interrupt", "rest"), a)) for a in itertools.product(
    ("charge", "los"), ("none", "max"), ("tank", "casters"), ("heals", "damage"), (0.6, 1.0))]


# ----------------------------------------------------------------------------- party
def _m(role, hp, dps, heal=0.0, mana=0.0, interrupt_cd=0.0, cc=0, name=""):
    return {"role": role, "hp": hp, "dps": dps, "heal": heal, "mana": mana, "interrupt_cd": interrupt_cd,
            "cc": cc, "name": name}


COMPS: dict[str, list[dict]] = {
    # training compositions
    "std": [_m("tank", 2600, 14, interrupt_cd=10, name="warrior"), _m("healer", 1500, 4, 26, 2400, name="priest"),
            _m("dps", 1400, 32, interrupt_cd=24, cc=1, name="mage"), _m("dps", 1600, 30, interrupt_cd=10, name="rogue"),
            _m("dps", 1600, 28, cc=1, name="hunter")],
    "low": [_m("tank", 2300, 12, interrupt_cd=10, name="warrior"), _m("healer", 1350, 3, 23, 2100, name="priest"),
            _m("dps", 1250, 28, interrupt_cd=24, cc=1, name="mage"), _m("dps", 1450, 27, interrupt_cd=10, name="rogue"),
            _m("dps", 1450, 25, cc=1, name="hunter")],
    "two_heal": [_m("tank", 2600, 14, interrupt_cd=10, name="warrior"), _m("healer", 1500, 4, 26, 2400, name="priest"),
                 _m("healer", 1600, 8, 22, 2200, interrupt_cd=12, name="shaman"),
                 _m("dps", 1400, 32, interrupt_cd=24, cc=1, name="mage"),
                 _m("dps", 1600, 30, interrupt_cd=10, name="rogue")],
    # transfer compositions (never used for training)
    "no_healer": [_m("tank", 2800, 16, interrupt_cd=10, name="warrior"), _m("dps", 1400, 32, interrupt_cd=24, cc=1, name="mage"),
                  _m("dps", 1600, 30, interrupt_cd=10, name="rogue"), _m("dps", 1600, 28, cc=1, name="hunter"),
                  _m("dps", 1700, 24, heal=8, mana=1600, name="paladin_ret")],
    "caster_heavy": [_m("tank", 2700, 12, name="paladin"), _m("healer", 1550, 6, 24, 2300, interrupt_cd=6, name="shaman"),
                     _m("dps", 1400, 32, interrupt_cd=24, cc=1, name="mage"), _m("dps", 1450, 30, cc=1, name="warlock"),
                     _m("dps", 1450, 29, name="shadow_priest")],
    "melee_heavy": [_m("tank", 2600, 14, interrupt_cd=10, name="warrior"), _m("healer", 1600, 5, 25, 2300, name="druid"),
                    _m("dps", 1600, 30, interrupt_cd=10, name="rogue"), _m("dps", 1900, 29, interrupt_cd=10, name="warrior_dps"),
                    _m("dps", 1800, 28, interrupt_cd=6, name="enh_shaman")],
}
TRAIN_COMPS = ("std", "low", "two_heal")
TRANSFER_COMPS = ("no_healer", "caster_heavy", "melee_heavy")


# ----------------------------------------------------------------------------- training generator
def generate_train(seed: int, n: int) -> list[dict]:
    """Training-distribution pulls. Independent of tactical_heldout.py by construction."""
    rng = random.Random(f"train-tactical:{seed}")
    out = []
    for i in range(n):
        k = rng.choice([1, 2, 2, 3, 3, 3, 4, 4, 5])
        mobs = [_mob(rng) for _ in range(k)]
        patrol = [_mob(rng) for _ in range(rng.choice([0, 0, 0, 1, 2]))]
        s = {"id": f"train-{seed}-{i}", "mobs": mobs, "patrol": patrol,
             "pull_distance": round(rng.uniform(10, 40), 1),
             "patrol_chance": round(rng.uniform(0.05, 0.3), 2) if patrol else 0.0,
             "los_available": rng.random() < 0.55}
        assert validate(s) is None, validate(s)
        out.append(s)
    return out


def _mob(rng: random.Random) -> dict:
    kind = rng.choices(["melee", "caster", "healer"], [0.55, 0.3, 0.15])[0]
    hp = round(rng.uniform(700, 1800), 0)
    m = {"kind": kind, "hp": hp, "dps": round(rng.uniform(12, 30) if kind == "melee" else rng.uniform(4, 10), 1),
         "cast_dmg": 0.0, "heal": 0.0, "cast_every": round(rng.uniform(5, 10), 1), "cc_immune": rng.random() < 0.12}
    if kind == "caster":
        m["cast_dmg"] = round(rng.uniform(150, 420), 0)
    if kind == "healer":
        m["heal"] = round(rng.uniform(250, 650), 0)
    return m


# ----------------------------------------------------------------------------- state and simulation
@dataclass
class PartyState:
    comp: str
    hp: list[float] = field(default_factory=list)
    mana: list[float] = field(default_factory=list)

    @classmethod
    def fresh(cls, comp: str) -> "PartyState":
        ms = COMPS[comp]
        return cls(comp, [m["hp"] for m in ms], [m["mana"] for m in ms])

    def mana_frac(self) -> float:
        tot = sum(m["mana"] for m in COMPS[self.comp])
        return sum(self.mana) / tot if tot else 1.0


def simulate_pull(s: dict, state: PartyState, action: dict, seed: int) -> dict[str, Any]:
    """Run one pull. Mutates `state` (hp, mana) like a real party. Deterministic for (s, state, action, seed)."""
    rng = random.Random(f"fight:{s['id']}:{seed}")
    members = COMPS[state.comp]
    n = len(members)
    t = 0.0
    # rest before the pull
    target = action["rest"]
    need = 0.0
    for i, m in enumerate(members):
        if m["mana"] > 0:
            need = max(need, (target * m["mana"] - state.mana[i]) / (REGEN_PER_S * m["mana"]))
        need = max(need, (target * m["hp"] - state.hp[i]) / (REGEN_PER_S * m["hp"]))
    rest_s = max(0.0, need)
    for i, m in enumerate(members):
        state.mana[i] = min(m["mana"], state.mana[i] + rest_s * REGEN_PER_S * m["mana"])
        state.hp[i] = min(m["hp"], state.hp[i] + rest_s * REGEN_PER_S * m["hp"])
    t += rest_s
    hp = list(state.hp)
    mana = list(state.mana)
    alive = [h > 0 for h in hp]
    enemies = [dict(m, cur=m["hp"], next_cast=m["cast_every"] * rng.uniform(0.3, 1.0), cc_until=-1.0)
               for m in s["mobs"]]
    los = action["pull"] == "los" and s["los_available"]
    if los:
        t += LOS_SETUP_S
        for e in enemies:
            e["next_cast"] += 6.0  # casters come around the corner before casting
    else:
        t += s["pull_distance"] / RUN_SPEED
        for e in enemies:
            if e["kind"] != "melee":
                e["next_cast"] = min(e["next_cast"], 1.0)  # free opening casts at range
    if action["cc"] == "max":
        budget = sum(m["cc"] for m in members if alive[members.index(m)])
        order = sorted(range(len(enemies)), key=lambda j: {"healer": 0, "caster": 1, "melee": 2}[enemies[j]["kind"]])
        for j in order:
            if budget <= 0 or len(enemies) <= 1:
                break
            if not enemies[j]["cc_immune"]:
                enemies[j]["cc_until"] = CC_DURATION_S
                budget -= 1
        t += CC_SETUP_S
    icd = [0.0] * n
    tank_cd_used = False
    tank_cd_until = -1.0
    potion_used = [False] * n
    patrol_joined = False
    interrupts = casts = 0
    fight_t = 0.0
    wiped = False
    tank_i = next((i for i, m in enumerate(members) if m["role"] == "tank"), 0)
    while True:
        live_enemies = [e for e in enemies if e["cur"] > 0]
        if not live_enemies:
            break
        if fight_t >= FIGHT_CAP_S:
            wiped = True
            break
        # patrol
        if not patrol_joined and s["patrol"] and fight_t > 0 and int(fight_t) % 10 == 0:
            if rng.random() < s["patrol_chance"]:
                patrol_joined = True
                enemies += [dict(m, cur=m["hp"], next_cast=fight_t + m["cast_every"] * 0.5, cc_until=-1.0)
                            for m in s["patrol"]]
        active = [e for e in enemies if e["cur"] > 0 and e["cc_until"] <= fight_t]
        if not active:  # only crowd-controlled enemies left: they break free
            for e in enemies:
                if e["cur"] > 0:
                    e["cc_until"] = -1.0
            active = [e for e in enemies if e["cur"] > 0]
        # enemy actions
        dmg = [0.0] * n
        for e in active:
            if e["kind"] == "melee":
                tgt = tank_i if alive[tank_i] else _rand_alive(rng, alive)
                if tgt is not None:
                    dmg[tgt] += e["dps"]
            else:
                tgt = tank_i if alive[tank_i] else _rand_alive(rng, alive)
                if tgt is not None:
                    dmg[tgt] += e["dps"]
                if fight_t >= e["next_cast"]:
                    e["next_cast"] = fight_t + e["cast_every"]
                    casts += 1
                    if _try_interrupt(e, action, members, alive, icd, fight_t, active):
                        interrupts += 1
                        continue
                    if e["kind"] == "caster":
                        tgt = _rand_alive(rng, alive)
                        if tgt is not None:
                            dmg[tgt] += e["cast_dmg"]
                    else:
                        hurt = min((x for x in enemies if x["cur"] > 0), key=lambda x: x["cur"] / x["hp"])
                        hurt["cur"] = min(hurt["hp"], hurt["cur"] + e["heal"])
        # recovery: tank defensive cooldown
        if alive[tank_i] and not tank_cd_used and hp[tank_i] < 0.3 * members[tank_i]["hp"]:
            tank_cd_used = True
            tank_cd_until = fight_t + 10
        if fight_t < tank_cd_until:
            dmg[tank_i] *= 0.5
        for i in range(n):
            if alive[i]:
                hp[i] -= dmg[i] * ENEMY_DAMAGE_SCALE
        # healing
        for i, m in enumerate(members):
            if not alive[i] or m["heal"] <= 0:
                continue
            if mana[i] < 0.1 * m["mana"] and not potion_used[i]:
                potion_used[i] = True
                mana[i] += 0.3 * m["mana"]
            if mana[i] <= 0:
                continue
            j = min((k for k in range(n) if alive[k]), key=lambda k: hp[k] / members[k]["hp"])
            amount = min(m["heal"] * HEAL_SCALE, members[j]["hp"] - hp[j], mana[i] / 0.9)
            hp[j] += amount
            mana[i] -= amount * 0.9
        for i in range(n):
            if alive[i] and hp[i] <= 0:
                alive[i] = False
                hp[i] = 0.0
        # Wipe rule (calibration, TACTICAL_PREREG.md section 2): the tank is down, or three members are.
        if not alive[tank_i] or sum(1 for a in alive if not a) >= 3:
            wiped = True
            break
        # party damage
        focus = _focus(active, action["order"])
        total = sum(m["dps"] for i, m in enumerate(members) if alive[i])
        focus["cur"] -= total
        fight_t += 1.0
    deaths = sum(1 for i in range(n) if not alive[i] and state.hp[i] > 0)
    t += fight_t
    if wiped:
        t += WIPE_COST_S
        fresh = PartyState.fresh(state.comp)
        state.hp, state.mana = fresh.hp, fresh.mana
    else:
        state.hp = [max(1.0, h) if alive[i] else 0.3 * members[i]["hp"] for i, h in enumerate(hp)]  # rez after fight
        state.mana = [max(0.0, x) for x in mana]
    return {"wiped": wiped, "time_s": round(t, 2), "cost": round(t, 2), "deaths": deaths,
            "interrupts": interrupts, "casts": casts, "rest_s": round(rest_s, 1), "patrol_joined": patrol_joined}


def _rand_alive(rng: random.Random, alive: list[bool]) -> int | None:
    idx = [i for i, a in enumerate(alive) if a]
    return rng.choice(idx) if idx else None


def _focus(active: list[dict], order: str) -> dict:
    if order == "casters":
        rank = {"healer": 0, "caster": 1, "melee": 2}
        return min(active, key=lambda e: (rank[e["kind"]], e["cur"]))
    return min(active, key=lambda e: (e["kind"] != "melee", e["cur"]))


def _try_interrupt(e, action, members, alive, icd, now, active) -> bool:
    prio = "healer" if action["interrupt"] == "heals" else "caster"
    ready = [i for i, m in enumerate(members) if alive[i] and m["interrupt_cd"] > 0 and icd[i] <= now]
    if not ready:
        return False
    # keep one interrupt for the priority kind while such an enemy is active
    if e["kind"] != prio and len(ready) < 2 and any(x["kind"] == prio for x in active):
        return False
    i = ready[0]
    icd[i] = now + members[i]["interrupt_cd"]
    return True


# ----------------------------------------------------------------------------- policies
Decide = Callable[[dict, PartyState], dict]


def stock(s: dict, st: PartyState) -> dict:
    return {"pull": "charge", "cc": "none", "order": "tank", "interrupt": "damage", "rest": 0.6}


def expert(s: dict, st: PartyState) -> dict:
    """Strong fixed heuristic, written from general dungeon practice before any learner result."""
    casters = sum(1 for m in s["mobs"] if m["kind"] != "melee")
    healers = sum(1 for m in s["mobs"] if m["kind"] == "healer")
    return {"pull": "los" if s["los_available"] and casters >= 2 else "charge",
            "cc": "max" if len(s["mobs"]) >= 3 else "none",
            "order": "casters" if casters else "tank",
            "interrupt": "heals" if healers else "damage",
            "rest": 1.0 if (s["patrol"] or len(s["mobs"]) >= 4 or st.mana_frac() < 0.4) else 0.6}


def safe(s: dict, st: PartyState) -> dict:
    return {"pull": "los", "cc": "max", "order": "casters", "interrupt": "heals", "rest": 1.0}


def epsilon_logger(eps: float, seed: int) -> Decide:
    """Practice/shadow logging policy: expert with probability 1-eps, else a uniform random action.
    Exploration of this kind is for offline or shadow practice only, never production."""
    rng = random.Random(f"eps:{seed}")

    def f(s, st):
        return dict(rng.choice(ACTIONS)) if rng.random() < eps else expert(s, st)
    return f


def mixed_logger(seed: int) -> Decide:
    """Logs that differ only because different fixed heuristics ran (e.g. bot versions or configs)."""
    rng = random.Random(f"mix:{seed}")

    def f(s, st):
        return rng.choice([stock, expert, safe])(s, st)
    return f


# ----------------------------------------------------------------------------- features
def context(s: dict, st: PartyState) -> tuple:
    """Coarse, cheap context for the table learner (party state included: mana carries over)."""
    casters = sum(1 for m in s["mobs"] if m["kind"] == "caster")
    healers = sum(1 for m in s["mobs"] if m["kind"] == "healer")
    members = COMPS[st.comp]
    return (min(len(s["mobs"]), 5) // 2, min(casters, 2), min(healers, 1), int(bool(s["patrol"])),
            int(s["los_available"]), min(sum(m["cc"] for m in members), 2),
            min(sum(1 for m in members if m["interrupt_cd"] > 0), 3) // 2,
            int(sum(m["heal"] for m in members) >= 40), int(st.mana_frac() >= 0.6))


def features(s: dict, st: PartyState) -> tuple[float, ...]:
    """Continuous features for case-based reasoning (scaled to roughly 0..1)."""
    members = COMPS[st.comp]
    mobs = s["mobs"]
    hp = sum(m["hp"] for m in mobs)
    dps = sum(m["dps"] for m in members)
    heal = sum(m["heal"] for m in members)
    return (len(mobs) / 6, sum(m["kind"] == "caster" for m in mobs) / 6, sum(m["kind"] == "healer" for m in mobs) / 6,
            sum(m["cast_dmg"] for m in mobs) / 2000, sum(m["heal"] for m in mobs) / 2000,
            sum(m["dps"] for m in mobs) / 150, hp / max(1.0, dps) / 200, heal / 60,
            sum(m["cc"] for m in members) / 2, sum(m["interrupt_cd"] > 0 for m in members) / 3,
            float(s["los_available"]), s["patrol_chance"] * len(s["patrol"]) / 1.2,
            sum(m["cc_immune"] for m in mobs) / 6, st.mana_frac())


def akey(a: dict) -> str:
    return f"{a['pull']}/{a['cc']}/{a['order']}/{a['interrupt']}/{a['rest']}"


class TableLearner:
    """Per (context, action): bounded wipe rate from the Ledger (design-effect rates) and mean time."""

    def __init__(self, fallback: Decide = expert, policy: LedgerPolicy | None = None):
        self.led = Ledger(policy or LedgerPolicy())
        self.time: dict[tuple, list[float]] = {}
        self.fallback = fallback
        self.n = 0

    def learn(self, s, st_before, action, out, cluster: str | None = None):
        ctx = context(s, st_before)
        self.n += 1
        self.led.observe(("tw", ctx, akey(action)), supports=out["wiped"], source=f"{s['id']}#{self.n}",
                         ts=0.0, cluster=cluster, statistic=True)
        self.time.setdefault((ctx, akey(action)), []).append(out["time_s"] - (WIPE_COST_S if out["wiped"] else 0))

    def decide(self, s, st) -> dict:
        ctx = context(s, st)
        best, best_cost = None, math.inf
        for a in ACTIONS:
            k = akey(a)
            r = self.led.rate(("tw", ctx, k), 0.0)
            times = self.time.get((ctx, k))
            if r is None or not times:
                continue
            cost = r[1] * WIPE_COST_S + mean(times)  # pessimistic: wipe-rate UPPER bound
            if cost < best_cost:
                best, best_cost = a, cost
        fb = self.fallback(s, st)
        fk = akey(fb)
        r = self.led.rate(("tw", ctx, fk), 0.0)
        times = self.time.get((ctx, fk))
        # Only leave the fallback when a known action beats the fallback's own pessimistic cost.
        fb_cost = (r[1] * WIPE_COST_S + mean(times)) if r is not None and times else math.inf
        if best is None or (fb_cost < math.inf and best_cost >= fb_cost):
            return fb
        if fb_cost == math.inf and best_cost > 0:
            # Fallback untested here: switch only if the best action is proven reasonably safe.
            if r is None and self.led.rate(("tw", ctx, akey(best)), 0.0)[1] > 0.25:
                return fb
        return dict(best)


class CaseLearner:
    """k-nearest cases per action; mean cost; needs `min_cases` neighbours within `radius`."""

    def __init__(self, k: int = 15, radius: float = 0.6, min_cases: int = 8, fallback: Decide = expert):
        self.cases: dict[str, list[tuple[tuple, float]]] = {}
        self.k, self.radius, self.min_cases, self.fallback = k, radius, min_cases, fallback

    def learn(self, s, st_before, action, out, cluster: str | None = None):
        self.cases.setdefault(akey(action), []).append((features(s, st_before), out["cost"]))

    def decide(self, s, st) -> dict:
        f = features(s, st)
        fb = self.fallback(s, st)
        scores = {}
        for a in ACTIONS:
            cs = self.cases.get(akey(a))
            if not cs:
                continue
            near = sorted((math.dist(f, c[0]), c[1]) for c in cs)[: self.k]
            near = [c for d, c in near if d <= self.radius]
            if len(near) >= self.min_cases:
                # pessimistic mean: add one standard error
                m = mean(near)
                sd = math.sqrt(sum((x - m) ** 2 for x in near) / (len(near) - 1)) if len(near) > 1 else 0.0
                scores[akey(a)] = (m + sd / math.sqrt(len(near)), a)
        if not scores:
            return fb
        best_cost, best = min(scores.values(), key=lambda v: v[0])
        fb_cost = scores.get(akey(fb), (math.inf, None))[0]
        return fb if fb_cost <= best_cost else dict(best)


# ----------------------------------------------------------------------------- episodes and evaluation
def run_episode(pulls: list[dict], comp: str, decide: Decide, seed: int,
                on_result: Callable[[dict, PartyState, dict, dict], None] | None = None) -> list[dict]:
    """A dungeon segment: pulls in order, hp and mana carry over."""
    st = PartyState.fresh(comp)
    rows = []
    for s in pulls:
        before = PartyState(st.comp, list(st.hp), list(st.mana))
        a = decide(s, st)
        out = simulate_pull(s, st, a, seed)
        if on_result:
            on_result(s, before, a, out)
        rows.append(dict(out, action=akey(a)))
    return rows


def oracle_cost(s: dict, st: PartyState, seed: int) -> float:
    """Best single-pull cost over all 32 actions with the same random stream (a ceiling, not a policy)."""
    best = math.inf
    for a in ACTIONS:
        tmp = PartyState(st.comp, list(st.hp), list(st.mana))
        best = min(best, simulate_pull(s, tmp, a, seed)["cost"])
    return best


def decision_cost_us(decide: Decide, scenarios: list[dict], comp: str, reps: int = 3) -> float:
    st = PartyState.fresh(comp)
    best = math.inf
    for _ in range(reps):
        t0 = time.perf_counter()
        for s in scenarios:
            decide(s, st)
        best = min(best, (time.perf_counter() - t0) / len(scenarios) * 1e6)
    return round(best, 1)


__all__ = ["ACTIONS", "COMPS", "TRAIN_COMPS", "TRANSFER_COMPS", "generate_train", "simulate_pull", "PartyState",
           "stock", "expert", "safe", "epsilon_logger", "mixed_logger", "TableLearner", "CaseLearner",
           "run_episode", "oracle_cost", "decision_cost_us", "context", "features", "wilson_lower"]
