// Differential harness for CompanionReagentIndexLogic.h (test only, not shipped).
// Reads generated cases from stdin, builds the index ONCE per case, and compares Contains(item) with a literal
// transcription of the ORIGINAL per-item rule (CompanionCraft::IsKnownReagent, CompanionCraft.cpp:2887-2910) for every item.
#include "CompanionReagentIndexLogic.h"

#include <cstdint>
#include <cstdio>
#include <iostream>
#include <vector>

using namespace CompanionReagentIndexLogic;

// Independent literal copy of the craft set (ids from hearthcore/guides.py), NOT taken from the header under test.
static bool OracleIsCraftSkill(std::uint32_t id)
{
    static const std::uint32_t ids[] = {164, 165, 171, 185, 186, 197, 202, 333, 129, 755, 773};
    for (std::uint32_t v : ids)
        if (v == id)
            return true;
    return false;
}

static bool OracleHasSkill(Input const& in, std::uint32_t id)
{
    for (auto const& s : in.skills) if (s.skillId == id) return s.has;
    return false;
}
static std::uint32_t OraclePure(Input const& in, std::uint32_t id)
{
    for (auto const& s : in.skills) if (s.skillId == id) return s.pureValue;
    return 0;
}
static std::uint32_t OracleMax(Input const& in, std::uint32_t id)
{
    for (auto const& s : in.skills) if (s.skillId == id) return s.pureMax;
    return 0;
}

// Transcription of the original function body. bot is never null here (the null-bot branch is a caller concern).
static bool OracleIsKnownReagent(Input const& in, std::uint32_t entry)
{
    if (!entry || !in.areaEnabled)
        return false;
    for (KnownSpell const& sp : in.spells)
    {
        if (sp.removed || !sp.active)
            continue;
        if (!sp.hasInfo)
            continue;
        bool uses = false;
        for (std::uint8_t i = 0; i < 8 && !uses; ++i)
            uses = sp.reagent[i] > 0 && static_cast<std::uint32_t>(sp.reagent[i]) == entry;
        if (!uses)
            continue;
        for (std::uint32_t line : sp.skillLines)
            if (OracleIsCraftSkill(line) && OracleHasSkill(in, line) && OraclePure(in, line) < OracleMax(in, line))
                return true;
    }
    return false;
}

int main()
{
    std::uint64_t cases = 0, comparisons = 0, mismatches = 0, positives = 0, indexTrue = 0;
    std::uint64_t nCases = 0;
    if (!(std::cin >> nCases))
        return 2;
    for (std::uint64_t c = 0; c < nCases; ++c)
    {
        Input in;
        int area = 0;
        std::size_t nskills = 0, nspells = 0, nitems = 0;
        std::cin >> area >> nskills >> nspells >> nitems;
        in.areaEnabled = area != 0;
        for (std::size_t i = 0; i < nskills; ++i)
        {
            SkillState s;
            int has = 0;
            std::cin >> s.skillId >> has >> s.pureValue >> s.pureMax;
            s.has = has != 0;
            in.skills.push_back(s);
        }
        for (std::size_t i = 0; i < nspells; ++i)
        {
            KnownSpell sp;
            int removed = 0, active = 0, hasInfo = 0;
            std::size_t nl = 0;
            std::cin >> removed >> active >> hasInfo;
            sp.removed = removed != 0;
            sp.active = active != 0;
            sp.hasInfo = hasInfo != 0;
            for (int r = 0; r < 8; ++r)
                std::cin >> sp.reagent[r];
            std::cin >> nl;
            for (std::size_t k = 0; k < nl; ++k)
            {
                std::uint32_t l = 0;
                std::cin >> l;
                sp.skillLines.push_back(l);
            }
            in.spells.push_back(std::move(sp));
        }
        ReagentIndex idx = BuildReagentIndex(in);  // once per case
        for (std::size_t i = 0; i < nitems; ++i)
        {
            unsigned long long raw = 0;
            std::cin >> raw;
            std::uint32_t const item = static_cast<std::uint32_t>(raw);
            bool const want = OracleIsKnownReagent(in, item);
            bool const got = idx.Contains(item);
            ++comparisons;
            positives += want ? 1 : 0;
            indexTrue += got ? 1 : 0;
            if (want != got)
            {
                if (mismatches < 5)
                    std::fprintf(stderr, "MISMATCH case=%llu item=%u oracle=%d index=%d\n", (unsigned long long)c, item,
                                 (int)want, (int)got);
                ++mismatches;
            }
        }
        ++cases;
    }
    std::printf("cases=%llu comparisons=%llu positives=%llu index_true=%llu mismatches=%llu\n", (unsigned long long)cases,
                (unsigned long long)comparisons, (unsigned long long)positives, (unsigned long long)indexTrue,
                (unsigned long long)mismatches);
    return mismatches == 0 ? 0 : 1;
}
