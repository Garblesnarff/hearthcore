/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionBotMgr.h"
#include "CompanionLife.h"
#include "SpellMgr.h"
#include "SpellInfo.h"
#include "EquipAction.h"
#include "Event.h"
#include "ItemCountValue.h"
#include "ItemPackets.h"
#include "ItemUsageValue.h"
#include "ItemVisitors.h"
#include "Playerbots.h"
#include "StatsWeightCalculator.h"
#include <utility>

namespace
{
// Says "I equipped X" when an item the companion did not already wear ends up equipped. Destructor so every return
// path of EquipItem is covered.
struct GearMilestone
{
    GearMilestone(PlayerbotAI* ai, Player* bot, ItemTemplate const* proto)
        : ai(ai), bot(bot), proto(proto), wasEquipped(IsEquipped()) { }
    ~GearMilestone()
    {
        if (!wasEquipped && IsEquipped() && sCompanionBotMgr.IsCompanion(bot))
            sCompanionBotMgr.SendMilestone(ai, "gear", "I equipped " + std::string(proto->Name1) + ".");
    }
    bool IsEquipped() const
    {
        for (uint8 slot = EQUIPMENT_SLOT_START; slot < EQUIPMENT_SLOT_END; ++slot)
        {
            Item* equipped = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
            if (equipped && equipped->GetEntry() == proto->ItemId)
                return true;
        }
        return false;
    }

    PlayerbotAI* ai;
    Player* bot;
    ItemTemplate const* proto;
    bool wasEquipped;
};
}  // namespace

namespace
{
// True when the bot knows a spell that creates the item.
bool CanMake(Player* bot, uint32 itemId)
{
    for (auto const& [spellId, spell] : bot->GetSpellMap())
    {
        if (!spell || spell->State == PLAYERSPELL_REMOVED || !spell->Active)
            continue;
        if (SpellInfo const* info = sSpellMgr->GetSpellInfo(spellId))
            for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
                if (info->Effects[i].Effect == SPELL_EFFECT_CREATE_ITEM && info->Effects[i].ItemType == itemId)
                    return true;
    }
    return false;
}

// Gear that was ordered for this companion is only replaced by a higher item level. With two possible slots, an empty
// one means nothing is replaced.
bool ReplacesOrderedGear(Player* bot, ItemTemplate const* proto)
{
    uint8 const first = bot->FindEquipSlot(proto, NULL_SLOT, true);
    if (first == NULL_SLOT)
        return false;
    uint8 second = NULL_SLOT;
    if (first == EQUIPMENT_SLOT_FINGER1 || first == EQUIPMENT_SLOT_FINGER2)
        second = first == EQUIPMENT_SLOT_FINGER1 ? EQUIPMENT_SLOT_FINGER2 : EQUIPMENT_SLOT_FINGER1;
    else if (first == EQUIPMENT_SLOT_TRINKET1 || first == EQUIPMENT_SLOT_TRINKET2)
        second = first == EQUIPMENT_SLOT_TRINKET1 ? EQUIPMENT_SLOT_TRINKET2 : EQUIPMENT_SLOT_TRINKET1;
    bool ordered = false;
    for (uint8 slot : {first, second})
    {
        if (slot == NULL_SLOT)
            continue;
        Item const* worn = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
        if (!worn)
            return false;
        ordered = ordered || (worn->GetTemplate()->ItemLevel >= proto->ItemLevel &&
                              CompanionLife::GearForRequester(bot->GetGUID().GetCounter(), worn->GetEntry()));
    }
    return ordered;
}
}  // namespace

bool EquipAction::Execute(Event event)
{
    std::string const text = event.getParam();
    ItemIds ids = chat->parseItems(text);
    EquipItems(ids);
    return true;
}

void EquipAction::EquipItems(ItemIds ids)
{
    for (ItemIds::iterator i = ids.begin(); i != ids.end(); i++)
    {
        FindItemByIdVisitor visitor(*i);
        EquipItem(&visitor);
    }
}

// Return bagslot with smalest bag.
uint8 EquipAction::GetSmallestBagSlot()
{
    int8 curBag = 0;
    uint32 curSlots = 0;
    for (uint8 bag = INVENTORY_SLOT_BAG_START; bag < INVENTORY_SLOT_BAG_END; ++bag)
    {
        Bag const* const pBag = (Bag*)bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bag);
        if (pBag)
        {
            if (curBag > 0 && curSlots < pBag->GetBagSize())
                continue;

            curBag = bag;
            curSlots = pBag->GetBagSize();
        }
        else
            return bag;
    }

    return curBag;
}

void EquipAction::EquipItem(FindItemVisitor* visitor)
{
    IterateItems(visitor);
    std::vector<Item*> items = visitor->GetResult();
    if (!items.empty())
        EquipItem(*items.begin());
}

void EquipAction::EquipItem(Item* item)
{
    uint8 bagIndex = item->GetBagSlot();
    uint8 slot = item->GetSlot();
    ItemTemplate const* itemProto = item->GetTemplate();
    // companion bots never equip a heirloom or replace one
    if (sCompanionBotMgr.IsCompanion(bot) && !sCompanionBotMgr.CanEquip(bot, itemProto))
        return;
    if (sCompanionBotMgr.IsCompanion(bot))
    {
        uint32 const low = bot->GetGUID().GetCounter();
        // Made for somebody else's order: it stays in the bags until it is delivered.
        if (CompanionLife::HasPendingDeliveryFor(low, itemProto->ItemId) ||
            (CompanionLife::GearCraftRemaining(low, itemProto->ItemId) && CanMake(bot, itemProto->ItemId)))
            return;
        if (ReplacesOrderedGear(bot, itemProto))
            return;
    }
    GearMilestone milestone(botAI, bot, itemProto);
    uint32 itemId = itemProto->ItemId;
    uint8 invType = itemProto->InventoryType;

    // Handle ammunition separately
    if (invType == INVTYPE_AMMO)
    {
        bot->SetAmmo(itemId);
        std::ostringstream out;
        out << "equipping " << chat->FormatItem(itemProto);
        botAI->TellMaster(out);
        return;
    }

    // Handle bags first
    bool equippedBag = false;
    if (itemProto->Class == ITEM_CLASS_CONTAINER)
    {
        // Attempt to equip as a bag
        uint8 newBagSlot = GetSmallestBagSlot();

        if (newBagSlot > 0)
        {
            uint16 src = ((bagIndex << 8) | slot);
            uint16 dst = ((INVENTORY_SLOT_BAG_0 << 8) | newBagSlot);
            bot->SwapItem(src, dst);
            equippedBag = true;
        }
    }

    // If we didn't equip as a bag, try to equip as gear
    if (!equippedBag)
    {
        // Ranged weapons aren't handled by the rest of the weapon equip logic
        // Handle them early here to avoid issues.
        if (invType == INVTYPE_RANGED || invType == INVTYPE_THROWN || invType == INVTYPE_RANGEDRIGHT)
        {
            WorldPacket packet(CMSG_AUTOEQUIP_ITEM_SLOT, 2);
            ObjectGuid itemguid = item->GetGUID();
            packet << itemguid << uint8(EQUIPMENT_SLOT_RANGED);

            WorldPackets::Item::AutoEquipItemSlot nicePacket(std::move(packet));
            nicePacket.Read();
            bot->GetSession()->HandleAutoEquipItemSlotOpcode(nicePacket);

            std::ostringstream out;
            out << "Equipping " << chat->FormatItem(itemProto) << " in ranged slot";
            botAI->TellMaster(out);
            return;
        }

        uint8 dstSlot = botAI->FindEquipSlot(itemProto, NULL_SLOT, true);

        // Companion tank shield rule (CompanionBotMgr::TankKeepsShield): one-hand weapons go to the main hand only,
        // and a shield goes over a weapon in the off hand.
        bool const companion = sCompanionBotMgr.IsCompanion(bot);
        bool const tankShield = companion && sCompanionBotMgr.TankKeepsShield(bot);
        if (tankShield && CompanionBotMgr::IsShield(itemProto))
        {
            Item* off = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_OFFHAND);
            if (off && off->GetTemplate()->Class == ITEM_CLASS_WEAPON)
                LOG_INFO("playerbots", "Companion {}: tank shield equip item={} replaces offhand weapon={}",
                         bot->GetName(), itemId, off->GetEntry());
            else if (off && CompanionBotMgr::IsShield(off->GetTemplate()))
            {
                // Several bag shields can be marked EQUIP while a weapon sat in the off hand: once one shield is
                // on, a later one goes on only when it scores strictly higher.
                StatsWeightCalculator calc(bot);
                calc.SetItemSetBonus(false);
                calc.SetOverflowPenalty(false);
                if (calc.CalculateItem(itemId, item->GetItemRandomPropertyId()) <=
                    calc.CalculateItem(off->GetEntry(), off->GetItemRandomPropertyId()))
                    return;
            }
        }

        // Check if the item is a weapon and whether the bot can dual wield or use Titan Grip
        bool isWeapon = (itemProto->Class == ITEM_CLASS_WEAPON);
        bool canTitanGrip = bot->CanTitanGrip();
        bool canDualWield = bot->CanDualWield();
        // Last guard for the slot paths below: a shield tank puts nothing but a shield in the off hand.
        if (tankShield && dstSlot == EQUIPMENT_SLOT_OFFHAND && !CompanionBotMgr::IsShield(itemProto) &&
            itemProto->InventoryType != INVTYPE_WEAPON)
            return;

        bool isTwoHander = (invType == INVTYPE_2HWEAPON);
        bool isValidTGWeapon = false;
        if (canTitanGrip && isTwoHander)
        {
            // Titan Grip-valid 2H weapon subclasses: Axe2, Mace2, Sword2
            isValidTGWeapon = (itemProto->SubClass == ITEM_SUBCLASS_WEAPON_AXE2 ||
                               itemProto->SubClass == ITEM_SUBCLASS_WEAPON_MACE2 ||
                               itemProto->SubClass == ITEM_SUBCLASS_WEAPON_SWORD2);
        }

        // Check if the main hand currently has a 2H weapon equipped
        Item* currentMHItem = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_MAINHAND);
        bool have2HWeaponEquipped = (currentMHItem && currentMHItem->GetTemplate()->InventoryType == INVTYPE_2HWEAPON);

        // bool canDualWieldOrTG = (canDualWield || (canTitanGrip && isTwoHander));
        bool canDualWieldOrTG = (canDualWield || isTwoHander);

        // If this is a weapon and we can dual wield or Titan Grip, check if we can improve main/off-hand setup
        if (isWeapon && canDualWieldOrTG)
        {
            // Fetch current main hand and offhand items
            Item* mainHandItem = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_MAINHAND);
            Item* offHandItem  = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_OFFHAND);

            // Set up the stats calculator once and reuse results for performance
            StatsWeightCalculator calculator(bot);
            calculator.SetItemSetBonus(false);
            calculator.SetOverflowPenalty(false);

            // Calculate item scores once and store them
            float newItemScore = calculator.CalculateItem(itemId, item->GetItemRandomPropertyId());
            float mainHandScore = mainHandItem
                ? calculator.CalculateItem(mainHandItem->GetTemplate()->ItemId, mainHandItem->GetItemRandomPropertyId()) : 0.0f;
            float offHandScore = offHandItem
                ? calculator.CalculateItem(offHandItem->GetTemplate()->ItemId, offHandItem->GetItemRandomPropertyId()) : 0.0f;

            // Determine where this weapon can go
            bool canGoMain = (invType == INVTYPE_WEAPON ||
                              invType == INVTYPE_WEAPONMAINHAND ||
                              isTwoHander);

            bool canTGOff = false;
            if (canTitanGrip && isTwoHander && isValidTGWeapon)
                canTGOff = true;

            bool canGoOff = (invType == INVTYPE_WEAPON ||
                             invType == INVTYPE_WEAPONOFFHAND ||
                             canTGOff);
            bool const offBlockedByShield = tankShield && canGoOff;
            if (offBlockedByShield)
                canGoOff = false;

            // Check if the main hand item can go to offhand if needed
            bool mainHandCanGoOff = false;
            if (mainHandItem)
            {
                ItemTemplate const* mhProto = mainHandItem->GetTemplate();
                bool mhIsValidTG = false;
                if (canTitanGrip && mhProto->InventoryType == INVTYPE_2HWEAPON)
                {
                    mhIsValidTG = (mhProto->SubClass == ITEM_SUBCLASS_WEAPON_AXE2 ||
                                   mhProto->SubClass == ITEM_SUBCLASS_WEAPON_MACE2 ||
                                   mhProto->SubClass == ITEM_SUBCLASS_WEAPON_SWORD2);
                }

                mainHandCanGoOff = (mhProto->InventoryType == INVTYPE_WEAPON ||
                                    mhProto->InventoryType == INVTYPE_WEAPONOFFHAND ||
                                    (mhProto->InventoryType == INVTYPE_2HWEAPON && mhIsValidTG));
            }

            // Priority 1: Replace main hand if the new weapon is strictly better
            // and if conditions allow (e.g. no conflicting 2H logic)
            bool betterThanMH = (newItemScore > mainHandScore);
            // Issue #36: Slot-aware heirloom policy (preserves heirlooms until owner-authorized threshold,
            // and blocks indirect off-hand heirloom displacement by a non-Titan's-Grip 2H weapon).
            if (companion && !sCompanionBotMgr.CanReplaceSlot(bot, EQUIPMENT_SLOT_MAINHAND, newItemScore, mainHandScore))
                betterThanMH = false;
            if (companion && invType == INVTYPE_2HWEAPON && !(canTitanGrip && isValidTGWeapon) &&
                !sCompanionBotMgr.CanReplaceSlot(bot, EQUIPMENT_SLOT_OFFHAND, newItemScore, mainHandScore + offHandScore))
                betterThanMH = false;
            if (tankShield)
                mainHandCanGoOff = false;
            // If a one-handed weapon is better, we can still use it instead of a two-handed weapon
            bool mhConditionOK = (invType != INVTYPE_2HWEAPON ||
                      (isTwoHander && !canTitanGrip) ||
                      (canTitanGrip && isValidTGWeapon));

            if (canGoMain && betterThanMH && mhConditionOK)
            {
                // Equip new weapon in main hand
                {
                    WorldPacket eqPacket(CMSG_AUTOEQUIP_ITEM_SLOT, 2);
                    ObjectGuid newItemGuid = item->GetGUID();
                    eqPacket << newItemGuid << uint8(EQUIPMENT_SLOT_MAINHAND);
                    WorldPackets::Item::AutoEquipItemSlot nicePacket(std::move(eqPacket));
                    nicePacket.Read();
                    bot->GetSession()->HandleAutoEquipItemSlotOpcode(nicePacket);
                }

                // Try moving old main hand weapon to offhand if beneficial (Issue #36: never displace protected off-hand heirloom)
                if (mainHandItem && mainHandCanGoOff && (!offHandItem || mainHandScore > offHandScore) &&
                    (!companion || sCompanionBotMgr.CanReplaceSlot(bot, EQUIPMENT_SLOT_OFFHAND, mainHandScore, offHandScore)))
                {
                    ItemTemplate const* oldMHProto = mainHandItem->GetTemplate();

                    WorldPacket offhandPacket(CMSG_AUTOEQUIP_ITEM_SLOT, 2);
                    ObjectGuid oldMHGuid = mainHandItem->GetGUID();
                    offhandPacket << oldMHGuid << uint8(EQUIPMENT_SLOT_OFFHAND);
                    WorldPackets::Item::AutoEquipItemSlot nicePacket(std::move(offhandPacket));
                    nicePacket.Read();
                    bot->GetSession()->HandleAutoEquipItemSlotOpcode(nicePacket);

                    std::ostringstream moveMsg;
                    moveMsg << "Main hand upgrade found. Moving " << chat->FormatItem(oldMHProto) << " to offhand";
                    botAI->TellMaster(moveMsg);
                }

                std::ostringstream out;
                out << "Equipping " << chat->FormatItem(itemProto) << " in main hand";
                botAI->TellMaster(out);
                return;
            }

            // Priority 2: If not better than main hand, check if better than offhand
            else if (canGoOff && newItemScore > offHandScore &&
                     (!companion || sCompanionBotMgr.CanReplaceSlot(bot, EQUIPMENT_SLOT_OFFHAND, newItemScore, offHandScore,
                                                                    tankShield && CompanionBotMgr::IsShield(itemProto))))
            {
                // Equip in offhand
                WorldPacket eqPacket(CMSG_AUTOEQUIP_ITEM_SLOT, 2);
                ObjectGuid newItemGuid = item->GetGUID();
                eqPacket << newItemGuid << uint8(EQUIPMENT_SLOT_OFFHAND);
                WorldPackets::Item::AutoEquipItemSlot nicePacket(std::move(eqPacket));
                nicePacket.Read();
                bot->GetSession()->HandleAutoEquipItemSlotOpcode(nicePacket);

                std::ostringstream out;
                out << "Equipping " << chat->FormatItem(itemProto) << " in offhand";
                botAI->TellMaster(out);
                return;
            }
            else
            {
                // No improvement, do nothing
                if (offBlockedByShield && newItemScore > offHandScore)
                    LOG_INFO("playerbots", "Companion {}: tank shield kept weapon={} offhand=blocked",
                             bot->GetName(), itemId);
                return;
            }
        }

        // If not a special dual-wield/TG scenario or no improvement found, fall back to original logic
        if (dstSlot == EQUIPMENT_SLOT_FINGER1 ||
            dstSlot == EQUIPMENT_SLOT_TRINKET1 ||
            (dstSlot == EQUIPMENT_SLOT_MAINHAND && canDualWield &&
                ((invType != INVTYPE_2HWEAPON && !have2HWeaponEquipped) || (canTitanGrip && isValidTGWeapon))))
        {
            // Handle ring/trinket dual-slot logic
            Item* const equippedItems[2] = {
                bot->GetItemByPos(INVENTORY_SLOT_BAG_0, dstSlot),
                bot->GetItemByPos(INVENTORY_SLOT_BAG_0, dstSlot + 1)
            };

            if (equippedItems[0])
            {
                if (equippedItems[1])
                {
                    // Both slots are full - pick the worst item to replace, but only if new item is better
                    StatsWeightCalculator calc(bot);
                    calc.SetItemSetBonus(false);
                    calc.SetOverflowPenalty(false);

                    // Calculate new item score with random properties
                    int32 newItemRandomProp = item->GetItemRandomPropertyId();
                    float newItemScore = calc.CalculateItem(itemId, newItemRandomProp);

                    // Calculate equipped items scores with random properties
                    int32 firstRandomProp = equippedItems[0]->GetItemRandomPropertyId();
                    int32 secondRandomProp = equippedItems[1]->GetItemRandomPropertyId();
                    float firstItemScore = calc.CalculateItem(equippedItems[0]->GetTemplate()->ItemId, firstRandomProp);
                    float secondItemScore = calc.CalculateItem(equippedItems[1]->GetTemplate()->ItemId, secondRandomProp);

                    // Determine which slot (if any) should be replaced (Issue #36: respect per-slot heirloom policy)
                    bool const canRepFirst = !companion ||
                        sCompanionBotMgr.CanReplaceSlot(bot, dstSlot, newItemScore, firstItemScore);
                    bool const canRepSecond = !companion ||
                        sCompanionBotMgr.CanReplaceSlot(bot, dstSlot + 1, newItemScore, secondItemScore);
                    bool betterThanFirst = canRepFirst && (newItemScore > firstItemScore);
                    bool betterThanSecond = canRepSecond && (newItemScore > secondItemScore);

                    // Early return if new item is not better than either equipped item
                    if (!betterThanFirst && !betterThanSecond)
                        return;

                    if (betterThanFirst && betterThanSecond)
                    {
                        // New item is better than both - replace the worse of the two equipped items
                        if (firstItemScore > secondItemScore)
                            dstSlot++; // Replace second slot (worse)
                        // else: keep dstSlot as-is (replace first slot)
                    }
                    else if (betterThanSecond)
                        dstSlot++; // Only better than second slot - replace it
                }
                else
                {
                    // Second slot empty, use it
                    dstSlot++;
                }
            }
        }

        // Issue #36: Single-slot heirloom protection & stat-weight margin check before final equip packet
        if (sCompanionBotMgr.IsCompanion(bot) && sCompanionBotMgr.SlotHoldsHeirloom(bot, dstSlot))
        {
            Item* curItem = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, dstSlot);
            StatsWeightCalculator calc(bot);
            calc.SetItemSetBonus(false);
            calc.SetOverflowPenalty(false);
            float const newScore = calc.CalculateItem(itemId, item->GetItemRandomPropertyId());
            float const curScore = curItem ? calc.CalculateItem(curItem->GetTemplate()->ItemId, curItem->GetItemRandomPropertyId()) : 0.0f;
            bool const shieldExc = sCompanionBotMgr.TankKeepsShield(bot) && CompanionBotMgr::IsShield(itemProto);
            if (!sCompanionBotMgr.CanReplaceSlot(bot, dstSlot, newScore, curScore, shieldExc))
                return;
        }

        // Equip the item in the chosen slot
        {
            WorldPacket packet(CMSG_AUTOEQUIP_ITEM_SLOT, 2);
            ObjectGuid itemguid = item->GetGUID();
            packet << itemguid << dstSlot;
            WorldPackets::Item::AutoEquipItemSlot nicePacket(std::move(packet));
            nicePacket.Read();
            bot->GetSession()->HandleAutoEquipItemSlotOpcode(nicePacket);
        }
    }

    std::ostringstream out;
    out << "Equipping " << chat->FormatItem(itemProto);
    botAI->TellMaster(out);
}

ItemIds EquipAction::SelectInventoryItemsToEquip()
{
    CollectItemsVisitor visitor;
    IterateItems(&visitor, ITERATE_ITEMS_IN_BAGS);

    ItemIds items;
    for (auto i = visitor.items.begin(); i != visitor.items.end(); ++i)
    {
        Item* item = *i;
        if (!item)
            continue;

        ItemTemplate const* itemTemplate = item->GetTemplate();
        if (!itemTemplate)
            continue;

        //TODO Expand to Glyphs and Gems, that can be placed in equipment
        //Pre-filter non-equipable items
        if (itemTemplate->InventoryType == INVTYPE_NON_EQUIP)
            continue;

        int32 randomProperty = item->GetItemRandomPropertyId();
        uint32 itemId = item->GetTemplate()->ItemId;
        std::string itemUsageParam;
        if (randomProperty != 0)
            itemUsageParam = std::to_string(itemId) + "," + std::to_string(randomProperty);
        else
            itemUsageParam = std::to_string(itemId);

        ItemUsage usage = AI_VALUE2(ItemUsage, "item upgrade", itemUsageParam);
        if (usage == ITEM_USAGE_EQUIP || usage == ITEM_USAGE_REPLACE || usage == ITEM_USAGE_BAD_EQUIP)
            items.insert(itemId);
    }
    return items;
}

bool EquipUpgradesPacketAction::Execute(Event event)
{
    if (!sPlayerbotAIConfig.autoEquipUpgradeLoot && !sRandomPlayerbotMgr.IsRandomBot(bot))
        return false;
    std::string const source = event.GetSource();
    if (source == "trade status")
    {
        WorldPacket p(event.getPacket());
        p.rpos(0);
        uint32 status;
        p >> status;

        if (status != TRADE_STATUS_TRADE_ACCEPT)
            return false;
    }

    else if (source == "item push result")
    {
        WorldPacket p(event.getPacket());
        p.rpos(0);
        ObjectGuid playerGuid;
        uint32 received, created, sendChatMessage, itemSlot, itemId;
        uint8 bagSlot;

        p >> playerGuid;
        p >> received;
        p >> created;
        p >> sendChatMessage;
        p >> bagSlot;
        p >> itemSlot;
        p >> itemId;

        ItemTemplate const* item = sObjectMgr->GetItemTemplate(itemId);
        if (item->InventoryType == INVTYPE_NON_EQUIP)
            return false;
    }

    ItemIds items = SelectInventoryItemsToEquip();
    EquipItems(items);
    return true;
}

bool EquipUpgradeAction::Execute(Event /*event*/)
{
    ItemIds items = SelectInventoryItemsToEquip();
    EquipItems(items);
    return true;
}
