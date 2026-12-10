#ifndef _PLAYERBOT_COMPANIONREAGENTINDEXLOGIC_H
#define _PLAYERBOT_COMPANIONREAGENTINDEXLOGIC_H

#include <cstddef>
#include <cstdint>
#include <vector>

// Pure C++17 logic for "is this item a reagent of a craft spell the bot still trains" (Craft.KeepReagents).
// Zero AzerothCore header dependencies, standard library only. Included by nothing but tests until the Acer wires it.
//
// The original rule is CompanionCraft::IsKnownReagent(bot, entry)
// (mod-playerbots-companions/src/Bot/CompanionCraft.cpp:2887-2910 on master d0b3d4b):
//   entry is a reagent (Reagent[i] > 0 and == entry, i < kReagentSlots = 8) of a spell in the bot's spell map that
//   is not PLAYERSPELL_REMOVED and is Active and has a SpellInfo, AND one of that spell's SkillLineAbility rows has
//   a craft skill line (IsCraftSkillId) that the bot has (HasSkill) and has not capped
//   (GetPureSkillValue < GetPureMaxSkillValue).  A null bot, entry 0 or Craft area disabled give false.
// That rule is run once per bag item (CompanionBrain::ClassifyItem), so one bag scan costs items x spells.
//
// This header builds the set of all such reagents ONCE (from the spells and skills as they are at that moment) and
// answers membership in O(1). There is no static state, no mutex and no clock: the index is a value that the caller
// builds at the start of a bag scan and drops at the end, so it cannot be stale relative to that scan.
namespace CompanionReagentIndexLogic
{
inline constexpr std::size_t kReagentSlots = 8;  // equals the core macro MAX_SPELL_REAGENTS (SpellInfo.h); renamed to avoid a clash

// Skill line ids as in WotLK 3.3.5 SharedDefines.h (also used in hearthcore/guides.py skill names).
inline constexpr std::uint32_t kSkillBlacksmithing = 164;
inline constexpr std::uint32_t kSkillLeatherworking = 165;
inline constexpr std::uint32_t kSkillAlchemy = 171;
inline constexpr std::uint32_t kSkillCooking = 185;
inline constexpr std::uint32_t kSkillMining = 186;
inline constexpr std::uint32_t kSkillTailoring = 197;
inline constexpr std::uint32_t kSkillEngineering = 202;
inline constexpr std::uint32_t kSkillFirstAid = 129;
inline constexpr std::uint32_t kSkillJewelcrafting = 755;
inline constexpr std::uint32_t kSkillInscription = 773;

// Exact copy of the set in the original IsCraftSkill (CompanionCraft.cpp:79-97 on master d0b3d4b; cases at lines 83-92).
// Enchanting is left out on purpose (its spells target an item). Herbalism, Skinning and Fishing are not craft skills.
inline bool IsCraftSkillId(std::uint32_t skillId)
{
    switch (skillId)
    {
        case kSkillAlchemy:
        case kSkillBlacksmithing:
        case kSkillEngineering:
        case kSkillInscription:
        case kSkillJewelcrafting:
        case kSkillLeatherworking:
        case kSkillMining:  // smelting
        case kSkillTailoring:
        case kSkillCooking:
        case kSkillFirstAid:
            return true;
        default:
            return false;
    }
}

// What the bot has for one skill line right now (HasSkill, GetPureSkillValue, GetPureMaxSkillValue).
// A line that is not listed counts as "the bot lacks this skill".
struct SkillState
{
    std::uint32_t skillId = 0;
    bool has = false;
    std::uint32_t pureValue = 0;
    std::uint32_t pureMax = 0;
};

// One entry of the bot's spell map, reduced to what the rule reads.
struct KnownSpell
{
    bool removed = false;   // playerSpell->State == PLAYERSPELL_REMOVED
    bool active = true;     // playerSpell->Active
    bool hasInfo = true;    // sSpellMgr->GetSpellInfo(spellId) != nullptr
    std::int32_t reagent[kReagentSlots] = {0, 0, 0, 0, 0, 0, 0, 0};  // SpellInfo::Reagent[] (signed in the DBC)
    std::vector<std::uint32_t> skillLines;                               // SkillLine of each SkillLineAbility row
};

struct Input
{
    bool areaEnabled = true;           // CompanionCraft::AreaEnabled("Craft")
    std::vector<KnownSpell> spells;
    std::vector<SkillState> skills;
};

// A skill line is "open" when the bot has it and has not capped it (the exact test in the original rule).
inline bool SkillOpen(std::vector<SkillState> const& skills, std::uint32_t skillId)
{
    for (SkillState const& s : skills)
        if (s.skillId == skillId)
            return s.has && s.pureValue < s.pureMax;
    return false;
}

// Immutable set of reagent item ids. Open addressing, power-of-two table, 0 = empty slot (a reagent id is always > 0).
class ReagentIndex
{
public:
    bool Contains(std::uint32_t entry) const
    {
        if (entry == 0 || table_.empty())
            return false;
        std::size_t i = Slot(entry);
        for (;;)
        {
            std::uint32_t const v = table_[i];
            if (v == entry)
                return true;
            if (v == 0)
                return false;
            i = (i + 1) & mask_;
        }
    }

    std::size_t Size() const { return size_; }
    std::size_t MemoryBytes() const { return table_.size() * sizeof(std::uint32_t); }

private:
    friend class ReagentIndexBuilder;

    std::size_t Slot(std::uint32_t k) const
    {
        return static_cast<std::size_t>((k * 2654435761u) >> 7) & mask_;
    }

    void Build(std::vector<std::uint32_t> const& ids)
    {
        table_.clear();
        size_ = 0;
        mask_ = 0;
        if (ids.empty())
            return;
        std::size_t cap = 16;
        while (cap < ids.size() * 2)
            cap <<= 1;
        table_.assign(cap, 0u);
        mask_ = cap - 1;
        for (std::uint32_t const id : ids)
        {
            std::size_t i = Slot(id);
            while (table_[i] != 0 && table_[i] != id)
                i = (i + 1) & mask_;
            if (table_[i] == 0)
            {
                table_[i] = id;
                ++size_;
            }
        }
    }

    std::vector<std::uint32_t> table_;
    std::size_t mask_ = 0;
    std::size_t size_ = 0;
};

// Streaming builder: the caller feeds the bot's spells one by one (no copy of the spell map is needed), then Finish().
class ReagentIndexBuilder
{
public:
    ReagentIndexBuilder(bool areaEnabled, std::vector<SkillState> const& skills)
        : enabled_(areaEnabled), skills_(skills)
    {
    }

    // One spell of the bot's spell map. skillLines/nSkillLines are the SkillLineAbility rows of this spell.
    void AddSpell(bool removed, bool active, bool hasInfo, std::int32_t const* reagent /* 8 entries */,
                  std::uint32_t const* skillLines, std::size_t nSkillLines)
    {
        if (!enabled_ || removed || !active || !hasInfo)
            return;
        bool anyReagent = false;
        for (std::size_t i = 0; i < kReagentSlots; ++i)
            anyReagent = anyReagent || reagent[i] > 0;
        if (!anyReagent)
            return;
        bool open = false;
        for (std::size_t i = 0; i < nSkillLines && !open; ++i)
            open = IsCraftSkillId(skillLines[i]) && SkillOpen(skills_, skillLines[i]);
        if (!open)
            return;
        for (std::size_t i = 0; i < kReagentSlots; ++i)
            if (reagent[i] > 0)
                ids_.push_back(static_cast<std::uint32_t>(reagent[i]));
    }

    ReagentIndex Finish() const
    {
        ReagentIndex idx;
        idx.Build(ids_);
        return idx;
    }

private:
    bool enabled_;
    std::vector<SkillState> const& skills_;
    std::vector<std::uint32_t> ids_;
};

// Convenience: build the index from a whole Input.
inline ReagentIndex BuildReagentIndex(Input const& in)
{
    ReagentIndexBuilder b(in.areaEnabled, in.skills);
    for (KnownSpell const& s : in.spells)
        b.AddSpell(s.removed, s.active, s.hasInfo, s.reagent, s.skillLines.data(), s.skillLines.size());
    return b.Finish();
}
}  // namespace CompanionReagentIndexLogic

#endif
