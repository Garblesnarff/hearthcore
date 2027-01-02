/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_LIFE_H
#define PLAYERBOTS_COMPANION_LIFE_H

#include "Define.h"
#include "ObjectGuid.h"

#include <string>
#include <vector>

class Creature;
class Guild;
struct ItemTemplate;
class Player;
class PlayerbotAI;
class Quest;

// Guild Life v1: personality profiles, real Event Memory (rolling 5-10 events/bot), pair relationships,
// guild work orders with stories, owner session availability (AVAILABLE / BUSY / COMMITTED),
// contextual emotes (wave back, cheer level-ups, sit at inn), and kid-safe activity proposals.
class CompanionLife
{
public:
    enum class Availability : uint8
    {
        Available = 0,
        Busy = 1,
        Committed = 2,
    };

    struct Profile
    {
        uint32 guid = 0;
        std::string name;
        std::string archetype;
        std::string culture;
        std::string flaw;
        std::string bio;
    };

    struct EventRecord
    {
        std::string type;
        std::string summary;
        uint32 partnerGuid = 0;
        uint32 zoneId = 0;
        uint32 atSec = 0;
    };

    struct Relation
    {
        uint32 otherGuid = 0;
        uint32 runsTogether = 0;
        uint32 wipes = 0;
        uint32 helpGiven = 0;
        uint32 lootContests = 0;
        int32 affinity = 0;
        std::string lastEvent;
        uint32 updatedAt = 0;
    };

    struct WorkOrder
    {
        uint64 id = 0;
        uint32 requesterGuid = 0;
        std::string requesterName;
        uint32 crafterGuid = 0;
        std::string crafterName;
        uint64 attemptId = 0;
        uint32 itemEntry = 0;
        std::string itemName;
        uint32 quantity = 1;
        uint32 producedQty = 0;
        uint32 transferredQty = 0;
        uint32 receivedQty = 0;
        uint8 deliveryTab = 255;
        std::string story;
        std::string status;
        uint32 revision = 1;
        uint32 createdAt = 0;
        uint32 updatedAt = 0;
    };

    // World thread: periodic refresh of profiles, events, relationships, and work orders.
    static void UpdateWorld(uint32 elapsed);
    // World thread (or GM command): force reload from DB.
    static void ReloadAll();

    // Map thread: runs from CompanionBotMgr::TickBot (every 10s, O(1) fast).
    // Handles inn sitting and owner activity proposals.
    static void TickBot(PlayerbotAI* botAI);

    // Owner session awareness: returns AVAILABLE / BUSY / COMMITTED and a short truthful reason.
    static Availability GetAvailability(Player* bot, std::string& detail);
    static char const* AvailabilityName(Availability a);

    // Real event hooks (never hallucinated — strictly from real in-game events).
    static void OnLevelUp(Player* player);
    static void OnQuestComplete(Player* player, Quest const* quest);
    static void OnSkillMilestone(Player* player, uint32 skillId, uint32 newValue);
    static void OnCraftMade(Player* bot, uint32 itemEntry, std::string const& itemName, uint32 skillId,
                            uint32 producedCount = 1, uint64 callbackEventId = 0);
    // Verified guild-bank deposit hook (Issue #27): called ONLY after legal SwapItemsWithInventory moves items
    // out of crafter's bags into bankTab. Completes a claimed order only on DB-confirmed full accessible receipt.
    static void OnBankDepositVerified(Player* bot, uint32 itemEntry, uint32 transferredCount, uint32 receivedCount,
                                      uint8 bankTab, uint64 callbackEventId = 0);
    // Explicit atomic claim of an open work order by a crafter (never steals another crafter's active claim).
    static bool ClaimWorkOrder(uint64 orderId, Player* crafter, uint64& outAttemptId);
    static void OnCreatureKill(Player* killer, Creature* killed);
    static void OnPlayerDeath(Player* victim, Creature* killer);

    // Contextual emote reaction when an owner (Wonky / Logan) waves, cheers, salutes, or hugs nearby.
    static void OnTextEmote(Player* bot, ObjectGuid senderGuid, uint32 textEmote);

    // Owner whisper handler for Guild Life queries ("busy", "news", "story", "no", "later").
    // Returns true if handled.
    static bool HandleOwnerWhisper(PlayerbotAI* botAI, Player* sender, std::string const& message);

    // Create a guild work order with a story (deduplicated per requester + itemEntry).
    static bool CreateWorkOrder(uint32 requesterGuid, std::string const& requesterName, uint32 itemEntry,
                                uint32 quantity, std::string const& story);

    // Guild Life v2: autonomous work-order priority, neighbourhood presence, and weekly guild events.
    static bool HasOpenWorkOrderFor(uint32 itemEntry, uint32 crafterGuid);
    static bool HasOpenWorkOrderById(uint64 orderId, uint32 crafterGuid, uint32& outItemEntry);
    static bool HasPendingDeliveryFor(uint32 crafterGuid, uint32 itemEntry);
    static uint32 PendingDeliveryQty(uint32 crafterGuid, uint32 itemEntry);
    static uint32 ReservedBankQty(uint32 itemEntry, uint32 excludeRequesterGuid = 0);
    // Produced work-order items this crafter has not mailed yet.
    struct MailDelivery
    {
        uint64 orderId = 0;
        uint32 itemEntry = 0;
        uint32 quantity = 0;
        uint32 requesterGuid = 0;
        std::string requesterName;
    };
    static std::vector<MailDelivery> PendingMailDeliveries(uint32 crafterGuid);
    static bool PendingDeliveryIsBankRouted(uint32 crafterGuid, uint32 itemEntry);
    // The crafter carries finished items of a guild stock order.
    static bool HasBankDeliveryWaiting(Player* crafter, bool* ready = nullptr);
    static bool ReceivedByMail(uint32 requesterGuid, uint32 itemEntry);
    // Any thread. Gear orders: pieces still to craft, and gear that is meant for this companion to wear.
    static uint32 GearCraftRemaining(uint32 crafterGuid, uint32 itemEntry);
    static bool GearForRequester(uint32 requesterGuid, uint32 itemEntry);
    // Any thread. Verified craftable guild work-order demand (gear commissions + guild stock/consumable orders; Issue #32).
    struct CraftDemand
    {
        uint64 orderId = 0;
        uint32 remainingQty = 0;
        bool isGearOrder = false;
        bool isProposalBound = false;
    };
    static CraftDemand WorkOrderCraftDemand(uint32 crafterGuid, uint32 itemEntry, uint64 preferredOrderId = 0);
    // Materials orders: (order id, item, quantity) this companion may serve from what it holds.
    struct MatsNeed
    {
        uint64 orderId = 0;
        uint32 itemEntry = 0;
        uint32 quantity = 0;
        uint32 requesterGuid = 0;
    };
    static std::vector<MatsNeed> MatsNeeds(uint32 holderGuid);
    static uint32 PromisedQty(uint32 holderGuid, uint32 itemEntry);
    // Any thread. Sum of remaining undelivered quantity across open/claimed work orders for itemEntry (optionally
    // scoped to guildId) (Issue #51).
    static uint32 OpenOrderRemainingQty(uint32 itemEntry, uint32 guildId = 0);
    static bool WantsMats(uint32 holderGuid, uint32 itemEntry);
    // Records held materials as ready to send against one materials order.
    static void CreditHeldMaterials(Player* bot, MatsNeed const& need, uint32 count, uint64 callbackEventId);
    static bool IsGuildBankTransferable(ItemTemplate const* proto);
    static bool RequesterCanAccessBankTab(Guild const* guild, uint32 crafterGuid, uint32 itemEntry, uint8 bankTab);
    static bool MemberBankTabWithdrawRights(Guild const* guild, uint32 memberGuid, uint8 bankTab, bool& outCanView,
                                            int32& outSlotsPerDay, uint32* outRemainingSlotsToday = nullptr);
    static float NeighborhoodHubBonus(Player* bot, uint32 hubZoneId);
    static float WeeklyFishingBonus();
    static float WeeklyCraftBonus();
    static std::string ActiveWeeklyEventLabel();
    static uint32 TriggerWorkOrderPulse();

    // Read-only summaries for GM commands (.companion life ...).
    static std::vector<std::string> StatusLines(std::string const& botNameFilter);
    static std::vector<std::string> EventLines(std::string const& botName);
    static std::vector<std::string> RelationLines(std::string const& botNameFilter);
    static std::vector<std::string> WorkOrderLines();
    static std::vector<std::string> WeeklyEventLines();
    static void AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out);
    // 2-way WoW 3.3.5a Addon ("HGOrders") handler for real human guild players.
    // Returns true if the message belonged to HGOrders and was consumed.
    static bool HandleWorkOrderAddonMessage(Player* player, uint32 lang, std::string const& msg);
};

#endif
