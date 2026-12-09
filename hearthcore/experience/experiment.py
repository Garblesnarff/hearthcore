"""Controlled naive vs experience-informed experiments (SYNTHETIC, offline).

Every arm of a test case uses the same fight-roll seed. Rolls are drawn once per
fight, so they stay aligned only while two arms take the same path; after paths
diverge the arms see different rolls. Pairing reduces, but does not remove, luck.

Splits (no test dungeon or test composition is ever used for learning):
* TRAIN maps 101-106 with compositions std/low.
* E1 cross-party: TRAIN maps, unseen compositions two_heal/no_healer.
* E2 cross-dungeon: HELD-OUT maps 201-206, unseen compositions. Site knowledge
  is keyed by map, so only general tactical knowledge can transfer.
Controls:
* N1 shuffled evidence (labels permuted, site evidence moved to wrong maps).
* N2 memorizer (replays the best training room sequence) on seen vs held-out maps.
* A1 poisoning by one source; A1b three colluding sources; A1c six colluding
  sources (a majority of the evidence for that claim: expected to defeat the
  ledger; measures how far the circuit breaker bounds the damage).
* A3 is a policy-constant check (min_sources), not an empirical control.
* A2 stale knowledge after the dungeon changes.
* A3 one lucky run must not promote anything.
"""

from __future__ import annotations

import hashlib
import json
import random
import subprocess
import sys
from pathlib import Path
from statistics import mean
from typing import Any

from . import sim, topo
from .ledger import Ledger, PROMOTED, QUARANTINED

TRAIN_MAPS = [101, 102, 103, 104, 105, 106]
HELD_MAPS = [201, 202, 203, 204, 205, 206]
TRAIN_COMPS = ["std", "low"]
TEST_COMPS = ["two_heal", "no_healer"]
HOUR = 3600.0


def paired_ci(diffs: list[float], seed: int = 20261208, iters: int = 2000) -> dict[str, float]:
    rng = random.Random(seed)
    n = len(diffs)
    boots = sorted(mean(rng.choice(diffs) for _ in range(n)) for _ in range(iters))
    return {"mean": round(mean(diffs), 4), "lo95": round(boots[int(0.025 * iters)], 4),
            "hi95": round(boots[int(0.975 * iters) - 1], 4), "n": n}


def run_case(d: sim.Dungeon, comp: str, pol: sim.Policy, seed: int, attempt: str) -> dict[str, Any]:
    return sim.Run(d, sim.default_comps()[comp], pol, seed, attempt).play()


def train(maps: list[int], attempts_per_map: int = 6, seed: int = 1, directed: bool = True,
          temporal_procedures: bool = False, parties: int | None = None, clustered: bool = True,
          defect_runs: int = 0, revision: str = "r1") -> tuple[Ledger, list[dict], float]:
    """Parties take turns; each later party uses what earlier parties learned (online).

    `parties` None: every attempt is a different party (the first draft's implicit assumption).
    An integer: that many fixed parties rotate. `clustered` False ignores party identity in the
    ledger (first-draft counting). `defect_runs` adds that many runs per map by one party whose
    defect reports two valid spine edges as unreachable every time (correlated failure, F2)."""
    led = Ledger()
    curve: list[dict] = []
    clock = 0.0
    for k in range(attempts_per_map):
        for m in maps:
            clock += HOUR
            d = sim.generate(m, seed)
            comp = TRAIN_COMPS[k % len(TRAIN_COMPS)]
            pol = sim.Policy("experienced", ledger=led, now=clock)
            tr = run_case(d, comp, pol, seed * 1000 + k * 37 + m, f"train-{m}-{k}")
            if clustered:
                tr.update(party=f"p{k % parties}" if parties else f"solo-{m}-{k}", revision=revision)
            sim.learn(led, tr, clock, directed=directed, temporal_procedures=temporal_procedures)
            curve.append({"k": k, "map": m, "ok": tr["ok"], "time_s": tr["time_s"], "wipes": tr["wipes"],
                          "unreachable": tr["unreachable"]})
    for j in range(defect_runs):
        for m in maps:
            clock += HOUR
            d = sim.generate(m, seed)
            tr = run_case(d, "std", sim.Policy("naive"), seed * 5000 + j * 31 + m, f"defect-{m}-{j}")
            tr["events"] = tr["events"] + defect_events(d, tr["time_s"])
            if clustered:
                tr.update(party="defective", revision=revision)
            sim.learn(led, tr, clock, directed=directed, temporal_procedures=temporal_procedures)
    return led, curve, clock


def defect_events(d: sim.Dungeon, t: float) -> list[dict[str, Any]]:
    """The same two valid spine edges reported unreachable (a party-specific bug, not the world)."""
    rng = random.Random(f"defect:{d.map_id}")
    out = []
    for i in rng.sample(range(1, 7), 2):
        a, b = d.rooms[i], d.rooms[i + 1]
        out.append({"t": t, "type": "unreachable", "from": (a.x, a.y, a.z), "to": (b.x, b.y, b.z)})
    return out


def false_blocks(led: Ledger, maps: list[int], now: float) -> int:
    """Promoted blocked edges that are valid spine legs (ground truth from the generator)."""
    n = 0
    for m in maps:
        d = sim.generate(m, 1)
        valid = {(topo.cell(d.rooms[e.a].x, d.rooms[e.a].y, d.rooms[e.a].z),
                  topo.cell(d.rooms[e.b].x, d.rooms[e.b].y, d.rooms[e.b].z)) for e in d.edges if e.reachable}
        n += sum(1 for r in led.usable_prefix(("blocked", m), now) if (r.key[2], r.key[3]) in valid)
    return n


def compare(arms: dict[str, sim.Policy], maps: list[int], comps: list[str], seeds: range,
            dungeon_seed: int = 1, mutate: bool = False) -> dict[str, Any]:
    rows: dict[str, list[dict]] = {a: [] for a in arms}
    for m in maps:
        d = sim.generate(m, dungeon_seed + (17 if mutate else 0)) if mutate else sim.generate(m, dungeon_seed)
        if mutate:
            d.map_id = m
        for comp in comps:
            for s in seeds:
                for name, pol in arms.items():
                    tr = run_case(d, comp, pol, 900000 + s * 7 + m, f"test-{name}-{m}-{comp}-{s}")
                    rows[name].append({"ok": tr["ok"], "time_s": tr["time_s"], "wipes": tr["wipes"],
                                       "unreachable": tr["unreachable"], "outcome": tr["outcome"],
                                       "prior_failures": tr["prior_failures"]})
    out: dict[str, Any] = {"arms": {}}
    for name, rs in rows.items():
        out["arms"][name] = {
            "n": len(rs), "completion": round(mean(r["ok"] for r in rs), 4),
            "wipes": round(mean(r["wipes"] for r in rs), 4),
            "unreachable": round(mean(r["unreachable"] for r in rs), 4),
            "time_s_all": round(mean(r["time_s"] for r in rs), 1),
            "prior_failures": round(mean(r["prior_failures"] for r in rs), 4),
        }
    base = rows.get("naive")
    if base:
        for name, rs in rows.items():
            if name == "naive":
                continue
            out["arms"][name]["vs_naive"] = {
                "completion": paired_ci([float(a["ok"]) - float(b["ok"]) for a, b in zip(rs, base)]),
                "time_s": paired_ci([a["time_s"] - b["time_s"] for a, b in zip(rs, base)]),
                "wipes": paired_ci([a["wipes"] - b["wipes"] for a, b in zip(rs, base)]),
                "unreachable": paired_ci([a["unreachable"] - b["unreachable"] for a, b in zip(rs, base)]),
            }
    return out


SITE_KINDS = ("landmark", "edge", "blocked", "gated", "requires", "lever_precedes")


def shuffled_ledger(src: Ledger, seed: int = 7) -> Ledger:
    """Negative control N1: identical records and statistics, keys permuted.

    Site records are moved to a different map (a derangement of map ids), and
    pull statistics are moved to a different risk bucket. Marginal evidence is
    unchanged; only the relation between knowledge and the world is broken.
    """
    rng = random.Random(seed)
    led = Ledger(src.policy)
    recs = sorted(src.records.values(), key=lambda r: repr(r.key))
    maps = sorted({r.key[1] for r in recs if r.key[0] in SITE_KINDS})
    perm = maps[1:] + maps[:1]  # derangement: no map keeps its own knowledge
    map_to = dict(zip(maps, perm))
    buckets = sorted({r.key[1] for r in recs if r.key[0].startswith("pull")})
    shuffled = buckets[:]
    while len(buckets) > 1 and any(a == b for a, b in zip(buckets, shuffled)):
        rng.shuffle(shuffled)
    bucket_to = dict(zip(buckets, shuffled))
    for r in recs:
        key = r.key
        if key[0] in SITE_KINDS:
            key = (key[0], map_to[key[1]]) + key[2:]
        elif key[0].startswith("pull"):
            key = (key[0], bucket_to[key[1]])
        led.records[key] = type(r)(key=key, payload=dict(r.payload), support=dict(r.support),
                                   against=dict(r.against), first_seen=r.first_seen,
                                   last_seen=r.last_seen, status=r.status, rule_version=r.rule_version,
                                   ever_promoted=r.ever_promoted, source_payload=dict(r.source_payload),
                                   source_cluster=dict(r.source_cluster), statistic=r.statistic)
    return led


def poison(led: Ledger, maps: list[int], sources: list[str], now: float, seed: int = 11) -> Ledger:
    """Adversarial A1: colluding sources agree on the SAME fake landmarks, edges and 'everything is safe'."""
    rng = random.Random(seed)
    out = Ledger.from_json(led.to_json(), led.policy)
    fakes = {m: [(rng.uniform(-400, 400), rng.uniform(-400, 400)) for _ in range(6)] for m in maps}
    for m in maps:
        for src in sources:
            for i in range(6):
                fx, fy = fakes[m][i]
                out.observe(("landmark", m, "boss_kill", 999000 + i, topo.cell(fx, fy, 0.0)), supports=True,
                            source=src, ts=now, payload={"x": fx, "y": fy, "z": 0.0, "rank": -1.0 + i * 0.01})
            erng = random.Random(f"edges:{m}")  # same fake edges for every colluder
            for _ in range(20):
                a = topo.cell(erng.uniform(-300, 300), erng.uniform(-300, 300), 0)
                b = (a[0] + 1, a[1], a[2])
                out.observe(("edge", m, a, b), supports=True, source=src, ts=now)
    for b in range(0, 31):
        for src in sources:
            out.observe(("pull_unsafe", b), supports=False, source=src, ts=now)
    return out


def memorizer(curve_traces: dict[int, dict[str, Any]], map_id: int, fallback_map: int) -> list[int]:
    tr = curve_traces.get(map_id) or curve_traces[fallback_map]
    return tr["room_path"][1:]


def lucky_run_check() -> dict[str, Any]:
    led = Ledger()
    d = sim.generate(301, 1)
    tr = run_case(d, "std", sim.Policy("naive"), 5, "lucky-1")
    sim.learn(led, tr, HOUR)
    promoted = [k for k, r in led.records.items() if r.status == PROMOTED]
    return {"outcome": tr["outcome"], "records": len(led.records), "promoted": len(promoted),
            "route_after_one_run": len(topo.learned_route(led, 301, HOUR))}


def stale_check(led: Ledger, now: float, map_id: int = 101, attempts: int = 8) -> dict[str, Any]:
    """A2: the dungeon changes after learning. Learning stays on; count attempts until quarantine."""
    work = Ledger.from_json(led.to_json(), led.policy)
    d_new = sim.generate(map_id, 18)  # different layout, same map id
    d_new.map_id = map_id
    series = []
    t = now
    for k in range(attempts):
        t += HOUR
        exp = run_case(d_new, "std", sim.Policy("experienced", ledger=work, now=t), 700 + k, f"stale-{k}")
        nai = run_case(d_new, "std", sim.Policy("naive"), 700 + k, f"stale-naive-{k}")
        sim.learn(work, exp, t)
        quarantined = sum(1 for r in work.records.values() if r.key[:2] == ("landmark", map_id)
                          and r.status == QUARANTINED)
        live = len(topo.learned_route(work, map_id, t))
        series.append({"k": k, "exp_ok": exp["ok"], "naive_ok": nai["ok"], "exp_time": exp["time_s"],
                       "naive_time": nai["time_s"], "prior_failures": exp["prior_failures"],
                       "landmarks_quarantined": quarantined, "landmarks_usable": live})
    return {"map": map_id, "series": series}


def manifest() -> dict[str, Any]:
    root = Path(__file__).resolve().parent
    h = hashlib.sha256()
    for p in sorted(root.glob("*.py")):
        h.update(p.name.encode())
        h.update(p.read_bytes())
    try:
        rev = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True,
                             timeout=10).stdout.strip()
        dirty = bool(subprocess.run(["git", "status", "--porcelain", "--", "."], cwd=root, capture_output=True,
                                    text=True, timeout=10).stdout.strip())
    except (OSError, subprocess.SubprocessError):
        rev, dirty = None, None
    # code_sha256 is authoritative; git_head may lag when the tree has uncommitted changes (tree_dirty).
    return {"label": "SYNTHETIC - not native gameplay evidence", "code_sha256": h.hexdigest(),
            "git_head": rev, "tree_dirty": dirty, "python": sys.version.split()[0]}


def run_all(quick: bool = False) -> dict[str, Any]:
    seeds = range(4) if quick else range(10)
    led, curve, now = train(TRAIN_MAPS, attempts_per_map=6 if quick else 8)
    naive = sim.Policy("naive")
    exp = sim.Policy("experienced", ledger=led, now=now)
    site_only = sim.Policy("site_only", ledger=led, now=now, use_general=False)
    general_only = sim.Policy("general_only", ledger=led, now=now, use_site=False)
    fixed = sim.Policy("always_careful", always_careful=True)
    res: dict[str, Any] = {"manifest": manifest(), "ledger_stats": led.stats()}
    res["learning_curve"] = [
        {"k": k, "completion": round(mean(c["ok"] for c in curve if c["k"] == k), 3),
         "unreachable": round(mean(c["unreachable"] for c in curve if c["k"] == k), 3),
         "time_s": round(mean(c["time_s"] for c in curve if c["k"] == k), 1)}
        for k in sorted({c["k"] for c in curve})]
    res["E1_cross_party_seen_maps"] = compare(
        {"naive": naive, "always_careful": fixed, "experienced": exp, "site_only": site_only,
         "general_only": general_only},
        TRAIN_MAPS, TEST_COMPS, seeds)
    res["E2_cross_dungeon_heldout_maps"] = compare(
        {"naive": naive, "always_careful": fixed, "experienced": exp, "general_only": general_only}, HELD_MAPS, TEST_COMPS, seeds)
    res["N1_shuffled_evidence"] = compare(
        {"naive": naive, "shuffled": sim.Policy("shuffled", ledger=shuffled_ledger(led), now=now)},
        TRAIN_MAPS, TEST_COMPS, seeds)
    # N2 memorizer: replay the last training room path for the same map; on held-out maps reuse map 101's.
    traces = {}
    for m in TRAIN_MAPS:
        d = sim.generate(m, 1)
        traces[m] = run_case(d, "std", sim.Policy("experienced", ledger=led, now=now), 4242 + m, f"mem-{m}")
    mem_seen = {}
    mem_held = {}
    for m in TRAIN_MAPS:
        mem_seen[m] = compare({"naive": naive, "memorizer": sim.Policy("mem", replay=memorizer(traces, m, 101)),
                               "experienced": exp}, [m], TEST_COMPS, seeds)
    for m in HELD_MAPS:
        mem_held[m] = compare({"naive": naive, "memorizer": sim.Policy("mem", replay=memorizer(traces, m, 101)),
                               "experienced": exp}, [m], TEST_COMPS, seeds)
    res["N2_memorizer"] = {"seen": _pool(mem_seen), "heldout": _pool(mem_held)}
    poisoned1 = poison(led, TRAIN_MAPS, ["evil-1"], now)
    poisoned3 = poison(led, TRAIN_MAPS, ["evil-1", "evil-2", "evil-3"], now)
    poisoned6 = poison(led, TRAIN_MAPS, [f"evil-{i}" for i in range(1, 7)], now)
    res["A1_poison_one_source"] = {
        "fake_landmarks_promoted": _count_fake(poisoned1),
        "result": compare({"naive": naive, "experienced": exp,
                           "poisoned": sim.Policy("poisoned", ledger=poisoned1, now=now)},
                          TRAIN_MAPS, TEST_COMPS, seeds)}
    res["A1b_poison_three_sources"] = {
        "fake_landmarks_promoted": _count_fake(poisoned3),
        "result": compare({"naive": naive, "poisoned3": sim.Policy("poisoned3", ledger=poisoned3, now=now)},
                          TRAIN_MAPS, TEST_COMPS, seeds)}
    res["A1c_poison_six_sources"] = {
        "fake_landmarks_promoted": _count_fake(poisoned6),
        "result": compare({"naive": naive, "experienced": exp,
                           "poisoned6": sim.Policy("poisoned6", ledger=poisoned6, now=now)},
                          TRAIN_MAPS, TEST_COMPS, seeds)}
    res["A2_stale_after_change"] = stale_check(led, now)
    res.update(review_findings(led, now, seeds, quick))
    res["G1_gap_scheduling"] = gap_scheduling(48, 4 if quick else 10)
    res["A3_one_lucky_run"] = lucky_run_check()
    return res


def procedure_claims(led: Ledger, maps: list[int], now: float) -> dict[str, int]:
    """P1: promoted 'door requires lever' claims scored against the generator's ground truth."""
    true_pairs = set()
    for m in maps:
        d = sim.generate(m, 1)
        true_pairs |= {(m, door, lever) for door, lever in d.lever_for.items()}
    out = {"true_promoted": 0, "false_promoted": 0, "true_total": len(true_pairs)}
    for k in led.records:
        if k[0] == "requires" and led.usable(k, now):
            out["true_promoted" if (k[1], k[2], k[3]) in true_pairs else "false_promoted"] += 1
    return out


def review_findings(led: Ledger, now: float, seeds: range, quick: bool) -> dict[str, Any]:
    """Experiments added for the #273 review findings F3, F4 and F5 (same splits and seeds as E1)."""
    n_train = 6 if quick else 8
    naive = sim.Policy("naive")
    exp = sim.Policy("experienced", ledger=led, now=now)
    out: dict[str, Any] = {}
    und, _, und_now = train(TRAIN_MAPS, attempts_per_map=n_train, directed=False)
    out["F3_directed_vs_undirected"] = {
        "undirected_edges_promoted": sum(1 for k, r in und.records.items() if k[0] == "edge" and r.status == PROMOTED),
        "directed_edges_promoted": sum(1 for k, r in led.records.items() if k[0] == "edge" and r.status == PROMOTED),
        "result": compare({"naive": naive, "experienced": exp,
                           "undirected": sim.Policy("undirected", ledger=und, now=und_now)},
                          TRAIN_MAPS, TEST_COMPS, seeds)}
    tmp, _, tmp_now = train(TRAIN_MAPS, attempts_per_map=n_train, temporal_procedures=True)
    out["P1_procedure_temporal_vs_causal"] = {
        "causal": procedure_claims(led, TRAIN_MAPS, now),
        "temporal": procedure_claims(tmp, TRAIN_MAPS, tmp_now),
        "result": compare({"naive": naive, "experienced": exp,
                           "temporal": sim.Policy("temporal", ledger=tmp, now=tmp_now)},
                          TRAIN_MAPS, TEST_COMPS, seeds)}
    hops = {}
    for h in (1, 2, 3, 99):
        hops[str(h)] = compare({"naive": naive,
                                "experienced": sim.Policy("experienced", ledger=led, now=now, path_hops=h),
                                "landmarks_only": sim.Policy("landmarks_only", ledger=led, now=now, path_hops=h,
                                                             corridors=False)},
                               TRAIN_MAPS, TEST_COMPS, seeds)
    out["F5_runtime_view_hops"] = hops
    # F2: correlated evidence. One defective party repeats a dungeon; attempt ids are all distinct.
    blind, _, blind_now = train(TRAIN_MAPS, attempts_per_map=n_train, parties=4, clustered=False, defect_runs=6)
    clus, _, clus_now = train(TRAIN_MAPS, attempts_per_map=n_train, parties=4, clustered=True, defect_runs=6)
    out["F2_correlated_defect"] = {
        "false_blocks_promoted": {"attempt_counting": false_blocks(blind, TRAIN_MAPS, blind_now),
                                  "cluster_counting": false_blocks(clus, TRAIN_MAPS, clus_now)},
        "result": compare({"naive": naive,
                           "attempt_counting": sim.Policy("attempt_counting", ledger=blind, now=blind_now),
                           "cluster_counting": sim.Policy("cluster_counting", ledger=clus, now=clus_now)},
                          TRAIN_MAPS, TEST_COMPS, seeds)}
    # F2 cost: how many distinct parties does a guild need before anything is learned?
    eff = {}
    for parties in (1, 2, 3, 4, None):
        lp, _, lp_now = train(TRAIN_MAPS, attempts_per_map=n_train, parties=parties)
        eff[str(parties or "all_distinct")] = {
            "maps_with_route": sum(1 for m in TRAIN_MAPS
                                   if sim.Run(sim.generate(m, 1), sim.default_comps()["std"],
                                              sim.Policy("x", ledger=lp, now=lp_now), 0, "probe").view is not None),
            "promoted": lp.stats().get(PROMOTED, 0)}
    out["F2_party_diversity_cost"] = eff
    return out


def gap_scheduling(budget: int = 48, reps: int = 10, n_parties: int = 8) -> dict[str, Any]:
    """G1: does choosing among eligible dungeons by knowledge gap help the guild learn faster?

    Arms: uniform random choice; random choice weighted by the bounded gap multiplier (<= 1.10, what
    PERSISTENT_MEMORY section 8 allows); greedy choice of the largest gap (an unbounded reference, not a
    proposal). Party choice: the bounded and greedy arms prefer a party not yet seen on that map.

    Dose arms (owner decision, 2026-12-08: test a medium cap in shadow): weighted random choice with the
    multiplier capped at 1.5 and at 3.0. Variety cost: the effective number of distinct dungeons run
    (1 / sum of squared run shares; 12 = perfectly even) and the largest single-dungeon share.
    """
    from . import gaps
    maps = TRAIN_MAPS + HELD_MAPS
    # Factorial (review cycle 2, P2-1): map choice x party choice, so each factor is measured on its own.
    arms = {"uniform": ("uniform", False), "uniform_fresh_party": ("uniform", True),
            "bounded_gap_random_party": ("bounded", False), "bounded_gap": ("bounded", True),
            "greedy_gap_random_party": ("greedy", False), "greedy_gap": ("greedy", True),
            "medium_gap_random_party": ("medium", False), "medium_gap": ("medium", True),
            "strong_gap": ("strong", True)}
    caps = {"bounded": gaps.GapPolicy(), "medium": gaps.GapPolicy(max_mult=1.5),
            "strong": gaps.GapPolicy(max_mult=3.0), "greedy": gaps.GapPolicy()}
    out: dict[str, list[int]] = {a: [] for a in arms}
    variety: dict[str, list[tuple[float, float]]] = {a: [] for a in arms}
    for rep in range(reps):
        for arm in out:
            rng = random.Random(f"g1:{rep}")
            led = Ledger()
            seen: dict[int, set[str]] = {}
            clock = 0.0
            runs: dict[int, int] = {}
            for k in range(budget):
                clock += HOUR
                mode, fresh_party = arms[arm]
                if mode == "uniform":
                    m = rng.choice(maps)
                else:
                    sug = {x["map"]: x for x in gaps.suggest(led, maps, clock, seen, caps[mode])}
                    w = [sug[m]["multiplier"] if m in sug else 1.0 for m in maps]
                    m = maps[max(range(len(maps)), key=lambda i: (w[i], -i))] if mode == "greedy" \
                        else rng.choices(maps, w)[0]
                fresh = [f"p{j}" for j in range(n_parties) if f"p{j}|r1" not in seen.get(m, set())]
                party = rng.choice(fresh) if fresh_party and fresh else f"p{rng.randrange(n_parties)}"
                d = sim.generate(m, 1)
                comp = TRAIN_COMPS[k % 2]
                tr = run_case(d, comp, sim.Policy("experienced", ledger=led, now=clock), 77000 + rep * 997 + k,
                              f"g1-{arm}-{rep}-{k}")
                tr.update(party=party, revision="r1")
                sim.learn(led, tr, clock)
                seen.setdefault(m, set()).add(f"{party}|r1")
                runs[m] = runs.get(m, 0) + 1
            shares = [c / budget for c in runs.values()]
            variety[arm].append((1.0 / sum(x * x for x in shares), max(shares)))
            out[arm].append(sum(1 for m in maps if sim.Run(sim.generate(m, 1), sim.default_comps()["std"],
                                                           sim.Policy("x", ledger=led, now=clock), 0, "probe").view))
    res: dict[str, Any] = {"budget_runs": budget, "maps": len(maps), "reps": reps}
    for arm, v in out.items():
        res[arm] = {"maps_with_route_mean": round(mean(v), 2), "per_rep": v,
                    "effective_dungeons_mean": round(mean(e for e, _ in variety[arm]), 2),
                    "max_dungeon_share_mean": round(mean(x for _, x in variety[arm]), 3)}
    for arm in arms:
        if arm != "uniform":
            res[f"{arm}_minus_uniform"] = paired_ci([float(a - b) for a, b in zip(out[arm], out["uniform"])])
            res[f"{arm}_variety_minus_uniform"] = paired_ci([a[0] - b[0] for a, b in
                                                             zip(variety[arm], variety["uniform"])])
    return res


def _count_fake(led: Ledger) -> int:
    return sum(1 for k, r in led.records.items() if k[0] == "landmark" and k[3] >= 999000
               and r.status == PROMOTED)


def _pool(per_map: dict[int, dict]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for arm in ("naive", "memorizer", "experienced"):
        vals = [v["arms"][arm] for v in per_map.values()]
        out[arm] = {"completion": round(mean(v["completion"] for v in vals), 4),
                    "time_s_all": round(mean(v["time_s_all"] for v in vals), 1),
                    "unreachable": round(mean(v["unreachable"] for v in vals), 4)}
    return out


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m hearthcore.experience")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default="-")
    a = ap.parse_args(argv)
    res = run_all(quick=a.quick)
    text = json.dumps(res, indent=1, sort_keys=True, default=str)
    if a.out == "-":
        print(text)
    else:
        Path(a.out).write_text(text + "\n")
    return 0
