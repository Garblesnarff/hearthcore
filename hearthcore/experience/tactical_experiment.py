"""Pre-registered tactical experiment (SYNTHETIC). See docs/experience/TACTICAL_PREREG.md.

Run:  python3 -m hearthcore.experience.tactical_experiment [--quick] [--out FILE]

Everything here was committed before the first run of a learner comparison.
"""

from __future__ import annotations

import json
import random
import sys
from pathlib import Path
from statistics import mean
from typing import Any, Callable

from . import tactical as T
from .experiment import manifest
from .tactical_heldout import generate_heldout

EPISODE_PULLS = 6
MARGIN = 0.05  # non-inferiority margin: 5 % of the expert's mean episode cost


def episodes(scen: list[dict], comps: tuple[str, ...]) -> list[tuple[list[dict], str, int]]:
    out = []
    for i in range(0, len(scen) - EPISODE_PULLS + 1, EPISODE_PULLS):
        out.append((scen[i:i + EPISODE_PULLS], comps[(i // EPISODE_PULLS) % len(comps)], 1000 + i))
    return out


def collect_logs(logger: T.Decide, n_pulls: int, seed: int = 1, poison_frac: float = 0.0) -> list[tuple]:
    """(scenario, state_before, action, outcome, cluster) rows from training scenarios and compositions."""
    scen = T.generate_train(seed, n_pulls)
    rows: list[tuple] = []
    prng = random.Random(f"poison:{seed}")
    for ep, (pulls, comp, s) in enumerate(episodes(scen, T.TRAIN_COMPS)):
        cluster = f"{comp}-party{ep % 4}|r1"

        def keep(sc, before, a, out, cluster=cluster):
            rows.append((sc, before, a, out, cluster))
        T.run_episode(pulls, comp, logger, s, keep)
    if poison_frac > 0:
        # One colluding party reports the stock action as fast and never wiping (A5 robustness).
        fake = []
        for sc, before, a, out, _cl in rows[: int(len(rows) * poison_frac)]:
            sa = T.stock(sc, before)
            fake.append((sc, before, sa, dict(out, wiped=False, time_s=10.0, cost=10.0), "liar|r1"))
        rows = rows + fake
        prng.shuffle(rows)
    return rows


def fit(learner: Any, rows: list[tuple]) -> Any:
    for sc, before, a, out, cl in rows:
        learner.learn(sc, before, a, out, cluster=cl)
    return learner


def evaluate(arms: dict[str, T.Decide], eps: list[tuple[list[dict], str, int]]) -> dict[str, Any]:
    per: dict[str, list[dict]] = {}
    for name, dec in arms.items():
        rows = []
        for pulls, comp, seed in eps:
            r = T.run_episode(pulls, comp, dec, seed)
            rows.append({"cost": sum(x["cost"] for x in r), "wipes": sum(x["wiped"] for x in r),
                         "deaths": sum(x["deaths"] for x in r), "pulls": len(r),
                         "left_fallback": sum(1 for x, p in zip(r, pulls)
                                              if x["action"] != T.akey(T.expert(p, T.PartyState.fresh(comp))))})
        per[name] = rows
    out: dict[str, Any] = {"n_episodes": len(eps), "arms": {}}
    base = per.get("expert")
    for name, rows in per.items():
        n_p = sum(r["pulls"] for r in rows)
        a = {"cost_per_episode": round(mean(r["cost"] for r in rows), 1),
             "wipe_rate": round(sum(r["wipes"] for r in rows) / n_p, 4),
             "deaths_per_pull": round(sum(r["deaths"] for r in rows) / n_p, 4)}
        if base is not None and name != "expert":
            d = [x["cost"] - y["cost"] for x, y in zip(rows, base)]
            ci = boot(d)
            a["vs_expert"] = ci
            ref = mean(r["cost"] for r in base)
            a["verdict_vs_expert"] = ("superior" if ci["hi95"] < 0 else
                                      "non_inferior" if ci["hi95"] < MARGIN * ref else
                                      "inferior" if ci["lo95"] > MARGIN * ref else "inconclusive")
        out["arms"][name] = a
    return out


def boot(d: list[float], seed: int = 20261208, iters: int = 2000) -> dict[str, float]:
    rng = random.Random(seed)
    n = len(d)
    bs = sorted(mean(rng.choice(d) for _ in range(n)) for _ in range(iters))
    return {"mean": round(mean(d), 1), "lo95": round(bs[int(0.025 * iters)], 1),
            "hi95": round(bs[int(0.975 * iters) - 1], 1), "n": n}


def baselines() -> dict[str, T.Decide]:
    return {"stock": T.stock, "expert": T.expert, "safe": T.safe}


def run_all(quick: bool = False) -> dict[str, Any]:
    n_test = 240 if quick else 900
    n_train = 600 if quick else 3000
    tests = {
        "T1_in_distribution": episodes(T.generate_train(2, n_test), T.TRAIN_COMPS),
        "T2_heldout_generator": episodes(generate_heldout(3, n_test), T.TRAIN_COMPS),
        "T3_transfer_comps": episodes(T.generate_train(2, n_test), T.TRANSFER_COMPS),
        "T4_heldout_and_transfer": episodes(generate_heldout(3, n_test), T.TRANSFER_COMPS),
    }
    logs = {
        "eps": collect_logs(T.epsilon_logger(0.3, 1), n_train),
        "mixed": collect_logs(T.mixed_logger(1), n_train),
        "stock_only": collect_logs(T.stock, n_train),
    }
    arms = dict(baselines())
    learners: dict[str, Any] = {}
    for lname, rows in logs.items():
        learners[f"table[{lname}]"] = fit(T.TableLearner(), rows)
        learners[f"cbr[{lname}]"] = fit(T.CaseLearner(), rows)
    for name, l in learners.items():
        arms[name] = l.decide
    res: dict[str, Any] = {"manifest": manifest(), "prereg": "docs/experience/TACTICAL_PREREG.md",
                           "n_train_pulls": n_train}
    for tname, eps in tests.items():
        res[tname] = evaluate(arms, eps)
    # Oracle ceiling on fresh party state (single pull, same random stream): how much room is there?
    sample = T.generate_train(2, 120 if quick else 300)
    res["oracle_gap_per_pull"] = {
        name: round(mean(T.simulate_pull(s, T.PartyState.fresh("std"), dec(s, T.PartyState.fresh("std")), 7)["cost"]
                         - T.oracle_cost(s, T.PartyState.fresh("std"), 7) for s in sample), 1)
        for name, dec in (("stock", T.stock), ("expert", T.expert), ("safe", T.safe),
                          ("table[eps]", learners["table[eps]"].decide), ("cbr[eps]", learners["cbr[eps]"].decide))}
    # Sample efficiency (eps logs)
    curve = {}
    for n in ((150, 600) if quick else (150, 600, 1500, 3000)):
        rows = collect_logs(T.epsilon_logger(0.3, 1), n)
        a = {"expert": T.expert, "table": fit(T.TableLearner(), rows).decide, "cbr": fit(T.CaseLearner(), rows).decide}
        curve[str(n)] = {t: evaluate(a, tests[t]) for t in ("T1_in_distribution", "T2_heldout_generator")}
    res["sample_efficiency"] = curve
    # Robustness: 20 % fabricated logs from one colluding party
    pois = collect_logs(T.epsilon_logger(0.3, 1), n_train, poison_frac=0.2)
    res["A5_poisoned_logs"] = evaluate({"expert": T.expert, "table": fit(T.TableLearner(), pois).decide,
                                        "cbr": fit(T.CaseLearner(), pois).decide}, tests["T1_in_distribution"])
    # Computational cost per decision (median scenario set, this machine)
    probe = T.generate_train(9, 200)
    res["cost_us_per_decision"] = {name: T.decision_cost_us(dec, probe, "std")
                                   for name, dec in (("expert", T.expert), ("table[eps]", learners["table[eps]"].decide),
                                                     ("cbr[eps]", learners["cbr[eps]"].decide))}
    res["model_size"] = {"table[eps]_records": len(learners["table[eps]"].led.records),
                         "cbr[eps]_cases": sum(len(v) for v in learners["cbr[eps]"].cases.values())}
    return res


def main(argv: list[str] | None = None) -> int:
    import argparse
    ap = argparse.ArgumentParser(prog="python3 -m hearthcore.experience.tactical_experiment")
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--out", default="-")
    a = ap.parse_args(argv)
    text = json.dumps(run_all(a.quick), indent=1, sort_keys=True)
    if a.out == "-":
        print(text)
    else:
        Path(a.out).write_text(text + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
