# Reagent index: one set per bag scan (replaces the rejected cache in #274)

Status: pure logic and tests only. **Nothing here is wired into the server.** The native mirror under
`mod-playerbots-companions/src/` is not edited by this change. **No server CPU saving is claimed** until the Acer
measures `[SlowDutyBreakdown]` before and after.

Evidence level: all timings are a **synthetic microbenchmark in a 2-core cloud sandbox** (g++ `-O2`). They are not server
measurements.

## The rule (original, on master `d0b3d4b`)

`CompanionCraft::IsKnownReagent(bot, entry)` at `mod-playerbots-companions/src/Bot/CompanionCraft.cpp:2887-2910`.
It returns true when all of these hold:

- the bot is not null, `entry != 0` and `AreaEnabled("Craft")` (line 2889);
- some spell in `bot->GetSpellMap()` is not `PLAYERSPELL_REMOVED`, is `Active`, and has a `SpellInfo`
  (lines 2891-2897);
- that spell has `Reagent[i] > 0 && Reagent[i] == entry` for some `i < MAX_SPELL_REAGENTS` (8) (lines 2899-2902);
- one of the spell's `SkillLineAbility` rows has a skill line that is a craft skill (`IsCraftSkill`,
  `CompanionCraft.cpp:79-97`, cases at lines 83-92), that the bot has (`HasSkill`), and whose
  `GetPureSkillValue < GetPureMaxSkillValue` (lines 2905-2908).

Craft skills: Alchemy, Blacksmithing, Engineering, Inscription, Jewelcrafting, Leatherworking, Mining (smelting),
Tailoring, Cooking, First Aid. Not craft: Enchanting, Herbalism, Skinning, Fishing.

`CompanionBrain::ClassifyItem` calls it once per bag item (`CompanionBrain.cpp:683-684`), and `ShouldTakeBack` calls it
too (`CompanionDuty.cpp:882`). A scan therefore costs items x spells.

## The design

`mod-playerbots-companions/src/Bot/CompanionReagentIndexLogic.h` (new, standard library only, included by nothing but tests).

- `ReagentIndexBuilder::AddSpell(...)` is fed the bot's spells one at a time; `Finish()` gives an immutable
  `ReagentIndex`. `BuildReagentIndex(Input)` is the same thing for a whole `Input`.
- The index is the set of all reagent ids of all spells that pass the spell test and the skill test above.
- `Contains(entry)` is an open-addressing hash lookup (expected O(1)). `Contains(0)` is false.
- No static state, no mutex, no clock, no TTL. The caller builds it at the start of a scan and drops it at the end.

### Why a per-scan index is never stale

It is a value computed from the spells and skills at the moment of the build. It lives only as long as the scan context
that holds it. The original rule also reads live state, so the two can differ only if a spell or skill changes **during**
one synchronous loop on the bot's map thread. The old rule would then see the change for later items. This is the one
semantic difference. The loops in question (sell, stash, guild-bank, take-back) do not learn spells or change skills.
The #274 cache differed in a worse way: it kept the answer across ticks (5 s), so any recipe, `Active` or cap change in
that window gave a wrong keep/sell answer. This design has no cross-tick state at all.

## Differential test (real, not string checks)

`tests/test_reagent_index_differential.py` compiles `tests/native/reagent_index_harness.cpp` with g++ (skipped with a
clear reason when there is no compiler; CI has g++). The harness holds a **literal transcription of the original
per-item rule** as oracle, with its own independent copy of the craft skill ids.

Run in the sandbox (fixed seeds, 5 tests, 10.7 s):

- 2585 generated cases, 106196 item comparisons (every item of every case), 16853 true answers, **0 mismatches**.
- Cases include: zero spells; all spells removed; all inactive; no `SpellInfo`; Craft area disabled; every skill
  capped; bot lacks all skills; spells with no reagents; reagent id 0, negative, `INT32_MAX`, `INT32_MIN`; items 0 and
  `0xFFFFFFFF` (the unsigned cast of -1); duplicate reagents inside and across spells; a skill listed with `has=false`;
  `pure > max`; 26 variants of one 50-spell book that swap one recipe (same spell count, different recipes); 25 variants
  that flip one `removed`/`active` flag; 23 cases of 150-500 spells x 120 items; 2 cases of 350 spells x 75 items.
- The craft-skill set in the header is checked against the `case SKILL_*` list parsed from `CompanionCraft.cpp`, and the
  numeric ids against `hearthcore/guides.py`.
- Purity check: no mutex, clock or static container in the header; only `<cstddef> <cstdint> <vector>`.

Mutation checks (each edits a copy of the header; each must produce mismatches). All 10 were caught:

| mutant | mismatches |
|---|---|
| ignore the `Active` flag | 1439 |
| ignore the cap rule (`pure < max`) | 6345 |
| treat removed spells as known | 1026 |
| ignore `HasSkill` | 906 |
| ignore the craft-skill set | 3079 |
| ignore missing `SpellInfo` | 372 |
| accept negative reagent ids | 9389 |
| drop the 8th reagent slot | 1254 |
| look only at the first skill line | 3707 |
| ignore the Craft area gate | 20 |

An eleventh variant I tried (`reagent != 0` as the "has reagent" pre-filter) is an equivalent mutant (the later `> 0`
check still decides), so I removed it instead of counting it.

## Candidate designs (standalone benchmark, not the AutoResearch engine)

I did **not** host this in the AutoResearch engine. Its backend (`hearthcore/autoresearch/blackboard.py`) is specific to
one program (a bench driver, mutants and equivalence generator for one header), the baseline step refused this sandbox
(A/A noise floor 11.1% against a 10% cap, see PR #279), and a 50x effect does not need paired-gate statistics. So the
comparison is `research/reagent_index/bench.cpp` + `run_bench.py`, with raw results in
`research/reagent_index/results_run1.json` and `results_run2.json`.

Gates in the benchmark: every candidate must equal the original rule on 18000 items (150 seeds) before it is timed.
All 10 candidates passed; none was invalid. Timing: 25 interleaved rounds, rotated start, about 4 ms per sample, medians
with inter-quartile range, per bag scan (build + all lookups), two full runs.

SYNTHETIC, sandbox. Median ns per scan (run 1 / run 2); speed-up is oracle / candidate within the same run.

| design | 20 items x 100 spells | 75 items x 350 spells | 120 items x 500 spells | verdict |
|---|---|---|---|---|
| oracle (original per-item rule) | 12.7k / 14.6k | 167k / 204k | 368k / 448k | reference |
| oracle again (A/A twin) | 11.9k / 14.6k | 173k / 204k | 373k / 445k | noise: ratio 0.94-1.03 |
| per-spell open flag precomputed, per-item spell scan | 4.4k / 5.1k | 14.6k / 17.6k | 58k / 78k | valid, 6-12x, still items x spells |
| sorted vector + binary search | 1.25k / 1.41k | 3.14k / 3.37k | 5.7k / 6.4k | valid, about 50-70x |
| `std::unordered_set` | 2.1k / 2.3k | 3.5k / 3.7k | 8.3k / 8.7k | valid, slower (node allocations) |
| flat hash (the header) | 1.08k / 1.25k | 3.13k / 3.41k | 5.0k / 5.5k | valid, about 55-80x, chosen |
| 4096-bit prefilter + sorted vector | 1.21k / 1.37k | 2.84k / 3.01k | 4.9k / 5.6k | valid, same as flat hash within spread |
| 64k direct bitmap + sorted fallback | 1.09k / 1.21k | 2.93k / 3.00k | 4.4k / 4.7k | valid, fastest at large, 8 KB zero fill per scan |
| unsorted vector, linear find | 1.09k / 1.23k | 3.11k / 3.27k | 8.4k / 9.3k | valid, degrades with set size |
| rebuild the whole index for every item | 20.8k / 24.1k | 225k / 242k | 534k / 615k | valid but 0.6-0.8x: slower than the original |

Reading of the table:

- The big win comes from building once and doing O(1)-ish lookups. The index designs are within about 10-30% of one
  another, which is the same size as the run-to-run spread, so I do not claim a real winner among them.
- The header uses the flat hash because it never allocates per node, has no sorted-order dependence and was in the top
  group at all three sizes. A sorted vector would be an equally correct, slightly smaller alternative.
- "Build per item" (no sharing) is slower than the original. A caller that has no scan context must keep calling the old
  `IsKnownReagent`. See the handoff.
- Build-per-scan versus a cache across ticks: the build is a linear pass over the spells (the part all index designs
  share). A cache would save only that pass, and it is what made #274 unsafe. Not benchmarked further.
- Caveat: in this synthetic generator only 19 / 38 / 121 reagent ids qualify per workload, so the sets are small. A real
  bot with more recipes has a bigger set; the build pass still dominates and stays linear in spells.

## Memory cost

- Index table: 4 bytes x capacity, capacity = smallest power of two >= 2 x entries (minimum 16 slots). Measured in the
  benchmark: 19 entries = 256 B, 38 = 512 B, 121 = 1024 B.
- Worst case (350 spells x 8 distinct reagents = 2800 ids): 8192 slots = 32 KB, plus about 11 KB for the builder's id
  list while building. Both are heap vectors that live only during one scan.
- Nothing persists between scans, so there is no per-bot or per-GUID table to bound or evict.

## HANDOFF for the Acer agent (native wiring; not applied here)

Call sites (master `d0b3d4b`): every `ClassifyItem` caller passes an `InventoryEvalContext` that is built once per
batch: `CompanionDuty.cpp:593`, `901`, `925`, `950`, `1595` and `Ai/Base/Actions/GuildBankAction.cpp` (~470). The index
belongs in that context.

1. **Add one function** in `CompanionCraft.cpp` (declare next to `IsKnownReagent`, `CompanionCraft.h:263`):
   `CompanionReagentIndexLogic::ReagentIndex CompanionCraft::BuildReagentIndex(Player* bot)`.
   - `areaEnabled = AreaEnabled("Craft")`, null bot gives an empty index.
   - `skills`: for each id in the 10 craft skills, fill `{id, bot->HasSkill(id), bot->GetPureSkillValue(id), bot->GetPureMaxSkillValue(id)}`
     (30 reads once per scan instead of 3 per spell row per item).
   - Loop `bot->GetSpellMap()` with the same skips as lines 2891-2897 (null, `PLAYERSPELL_REMOVED`, `!Active`, no
     `SpellInfo`). Only for a spell with some `Reagent[i] > 0`, fetch its `SkillLineAbility` rows
     (`GetSkillLineAbilityMapBounds`, as at line 2903) into a small array and call
     `builder.AddSpell(removed, active, hasInfo, info->Reagent, lines, n)`. `info->Reagent` is `int32[8]`.
2. **Change `CompanionBrain::BuildInventoryEvalContext`** (`CompanionBrain.cpp:540-574`): after
   `InventoryEvalContext::Build(...)` set `ctx.reagentIndex = CompanionCraft::BuildReagentIndex(bot)` and
   `ctx.reagentsBuilt = true`. This needs two new fields in `InventoryEvalContext`
   (`CompanionEvalContextLogic.h:32`, plus the `#include`). The struct is a value type; a rebuild after a sell batch
   (`CompanionDuty.cpp:602`, `:929`) rebuilds the index too.
3. **Change `CompanionBrain::ClassifyItem`** at `CompanionBrain.cpp:683-684`: replace
   `CompanionCraft::IsKnownReagent(bot, proto->ItemId)` with
   `(ctx->reagentsBuilt ? ctx->reagentIndex.Contains(proto->ItemId) : CompanionCraft::IsKnownReagent(bot, proto->ItemId))`.
   `ctx` is already the validated context (`:603-609`). Do the same in `ShouldTakeBack` at `CompanionDuty.cpp:882`
   (`invCtx` may be null there, so keep the fallback).
4. **Keep `IsKnownReagent`** for callers that have no context. A per-item rebuild is slower than the original (table above).
5. Cost note: the index is built with every context even when no item reaches the reagent rule. It is one linear pass
   over the spell map. If that shows up in `[SlowDutyBreakdown]`, build it lazily.

Acceptance (Acer): compare `[SlowDutyBreakdown]` `bag_scan` before and after on the same bots; check classification
logs for the same keep/sell/bank answers on a real bag. The only claim made by this PR is the synthetic comparison and
the equivalence to the original rule on generated inputs.

## What was not verified

- Nothing was compiled against AzerothCore headers; the native snippets above are descriptions, not tested code.
- No server timing. The bag_scan share (20.4% of slow-duty time) is the campaign's attribution, not mine.
- The benchmark generator is synthetic; real recipe sets and bag contents may differ.
- I did not check that the benchmark gate would reject a broken candidate (no broken candidate was fed to it); the
  differential test's mutation checks cover the header, not `bench.cpp`.
