/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_EVAL_CONTEXT_LOGIC_H
#define PLAYERBOTS_COMPANION_EVAL_CONTEXT_LOGIC_H

#include "CompanionReserveLogic.h"

#include <algorithm>
#include <cstdint>
#include <functional>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

// Pure C++17 immutable per-evaluation inventory and indexed guild-bank context (Issue #45).
// Eliminates O(N^2) bag scans inside CompanionBrain::ClassifyItem loops and repeated bank-snapshot
// copies inside CompanionCraft::ChooseRecipe while preserving exact classification, rights, daily
// slot limits, and fail-closed freshness semantics.
namespace CompanionEvalContext
{
struct GeneralBagSummary
{
    bool isGeneralContainer = false;   // true only for ITEM_CLASS_CONTAINER + ITEM_SUBCLASS_CONTAINER
    std::uint32_t bagSize = 0;
    std::uint32_t freeSlots = 0;
};

struct InventoryEvalContext
{
    std::uint32_t botGuid = 0;
    std::uint32_t generalFreeSlots = 0;
    bool alreadyHasShieldEquipped = false;
    bool tankKeepsShield = false;
    std::uint32_t equippedGeneralBagCount = 0;
    std::uint32_t smallestEquippedGeneralBag = 999;
    bool protectOffSpecGear = false;
    // #300: Precomputed once per inventory scan (O(N), no O(N^2) rescan in ClassifyItem):
    // InventoryType -> (bestItemLevel, bestItemEntry) among eligible alternate-role bag candidates.
    std::unordered_map<std::uint8_t, std::pair<std::uint32_t, std::uint32_t>> bestAltRoleByInvType;
    // #367: Canonical keeper (lowest raw GUID) + count for soulbound stack=1 profession tools in bags.
    // Guarantees at least 1 copy is always OWNER_PROTECTED while extra copies can be sold or destroyed.
    std::unordered_map<std::uint32_t, std::pair<std::uint64_t, std::uint32_t>> soulboundToolKeeper;
    bool valid = false;

    void RecordSoulboundTool(std::uint32_t itemEntry, std::uint64_t rawGuid)
    {
        if (itemEntry == 0 || rawGuid == 0)
            return;
        auto it = soulboundToolKeeper.find(itemEntry);
        if (it == soulboundToolKeeper.end())
        {
            soulboundToolKeeper.emplace(itemEntry, std::make_pair(rawGuid, 1u));
            return;
        }
        if (rawGuid < it->second.first)
            it->second.first = rawGuid;
        ++it->second.second;
    }

    bool IsDuplicateSoulboundTool(std::uint32_t itemEntry, std::uint64_t rawGuid) const
    {
        auto it = soulboundToolKeeper.find(itemEntry);
        if (it == soulboundToolKeeper.end())
            return false;
        return it->second.second > 1u && rawGuid != 0 && rawGuid != it->second.first;
    }

    bool BagsTight() const { return generalFreeSlots <= 2; }

    bool IsObsoleteGeneralBag(std::uint32_t containerSlots) const
    {
        return equippedGeneralBagCount >= 4 && containerSlots < smallestEquippedGeneralBag;
    }

    void Invalidate() { valid = false; }

    bool IsValidForBot(std::uint32_t expectedBotGuid) const
    {
        return valid && botGuid != 0 && botGuid == expectedBotGuid;
    }

    static InventoryEvalContext Build(std::uint32_t botGuid_, std::uint32_t backpackFreeSlots,
                                      std::vector<GeneralBagSummary> const& equippedBags,
                                      bool hasShieldEquipped, bool keepsTankShield)
    {
        InventoryEvalContext ctx;
        ctx.botGuid = botGuid_;
        ctx.generalFreeSlots = backpackFreeSlots;
        ctx.alreadyHasShieldEquipped = hasShieldEquipped;
        ctx.tankKeepsShield = keepsTankShield;
        ctx.equippedGeneralBagCount = 0;
        ctx.smallestEquippedGeneralBag = 999;
        for (GeneralBagSummary const& bag : equippedBags)
        {
            if (!bag.isGeneralContainer)
                continue;
            ctx.generalFreeSlots += bag.freeSlots;
            ++ctx.equippedGeneralBagCount;
            ctx.smallestEquippedGeneralBag = std::min<std::uint32_t>(ctx.smallestEquippedGeneralBag, bag.bagSize);
        }
        ctx.valid = (botGuid_ != 0);
        return ctx;
    }
};

class IndexedBankContext
{
public:
    std::uint32_t guildId = 0;
    std::uint32_t botGuid = 0;
    std::uint64_t snapshotVersion = 0;
    bool valid = false;

    static IndexedBankContext Build(std::uint32_t guildId_, std::uint32_t botGuid_, std::uint64_t snapshotVersion_,
                                    bool snapshotValid,
                                    std::vector<CompanionReserveLogic::BankSlotView> const& slots,
                                    std::vector<CompanionReserveLogic::TabWithdrawPolicy> const& policies)
    {
        IndexedBankContext ctx;
        ctx.guildId = guildId_;
        ctx.botGuid = botGuid_;
        ctx.snapshotVersion = snapshotVersion_;
        if (!snapshotValid || !guildId_ || !botGuid_ || !snapshotVersion_)
        {
            ctx.valid = false;
            return ctx;
        }

        // Flat policy table for O(1) tab lookup (last policy wins, matching ComputeWithdrawableStock).
        std::vector<CompanionReserveLogic::TabWithdrawPolicy> policyTable;
        std::vector<bool> hasPolicy;
        std::uint8_t maxTab = 0;
        for (CompanionReserveLogic::TabWithdrawPolicy const& p : policies)
            maxTab = std::max(maxTab, p.tab);
        if (!policies.empty())
        {
            std::size_t const tableSize = static_cast<std::size_t>(maxTab) + 1;
            policyTable.resize(tableSize);
            hasPolicy.assign(tableSize, false);
            for (CompanionReserveLogic::TabWithdrawPolicy const& p : policies)
            {
                policyTable[p.tab] = p;
                hasPolicy[p.tab] = true;
            }
        }

        // Single flat buffer of withdrawable (entry, tab, count) tuples: 1 allocation, cache-friendly sort.
        struct EntryTabCount
        {
            std::uint32_t entry;
            std::uint8_t tab;
            std::uint32_t count;
        };
        std::vector<EntryTabCount> withdrawable;
        withdrawable.reserve(slots.size());
        ctx._viewableEntries.reserve(slots.size());

        for (CompanionReserveLogic::BankSlotView const& s : slots)
        {
            if (s.entry == 0 || s.count == 0)
                continue;
            if (s.tab >= hasPolicy.size() || !hasPolicy[s.tab])
                continue;
            CompanionReserveLogic::TabWithdrawPolicy const& pol = policyTable[s.tab];
            if (!pol.canView)
                continue;
            ctx._viewableEntries.insert(s.entry);
            if (!CompanionReserveLogic::CanWithdrawFromTab(pol))
                continue;
            withdrawable.push_back(EntryTabCount{s.entry, s.tab, s.count});
        }

        // Sort by (entry asc, tab asc, count desc) so top-K stacks per (entry, tab) are contiguous.
        std::sort(withdrawable.begin(), withdrawable.end(),
                  [](EntryTabCount const& a, EntryTabCount const& b)
                  {
                      if (a.entry != b.entry)
                          return a.entry < b.entry;
                      if (a.tab != b.tab)
                          return a.tab < b.tab;
                      return a.count > b.count;
                  });

        ctx._withdrawableByEntry.reserve(withdrawable.size());
        std::size_t i = 0;
        while (i < withdrawable.size())
        {
            std::uint32_t const entry = withdrawable[i].entry;
            std::uint32_t total = 0;
            while (i < withdrawable.size() && withdrawable[i].entry == entry)
            {
                std::uint8_t const tab = withdrawable[i].tab;
                CompanionReserveLogic::TabWithdrawPolicy const& pol = policyTable[tab];
                bool const unlimited = (pol.unlimited || pol.slotsPerDay < 0);
                std::uint32_t taken = 0;
                while (i < withdrawable.size() && withdrawable[i].entry == entry && withdrawable[i].tab == tab)
                {
                    if (unlimited || taken < pol.remainingSlotsToday)
                    {
                        total = CompanionReserveLogic::SaturatingAddU32(total, withdrawable[i].count);
                        ++taken;
                    }
                    ++i;
                }
            }
            if (total > 0)
                ctx._withdrawableByEntry[entry] = total;
        }

        ctx.valid = true;
        return ctx;
    }

    bool IsFresh(std::uint32_t currentGuildId, std::uint64_t currentSnapshotVersion) const
    {
        return valid && guildId != 0 && guildId == currentGuildId && snapshotVersion != 0 &&
               snapshotVersion == currentSnapshotVersion;
    }

    void Invalidate()
    {
        valid = false;
        snapshotVersion = 0;
    }

    bool HasViewableStock(std::uint32_t entry) const
    {
        if (!valid || !entry)
            return false;
        return _viewableEntries.find(entry) != _viewableEntries.end();
    }

    std::uint32_t WithdrawableStock(std::uint32_t entry) const
    {
        if (!valid || !entry)
            return 0;
        auto it = _withdrawableByEntry.find(entry);
        return it != _withdrawableByEntry.end() ? it->second : 0;
    }

    std::uint32_t AvailableFor(std::uint32_t entry, std::uint32_t promisedToOthers,
                               std::uint32_t reservedByOthers) const
    {
        if (!valid || !entry)
            return 0;
        std::uint32_t total = WithdrawableStock(entry);
        total = total > promisedToOthers ? total - promisedToOthers : 0u;
        return total > reservedByOthers ? total - reservedByOthers : 0u;
    }

    std::size_t IndexedEntryCount() const { return _withdrawableByEntry.size(); }

private:
    std::unordered_map<std::uint32_t, std::uint32_t> _withdrawableByEntry;
    std::unordered_set<std::uint32_t> _viewableEntries;
};

}   // namespace CompanionEvalContext

#endif
