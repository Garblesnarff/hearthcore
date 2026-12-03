/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_RESERVE_LOGIC_H
#define PLAYERBOTS_COMPANION_RESERVE_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <limits>
#include <string>
#include <unordered_map>
#include <vector>

// Pure C++17 atomic, permission-aware guild-bank material reservation ledger (Issue #33).
// Zero AzerothCore dependencies so CompanionCraft.cpp and standalone native unit tests execute
// the exact same bounded check-and-reserve, daily-limit, and reconciliation rules.
namespace CompanionReserveLogic
{
struct BankSlotView
{
    std::uint8_t tab = 0;
    std::uint32_t entry = 0;
    std::uint32_t count = 0;
};

struct TabWithdrawPolicy
{
    std::uint8_t tab = 0;
    bool canView = false;
    std::int32_t slotsPerDay = 0;          // -1 = unlimited, 0 = view-only (no withdraw), >0 = daily cap
    std::uint32_t remainingSlotsToday = 0; // ignored when unlimited == true
    bool unlimited = false;
};

struct ReagentRequest
{
    std::uint32_t entry = 0;
    std::uint32_t count = 0;
    std::uint32_t promisedToOthers = 0;    // work-order bank stock reserved for other requesters
};

struct ReservationRecord
{
    std::uint32_t guildId = 0;
    std::uint32_t botGuid = 0;
    std::uint32_t entry = 0;
    std::uint32_t count = 0;
    std::uint32_t planRevision = 0;
    std::uint32_t untilSec = 0;
};

struct ExpiredReservation
{
    std::uint32_t botGuid = 0;
    std::uint32_t entry = 0;
    std::uint32_t count = 0;
};

struct ReserveResult
{
    bool ok = false;
    std::string reason;
    std::uint32_t planRevision = 0;
    std::vector<ReservationRecord> granted;
    std::vector<ReservationRecord> replaced;
    std::vector<ExpiredReservation> expired;
};

struct ReconcileResult
{
    std::uint32_t matchedQty = 0;
    std::uint32_t withdrawnQty = 0;
    std::uint32_t releasedRemainderQty = 0;
    std::string reason;
    std::vector<ExpiredReservation> expired;
};

inline bool CanWithdrawFromTab(TabWithdrawPolicy const& p)
{
    if (!p.canView)
        return false;
    if (p.unlimited || p.slotsPerDay < 0)
        return true;
    return p.slotsPerDay > 0 && p.remainingSlotsToday > 0;
}

inline std::uint32_t SaturatingAddU32(std::uint32_t a, std::uint32_t b)
{
    std::uint64_t const sum = static_cast<std::uint64_t>(a) + static_cast<std::uint64_t>(b);
    return sum > std::numeric_limits<std::uint32_t>::max() ? std::numeric_limits<std::uint32_t>::max()
                                                           : static_cast<std::uint32_t>(sum);
}

class ReservationLedger
{
public:
    // Computes how many units of `entry` this member can legally withdraw from the guild bank,
    // respecting BOTH tab view+withdraw rights AND finite daily withdrawal slot caps per tab.
    static std::uint32_t ComputeWithdrawableStock(std::vector<BankSlotView> const& slots,
                                                  std::vector<TabWithdrawPolicy> const& policies,
                                                  std::uint32_t entry, bool* outHasAnyViewableStock = nullptr)
    {
        if (outHasAnyViewableStock)
            *outHasAnyViewableStock = false;
        if (!entry)
            return 0;

        std::unordered_map<std::uint8_t, TabWithdrawPolicy> policyByTab;
        policyByTab.reserve(policies.size());
        for (TabWithdrawPolicy const& p : policies)
            policyByTab[p.tab] = p;

        // Group matching slot stacks per tab so finite remainingSlotsToday caps the number of stacks.
        std::unordered_map<std::uint8_t, std::vector<std::uint32_t>> stacksByTab;
        for (BankSlotView const& s : slots)
        {
            if (s.entry != entry || s.count == 0)
                continue;
            auto pit = policyByTab.find(s.tab);
            if (pit == policyByTab.end() || !pit->second.canView)
                continue;
            if (outHasAnyViewableStock)
                *outHasAnyViewableStock = true;
            if (!CanWithdrawFromTab(pit->second))
                continue;
            stacksByTab[s.tab].push_back(s.count);
        }

        std::uint32_t total = 0;
        for (auto& [tab, counts] : stacksByTab)
        {
            TabWithdrawPolicy const& p = policyByTab[tab];
            if (p.unlimited || p.slotsPerDay < 0)
            {
                for (std::uint32_t c : counts)
                    total = SaturatingAddU32(total, c);
            }
            else
            {
                // Finite daily slot cap: take at most remainingSlotsToday largest stacks from this tab.
                std::sort(counts.begin(), counts.end(), std::greater<std::uint32_t>());
                std::size_t const take =
                    std::min<std::size_t>(counts.size(), static_cast<std::size_t>(p.remainingSlotsToday));
                for (std::size_t i = 0; i < take; ++i)
                    total = SaturatingAddU32(total, counts[i]);
            }
        }
        return total;
    }

    // Read-only planning helper: fresh withdrawable stock minus promised work orders minus other bots' active holds.
    // Fails closed (returns 0) when snapshotValid == false.
    std::uint32_t AvailableFor(std::uint32_t guildId, std::uint32_t botGuid, std::uint32_t entry, bool snapshotValid,
                               std::vector<BankSlotView> const& slots, std::vector<TabWithdrawPolicy> const& policies,
                               std::uint32_t promisedToOthers, std::uint32_t nowSec) const
    {
        if (!snapshotValid || !guildId || !botGuid || !entry)
            return 0;
        std::uint32_t total = ComputeWithdrawableStock(slots, policies, entry);
        total = total > promisedToOthers ? total - promisedToOthers : 0u;
        std::uint32_t const otherReserved = ReservedByOthers(guildId, botGuid, entry, nowSec);
        return total > otherReserved ? total - otherReserved : 0u;
    }

    // Atomic, bounded, all-or-nothing multi-reagent reservation (Issue #33).
    // Caller must hold a single mutex guarding this ledger. Either EVERY requested reagent is reserved
    // against fresh withdrawable stock, commitments, rights, daily limits, and plan revision, OR zero
    // reservations are mutated (compensating rollback).
    ReserveResult TryReserveBundle(std::uint32_t guildId, std::uint32_t botGuid,
                                   std::vector<ReagentRequest> const& requests, bool snapshotValid,
                                   std::vector<BankSlotView> const& slots,
                                   std::vector<TabWithdrawPolicy> const& policies, std::uint32_t ttlSec,
                                   std::uint32_t nowSec, std::uint32_t expectedPlanRevision = 0)
    {
        ReserveResult res;
        res.expired = PruneExpired(nowSec);

        if (!guildId || !botGuid)
        {
            res.reason = "invalid_actor_or_guild";
            return res;
        }
        if (!snapshotValid)
        {
            res.reason = "missing_snapshot";
            return res;
        }
        if (ttlSec == 0)
        {
            res.reason = "invalid_ttl";
            return res;
        }

        std::uint32_t const curRev = _planRevisionByBot[botGuid];
        if (expectedPlanRevision != 0 && expectedPlanRevision != curRev)
        {
            res.reason = "stale_plan_revision";
            res.planRevision = curRev;
            return res;
        }

        // Aggregate duplicate item entries within the bundle so total demand is checked atomically.
        std::vector<std::uint32_t> order;
        std::unordered_map<std::uint32_t, ReagentRequest> agg;
        for (ReagentRequest const& req : requests)
        {
            if (req.entry == 0 || req.count == 0)
                continue;
            auto it = agg.find(req.entry);
            if (it == agg.end())
            {
                order.push_back(req.entry);
                agg[req.entry] = req;
            }
            else
            {
                it->second.count = SaturatingAddU32(it->second.count, req.count);
                it->second.promisedToOthers = std::max(it->second.promisedToOthers, req.promisedToOthers);
            }
        }
        if (order.empty())
        {
            res.reason = "empty_request";
            return res;
        }

        // Build mutable per-tab daily slot budget so a multi-reagent bundle cannot exceed finite daily withdraw slots.
        std::unordered_map<std::uint8_t, TabWithdrawPolicy> workingPolicies;
        workingPolicies.reserve(policies.size());
        for (TabWithdrawPolicy const& p : policies)
            workingPolicies[p.tab] = p;

        // Validate every reagent before mutating any state (all-or-nothing with zero partial leaks).
        for (std::uint32_t entry : order)
        {
            ReagentRequest const& req = agg[entry];
            bool hasViewable = false;
            std::uint32_t const withdrawable = ComputeWithdrawableStock(slots, policies, entry, &hasViewable);
            if (withdrawable == 0)
            {
                res.reason = hasViewable ? "no_withdraw_rights" : "insufficient_stock";
                return res;
            }

            std::uint32_t const afterPromised =
                withdrawable > req.promisedToOthers ? withdrawable - req.promisedToOthers : 0u;
            std::uint32_t const otherReserved = ReservedByOthers(guildId, botGuid, entry, nowSec);
            std::uint32_t const available = afterPromised > otherReserved ? afterPromised - otherReserved : 0u;
            if (available < req.count)
            {
                res.reason = "insufficient_stock";
                return res;
            }

            // Verify combined daily withdraw-slot budget across the bundle (consume unlimited tabs first, then finite).
            if (!ConsumeDailySlotBudget(slots, workingPolicies, entry, req.count))
            {
                res.reason = "daily_slot_limit";
                return res;
            }
        }

        // All reagents validated: atomically replace this bot's active reservations and bump planRevision.
        std::uint32_t const nextRev = curRev + 1;
        _planRevisionByBot[botGuid] = nextRev;
        std::uint32_t const untilSec = SaturatingAddU32(nowSec, ttlSec);

        std::vector<ReservationRecord>& botHolds = _byBot[botGuid];
        res.replaced.swap(botHolds);
        botHolds.reserve(order.size());
        for (std::uint32_t entry : order)
        {
            ReservationRecord rec;
            rec.guildId = guildId;
            rec.botGuid = botGuid;
            rec.entry = entry;
            rec.count = agg[entry].count;
            rec.planRevision = nextRev;
            rec.untilSec = untilSec;
            botHolds.push_back(rec);
            res.granted.push_back(rec);
        }

        res.ok = true;
        res.reason = "reserved";
        res.planRevision = nextRev;
        return res;
    }

    // Reconciles an actual bank withdrawal (full, partial, or zero/manually-removed) against active holds.
    ReconcileResult ReconcileWithdrawal(std::uint32_t botGuid, std::uint32_t entry, std::uint32_t actualWithdrawnQty,
                                        std::uint32_t nowSec)
    {
        ReconcileResult out;
        out.expired = PruneExpired(nowSec);
        out.withdrawnQty = actualWithdrawnQty;

        auto it = _byBot.find(botGuid);
        if (it == _byBot.end())
        {
            out.reason = "no_active_reservation";
            return out;
        }

        std::uint32_t matched = 0;
        auto& vec = it->second;
        for (auto rit = vec.begin(); rit != vec.end();)
        {
            if (rit->entry == entry)
            {
                matched = SaturatingAddU32(matched, rit->count);
                rit = vec.erase(rit);
            }
            else
            {
                ++rit;
            }
        }
        if (vec.empty())
            _byBot.erase(it);

        out.matchedQty = matched;
        if (matched == 0)
        {
            out.reason = "no_active_reservation";
        }
        else if (actualWithdrawnQty == 0)
        {
            out.releasedRemainderQty = matched;
            out.reason = "manual_removed_or_blocked";
        }
        else if (actualWithdrawnQty < matched)
        {
            out.releasedRemainderQty = matched - actualWithdrawnQty;
            out.reason = "withdrawn_partial_released";
        }
        else
        {
            out.releasedRemainderQty = 0;
            out.reason = "withdrawn_full";
        }
        return out;
    }

    std::uint32_t ReleaseEntry(std::uint32_t botGuid, std::uint32_t entry, std::uint32_t nowSec,
                               std::vector<ExpiredReservation>* outExpired = nullptr)
    {
        auto expired = PruneExpired(nowSec);
        if (outExpired)
            *outExpired = std::move(expired);

        auto it = _byBot.find(botGuid);
        if (it == _byBot.end())
            return 0;
        std::uint32_t released = 0;
        auto& vec = it->second;
        for (auto rit = vec.begin(); rit != vec.end();)
        {
            if (rit->entry == entry)
            {
                released = SaturatingAddU32(released, rit->count);
                rit = vec.erase(rit);
            }
            else
            {
                ++rit;
            }
        }
        if (vec.empty())
            _byBot.erase(it);
        return released;
    }

    std::vector<ReservationRecord> ReleaseAll(std::uint32_t botGuid)
    {
        std::vector<ReservationRecord> released;
        auto it = _byBot.find(botGuid);
        if (it == _byBot.end())
            return released;
        released.swap(it->second);
        _byBot.erase(it);
        return released;
    }

    std::vector<ExpiredReservation> PruneExpired(std::uint32_t nowSec)
    {
        std::vector<ExpiredReservation> expired;
        for (auto it = _byBot.begin(); it != _byBot.end();)
        {
            auto& vec = it->second;
            for (auto rit = vec.begin(); rit != vec.end();)
            {
                if (nowSec >= rit->untilSec)
                {
                    expired.push_back(ExpiredReservation{it->first, rit->entry, rit->count});
                    rit = vec.erase(rit);
                }
                else
                {
                    ++rit;
                }
            }
            if (vec.empty())
                it = _byBot.erase(it);
            else
                ++it;
        }
        return expired;
    }

    std::uint32_t PlanRevision(std::uint32_t botGuid) const
    {
        auto it = _planRevisionByBot.find(botGuid);
        return it == _planRevisionByBot.end() ? 0u : it->second;
    }

    std::uint32_t ReservedByOthers(std::uint32_t guildId, std::uint32_t excludeBotGuid, std::uint32_t entry,
                                   std::uint32_t nowSec) const
    {
        std::uint32_t reserved = 0;
        for (auto const& [otherGuid, vec] : _byBot)
        {
            if (otherGuid == excludeBotGuid)
                continue;
            for (ReservationRecord const& r : vec)
                if (r.guildId == guildId && r.entry == entry && nowSec < r.untilSec)
                    reserved = SaturatingAddU32(reserved, r.count);
        }
        return reserved;
    }

    // Issue #45: Single-pass snapshot of all active reservations by other guildmates (acquires mutex once per planning call).
    std::unordered_map<std::uint32_t, std::uint32_t> SnapshotReservedByOthers(std::uint32_t guildId,
                                                                               std::uint32_t excludeBotGuid,
                                                                               std::uint32_t nowSec) const
    {
        std::unordered_map<std::uint32_t, std::uint32_t> reservedByEntry;
        for (auto const& [otherGuid, vec] : _byBot)
        {
            if (otherGuid == excludeBotGuid)
                continue;
            for (ReservationRecord const& r : vec)
            {
                if (r.guildId == guildId && nowSec < r.untilSec && r.entry != 0 && r.count > 0)
                {
                    auto& acc = reservedByEntry[r.entry];
                    acc = SaturatingAddU32(acc, r.count);
                }
            }
        }
        return reservedByEntry;
    }

    std::uint32_t HeldByBot(std::uint32_t botGuid, std::uint32_t entry, std::uint32_t nowSec) const
    {
        auto it = _byBot.find(botGuid);
        if (it == _byBot.end())
            return 0;
        std::uint32_t held = 0;
        for (ReservationRecord const& r : it->second)
            if (r.entry == entry && nowSec < r.untilSec)
                held = SaturatingAddU32(held, r.count);
        return held;
    }

    std::uint32_t TotalReserved(std::uint32_t guildId, std::uint32_t entry, std::uint32_t nowSec) const
    {
        return ReservedByOthers(guildId, 0, entry, nowSec);
    }

private:
    static bool ConsumeDailySlotBudget(std::vector<BankSlotView> const& slots,
                                       std::unordered_map<std::uint8_t, TabWithdrawPolicy>& policies,
                                       std::uint32_t entry, std::uint32_t needed)
    {
        if (needed == 0)
            return true;

        std::uint32_t remaining = needed;
        // Pass 1: use unlimited-withdrawal tabs first so finite daily slots are preserved.
        for (BankSlotView const& s : slots)
        {
            if (s.entry != entry || s.count == 0)
                continue;
            auto pit = policies.find(s.tab);
            if (pit == policies.end() || !pit->second.canView)
                continue;
            if (pit->second.unlimited || pit->second.slotsPerDay < 0)
            {
                if (s.count >= remaining)
                    return true;
                remaining -= s.count;
            }
        }

        // Pass 2: draw from finite-daily-slot tabs (largest stacks first within each tab).
        std::unordered_map<std::uint8_t, std::vector<std::uint32_t>> finiteStacks;
        for (BankSlotView const& s : slots)
        {
            if (s.entry != entry || s.count == 0)
                continue;
            auto pit = policies.find(s.tab);
            if (pit == policies.end() || !CanWithdrawFromTab(pit->second))
                continue;
            if (!pit->second.unlimited && pit->second.slotsPerDay > 0)
                finiteStacks[s.tab].push_back(s.count);
        }

        for (auto& [tab, counts] : finiteStacks)
        {
            TabWithdrawPolicy& p = policies[tab];
            std::sort(counts.begin(), counts.end(), std::greater<std::uint32_t>());
            for (std::uint32_t c : counts)
            {
                if (p.remainingSlotsToday == 0)
                    break;
                --p.remainingSlotsToday;
                if (c >= remaining)
                    return true;
                remaining -= c;
            }
        }
        return remaining == 0;
    }

    std::unordered_map<std::uint32_t, std::vector<ReservationRecord>> _byBot;
    std::unordered_map<std::uint32_t, std::uint32_t> _planRevisionByBot;
};
}  // namespace CompanionReserveLogic

#endif
