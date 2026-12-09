"""Differential test for CompanionReagentIndexLogic.h against the ORIGINAL per-item rule.

The oracle is a literal transcription of CompanionCraft::IsKnownReagent (CompanionCraft.cpp:2887-2910) inside
tests/native/reagent_index_harness.cpp. Random inventories and spell books come from fixed seeds. Every item of every
case is compared. Mutation checks edit a COPY of the header and must be caught. Skipped when no C++ compiler exists
(CI has g++).
"""
from __future__ import annotations

import random
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"
HEADER = BOT / "CompanionReagentIndexLogic.h"
HARNESS = ROOT / "tests" / "native" / "reagent_index_harness.cpp"
CRAFT_CPP = BOT / "CompanionCraft.cpp"

CRAFT = [164, 165, 171, 185, 186, 197, 202, 129, 755, 773]
NONCRAFT = [333, 182, 393, 356, 999, 0]
SKILL_NAMES = {164: "BLACKSMITHING", 165: "LEATHERWORKING", 171: "ALCHEMY", 185: "COOKING", 186: "MINING",
               197: "TAILORING", 202: "ENGINEERING", 129: "FIRST_AID", 755: "JEWELCRAFTING", 773: "INSCRIPTION",
               333: "ENCHANTING", 182: "HERBALISM", 393: "SKINNING", 356: "FISHING"}
BIG = 4294967295


def have_cxx() -> str | None:
    return shutil.which("g++") or shutil.which("c++") or shutil.which("clang++")


def make_case(rng, n_spells, n_items, pool=300, recipe_bias=0.6, flags="random", skills="random"):
    """Return dict(area, skills[(id,has,pure,max)], spells[...], items[...])."""
    area = 1
    sk = []
    for sid in CRAFT + [333, 182, 393, 356]:
        if skills == "none":
            continue
        if skills == "capped":
            sk.append((sid, 1, 300, 300))
            continue
        if rng.random() < 0.15:
            continue  # bot lacks this skill line
        has = 1 if rng.random() < 0.9 else 0  # listed but HasSkill false
        mx = rng.choice([0, 75, 150, 300, 375, 450])
        pure = rng.choice([0, 1, mx // 2, max(0, mx - 1), mx, mx + 5])  # includes capped and pure > max
        sk.append((sid, has, pure, mx))
    rng.shuffle(sk)
    spells = []
    used = []
    for _ in range(n_spells):
        removed = int(flags == "removed" or (flags == "random" and rng.random() < 0.1))
        active = int(not (flags == "inactive" or (flags == "random" and rng.random() < 0.12)))
        has_info = int(not (flags == "noinfo" or (flags == "random" and rng.random() < 0.03)))
        reag = [0] * 8
        if rng.random() < recipe_bias:
            for r in range(rng.randint(1, 8)):
                v = rng.choice([rng.randint(1, pool), rng.randint(1, 40), 0, -rng.randint(1, 50), 2147483647,
                                -2147483648, rng.randint(1, pool)])
                reag[rng.randrange(8)] = v  # duplicates inside one spell and across spells happen on purpose
        lines = [rng.choice(CRAFT + NONCRAFT) for _ in range(rng.choice([0, 1, 1, 2, 3]))]
        spells.append((removed, active, has_info, reag, lines))
        used += [x for x in reag if x != 0]
    items = []
    for _ in range(n_items):
        k = rng.random()
        if used and k < 0.45:
            v = rng.choice(used)
            items.append(v & 0xFFFFFFFF)  # negative reagent ids become large unsigned items
        elif k < 0.55:
            items.append(rng.choice([0, 1, BIG, 2147483647, 2147483648, 4294967294]))
        else:
            items.append(rng.randint(1, pool + 50))
    return dict(area=area, skills=sk, spells=spells, items=items)


def serialize(cases) -> str:
    out = [str(len(cases))]
    for c in cases:
        out.append(f"{c['area']} {len(c['skills'])} {len(c['spells'])} {len(c['items'])}")
        for s in c["skills"]:
            out.append(" ".join(map(str, s)))
        for removed, active, info, reag, lines in c["spells"]:
            out.append(f"{removed} {active} {info} " + " ".join(map(str, reag)) + f" {len(lines)} " + " ".join(map(str, lines)))
        out.append(" ".join(map(str, c["items"])) if c["items"] else "")
    return "\n".join(out) + "\n"


def build_cases():
    cases = []
    r = random.Random(20261209)
    cases.append(dict(area=1, skills=[(171, 1, 1, 300)], spells=[], items=[0, 1, 2, BIG]))               # zero spells
    cases.append(dict(area=1, skills=[], spells=[], items=[]))                                           # empty everything
    for flag in ("removed", "inactive", "noinfo"):
        cases.append(make_case(random.Random(11), 60, 60, flags=flag))
    cases.append(make_case(random.Random(12), 60, 80, skills="capped"))
    cases.append(make_case(random.Random(13), 60, 80, skills="none"))
    cases.append(make_case(random.Random(14), 80, 80, recipe_bias=0.0))                                   # no reagents at all
    c = make_case(random.Random(15), 80, 80)
    c["area"] = 0                                                                                        # Craft area disabled
    cases.append(c)
    # same spell count, different recipes: a base case and 25 variants that swap exactly one recipe
    base = make_case(random.Random(16), 50, 70, recipe_bias=0.9)
    cases.append(base)
    for i in range(25):
        v = dict(base, spells=list(base["spells"]))
        j = r.randrange(len(v["spells"]))
        rs, ac, inf, reag, lines = v["spells"][j]
        v["spells"][j] = (rs, ac, inf, [r.randint(1, 300) if x else 0 for x in reag], lines)
        cases.append(v)
    # active/removed/cap flip on the same recipes
    for i in range(25):
        v = dict(base, spells=list(base["spells"]))
        j = r.randrange(len(v["spells"]))
        rs, ac, inf, reag, lines = v["spells"][j]
        v["spells"][j] = (1 - rs if i % 2 else rs, ac if i % 2 else 1 - ac, inf, reag, lines)
        cases.append(v)
    # spells with many SkillLineAbility rows (12): only the LAST row is an open craft line, so truncation would be caught
    for k in range(6):
        c = make_case(random.Random(70 + k), 40, 60, pool=100, recipe_bias=1.0, flags="none", skills="random")
        c["skills"] = [(171, 1, 10, 300), (333, 1, 10, 300)]
        c["spells"] = [(0, 1, 1, [rr + 1 + i, 0, 0, 0, 0, 0, 0, 0], [333, 182, 393, 356, 999, 0, 333, 182, 393, 356, 999] + [171 if (i + k) % 2 else 333])
                       for i, rr in enumerate(range(40))]
        c["items"] = list(range(1, 60))
        cases.append(c)
    # big: 500 spells x 120 items, three seeds
    for seed in (21, 22, 23):
        cases.append(make_case(random.Random(seed), 500, 120, pool=1500))
    for seed in range(40, 60):
        cases.append(make_case(random.Random(seed), random.Random(seed).randint(150, 500), 120, pool=random.Random(seed).choice([200, 800, 3000])))
    # realistic bag: 350 spells x 75 items
    for seed in (31, 32):
        cases.append(make_case(random.Random(seed), 350, 75, pool=2000, recipe_bias=0.4))
    # many random small and medium cases
    for i in range(2500):
        cases.append(make_case(random.Random(1000 + i), r.randint(0, 70), r.randint(0, 80), pool=r.choice([30, 120, 400])))
    return cases


MUTANTS = {
    "ignore_active_flag": ("if (!enabled_ || removed || !active || !hasInfo)", "if (!enabled_ || removed || !hasInfo)"),
    "ignore_cap_rule": ("return s.has && s.pureValue < s.pureMax;", "return s.has;"),
    "treat_removed_as_known": ("if (!enabled_ || removed || !active || !hasInfo)", "if (!enabled_ || !active || !hasInfo)"),
    "ignore_has_skill": ("return s.has && s.pureValue < s.pureMax;", "return s.pureValue < s.pureMax;"),
    "ignore_craft_skill_set": ("open = IsCraftSkillId(skillLines[i]) && SkillOpen(", "open = SkillOpen("),
    "ignore_missing_spellinfo": ("if (!enabled_ || removed || !active || !hasInfo)", "if (!enabled_ || removed || !active)"),
    "negative_reagent_inserted": ("if (reagent[i] > 0)\n                ids_.push_back", "if (reagent[i] != 0)\n                ids_.push_back"),
    "last_reagent_slot_dropped": ("for (std::size_t i = 0; i < kReagentSlots; ++i)\n            if (reagent[i] > 0)",
                                  "for (std::size_t i = 0; i + 1 < kReagentSlots; ++i)\n            if (reagent[i] > 0)"),
    "only_first_skill_line": ("i < nSkillLines && !open", "i < 1 && i < nSkillLines && !open"),
    "area_gate_ignored": ("if (!enabled_ || removed", "if (removed"),
}


@unittest.skipUnless(have_cxx(), "no C++ compiler; CI has g++")
class ReagentIndexDifferential(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.cxx = have_cxx()
        cls.cases = build_cases()
        cls.data = serialize(cls.cases)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _build(self, name: str, header_text: str | None = None) -> Path:
        inc = self.dir / name
        inc.mkdir()
        (inc / HEADER.name).write_text(header_text if header_text is not None else HEADER.read_text())
        exe = inc / "h"
        r = subprocess.run([self.cxx, "-std=c++17", "-O1", "-Wall", "-Wextra", *(["-Werror"] if header_text is None else []), f"-I{inc}", str(HARNESS), "-o", str(exe)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return exe

    def _run(self, exe: Path):
        r = subprocess.run([str(exe)], input=self.data, capture_output=True, text=True, timeout=300)
        m = re.search(r"cases=(\d+) comparisons=(\d+) positives=(\d+) index_true=(\d+) mismatches=(\d+)", r.stdout)
        self.assertIsNotNone(m, r.stdout + r.stderr)
        return r.returncode, tuple(int(x) for x in m.groups()), r.stderr

    def test_index_matches_original_rule_for_every_item(self):
        code, (cases, comps, pos, idx_true, mism), err = self._run(self._build("real"))
        self.assertGreaterEqual(cases, 1200)
        self.assertGreater(comps, 100000)
        self.assertGreater(pos, 2000, "generator must produce many true answers")
        self.assertGreater(comps - pos, 2000, "generator must produce many false answers")
        self.assertEqual(idx_true, pos)
        self.assertEqual((code, mism), (0, 0), err)
        print(f"\nreagent differential: cases={cases} comparisons={comps} true={pos} mismatches={mism}")

    def test_mutants_are_caught(self):
        text = HEADER.read_text()
        for name, (old, new) in MUTANTS.items():
            with self.subTest(mutant=name):
                self.assertEqual(text.count(old), 1, f"anchor for {name} must occur exactly once")
                exe = self._build("mut_" + name, text.replace(old, new))
                code, (_, _, _, _, mism), _ = self._run(exe)
                print(f"mutant {name}: mismatches={mism}")
                self.assertGreater(mism, 0, f"mutant {name} was NOT caught")

    def test_craft_skill_set_equals_master_function(self):
        src = CRAFT_CPP.read_text()
        body = src[src.index("bool IsCraftSkill(uint32 skillId)"):]
        body = body[:body.index("default:")]
        master = {m for m in re.findall(r"case SKILL_([A-Z_]+):", body)}
        hdr = HEADER.read_text()
        h_body = hdr[hdr.index("inline bool IsCraftSkillId"):]
        h_body = h_body[:h_body.index("default:")]

        def to_snake(k):  # kSkillFirstAid -> FIRST_AID
            return re.sub(r"(?<!^)([A-Z])", r"_\1", k[len("kSkill"):]).upper()

        header = {to_snake(m) for m in re.findall(r"case (kSkill[A-Za-z]+):", h_body)}
        self.assertEqual(master, header)
        ids = {int(m.group(2)): to_snake(m.group(1)) for m in re.finditer(r"(kSkill[A-Za-z]+) = (\d+);", hdr)}
        for i in CRAFT:
            self.assertEqual(ids[i], SKILL_NAMES[i])
        self.assertEqual(set(ids.values()), master)
        self.assertNotIn("SKILL_", re.sub(r"//.*", "", hdr))
        self.assertNotIn("MAX_SPELL_REAGENTS", re.sub(r"//.*", "", hdr))

    def test_no_name_clash_with_core_macros(self):
        exe = self.dir / "clash"
        r = subprocess.run([self.cxx, "-std=c++17", "-Wall", "-Wextra", f"-I{BOT}", str(ROOT / "tests/native/reagent_index_clash_check.cpp"),
                            "-o", str(exe)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(subprocess.run([str(exe)]).returncode, 0)

    def test_header_is_pure(self):
        hdr = HEADER.read_text()
        for bad in ("static std::mutex", "std::mutex", "chrono", "getMSTime", "static std::unordered", "thread_local"):
            self.assertNotIn(bad, hdr)
        self.assertEqual(set(re.findall(r'#include <([a-z_]+)>', hdr)), {"cstddef", "cstdint", "vector"})

    def test_benchmark_candidates_pass_the_correctness_gate(self):
        """One quick round only: no timing claim here. Every design must equal the original rule on all gate items."""
        import importlib.util
        spec = importlib.util.spec_from_file_location("ri_run_bench", ROOT / "research" / "reagent_index" / "run_bench.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        d = mod.run(1)
        self.assertGreaterEqual(d["gate_items_per_candidate"], 10000)
        self.assertEqual([c["name"] for c in d["candidates"] if not c["valid"]], [])


if __name__ == "__main__":
    unittest.main()
