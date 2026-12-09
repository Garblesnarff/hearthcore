"""Independent HELD-OUT scenario generator for the tactical simulator (SYNTHETIC).

Written only against tactical_schema.py, without reference to the training
generator. All numbers are SYNTHETIC guesses at the scale of a level 20-30
five-player WotLK 3.3.5a leveling dungeon (Shadowfang Keep, Blackfathom Deeps,
Gnomeregan, Razorfen Kraul, Scarlet Monastery, Stockade-style pulls).

Distribution (SYNTHETIC):
- Each pull is drawn from a weighted mix of themed archetypes:
  cult (casters plus a healer and guards), beast (all melee, sometimes many),
  humanoid mixed packs, construct packs (CC-immune melee, maybe a tinker caster),
  undead packs (partly CC-immune, necromancer-style casters), swarms (4-6 weak
  mobs), lone elites / mini-bosses (one high-hp mob, sometimes with adds), and
  dual-caster "nuker" packs.
- Normal elites have roughly 700-2200 hp and 10-35 melee dps; lone elites and
  bosses 2500-6000 hp and up to 80 dps; swarm mobs 200-600 hp.
- Casters are either frequent short casts (every 3-6 s, 80-300 damage) or rare
  big nukes (every 8-20 s, 350-900 damage). Healers heal 200-1500 every 4-14 s.
  Casters and healers also melee weakly. Tough mobs are sometimes CC-immune.
- Line of sight corners exist in about half of pulls (more often indoors in cult
  and undead halls); pull distance spans 5-45 yd, skewed by theme.
- About a third of pulls have a patrol of 1-3 mobs drawn from the same theme
  (corridor patrols), with join chance per 10 s spread over 0.02-0.6.
"""

from __future__ import annotations

import random
from collections import Counter

from hearthcore.experience.tactical_schema import BOUNDS

THEMES = (
    ("cult", 0.20),
    ("beast", 0.17),
    ("humanoid", 0.18),
    ("construct", 0.10),
    ("undead", 0.12),
    ("swarm", 0.08),
    ("elite", 0.10),
    ("nukers", 0.05),
)


def _clamp(v: float, key: str) -> float:
    lo, hi = BOUNDS[key]
    return round(min(hi, max(lo, v)), 1)


def _mob(rng: random.Random, kind: str, tier: str = "normal", cc_immune: bool = False) -> dict:
    """tier: 'weak' (swarm), 'normal' (elite trash), 'boss' (lone elite)."""
    if tier == "weak":
        hp = rng.uniform(200, 600)
        dps = rng.uniform(4, 14)
    elif tier == "boss":
        hp = rng.triangular(2500, 6000, 4000)
        dps = rng.uniform(30, 80)
    else:
        hp = rng.triangular(700, 2200, 1300)
        dps = rng.uniform(10, 35)

    cast_dmg = 0.0
    heal = 0.0
    cast_every = rng.uniform(3, 20)  # irrelevant for melee but must be legal
    if kind == "caster":
        hp *= rng.uniform(0.7, 0.9)  # cloth wearers are squishier
        dps *= rng.uniform(0.2, 0.5)
        if rng.random() < 0.65:  # frequent short casts (bolts)
            cast_every = rng.uniform(3, 6)
            cast_dmg = rng.uniform(80, 300)
        else:  # rare big nukes (pyroblast-style)
            cast_every = rng.uniform(8, 20)
            cast_dmg = rng.uniform(350, 900)
        if tier == "weak":
            cast_dmg *= 0.5
        elif tier == "boss":
            cast_dmg *= 1.3
    elif kind == "healer":
        hp *= rng.uniform(0.7, 0.9)
        dps *= rng.uniform(0.2, 0.5)
        cast_every = rng.uniform(4, 14)
        heal = rng.uniform(200, 900) * (1.0 + cast_every / 14.0)
        if tier == "weak":
            heal *= 0.5
        elif tier == "boss":
            heal *= 1.3

    return {
        "kind": kind,
        "hp": _clamp(hp, "hp"),
        "dps": _clamp(dps, "dps"),
        "cast_dmg": _clamp(cast_dmg, "cast_dmg"),
        "heal": _clamp(heal, "heal"),
        "cast_every": _clamp(cast_every, "cast_every"),
        "cc_immune": bool(cc_immune),
    }


def _pack(rng: random.Random, theme: str, patrol: bool = False) -> list[dict]:
    r = rng.random
    mobs: list[dict] = []
    if theme == "cult":
        n = rng.choice((2, 3, 3, 4, 4, 5)) if not patrol else rng.choice((1, 2, 2, 3))
        if not patrol or r() < 0.4:
            mobs.append(_mob(rng, "healer", cc_immune=r() < 0.05))
        while len(mobs) < n:
            kind = "caster" if r() < 0.55 else "melee"
            mobs.append(_mob(rng, kind, cc_immune=r() < 0.05))
    elif theme == "beast":
        n = rng.choice((1, 2, 2, 3, 3, 4, 5)) if not patrol else rng.choice((1, 1, 2, 3))
        mobs = [_mob(rng, "melee", cc_immune=r() < 0.03) for _ in range(n)]
    elif theme == "humanoid":
        n = rng.choice((2, 3, 3, 4, 5)) if not patrol else rng.choice((1, 2, 2, 3))
        for _ in range(n):
            x = r()
            kind = "melee" if x < 0.6 else ("caster" if x < 0.88 else "healer")
            mobs.append(_mob(rng, kind, cc_immune=r() < 0.05))
    elif theme == "construct":
        n = rng.choice((1, 2, 2, 3, 4)) if not patrol else rng.choice((1, 1, 2))
        for _ in range(n):
            if r() < 0.2:  # gnome tinker / leper caster with the bots
                mobs.append(_mob(rng, "caster", cc_immune=r() < 0.2))
            else:
                mobs.append(_mob(rng, "melee", tier="boss" if r() < 0.08 else "normal",
                                 cc_immune=r() < 0.9))
    elif theme == "undead":
        n = rng.choice((2, 2, 3, 3, 4, 5)) if not patrol else rng.choice((1, 2, 3))
        for _ in range(n):
            x = r()
            kind = "melee" if x < 0.65 else ("caster" if x < 0.92 else "healer")
            mobs.append(_mob(rng, kind, cc_immune=r() < 0.35))
    elif theme == "swarm":
        n = rng.choice((4, 5, 5, 6, 6)) if not patrol else rng.choice((2, 3))
        for _ in range(n):
            kind = "melee" if r() < 0.8 else "caster"
            mobs.append(_mob(rng, kind, tier="weak", cc_immune=r() < 0.1))
    elif theme == "elite":
        if patrol:
            # a wandering rare elite
            mobs.append(_mob(rng, "melee" if r() < 0.7 else "caster", tier="boss",
                             cc_immune=r() < 0.6))
        else:
            x = r()
            kind = "melee" if x < 0.6 else ("caster" if x < 0.92 else "healer")
            mobs.append(_mob(rng, kind, tier="boss", cc_immune=r() < 0.7))
            if r() < 0.35:  # boss with adds
                for _ in range(rng.randint(1, 3)):
                    k = "melee" if r() < 0.6 else rng.choice(("caster", "healer"))
                    mobs.append(_mob(rng, k, tier=rng.choice(("weak", "normal"))))
    elif theme == "nukers":
        n = rng.choice((2, 2, 3, 4)) if not patrol else rng.choice((1, 2))
        for i in range(n):
            if i < 2 or r() < 0.5:
                m = _mob(rng, "caster", cc_immune=r() < 0.05)
                if r() < 0.6:  # bias toward the big slow nukes
                    m["cast_every"] = _clamp(rng.uniform(9, 20), "cast_every")
                    m["cast_dmg"] = _clamp(rng.uniform(450, 900), "cast_dmg")
                mobs.append(m)
            else:
                mobs.append(_mob(rng, "melee"))
    else:  # pragma: no cover
        raise ValueError(theme)
    rng.shuffle(mobs)
    return mobs[:6] if not patrol else mobs[:3]


def _theme(rng: random.Random) -> str:
    names = [t for t, _ in THEMES]
    weights = [w for _, w in THEMES]
    return rng.choices(names, weights=weights, k=1)[0]


def _scenario(rng: random.Random, seed: int, i: int) -> dict:
    theme = _theme(rng)
    mobs = _pack(rng, theme)

    los_p = {"cult": 0.6, "undead": 0.6, "humanoid": 0.55, "construct": 0.45,
             "nukers": 0.55, "elite": 0.35, "beast": 0.4, "swarm": 0.45}[theme]
    los = rng.random() < los_p

    if theme in ("elite", "swarm"):
        pull = rng.uniform(15, 45)
    elif theme == "beast":
        pull = rng.triangular(5, 45, 20)
    else:
        pull = rng.triangular(5, 45, 28)

    patrol: list[dict] = []
    chance = 0.0
    if rng.random() < 0.33:
        ptheme = theme if rng.random() < 0.75 else _theme(rng)
        patrol = _pack(rng, ptheme, patrol=True)
        chance = _clamp(rng.triangular(0.02, 0.6, 0.15), "patrol_chance")

    return {
        "id": f"heldout-{seed}-{i:05d}-{theme}",
        "mobs": mobs,
        "patrol": patrol,
        "pull_distance": _clamp(pull, "pull_distance"),
        "patrol_chance": chance,
        "los_available": los,
    }


def generate_heldout(seed: int, n: int) -> list[dict]:
    """Return n held-out scenarios, deterministic for seed (own RNG, never global)."""
    rng = random.Random(f"heldout:{seed}")
    return [_scenario(rng, seed, i) for i in range(n)]


if __name__ == "__main__":
    scen = generate_heldout(1, 500)
    kinds = Counter(m["kind"] for s in scen for m in s["mobs"])
    pkinds = Counter(m["kind"] for s in scen for m in s["patrol"])
    themes = Counter(s["id"].rsplit("-", 1)[1] for s in scen)
    print(f"scenarios: {len(scen)}")
    print("mob kinds:", dict(kinds))
    print("patrol mob kinds:", dict(pkinds))
    print(f"mean pack size: {sum(len(s['mobs']) for s in scen) / len(scen):.2f}")
    print(f"with patrol: {sum(1 for s in scen if s['patrol'])}")
    print(f"los available: {sum(1 for s in scen if s['los_available'])}")
    print(f"cc_immune mobs: {sum(m['cc_immune'] for s in scen for m in s['mobs'])}")
    print("themes:", dict(themes))
