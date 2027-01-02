/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_WORK_ORDER_LOGIC_H
#define PLAYERBOTS_COMPANION_WORK_ORDER_LOGIC_H

#include <algorithm>
#include <cstdint>
#include <deque>
#include <functional>
#include <string>
#include <unordered_set>
#include <vector>

// Pure C++17 work-order claim, production, legal bank delivery, reservation, and proposal-completion state machine
// (Issue #27). Zero AzerothCore dependencies so both CompanionLife.cpp and standalone native unit tests execute
// the exact same verification logic.
namespace CompanionWorkOrderLogic
{
inline constexpr std::uint8_t TAB_NONE = 255;
inline constexpr std::uint8_t TAB_MAIL = 254;   // delivery_tab of an order delivered to the requester by mail
inline constexpr std::size_t MAX_CALLBACK_CACHE = 2048;
inline constexpr std::uint32_t DELIVERY_RESERVE_TTL_SEC = 172800;   // 48h reservation window for delivered orders
inline constexpr std::uint32_t MAX_ACTIVE_WORK_ORDERS = 64;         // explicit admission cap (Issue #34)
inline constexpr std::uint32_t OPEN_ORDER_EXPIRY_SEC = 172800;      // 48h expiry for unclaimed open orders
inline constexpr std::uint32_t CLAIM_STALE_RELEASE_SEC = 21600;     // 6h zero-progress claim TTL -> release to open
inline constexpr std::uint32_t CLAIMED_STALL_EXPIRY_SEC = 86400;    // 24h inactivity grace for in-progress claims

// Guild stock orders (tagged by the Quartermaster) are delivered to the guild bank; a companion's own need is mailed.
inline bool IsBankRouted(std::string const& story)
{
    return story.find("[P1 Supply]") != std::string::npos || story.find("[P2 Buff]") != std::string::npos;
}

struct OrderState
{
    std::uint64_t id = 0;
    std::uint32_t requesterGuid = 0;
    std::string requesterName;
    std::uint32_t crafterGuid = 0;
    std::string crafterName;
    std::uint64_t attemptId = 0;
    std::uint32_t itemEntry = 0;
    std::string itemName;
    std::uint32_t quantity = 1;         // requested quantity
    std::uint32_t producedQty = 0;      // verified crafted quantity for this attempt
    std::uint32_t transferredQty = 0;   // verified quantity removed from crafter bags into guild bank
    std::uint32_t receivedQty = 0;      // verified quantity received into requester-accessible guild bank tab
    std::uint8_t deliveryTab = TAB_NONE;
    std::string story;
    std::string status = "open";        // open | claimed | delivered | expired
    std::uint32_t revision = 1;
    std::uint32_t createdAt = 0;
    std::uint32_t updatedAt = 0;
};

// A guild stock order that is fully crafted but not yet in the bank.
inline bool IsReadyBankDelivery(OrderState const& wo)
{
    return wo.status == "claimed" && IsBankRouted(wo.story) && wo.producedQty >= wo.quantity &&
           wo.producedQty > wo.transferredQty;
}

// Gear for a named wearer: crafted even without a skill-up, kept by its crafter, worn by the requester.
inline bool IsGearOrder(std::string const& story) { return story.find("[Gear]") != std::string::npos; }
// Materials for the requester: whoever already holds them sends them.
inline bool IsMatsOrder(std::string const& story) { return story.find("[Mats]") != std::string::npos; }

inline constexpr float ORDER_WAIVER_MAX_YARDS = 4000.0f;   // a finished order does not pull a crafter further than this

// Score of a bank trip made to deliver guild stock. A finished order within range is not charged for the distance (a
// far bank would otherwise lose to any quest); anything else is, so it goes along when the bank is near.
inline float DeliveryTripScore(float need, float weight, float travel, float travelWeight, bool ready, float yards)
{
    bool const waived = ready && yards <= ORDER_WAIVER_MAX_YARDS;
    return need * weight - (waived ? 0.0f : travel * travelWeight);
}

struct ProposalState
{
    std::uint64_t proposalId = 0;
    std::uint32_t crafterGuid = 0;
    std::uint64_t orderId = 0;
    std::uint32_t itemEntry = 0;
    std::uint32_t snapshotRev = 1;
    std::string status;
    std::uint32_t expiresAt = 0;
};

struct ActionResult
{
    bool ok = false;
    bool duplicate = false;
    bool stateChanged = false;
    bool completedNow = false;   // true ONLY on the single atomic claimed -> delivered transition
    std::uint64_t orderId = 0;
    std::uint64_t attemptId = 0;
    std::uint32_t expectedRevision = 0;
    std::uint32_t newRevision = 0;
    std::uint32_t creditedQty = 0;
    std::uint32_t creditedReceivedQty = 0;
    std::string previousStatus;
    OrderState order;
    std::string reason;
};

class BoundedIdSet
{
public:
    bool Contains(std::uint64_t id) const { return id != 0 && _set.count(id) > 0; }

    void Insert(std::uint64_t id)
    {
        if (id == 0 || !_set.insert(id).second)
            return;
        _fifo.push_back(id);
        while (_fifo.size() > MAX_CALLBACK_CACHE)
        {
            _set.erase(_fifo.front());
            _fifo.pop_front();
        }
    }

    void Clear()
    {
        _set.clear();
        _fifo.clear();
    }

private:
    std::unordered_set<std::uint64_t> _set;
    std::deque<std::uint64_t> _fifo;
};

// Progress-aware work-order timeout policy (Issue #34):
// - Unclaimed 'open' orders expire after OPEN_ORDER_EXPIRY_SEC (48h).
// - Zero-progress 'claimed' orders idle past CLAIM_STALE_RELEASE_SEC (6h) are released back to 'open'
//   (unless already past the 48h open deadline, in which case they expire).
// - Active 'claimed' orders with verified progress or recent activity (updatedAt within CLAIMED_STALL_EXPIRY_SEC)
//   are NOT terminated by a fixed 48h createdAt cutoff; they expire only when both createdAt > 48h AND
//   updatedAt > 24h idle.
enum class TimeoutAction : std::uint8_t
{
    None = 0,
    ReleaseStaleClaim = 1,
    Expire = 2,
};

inline TimeoutAction EvaluateOrderTimeout(OrderState const& wo, std::uint32_t nowSec)
{
    if (wo.id == 0 || nowSec == 0)
        return TimeoutAction::None;
    if (wo.status == "open")
    {
        if (wo.createdAt > 0 && nowSec > wo.createdAt + OPEN_ORDER_EXPIRY_SEC)
            return TimeoutAction::Expire;
        return TimeoutAction::None;
    }
    if (wo.status == "claimed")
    {
        bool const pastOpenDeadline = wo.createdAt > 0 && nowSec > wo.createdAt + OPEN_ORDER_EXPIRY_SEC;
        std::uint32_t const lastTouch = wo.updatedAt > 0 ? wo.updatedAt : wo.createdAt;
        bool const hasProgress = wo.producedQty > 0 || wo.transferredQty > 0 || wo.receivedQty > 0;
        if (!hasProgress && lastTouch > 0 && nowSec > lastTouch + CLAIM_STALE_RELEASE_SEC)
        {
            if (pastOpenDeadline)
                return TimeoutAction::Expire;
            // Materials orders are pinned to a named holder (crafterGuid != 0 while open); never wipe holder.
            return IsMatsOrder(wo.story) ? TimeoutAction::None : TimeoutAction::ReleaseStaleClaim;
        }
        if (pastOpenDeadline && lastTouch > 0 && nowSec > lastTouch + CLAIMED_STALL_EXPIRY_SEC)
            return TimeoutAction::Expire;
    }
    return TimeoutAction::None;
}

// Validates whether a native proposal may transition to 'completed' upon verified order delivery.
inline bool CanCompleteProposal(ProposalState const& prop, std::uint64_t completedOrderId, std::uint32_t crafterGuid,
                                std::uint32_t nowSec)
{
    if (prop.proposalId == 0 || completedOrderId == 0 || crafterGuid == 0)
        return false;
    if (prop.crafterGuid != crafterGuid || prop.orderId != completedOrderId)
        return false;
    if (prop.status != "accepted" && prop.status != "executing")
        return false;
    if (prop.expiresAt <= nowSec)
        return false;
    return true;
}

class Tracker
{
public:
    void LoadOrders(std::vector<OrderState> orders, std::uint64_t maxPersistedAttemptId = 0)
    {
        if (maxPersistedAttemptId >= _nextAttemptId)
            _nextAttemptId = maxPersistedAttemptId + 1;
        for (OrderState const& wo : orders)
            if (wo.attemptId >= _nextAttemptId)
                _nextAttemptId = wo.attemptId + 1;
        _orders = std::move(orders);
    }

    // Restores authoritative DB state for an order when a guarded DB CAS update did not match (e.g. expiry race).
    void RollbackOrReplaceOrder(OrderState const& authoritative)
    {
        if (authoritative.attemptId >= _nextAttemptId)
            _nextAttemptId = authoritative.attemptId + 1;
        for (OrderState& wo : _orders)
        {
            if (wo.id == authoritative.id)
            {
                wo = authoritative;
                return;
            }
        }
        _orders.push_back(authoritative);
    }

    std::vector<OrderState> const& Orders() const { return _orders; }
    std::vector<OrderState>& OrdersMutable() { return _orders; }

    // Explicit bounded admission check (Issue #34): rejects duplicates with exact existingOrderId
    // and rejects admission overflow once active (open/claimed) orders reach maxActive.
    bool CanAdmitNewOrder(std::uint32_t requesterGuid, std::uint32_t itemEntry, std::uint32_t maxActive,
                          std::string& outBlockedReason, std::uint64_t& outExistingOrderId) const
    {
        outBlockedReason.clear();
        outExistingOrderId = 0;
        if (!requesterGuid || !itemEntry)
        {
            outBlockedReason = "invalid_request";
            return false;
        }
        std::uint32_t activeCount = 0;
        for (OrderState const& wo : _orders)
        {
            if (wo.status != "open" && wo.status != "claimed")
                continue;
            ++activeCount;
            if (wo.requesterGuid == requesterGuid && wo.itemEntry == itemEntry)
            {
                outBlockedReason = "duplicate_active_order";
                outExistingOrderId = wo.id;
                return false;
            }
        }
        if (maxActive > 0 && activeCount >= maxActive)
        {
            outBlockedReason = "active_order_cap_reached";
            return false;
        }
        return true;
    }

    // Progress-aware, idempotent in-memory timeout revalidation (Issue #34).
    // Returns list of orders whose state changed (released stale claim or expired).
    std::vector<OrderState> ApplyTimeoutRevalidation(std::uint32_t nowSec)
    {
        std::vector<OrderState> changed;
        for (OrderState& wo : _orders)
        {
            TimeoutAction const act = EvaluateOrderTimeout(wo, nowSec);
            if (act == TimeoutAction::ReleaseStaleClaim)
            {
                wo.status = "open";
                wo.crafterGuid = 0;
                wo.crafterName.clear();
                wo.attemptId = 0;
                ++wo.revision;
                wo.updatedAt = nowSec;
                changed.push_back(wo);
            }
            else if (act == TimeoutAction::Expire)
            {
                wo.status = "expired";
                ++wo.revision;
                wo.updatedAt = nowSec;
                changed.push_back(wo);
            }
        }
        return changed;
    }

    void ResetCallbacks()
    {
        _craftCallbacks.Clear();
        _deliveryCallbacks.Clear();
    }

    bool HasOpenOrderFor(std::uint32_t itemEntry, std::uint32_t crafterGuid) const
    {
        if (!itemEntry || !crafterGuid)
            return false;
        for (OrderState const& wo : _orders)
        {
            if (wo.id == 0 || wo.itemEntry != itemEntry || wo.requesterGuid == crafterGuid)
                continue;
            if (wo.status == "open" && wo.crafterGuid == 0)
                return true;
            if (wo.status == "claimed" && wo.crafterGuid == crafterGuid && wo.producedQty < wo.quantity)
                return true;
        }
        return false;
    }

    bool HasOpenOrderById(std::uint64_t orderId, std::uint32_t crafterGuid, std::uint32_t& outItemEntry) const
    {
        outItemEntry = 0;
        if (!orderId || !crafterGuid)
            return false;
        for (OrderState const& wo : _orders)
        {
            if (wo.id != orderId || wo.requesterGuid == crafterGuid)
                continue;
            if ((wo.status == "open" && wo.crafterGuid == 0) ||
                (wo.status == "claimed" && wo.crafterGuid == crafterGuid && wo.receivedQty < wo.quantity))
            {
                outItemEntry = wo.itemEntry;
                return true;
            }
        }
        return false;
    }

    // Exact craftable work-order demand for a crafter and itemEntry (Issue #32):
    // covers ALL craftable open/claimed guild work orders (potions, food, gear commissions, raid supplies, etc.),
    // excluding [Mats] transfers, self-orders, other-guild orders, other-crafter claims, and fulfilled/expired orders.
    struct OrderProductionDemand
    {
        std::uint64_t orderId = 0;
        std::uint32_t remainingQty = 0;
        bool isGearOrder = false;
        bool isProposalBound = false;
    };

    template <typename SameGuildFn>
    OrderProductionDemand WorkOrderCraftRemaining(std::uint32_t crafterGuid, std::uint32_t itemEntry,
                                                  std::uint64_t preferredOrderId, SameGuildFn const& sameGuild,
                                                  std::uint32_t nowSec = 0) const
    {
        OrderProductionDemand best;
        if (!crafterGuid || !itemEntry)
            return best;

        auto remainingFor = [&](OrderState const& wo) -> std::uint32_t
        {
            if (wo.id == 0 || wo.itemEntry != itemEntry || wo.requesterGuid == crafterGuid)
                return 0;
            if (IsMatsOrder(wo.story))
                return 0;
            if (nowSec > 0 && EvaluateOrderTimeout(wo, nowSec) == TimeoutAction::Expire)
                return 0;
            if (!sameGuild(wo.requesterGuid))
                return 0;
            // Allow open unassigned orders OR open orders pre-assigned to this crafter (e.g. gear commissions).
            bool const eligibleOpen = (wo.status == "open" && (wo.crafterGuid == 0 || wo.crafterGuid == crafterGuid));
            bool const eligibleClaimed = (wo.status == "claimed" && wo.crafterGuid == crafterGuid);
            if (!eligibleOpen && !eligibleClaimed)
                return 0;
            if (wo.producedQty >= wo.quantity || wo.receivedQty >= wo.quantity)
                return 0;
            return std::min(wo.quantity - wo.producedQty, wo.quantity - wo.receivedQty);
        };

        // 1. Exact preferred/proposal-bound order takes top priority.
        if (preferredOrderId != 0)
        {
            for (OrderState const& wo : _orders)
            {
                if (wo.id != preferredOrderId)
                    continue;
                std::uint32_t const rem = remainingFor(wo);
                if (rem > 0)
                    return OrderProductionDemand{wo.id, rem, IsGearOrder(wo.story), true};
            }
        }

        // 2. Otherwise prefer an order already claimed by this crafter, then [Gear] commission, then oldest open order.
        int bestTier = -1;  // 3=claimed gear, 2=claimed normal, 1=open gear, 0=open normal
        for (OrderState const& wo : _orders)
        {
            std::uint32_t const rem = remainingFor(wo);
            if (rem == 0)
                continue;
            bool const claimed = (wo.status == "claimed");
            bool const gear = IsGearOrder(wo.story);
            int const tier = (claimed ? 2 : 0) + (gear ? 1 : 0);
            if (tier > bestTier || (tier == bestTier && (best.orderId == 0 || wo.id < best.orderId)))
            {
                bestTier = tier;
                best = OrderProductionDemand{wo.id, rem, gear, false};
            }
        }
        return best;
    }

    // Returns exact remaining produced-but-undelivered quantity for this crafter's claimed order.
    std::uint32_t PendingDeliveryQty(std::uint32_t crafterGuid, std::uint32_t itemEntry,
                                     std::uint32_t* outRequesterGuid = nullptr) const
    {
        if (outRequesterGuid)
            *outRequesterGuid = 0;
        if (!crafterGuid || !itemEntry)
            return 0;
        for (OrderState const& wo : _orders)
        {
            if (wo.id == 0 || wo.status != "claimed" || wo.crafterGuid != crafterGuid || wo.itemEntry != itemEntry)
                continue;
            if (wo.producedQty > wo.transferredQty && wo.receivedQty < wo.quantity)
            {
                if (outRequesterGuid)
                    *outRequesterGuid = wo.requesterGuid;
                return std::min(wo.producedQty - wo.transferredQty, wo.quantity - wo.receivedQty);
            }
        }
        return 0;
    }

    bool HasPendingDeliveryFor(std::uint32_t crafterGuid, std::uint32_t itemEntry,
                               std::uint32_t* outRequesterGuid = nullptr) const
    {
        return PendingDeliveryQty(crafterGuid, itemEntry, outRequesterGuid) > 0;
    }

    // True when what this crafter still owes of itemEntry goes to the guild bank.
    bool PendingDeliveryIsBankRouted(std::uint32_t crafterGuid, std::uint32_t itemEntry) const
    {
        for (OrderState const& wo : _orders)
            if (wo.id > 0 && wo.status == "claimed" && wo.crafterGuid == crafterGuid && wo.itemEntry == itemEntry &&
                wo.producedQty > wo.transferredQty && wo.receivedQty < wo.quantity)
                return IsBankRouted(wo.story);
        return false;
    }

    // Items a requester got by mail for an order delivered within the reservation window: it keeps them.
    bool ReceivedByMail(std::uint32_t requesterGuid, std::uint32_t itemEntry, std::uint32_t nowSec) const
    {
        for (OrderState const& wo : _orders)
            if (wo.id > 0 && wo.requesterGuid == requesterGuid && wo.itemEntry == itemEntry && !IsBankRouted(wo.story) &&
                wo.deliveryTab == TAB_MAIL && wo.receivedQty > 0 && wo.updatedAt + DELIVERY_RESERVE_TTL_SEC >= nowSec)
                return true;
        return false;
    }

    // Pieces of itemEntry this crafter still has to make for gear orders.
    std::uint32_t GearCraftRemaining(std::uint32_t crafterGuid, std::uint32_t itemEntry,
                                     std::function<bool(std::uint32_t)> const& recipientOk = nullptr) const
    {
        std::uint32_t total = 0;
        for (OrderState const& wo : _orders)
            if (wo.id > 0 && wo.itemEntry == itemEntry && IsGearOrder(wo.story) && wo.requesterGuid != crafterGuid &&
                wo.producedQty < wo.quantity &&
                ((wo.status == "open" && wo.crafterGuid == 0) ||
                 (wo.status == "claimed" && wo.crafterGuid == crafterGuid)) &&
                (!recipientOk || recipientOk(wo.requesterGuid)))
                total += wo.quantity - wo.producedQty;
        return total;
    }

    // Everything this holder has recorded for delivery of itemEntry and not yet sent, over all its orders.
    std::uint32_t PromisedQty(std::uint32_t holderGuid, std::uint32_t itemEntry) const
    {
        std::uint32_t total = 0;
        for (OrderState const& wo : _orders)
            if (wo.id > 0 && wo.status == "claimed" && wo.crafterGuid == holderGuid && wo.itemEntry == itemEntry &&
                wo.producedQty > wo.transferredQty)
                total += wo.producedQty - wo.transferredQty;
        return total;
    }

    // Materials orders this companion may serve from what it holds. An order that names a holder is that
    // companion's alone.
    struct MatsNeed
    {
        std::uint64_t orderId = 0;
        std::uint32_t itemEntry = 0;
        std::uint32_t quantity = 0;
        std::uint32_t requesterGuid = 0;
    };
    std::vector<MatsNeed> MatsNeeds(std::uint32_t holderGuid) const
    {
        std::vector<MatsNeed> out;
        for (OrderState const& wo : _orders)
            if (wo.id > 0 && IsMatsOrder(wo.story) && wo.requesterGuid != holderGuid && wo.producedQty < wo.quantity &&
                ((wo.status == "open" && (wo.crafterGuid == 0 || wo.crafterGuid == holderGuid)) ||
                 (wo.status == "claimed" && wo.crafterGuid == holderGuid)))
                out.push_back({wo.id, wo.itemEntry, wo.quantity - wo.producedQty, wo.requesterGuid});
        return out;
    }

    // A gear order that reached (or is held in the guild bank for) this requester within the reservation window.
    bool GearForRequester(std::uint32_t requesterGuid, std::uint32_t itemEntry, std::uint32_t nowSec) const
    {
        for (OrderState const& wo : _orders)
            if (wo.id > 0 && wo.requesterGuid == requesterGuid && wo.itemEntry == itemEntry && IsGearOrder(wo.story) &&
                wo.status == "delivered" && wo.updatedAt + DELIVERY_RESERVE_TTL_SEC >= nowSec)
                return true;
        return false;
    }

    // Quantity of itemEntry currently reserved in the guild bank for requesters of active partial or recent
    // delivered work orders. Prevents bank auto-organize/sell/withdraw from stripping delivered order stock.
    std::uint32_t ReservedBankQty(std::uint32_t itemEntry, std::uint32_t nowSec,
                                  std::uint32_t excludeRequesterGuid = 0) const
    {
        if (!itemEntry)
            return 0;
        std::uint64_t total = 0;
        for (OrderState const& wo : _orders)
        {
            if (wo.id == 0 || wo.itemEntry != itemEntry || wo.receivedQty == 0 || wo.deliveryTab == TAB_MAIL ||
                IsBankRouted(wo.story))   // guild stock is for everyone
                continue;
            if (excludeRequesterGuid && wo.requesterGuid == excludeRequesterGuid)
                continue;
            if (wo.status == "claimed")
                total += wo.receivedQty;
            else if (wo.status == "delivered" &&
                     (nowSec == 0 || wo.updatedAt + DELIVERY_RESERVE_TTL_SEC >= nowSec))
                total += wo.receivedQty;
        }
        return total > UINT32_MAX ? UINT32_MAX : static_cast<std::uint32_t>(total);
    }

    ActionResult ClaimOrder(std::uint64_t orderId, std::uint32_t crafterGuid, std::string const& crafterName,
                            bool itemIsTransferable, bool recipientInSameGuild, std::uint32_t nowSec)
    {
        ActionResult res;
        if (orderId == 0)
        {
            res.reason = "invalid_order_id";
            return res;
        }
        if (crafterGuid == 0)
        {
            res.reason = "invalid_crafter";
            return res;
        }
        if (!itemIsTransferable)
        {
            res.reason = "bound_item";
            return res;
        }
        if (!recipientInSameGuild)
        {
            res.reason = "recipient_missing";
            return res;
        }
        OrderState* target = FindById(orderId);
        if (!target)
        {
            res.reason = "no_matching_order";
            return res;
        }
        if (target->requesterGuid == crafterGuid)
        {
            res.reason = "self_order";
            return res;
        }
        if (target->status == "claimed")
        {
            if (target->crafterGuid == crafterGuid)
            {
                res.ok = true;
                res.stateChanged = false;
                res.orderId = target->id;
                res.attemptId = target->attemptId;
                res.expectedRevision = target->revision;
                res.newRevision = target->revision;
                res.previousStatus = target->status;
                res.order = *target;
                res.reason = "already_claimed_by_self";
                return res;
            }
            res.reason = "claimed_by_other";
            return res;
        }
        if (target->status != "open" || target->crafterGuid != 0)
        {
            res.reason = "order_not_open";
            return res;
        }

        res.previousStatus = target->status;
        res.expectedRevision = target->revision;
        target->status = "claimed";
        target->crafterGuid = crafterGuid;
        target->crafterName = crafterName;
        target->attemptId = NextAttemptId();
        target->revision += 1;
        target->updatedAt = nowSec;

        res.ok = true;
        res.stateChanged = true;
        res.orderId = target->id;
        res.attemptId = target->attemptId;
        res.newRevision = target->revision;
        res.order = *target;
        res.reason = "claimed";
        return res;
    }

    // Records verified crafted output toward an eligible order. NEVER marks delivered; crafting into own bags
    // is production only and requires verified guild-bank transfer & accessible receipt before delivery completes.
    ActionResult RecordProduction(std::uint32_t crafterGuid, std::string const& crafterName, std::uint32_t itemEntry,
                                  std::uint32_t producedDelta, std::uint64_t preferredOrderId, bool itemIsTransferable,
                                  std::function<bool(std::uint32_t)> const& recipientInSameGuildFn,
                                  std::uint64_t callbackId, std::uint32_t nowSec)
    {
        ActionResult res;
        if (!crafterGuid || !itemEntry)
        {
            res.reason = "invalid_args";
            return res;
        }
        if (producedDelta == 0)
        {
            res.reason = "zero_quantity";
            return res;
        }
        if (!itemIsTransferable)
        {
            res.reason = "bound_item";
            return res;
        }
        if (_craftCallbacks.Contains(callbackId))
        {
            res.ok = true;
            res.duplicate = true;
            res.reason = "duplicate_callback";
            return res;
        }

        OrderState* target = nullptr;
        if (preferredOrderId > 0)
        {
            OrderState* pref = FindById(preferredOrderId);
            if (!pref || pref->itemEntry != itemEntry)
            {
                res.reason = "preferred_order_unavailable";
                return res;
            }
            if (pref->requesterGuid == crafterGuid)
            {
                res.reason = "self_order";
                return res;
            }
            if (pref->status == "claimed" && pref->crafterGuid != crafterGuid)
            {
                res.reason = "claimed_by_other";
                return res;
            }
            if ((pref->status == "open" && (pref->crafterGuid == 0 || pref->crafterGuid == crafterGuid)) ||
                (pref->status == "claimed" && pref->crafterGuid == crafterGuid))
            {
                target = pref;
            }
            else
            {
                res.reason = "order_not_open";
                return res;
            }
        }
        else
        {
            // 1. Prefer an active order already claimed by THIS crafter that still needs production.
            for (OrderState& wo : _orders)
            {
                if (wo.id > 0 && wo.status == "claimed" && wo.crafterGuid == crafterGuid && wo.itemEntry == itemEntry &&
                    wo.requesterGuid != crafterGuid && wo.producedQty < wo.quantity)
                {
                    target = &wo;
                    break;
                }
            }
            // 2. Otherwise claim an unclaimed open order (NEVER overwrite another crafter's claim).
            if (!target)
            {
                for (OrderState& wo : _orders)
                {
                    if (wo.id > 0 && wo.status == "open" && wo.crafterGuid == 0 && wo.itemEntry == itemEntry &&
                        wo.requesterGuid != crafterGuid)
                    {
                        target = &wo;
                        break;
                    }
                }
            }
        }

        if (!target)
        {
            res.reason = "no_matching_order";
            return res;
        }
        if (!recipientInSameGuildFn || !recipientInSameGuildFn(target->requesterGuid))
        {
            res.reason = "recipient_missing";
            return res;
        }

        std::uint32_t const remaining =
            target->quantity > target->producedQty ? (target->quantity - target->producedQty) : 0;
        if (remaining == 0)
        {
            res.ok = true;
            res.stateChanged = false;
            res.orderId = target->id;
            res.attemptId = target->attemptId;
            res.expectedRevision = target->revision;
            res.newRevision = target->revision;
            res.previousStatus = target->status;
            res.order = *target;
            res.reason = "already_produced_full";
            return res;
        }

        std::uint32_t const credited = std::min(remaining, producedDelta);
        res.previousStatus = target->status;
        res.expectedRevision = target->revision;
        if (target->status == "open")
        {
            target->status = "claimed";
            target->crafterGuid = crafterGuid;
            target->crafterName = crafterName;
            target->attemptId = NextAttemptId();
        }
        target->producedQty += credited;
        target->revision += 1;
        target->updatedAt = nowSec;
        _craftCallbacks.Insert(callbackId);

        res.ok = true;
        res.stateChanged = true;
        res.completedNow = false;   // crafting for oneself is NEVER delivery
        res.orderId = target->id;
        res.attemptId = target->attemptId;
        res.newRevision = target->revision;
        res.creditedQty = credited;
        res.order = *target;
        res.reason = target->producedQty >= target->quantity ? "produced_ready_for_delivery" : "produced_partial";
        return res;
    }

    // Records verified legal guild-bank deposit toward THIS crafter's claimed order, tracking transferredQty
    // (bag removal) and receivedQty (accessible bank tab receipt) separately.
    ActionResult RecordBankDelivery(std::uint32_t crafterGuid, std::uint32_t itemEntry, std::uint32_t transferredDelta,
                                    std::uint32_t receivedDelta, std::uint8_t bankTab, bool itemIsTransferable,
                                    std::function<bool(std::uint32_t)> const& recipientInSameGuildFn,
                                    std::function<bool(std::uint32_t, std::uint8_t)> const& recipientCanAccessTabFn,
                                    std::uint64_t callbackId, std::uint32_t nowSec)
    {
        ActionResult res;
        if (!crafterGuid || !itemEntry)
        {
            res.reason = "invalid_args";
            return res;
        }
        if (transferredDelta == 0)
        {
            res.reason = "zero_quantity";
            return res;
        }
        if (bankTab == TAB_NONE)
        {
            res.reason = "bank_full";
            return res;
        }
        if (!itemIsTransferable)
        {
            res.reason = "bound_item";
            return res;
        }
        if (_deliveryCallbacks.Contains(callbackId))
        {
            res.ok = true;
            res.duplicate = true;
            res.reason = "duplicate_callback";
            return res;
        }

        // Match the first active claimed order with produced items still awaiting delivery (matches PendingDeliveryQty).
        OrderState* target = nullptr;
        bool foundClaimedWithoutProd = false;
        for (OrderState& wo : _orders)
        {
            if (wo.id > 0 && wo.status == "claimed" && wo.crafterGuid == crafterGuid && wo.itemEntry == itemEntry &&
                wo.requesterGuid != crafterGuid && wo.receivedQty < wo.quantity)
            {
                if (wo.producedQty > wo.transferredQty)
                {
                    target = &wo;
                    break;
                }
                foundClaimedWithoutProd = true;
            }
        }
        if (!target)
        {
            res.reason = foundClaimedWithoutProd ? "nothing_produced_to_deliver" : "no_claimed_order";
            return res;
        }
        if (!recipientInSameGuildFn || !recipientInSameGuildFn(target->requesterGuid))
        {
            res.reason = "recipient_missing";
            return res;
        }
        if (!recipientCanAccessTabFn || !recipientCanAccessTabFn(target->requesterGuid, bankTab))
        {
            res.reason = "tab_inaccessible";
            return res;
        }

        std::uint32_t const deliverable = target->producedQty - target->transferredQty;
        std::uint32_t const remTransfer =
            target->quantity > target->transferredQty ? (target->quantity - target->transferredQty) : 0;
        std::uint32_t const creditT = std::min({transferredDelta, deliverable, remTransfer});
        if (creditT == 0)
        {
            res.reason = "nothing_remaining";
            return res;
        }

        std::uint32_t const newTransferred = target->transferredQty + creditT;
        std::uint32_t const remReceive =
            target->quantity > target->receivedQty ? (target->quantity - target->receivedQty) : 0;
        std::uint32_t const maxReceivable =
            newTransferred > target->receivedQty ? (newTransferred - target->receivedQty) : 0;
        std::uint32_t const creditR = std::min({receivedDelta, remReceive, maxReceivable});

        res.previousStatus = target->status;
        res.expectedRevision = target->revision;
        target->transferredQty = newTransferred;
        target->receivedQty += creditR;
        target->deliveryTab = bankTab;
        target->revision += 1;
        target->updatedAt = nowSec;

        bool const fullyDelivered = target->producedQty >= target->quantity &&
                                    target->transferredQty >= target->quantity &&
                                    target->receivedQty >= target->quantity;
        if (fullyDelivered)
            target->status = "delivered";

        _deliveryCallbacks.Insert(callbackId);

        res.ok = true;
        res.stateChanged = true;
        res.completedNow = fullyDelivered;
        res.orderId = target->id;
        res.attemptId = target->attemptId;
        res.newRevision = target->revision;
        res.creditedQty = creditT;
        res.creditedReceivedQty = creditR;
        res.order = *target;
        res.reason = fullyDelivered ? "delivered_complete" : "delivered_partial";
        return res;
    }

private:
    OrderState* FindById(std::uint64_t orderId)
    {
        for (OrderState& wo : _orders)
            if (wo.id == orderId)
                return &wo;
        return nullptr;
    }

    std::uint64_t NextAttemptId()
    {
        if (_nextAttemptId == 0)
            _nextAttemptId = 1;
        return _nextAttemptId++;
    }

    std::vector<OrderState> _orders;
    std::uint64_t _nextAttemptId = 1;
    BoundedIdSet _craftCallbacks;
    BoundedIdSet _deliveryCallbacks;
};

// ---------------------------------------------------------------------------
// 2-way WoW 3.3.5a Addon protocol ("HGOrders") for player-driven work orders.
// Wire format over LANG_ADDON whisper: "HGOrders\t<payload>" (max 254 bytes).
// Client -> Server: "LIST", "CLAIM|<id>", "UNCLAIM|<id>", "DONE|<id>"
// Server -> Client: "BEGIN|<n>", "ROW|<id>|<status>|<item>|<qty>|<req>|<crafter>|<story>",
//                   "END|<n>", "ACK|<op>|<id>|<ok|err>|<reason>"
// ---------------------------------------------------------------------------
inline constexpr char const* ADDON_PREFIX = "HGOrders";
inline constexpr std::uint32_t LANG_ADDON_WIRE = 0xFFFFFFFFu;
inline constexpr std::size_t MAX_ADDON_WIRE_BYTES = 240;

enum class AddonCmd : std::uint8_t
{
    None = 0,
    List = 1,
    Claim = 2,
    Unclaim = 3,
    Done = 4,
};

struct AddonRequest
{
    AddonCmd cmd = AddonCmd::None;
    std::uint64_t orderId = 0;
    bool matchedPrefix = false;
    bool valid = false;
};

inline bool ParseStrictPositiveUint64(std::string const& s, std::uint64_t& out)
{
    if (s.empty() || s.size() > 19)
        return false;
    std::uint64_t v = 0;
    for (char ch : s)
    {
        if (ch < '0' || ch > '9')
            return false;
        v = v * 10u + static_cast<std::uint64_t>(ch - '0');
    }
    if (v == 0)
        return false;
    out = v;
    return true;
}

inline AddonRequest ParseAddonRequest(std::uint32_t lang, std::string const& rawMsg)
{
    AddonRequest req;
    if (lang != LANG_ADDON_WIRE)
        return req;
    std::string const env = std::string(ADDON_PREFIX) + "\t";
    if (rawMsg.size() < env.size() || rawMsg.compare(0, env.size(), env) != 0)
        return req;
    req.matchedPrefix = true;
    std::string const payload = rawMsg.substr(env.size());
    if (payload == "LIST")
    {
        req.cmd = AddonCmd::List;
        req.valid = true;
        return req;
    }
    std::size_t const sep = payload.find('|');
    if (sep == std::string::npos)
        return req;
    std::string const op = payload.substr(0, sep);
    std::string const arg = payload.substr(sep + 1);
    std::uint64_t id = 0;
    if (!ParseStrictPositiveUint64(arg, id))
        return req;
    if (op == "CLAIM")
        req.cmd = AddonCmd::Claim;
    else if (op == "UNCLAIM")
        req.cmd = AddonCmd::Unclaim;
    else if (op == "DONE")
        req.cmd = AddonCmd::Done;
    else
        return req;
    req.orderId = id;
    req.valid = true;
    return req;
}

inline std::string SanitizeWireField(std::string const& s, std::size_t maxLen)
{
    std::string out;
    out.reserve(s.size() < maxLen ? s.size() : maxLen);
    for (char ch : s)
    {
        if (out.size() >= maxLen)
            break;
        if (ch == '|' || ch == '\t' || ch == '\r' || ch == '\n')
            out.push_back(' ');
        else if (static_cast<unsigned char>(ch) >= 0x20)
            out.push_back(ch);
    }
    return out;
}

struct WorkOrderWireRow
{
    std::uint64_t id = 0;
    std::string status;
    std::uint32_t itemEntry = 0;
    std::uint32_t quantity = 1;
    std::string requesterName;
    std::string crafterName;
    std::string story;
};

inline std::string FormatOrderRow(WorkOrderWireRow const& r)
{
    std::string head = "ROW|" + std::to_string(r.id) + "|" + SanitizeWireField(r.status, 16) + "|" +
                       std::to_string(r.itemEntry) + "|" + std::to_string(r.quantity) + "|" +
                       SanitizeWireField(r.requesterName, 24) + "|" + SanitizeWireField(r.crafterName, 24) + "|";
    std::size_t const prefixLen = std::string(ADDON_PREFIX).size() + 1;
    std::size_t const budget =
        (MAX_ADDON_WIRE_BYTES > prefixLen + head.size()) ? (MAX_ADDON_WIRE_BYTES - prefixLen - head.size()) : 0u;
    return head + SanitizeWireField(r.story, budget);
}

struct AddonResult
{
    bool ok = false;
    std::string text;
};

// The order's row after the UPDATE decides the answer, not the click.
inline AddonResult JudgeAddonResult(AddonCmd cmd, std::string const& status, std::uint32_t crafterGuid,
                                    std::uint32_t playerGuid, std::string const& crafterName)
{
    bool const mine = playerGuid != 0 && crafterGuid == playerGuid;
    if (cmd == AddonCmd::Claim && status == "claimed" && mine)
        return {true, "claimed"};
    if (cmd == AddonCmd::Unclaim && status == "open")
        return {true, "open again"};
    if (cmd == AddonCmd::Done && status == "delivered" && mine)
        return {true, "delivered"};
    if (status == "claimed" && !mine)
        return {false, "already claimed by " + (crafterName.empty() ? std::string("another crafter") : crafterName)};
    return {false, "order is " + status};
}

inline std::string FormatAddonAck(std::string const& op, std::uint64_t orderId, bool ok, std::string const& reason)
{
    return "ACK|" + SanitizeWireField(op, 12) + "|" + std::to_string(orderId) + "|" + (ok ? "ok" : "err") + "|" +
           SanitizeWireField(reason, 48);
}

}  // namespace CompanionWorkOrderLogic

#endif
