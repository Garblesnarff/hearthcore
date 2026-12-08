/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_STATE_MERGE_LOGIC_H
#define PLAYERBOTS_COMPANION_STATE_MERGE_LOGIC_H

#include "CompanionWorkOrderLogic.h"

#include <algorithm>
#include <cstdint>
#include <deque>
#include <limits>
#include <string>
#include <unordered_map>
#include <unordered_set>
#include <vector>

// Pure C++17 state-merge and stale-reload protection for native guild state (Issue #37).
// Zero AzerothCore dependencies so CompanionLife.cpp, CompanionBrain.cpp, and standalone unit tests
// execute the exact same reconciliation rules.
//
// Authoritative writer boundaries:
// - companion_relationships: C++ CompanionLife is the sole writer (atomic SQL increments + epoch merge).
// - companion_events:        C++ CompanionLife is the sole writer (append-only + merge newest-first).
// - companion_work_orders:   Shared creation (C++ + Python), guarded CAS transitions (C++ + dashboard).
//                            Reloads merge by (revision, status rank, reload epoch, pending-insert grace).
// - companion_proposals:     Python creates 'proposed'; C++ transitions proposed -> accepted/executing -> terminal.
//                            Terminal tombstones + monotonic status rank prevent stale reloads from resurrecting
//                            completed/expired/interrupted/rejected proposals.
namespace CompanionStateMergeLogic
{
inline constexpr std::uint32_t DEFAULT_ASYNC_GRACE_SEC = 60;

inline std::uint32_t SaturatingAddU32(std::uint32_t base, std::uint32_t delta)
{
    std::uint64_t const sum = static_cast<std::uint64_t>(base) + static_cast<std::uint64_t>(delta);
    return sum > std::numeric_limits<std::uint32_t>::max() ? std::numeric_limits<std::uint32_t>::max()
                                                           : static_cast<std::uint32_t>(sum);
}

inline std::int32_t SaturatingAddI32(std::int32_t base, std::int32_t delta)
{
    std::int64_t const sum = static_cast<std::int64_t>(base) + static_cast<std::int64_t>(delta);
    if (sum > std::numeric_limits<std::int32_t>::max())
        return std::numeric_limits<std::int32_t>::max();
    if (sum < std::numeric_limits<std::int32_t>::min())
        return std::numeric_limits<std::int32_t>::min();
    return static_cast<std::int32_t>(sum);
}

// ---------------------------------------------------------------------------
// 1. Relationship Counter Merge (companion_relationships)
// ---------------------------------------------------------------------------
struct RelationRecord
{
    std::uint32_t otherGuid = 0;
    std::uint32_t runsTogether = 0;
    std::uint32_t wipes = 0;
    std::uint32_t helpGiven = 0;
    std::uint32_t lootContests = 0;
    std::int32_t affinity = 0;
    std::string lastEvent;
    std::uint32_t updatedAt = 0;
};

struct RelationDelta
{
    std::uint32_t addRuns = 0;
    std::uint32_t addWipes = 0;
    std::uint32_t addHelp = 0;
    std::uint32_t addLoot = 0;
    std::int32_t addAffinity = 0;
    std::string lastEvent;
};

class RelationStore
{
public:
    struct Entry
    {
        RelationRecord rec;
        std::uint64_t lastLocalSeq = 0;
        std::uint32_t lastLocalAtSec = 0;
        bool hasDbBase = false;
    };

    std::uint64_t BeginReload() const { return _seq; }

    RelationRecord ApplyLocalBump(std::uint64_t pairKey, std::uint32_t otherGuid, RelationDelta const& d,
                                  std::uint32_t nowSec)
    {
        ++_seq;
        Entry& e = _entries[pairKey];
        e.rec.otherGuid = otherGuid;
        e.rec.runsTogether = SaturatingAddU32(e.rec.runsTogether, d.addRuns);
        e.rec.wipes = SaturatingAddU32(e.rec.wipes, d.addWipes);
        e.rec.helpGiven = SaturatingAddU32(e.rec.helpGiven, d.addHelp);
        e.rec.lootContests = SaturatingAddU32(e.rec.lootContests, d.addLoot);
        e.rec.affinity = SaturatingAddI32(e.rec.affinity, d.addAffinity);
        if (nowSec >= e.rec.updatedAt)
        {
            e.rec.lastEvent = d.lastEvent;
            e.rec.updatedAt = nowSec;
        }
        e.lastLocalSeq = _seq;
        e.lastLocalAtSec = nowSec;
        return e.rec;
    }

    void MergeReload(std::unordered_map<std::uint64_t, RelationRecord> const& dbRows, std::uint64_t reloadStartSeq,
                     std::uint32_t nowSec, std::uint32_t asyncGraceSec = DEFAULT_ASYNC_GRACE_SEC)
    {
        std::unordered_map<std::uint64_t, Entry> merged;
        merged.reserve(std::max(dbRows.size(), _entries.size()));

        for (auto const& [key, db] : dbRows)
        {
            auto it = _entries.find(key);
            if (it == _entries.end())
            {
                merged[key] = Entry{db, 0, 0, true};
                continue;
            }

            Entry const& local = it->second;
            bool const bumpedDuringReload = local.lastLocalSeq > reloadStartSeq;
            bool const withinGrace =
                local.lastLocalSeq > 0 && nowSec <= local.lastLocalAtSec + asyncGraceSec;
            bool const dbBehindMonotonic =
                db.runsTogether < local.rec.runsTogether || db.wipes < local.rec.wipes ||
                db.helpGiven < local.rec.helpGiven || db.lootContests < local.rec.lootContests;

            // If local entry was bumped before its first DB base was loaded (startup race) and the DB already
            // had an older row from before the bump, fold the local deltas onto the DB base so affinity is exact.
            if (!local.hasDbBase && bumpedDuringReload && db.updatedAt <= local.rec.updatedAt)
            {
                Entry folded;
                folded.rec.otherGuid = db.otherGuid ? db.otherGuid : local.rec.otherGuid;
                folded.rec.runsTogether = SaturatingAddU32(db.runsTogether, local.rec.runsTogether);
                folded.rec.wipes = SaturatingAddU32(db.wipes, local.rec.wipes);
                folded.rec.helpGiven = SaturatingAddU32(db.helpGiven, local.rec.helpGiven);
                folded.rec.lootContests = SaturatingAddU32(db.lootContests, local.rec.lootContests);
                folded.rec.affinity = SaturatingAddI32(db.affinity, local.rec.affinity);
                folded.rec.lastEvent = local.rec.lastEvent;
                folded.rec.updatedAt = std::max(db.updatedAt, local.rec.updatedAt);
                folded.lastLocalSeq = local.lastLocalSeq;
                folded.lastLocalAtSec = local.lastLocalAtSec;
                folded.hasDbBase = true;
                merged[key] = std::move(folded);
                continue;
            }

            // If DB has already caught up (no bump during reload, DB monotonic counters >= local, and DB
            // updatedAt >= local updatedAt), accept DB directly so converged state is always clean.
            bool const dbCaughtUp = !bumpedDuringReload && !dbBehindMonotonic && db.updatedAt >= local.rec.updatedAt;
            if (!dbCaughtUp && (bumpedDuringReload || withinGrace || dbBehindMonotonic))
            {
                Entry kept = local;
                kept.hasDbBase = true;
                kept.rec.otherGuid = db.otherGuid ? db.otherGuid : local.rec.otherGuid;
                kept.rec.runsTogether = std::max(local.rec.runsTogether, db.runsTogether);
                kept.rec.wipes = std::max(local.rec.wipes, db.wipes);
                kept.rec.helpGiven = std::max(local.rec.helpGiven, db.helpGiven);
                kept.rec.lootContests = std::max(local.rec.lootContests, db.lootContests);
                if (db.updatedAt > local.rec.updatedAt && !bumpedDuringReload)
                {
                    kept.rec.lastEvent = db.lastEvent;
                    kept.rec.updatedAt = db.updatedAt;
                }
                merged[key] = std::move(kept);
            }
            else
            {
                merged[key] = Entry{db, 0, 0, true};
            }
        }

        // Preserve locally-created pairs whose async INSERT had not landed when ReloadAll queried DB.
        for (auto const& [key, local] : _entries)
        {
            if (merged.count(key) > 0)
                continue;
            bool const bumpedDuringReload = local.lastLocalSeq > reloadStartSeq;
            bool const withinGrace =
                local.lastLocalSeq > 0 && nowSec <= local.lastLocalAtSec + asyncGraceSec;
            if (bumpedDuringReload || withinGrace)
                merged[key] = local;
        }

        _entries.swap(merged);
    }

    std::unordered_map<std::uint64_t, Entry> const& Entries() const { return _entries; }

    RelationRecord const* Find(std::uint64_t pairKey) const
    {
        auto it = _entries.find(pairKey);
        return it == _entries.end() ? nullptr : &it->second.rec;
    }

    void Clear()
    {
        _entries.clear();
        _seq = 0;
    }

private:
    std::unordered_map<std::uint64_t, Entry> _entries;
    std::uint64_t _seq = 0;
};

// ---------------------------------------------------------------------------
// 2. Event Queue Merge (companion_events)
// ---------------------------------------------------------------------------
struct EventEntry
{
    std::string type;
    std::string summary;
    std::uint32_t partnerGuid = 0;
    std::uint32_t zoneId = 0;
    std::uint32_t atSec = 0;

    bool operator==(EventEntry const& o) const
    {
        return atSec == o.atSec && partnerGuid == o.partnerGuid && zoneId == o.zoneId && type == o.type &&
               summary == o.summary;
    }
};

inline std::unordered_map<std::uint32_t, std::deque<EventEntry>> MergeEventQueues(
    std::unordered_map<std::uint32_t, std::deque<EventEntry>> const& localEvents,
    std::unordered_map<std::uint32_t, std::deque<EventEntry>> const& dbEvents,
    std::unordered_map<std::uint32_t, std::uint64_t> const& localSeqByGuid, std::uint64_t reloadStartSeq,
    std::uint32_t nowSec, std::size_t maxPerBot, std::uint32_t asyncGraceSec = DEFAULT_ASYNC_GRACE_SEC)
{
    std::unordered_map<std::uint32_t, std::deque<EventEntry>> merged;
    std::unordered_set<std::uint32_t> allGuids;
    allGuids.reserve(localEvents.size() + dbEvents.size());
    for (auto const& [g, _] : dbEvents)
        allGuids.insert(g);
    for (auto const& [g, _] : localEvents)
        allGuids.insert(g);

    for (std::uint32_t guid : allGuids)
    {
        std::vector<EventEntry> combined;
        auto dbIt = dbEvents.find(guid);
        if (dbIt != dbEvents.end())
            combined.assign(dbIt->second.begin(), dbIt->second.end());

        std::uint32_t maxDbAtSec = 0;
        for (EventEntry const& ev : combined)
            maxDbAtSec = std::max(maxDbAtSec, ev.atSec);

        auto locIt = localEvents.find(guid);
        if (locIt != localEvents.end())
        {
            auto seqIt = localSeqByGuid.find(guid);
            bool const recordedDuringReload = seqIt != localSeqByGuid.end() && seqIt->second > reloadStartSeq;
            for (EventEntry const& ev : locIt->second)
            {
                bool const withinGrace = nowSec <= ev.atSec + asyncGraceSec;
                bool const newerThanDb = recordedDuringReload && ev.atSec >= maxDbAtSec;
                if (!withinGrace && !newerThanDb)
                    continue;
                if (std::find(combined.begin(), combined.end(), ev) == combined.end())
                    combined.push_back(ev);
            }
        }

        if (combined.empty())
            continue;
        std::stable_sort(combined.begin(), combined.end(),
                         [](EventEntry const& a, EventEntry const& b) { return a.atSec > b.atSec; });
        if (combined.size() > maxPerBot)
            combined.resize(maxPerBot);
        merged[guid].assign(combined.begin(), combined.end());
    }
    return merged;
}

// ---------------------------------------------------------------------------
// 3. Work-Order Reload Merge (companion_work_orders)
// ---------------------------------------------------------------------------
inline std::uint8_t WorkOrderStatusRank(std::string const& status)
{
    if (status == "open")
        return 1;
    if (status == "claimed")
        return 2;
    // 'admin_closed' = operator close from the dashboard (not a delivery); terminal so a stale local copy never revives it.
    if (status == "delivered" || status == "expired" || status == "cancelled" || status == "failed" ||
        status == "rejected" || status == "admin_closed")
        return 3;
    return 0;
}

inline void UpsertOrderDedup(std::vector<CompanionWorkOrderLogic::OrderState>& orders,
                             CompanionWorkOrderLogic::OrderState order)
{
    if (order.id == 0)
        return;
    for (auto& existing : orders)
    {
        if (existing.id == order.id)
        {
            if (order.revision > existing.revision ||
                (order.revision == existing.revision &&
                 WorkOrderStatusRank(order.status) > WorkOrderStatusRank(existing.status)))
                existing = std::move(order);
            return;
        }
    }
    orders.insert(orders.begin(), std::move(order));
}

inline std::vector<CompanionWorkOrderLogic::OrderState> MergeWorkOrders(
    std::vector<CompanionWorkOrderLogic::OrderState> const& currentOrders,
    std::vector<CompanionWorkOrderLogic::OrderState> const& dbOrders,
    std::unordered_map<std::uint64_t, std::uint64_t> const& localSeqByOrderId, std::uint64_t reloadStartSeq,
    std::uint32_t nowSec, std::uint32_t asyncGraceSec = DEFAULT_ASYNC_GRACE_SEC)
{
    std::unordered_map<std::uint64_t, CompanionWorkOrderLogic::OrderState> prevById;
    prevById.reserve(currentOrders.size());
    for (auto const& prev : currentOrders)
    {
        if (prev.id == 0)
            continue;
        auto it = prevById.find(prev.id);
        if (it == prevById.end() || prev.revision > it->second.revision)
            prevById[prev.id] = prev;
    }

    std::vector<CompanionWorkOrderLogic::OrderState> merged;
    merged.reserve(dbOrders.size() + currentOrders.size());
    std::unordered_set<std::uint64_t> seenIds;
    seenIds.reserve(dbOrders.size() + currentOrders.size());

    for (auto const& dbOrder : dbOrders)
    {
        if (dbOrder.id == 0 || !seenIds.insert(dbOrder.id).second)
            continue;

        CompanionWorkOrderLogic::OrderState chosen = dbOrder;
        auto pit = prevById.find(dbOrder.id);
        if (pit != prevById.end())
        {
            auto const& prev = pit->second;
            auto seqIt = localSeqByOrderId.find(dbOrder.id);
            bool const mutatedDuringReload = seqIt != localSeqByOrderId.end() && seqIt->second > reloadStartSeq;
            bool const withinGrace = nowSec <= prev.updatedAt + asyncGraceSec;

            // A confirmed delivered order must never be regressed to open/claimed by a stale snapshot,
            // while an authoritative DB terminal status (e.g. expired/cancelled) at >= revision still wins.
            bool const dbIsTerminal = WorkOrderStatusRank(dbOrder.status) == 3;
            if (prev.status == "delivered" && !dbIsTerminal && prev.revision >= dbOrder.revision)
            {
                chosen = prev;
            }
            else if (prev.revision > dbOrder.revision && (mutatedDuringReload || withinGrace) && !dbIsTerminal)
            {
                chosen = prev;
            }
            else if (prev.revision == dbOrder.revision &&
                     WorkOrderStatusRank(prev.status) > WorkOrderStatusRank(dbOrder.status) &&
                     (mutatedDuringReload || withinGrace) && !dbIsTerminal)
            {
                chosen = prev;
            }
        }
        merged.push_back(std::move(chosen));
    }

    // Preserve locally-inserted or recently-delivered orders that were not yet visible to the reload SELECT.
    for (auto const& prev : currentOrders)
    {
        if (prev.id == 0 || seenIds.count(prev.id) > 0)
            continue;
        auto seqIt = localSeqByOrderId.find(prev.id);
        bool const mutatedDuringReload = seqIt != localSeqByOrderId.end() && seqIt->second > reloadStartSeq;
        bool const recentCreate = prev.createdAt > 0 && nowSec <= prev.createdAt + asyncGraceSec;
        bool const recentDelivered =
            prev.status == "delivered" &&
            ((prev.updatedAt > 0 && nowSec <= prev.updatedAt + asyncGraceSec) ||
             ((CompanionWorkOrderLogic::IsGearOrder(prev.story) || CompanionWorkOrderLogic::IsMatsOrder(prev.story)) &&
              prev.updatedAt + CompanionWorkOrderLogic::DELIVERY_RESERVE_TTL_SEC > nowSec));

        if (mutatedDuringReload || recentCreate || recentDelivered)
        {
            seenIds.insert(prev.id);
            merged.push_back(prev);
        }
    }

    return merged;
}

// ---------------------------------------------------------------------------
// 4. Proposal Lifecycle & Stale-Reload Guard (companion_proposals)
// ---------------------------------------------------------------------------
inline std::uint8_t ProposalStatusRank(std::string const& status)
{
    if (status == "proposed")
        return 1;
    if (status == "accepted")
        return 2;
    if (status == "executing")
        return 3;
    if (status == "completed" || status == "expired" || status == "interrupted" || status == "rejected")
        return 4;
    return 0;
}

inline bool IsTerminalProposalStatus(std::string const& status)
{
    return ProposalStatusRank(status) == 4;
}

inline bool CanTransitionProposal(std::string const& currentStatus, std::string const& targetStatus)
{
    std::uint8_t const cur = ProposalStatusRank(currentStatus);
    std::uint8_t const nxt = ProposalStatusRank(targetStatus);
    if (cur == 0 || nxt == 0 || cur == 4)
        return false;
    return nxt > cur;
}

inline bool ShouldIgnoreLoadedProposal(std::uint64_t proposalId, std::string const& dbStatus, std::uint32_t expiresAt,
                                       std::uint32_t nowSec, CompanionWorkOrderLogic::BoundedIdSet const& terminalIds)
{
    if (proposalId == 0)
        return true;
    if (terminalIds.Contains(proposalId))
        return true;
    if (IsTerminalProposalStatus(dbStatus))
        return true;
    if (expiresAt <= nowSec)
        return true;
    return false;
}
}  // namespace CompanionStateMergeLogic

#endif
