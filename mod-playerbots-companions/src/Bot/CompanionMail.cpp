/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionMail.h"

#include <algorithm>
#include <atomic>
#include <memory>
#include <mutex>
#include <unordered_map>
#include <vector>

#include "Bag.h"
#include "CharacterCache.h"
#include "CompanionBrain.h"
#include "CompanionCraft.h"
#include "CompanionDuty.h"
#include "CompanionEnchantLogic.h"
#include "CompanionLife.h"
#include "CompanionWorkOrderLogic.h"
#include "DatabaseEnv.h"
#include "GameTime.h"
#include "Item.h"
#include "Log.h"
#include "Mail.h"
#include "ObjectAccessor.h"
#include "Player.h"
#include "PlayerbotAI.h"
#include "PlayerbotOperation.h"
#include "PlayerbotWorldThreadProcessor.h"
#include "WorldPacket.h"
#include "WorldSession.h"

namespace
{
// Above a craft session (about 110) plus the switch margin: a mailbox visit is short and has its own retry delay.
constexpr float SEND_NEED = 140.0f;
constexpr float COLLECT_NEED = 140.0f;
constexpr uint32 RETRY_SECONDS = 600;          // after a visit, so a refused move cannot loop
constexpr uint32 MAX_TAKEN_PER_VISIT = 12;

char const* const WORK_ORDER_SUBJECT = "Guild work order";
char const* const DE_PARCEL_SUBJECT = "Guild disenchant";

struct GuildEnchanterEntry
{
    uint32 lowGuid = 0;
    uint32 enchantSkill = 0;
    std::string name;
};

std::mutex gMailMutex;
std::unordered_map<uint32, uint32> gNextVisitSec;   // bot low guid -> earliest next MAIL need, game seconds
std::unordered_map<uint32, std::unordered_map<uint32, GuildEnchanterEntry>> gGuildEnchanters;  // guildId -> (low -> info)
std::atomic<uint64> gDeliveryEventId{uint64(1) << 62};

uint32 NowSec() { return static_cast<uint32>(GameTime::GetGameTime().count()); }

void NoteEnchanterIfEligible(Player* bot)
{
    if (!bot || !bot->GetGuildId() || !bot->HasSkill(SKILL_ENCHANTING))
        return;
    uint32 const guildId = bot->GetGuildId();
    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const skill = bot->GetSkillValue(SKILL_ENCHANTING);
    std::lock_guard<std::mutex> lock(gMailMutex);
    auto& byBot = gGuildEnchanters[guildId];
    if (byBot.size() > 64 && byBot.find(low) == byBot.end())
        return;
    byBot[low] = GuildEnchanterEntry{low, skill, bot->GetName()};
}

bool PickGuildEnchanter(Player* sender, uint32 reqDisenchantSkill, uint32& outGuid, std::string& outName)
{
    if (!sender || !sender->GetGuildId())
        return false;
    uint32 const guildId = sender->GetGuildId();
    uint32 const selfLow = sender->GetGUID().GetCounter();
    GuildEnchanterEntry best;
    {
        std::lock_guard<std::mutex> lock(gMailMutex);
        auto git = gGuildEnchanters.find(guildId);
        if (git == gGuildEnchanters.end())
            return false;
        for (auto const& [low, ent] : git->second)
        {
            if (low == selfLow || ent.enchantSkill < reqDisenchantSkill)
                continue;
            if (ent.enchantSkill > best.enchantSkill ||
                (ent.enchantSkill == best.enchantSkill && (best.lowGuid == 0 || low < best.lowGuid)))
                best = ent;
        }
    }
    if (!best.lowGuid)
        return false;
    outGuid = best.lowGuid;
    outName = best.name;
    return true;
}

// The bot's loose (bag, not equipped) tradable stacks of an item.
std::vector<Item*> LooseStacks(Player* bot, uint32 entry)
{
    std::vector<Item*> stacks;
    auto add = [&](Item* item)
    {
        if (item && item->GetEntry() == entry && item->CanBeTraded(true))
            stacks.push_back(item);
    };
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        add(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot));
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
        if (Bag* bag = bot->GetBagByPos(bagSlot))
            for (uint32 i = 0; i < bag->GetBagSize(); ++i)
                add(bag->GetItemByPos(static_cast<uint8>(i)));
    return stacks;
}

// A requester in the bot's guild.
bool CanReceive(Player* bot, uint32 requesterLow)
{
    if (!requesterLow || requesterLow == bot->GetGUID().GetCounter() || !bot->GetGuildId())
        return false;
    return sCharacterCache->GetCharacterGuildIdByGuid(ObjectGuid::Create<HighGuid::Player>(requesterLow)) ==
           bot->GetGuildId();
}

// Delivered, free work-order mail (or guild disenchant parcel for enchanters). Companions leave every other mail alone.
bool IsWorkOrderParcel(Player* bot, Mail const* mail)
{
    if (!mail || mail->state == MAIL_STATE_DELETED || mail->deliver_time > GameTime::GetGameTime().count() ||
        mail->COD || mail->messageType != MAIL_NORMAL)
        return false;
    if (mail->subject == WORK_ORDER_SUBJECT)
        return true;
    return bot && bot->HasSkill(SKILL_ENCHANTING) && mail->subject == DE_PARCEL_SUBJECT;
}

// True when at least one parcel item fits in the bags now.
bool HasParcelToCollect(Player* bot)
{
    for (Mail const* mail : bot->GetMails())
    {
        if (!IsWorkOrderParcel(bot, mail))
            continue;
        for (MailItemInfo const& info : mail->items)
        {
            ItemPosCountVec dest;
            Item* item = bot->GetMItem(info.item_guid);
            if (item && bot->CanStoreItem(NULL_BAG, NULL_SLOT, dest, item, false) == EQUIP_ERR_OK)
                return true;
        }
    }
    return false;
}

// Unwanted obsolete/duplicate BoE uncommon armor/weapons eligible to mail to a guild enchanter for DE.
std::vector<Item*> EligibleBoEDisenchantItems(Player* bot)
{
    std::vector<Item*> out;
    if (!bot || !bot->GetGuildId() || !CompanionCraft::DisenchantEnabled())
        return out;
    PlayerbotAI* botAI = sPlayerbotsMgr->GetPlayerbotAI(bot);
    if (!botAI)
        return out;
    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const guildId = bot->GetGuildId();
    uint32 const selfEnchSkill = bot->HasSkill(SKILL_ENCHANTING) ? bot->GetSkillValue(SKILL_ENCHANTING) : 0u;
    auto const invCtx = CompanionBrain::BuildInventoryEvalContext(botAI);

    auto check = [&](Item* item)
    {
        if (!item || !item->CanBeTraded(true) || item->IsSoulBound() || item->IsEquipped())
            return;
        ItemTemplate const* proto = item->GetTemplate();
        if (!proto || proto->Quality != ITEM_QUALITY_UNCOMMON || proto->Bonding != BIND_WHEN_EQUIPPED)
            return;
        if (proto->Class != ITEM_CLASS_ARMOR && proto->Class != ITEM_CLASS_WEAPON)
            return;
        // Only mail items ClassifyItem left as STASH (never KEEP/upgrade/order/mail-received/BANK).
        if (CompanionBrain::ClassifyItem(botAI, item, &invCtx) != CompanionBrain::ItemClass::STASH)
            return;
        CompanionEnchantLogic::BoEDisenchantRouteInput deIn;
        deIn.featureEnabled = true;
        deIn.isArmorOrWeapon = true;
        deIn.quality = proto->Quality;
        deIn.isBoE = true;
        deIn.isEquipped = false;
        deIn.isQuestItem = (proto->StartQuest != 0 || proto->Bonding == BIND_QUEST_ITEM);
        deIn.isProtected = false;
        deIn.isPlannedMaterial = CompanionCraft::IsPlannedMaterial(low, proto->ItemId);
        deIn.permEnchantId = item->GetEnchantmentId(PERM_ENCHANTMENT_SLOT);
        deIn.maxCount = proto->MaxCount;
        deIn.disenchantId = proto->DisenchantID;
        deIn.requiredLevel = proto->RequiredLevel;
        deIn.guildBankStock = CompanionDuty::BankStock(guildId, proto->ItemId);
        deIn.senderCanDisenchant =
            (selfEnchSkill > 0u && selfEnchSkill >= static_cast<uint32>(proto->RequiredDisenchantSkill));
        if (CompanionEnchantLogic::DecideBoEDisenchantRoute(deIn) ==
            CompanionEnchantLogic::BoEDisenchantRoute::MailToEnchanter)
            out.push_back(item);
    };
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        check(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot));
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
        if (Bag* bag = bot->GetBagByPos(bagSlot))
            for (uint32 i = 0; i < bag->GetBagSize(); ++i)
                check(bag->GetItemByPos(static_cast<uint8>(i)));
    return out;
}

// World thread. Mails eligible obsolete/duplicate green BoEs to a guild enchanter (up to MAX_MAIL_ITEMS per visit).
void SendDisenchantParcels(Player* bot)
{
    std::vector<Item*> const items = EligibleBoEDisenchantItems(bot);
    if (items.empty())
        return;

    uint32 maxReqSkill = 0;
    for (Item* item : items)
        if (ItemTemplate const* p = item->GetTemplate())
            maxReqSkill = std::max(maxReqSkill, static_cast<uint32>(p->RequiredDisenchantSkill));

    uint32 targetGuid = 0;
    std::string targetName;
    if (!PickGuildEnchanter(bot, maxReqSkill, targetGuid, targetName))
    {
        if (!PickGuildEnchanter(bot, 1u, targetGuid, targetName))
            return;
    }
    if (!CanReceive(bot, targetGuid))
        return;

    uint32 recipientSkill = 0;
    {
        std::lock_guard<std::mutex> lock(gMailMutex);
        auto git = gGuildEnchanters.find(bot->GetGuildId());
        if (git != gGuildEnchanters.end())
        {
            auto it = git->second.find(targetGuid);
            if (it != git->second.end())
                recipientSkill = it->second.enchantSkill;
        }
    }

    CharacterDatabaseTransaction trans = CharacterDatabase.BeginTransaction();
    MailDraft draft(DE_PARCEL_SUBJECT, "Obsolete guild BoE greens for disenchanting.");
    uint32 attached = 0;
    for (Item* item : items)
    {
        if (attached >= MAX_MAIL_ITEMS)
            break;
        ItemTemplate const* proto = item->GetTemplate();
        if (!proto || static_cast<uint32>(proto->RequiredDisenchantSkill) > recipientSkill)
            continue;
        item->SetNotRefundable(bot);
        bot->MoveItemFromInventory(item->GetBagSlot(), item->GetSlot(), true);
        item->DeleteFromInventoryDB(trans);
        if (item->GetState() == ITEM_UNCHANGED)
            item->FSetState(ITEM_CHANGED);
        item->SetOwnerGUID(ObjectGuid::Create<HighGuid::Player>(targetGuid));
        item->SaveToDB(trans);
        draft.AddItem(item);
        ++attached;
    }
    if (!attached)
        return;

    bot->SaveInventoryAndGoldToDB(trans);
    Player* recipient = ObjectAccessor::FindPlayerByLowGUID(targetGuid);
    draft.SendMailTo(trans, MailReceiver(recipient, targetGuid), MailSender(bot));
    CharacterDatabase.CommitTransaction(trans);

    CompanionDuty::RecordLedger(bot->GetGUID().GetCounter(), "mail", 0, attached, -1, "disenchant boe sent");
    LOG_INFO("playerbots", "[Companion] {} mailed {} obsolete BoE green(s) to enchanter {} for disenchanting",
             bot->GetName(), attached, targetName);
}

// Loose copies of an ordered material that are not already promised to a delivery.
uint32 SpareMaterials(Player* bot, CompanionLife::MatsNeed const& need)
{
    uint32 held = 0;
    for (Item* item : LooseStacks(bot, need.itemEntry))
        held += item->GetCount();
    if (!CanReceive(bot, need.requesterGuid))
        return 0;
    uint32 const promised = CompanionLife::PromisedQty(bot->GetGUID().GetCounter(), need.itemEntry);
    return held > promised ? std::min(held - promised, need.quantity) : 0;
}

// World thread. Mails what the bot owes on its work orders, one mail per order item.
void SendOrders(Player* bot)
{
    for (CompanionLife::MatsNeed const& need : CompanionLife::MatsNeeds(bot->GetGUID().GetCounter()))
        if (uint32 const spare = SpareMaterials(bot, need))
            CompanionLife::CreditHeldMaterials(bot, need, spare, gDeliveryEventId.fetch_add(1));
    for (CompanionLife::MailDelivery const& order : CompanionLife::PendingMailDeliveries(bot->GetGUID().GetCounter()))
    {
        if (!CanReceive(bot, order.requesterGuid))
            continue;
        std::vector<Item*> const stacks = LooseStacks(bot, order.itemEntry);
        if (stacks.empty())
            continue;

        CharacterDatabaseTransaction trans = CharacterDatabase.BeginTransaction();
        MailDraft draft(WORK_ORDER_SUBJECT, "Your guild work order #" + std::to_string(order.orderId) + ".");
        uint32 remaining = order.quantity;
        uint32 attached = 0;
        for (Item* item : stacks)
        {
            if (!remaining || attached >= MAX_MAIL_ITEMS)
                break;
            Item* parcel = item;
            uint32 take = item->GetCount();
            if (take <= remaining)
            {
                // The core's own send path: leave the inventory, change owner, save.
                item->SetNotRefundable(bot);
                bot->MoveItemFromInventory(item->GetBagSlot(), item->GetSlot(), true);
                item->DeleteFromInventoryDB(trans);
                if (item->GetState() == ITEM_UNCHANGED)
                    item->FSetState(ITEM_CHANGED);
            }
            else
            {
                take = remaining;
                parcel = item->CloneItem(take, bot);
                if (!parcel)
                    break;
                item->SetCount(item->GetCount() - take);
                bot->ItemRemovedQuestCheck(order.itemEntry, take);
                item->SetState(ITEM_CHANGED, bot);
            }
            parcel->SetOwnerGUID(ObjectGuid::Create<HighGuid::Player>(order.requesterGuid));
            parcel->SaveToDB(trans);
            draft.AddItem(parcel);
            remaining -= take;
            ++attached;
        }
        if (!attached)
            continue;

        uint32 const sent = order.quantity - remaining;
        bot->SaveInventoryAndGoldToDB(trans);
        Player* requester = ObjectAccessor::FindPlayerByLowGUID(order.requesterGuid);
        draft.SendMailTo(trans, MailReceiver(requester, order.requesterGuid), MailSender(bot));
        CharacterDatabase.CommitTransaction(trans);

        CompanionDuty::RecordLedger(bot->GetGUID().GetCounter(), "mail", order.itemEntry, sent, -1, "work order sent");
        LOG_INFO("playerbots", "[Companion] {} mailed item {} x{} to {} for work order #{}", bot->GetName(),
                 order.itemEntry, sent, order.requesterName, order.orderId);
        CompanionLife::OnBankDepositVerified(bot, order.itemEntry, sent, sent, CompanionWorkOrderLogic::TAB_MAIL,
                                             gDeliveryEventId.fetch_add(1));
    }
}

// World thread. Takes the items of the bot's work-order mail at this mailbox.
void Collect(Player* bot, ObjectGuid mailbox)
{
    // Read the ids first: taking an item changes the mail.
    std::vector<std::pair<uint32, MailItemInfo>> parcels;
    for (Mail const* mail : bot->GetMails())
        if (IsWorkOrderParcel(bot, mail))
            for (MailItemInfo const& info : mail->items)
                parcels.emplace_back(mail->messageID, info);

    uint32 taken = 0;
    for (auto const& [mailId, info] : parcels)
    {
        if (taken >= MAX_TAKEN_PER_VISIT)
            break;
        Item* item = bot->GetMItem(info.item_guid);
        if (!item)
            continue;
        uint32 const count = item->GetCount();   // the item object may be merged into a stack by the take
        WorldPacket packet;
        packet << mailbox;
        packet << mailId;
        packet << uint32(info.item_guid);
        bot->GetSession()->HandleMailTakeItem(packet);
        if (bot->GetMItem(info.item_guid))
            continue;   // refused (unique item, no room)
        ++taken;
        CompanionDuty::RecordLedger(bot->GetGUID().GetCounter(), "mail", info.item_template, count, -1, "collected");
        LOG_INFO("playerbots", "[Companion] {} collected mail item {} x{}", bot->GetName(), info.item_template, count);
    }
}

class CompanionMailOperation : public PlayerbotOperation
{
public:
    CompanionMailOperation(ObjectGuid bot, ObjectGuid mailbox) : _bot(bot), _mailbox(mailbox) {}

    bool Execute() override
    {
        Player* bot = ObjectAccessor::FindPlayer(_bot);
        if (!bot || !bot->IsAlive() || bot->IsInCombat() || bot->IsBeingTeleported() ||
            !bot->GetGameObjectIfCanInteractWith(_mailbox, GAMEOBJECT_TYPE_MAILBOX))
            return false;
        SendOrders(bot);
        SendDisenchantParcels(bot);
        Collect(bot, _mailbox);
        return true;
    }

    ObjectGuid GetBotGuid() const override { return _bot; }
    std::string GetName() const override { return "CompanionMail"; }
    bool IsValid() const override { return ObjectAccessor::FindPlayer(_bot) != nullptr; }

private:
    ObjectGuid _bot;
    ObjectGuid _mailbox;
};
}  // namespace

float CompanionMail::Need(Player* bot)
{
    if (!bot)
        return 0.0f;
    NoteEnchanterIfEligible(bot);
    {
        std::lock_guard<std::mutex> lock(gMailMutex);
        auto it = gNextVisitSec.find(bot->GetGUID().GetCounter());
        if (it != gNextVisitSec.end() && NowSec() < it->second)
            return 0.0f;
    }
    for (CompanionLife::MailDelivery const& order : CompanionLife::PendingMailDeliveries(bot->GetGUID().GetCounter()))
        if (CanReceive(bot, order.requesterGuid) && !LooseStacks(bot, order.itemEntry).empty())
            return SEND_NEED;
    for (CompanionLife::MatsNeed const& need : CompanionLife::MatsNeeds(bot->GetGUID().GetCounter()))
        if (SpareMaterials(bot, need))
            return SEND_NEED;
    if (CompanionCraft::DisenchantEnabled() && bot->GetGuildId())
    {
        std::vector<Item*> const deItems = EligibleBoEDisenchantItems(bot);
        if (!deItems.empty())
        {
            uint32 targetGuid = 0;
            std::string targetName;
            bool const hasEnchanter = PickGuildEnchanter(bot, 1u, targetGuid, targetName);
            PlayerbotAI* botAI = sPlayerbotsMgr->GetPlayerbotAI(bot);
            bool const bagsTight = botAI && CompanionBrain::BuildInventoryEvalContext(botAI).BagsTight();
            if (hasEnchanter &&
                (deItems.size() >= CompanionEnchantLogic::DEFAULT_MIN_BOE_DE_MAIL_BATCH || bagsTight))
                return SEND_NEED;
        }
    }
    return HasParcelToCollect(bot) ? COLLECT_NEED : 0.0f;
}

bool CompanionMail::QueueVisit(Player* bot, ObjectGuid mailbox)
{
    if (!bot)
        return false;
    {
        std::lock_guard<std::mutex> lock(gMailMutex);
        gNextVisitSec[bot->GetGUID().GetCounter()] = NowSec() + RETRY_SECONDS;
    }
    return PlayerbotWorldThreadProcessor::instance().QueueOperation(
        std::make_unique<CompanionMailOperation>(bot->GetGUID(), mailbox));
}

void CompanionMail::AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out)
{
    std::size_t next = 0;
    {
        std::lock_guard<std::mutex> lk(gMailMutex);
        next = gNextVisitSec.size();
    }
    out.emplace_back("mail_next", next);
}
