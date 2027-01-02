/*
 * Pure C++17 centralized item-instance disposition & protection policy (Issue #40).
 *
 * Enforces explicit precedence across vendor, guild bank, personal stash, and disenchant routes:
 *   0. Ambiguous / invalid state -> fail closed (KEEP; no destructive actions)
 *   1. Owner / core protected (heirlooms, enchanted gear, hearthstone, quest items, tools, tabards,
 *      BoP-tradeable/refundable items, tank's needed shield)
 *   2. Active commitments (work-order deliveries, mailed parcels, commissioned gear, reserved/planned mats)
 *   3. Current & future gear (uncommon+ usable future-level upgrades, alternate-role gear)
 *   4. Ordinary disposition (fallback to existing bank/stash/sell rules)
 *
 * All matching tiers AND their allow* flags together so a higher tier never loosens a lower tier's guard,
 * while non-destructive commitment routing (BANK for guild stock orders, KEEP for mail deliveries) is preserved.
 *
 * No AzerothCore dependencies so this header compiles and runs in standalone C++17 unit tests.
 */
#ifndef HEARTHCORE_COMPANION_ITEM_DISPOSITION_H
#define HEARTHCORE_COMPANION_ITEM_DISPOSITION_H

#include <cstdint>

namespace CompanionItemDisposition
{
enum class ProtectionTier : uint8_t
{
    NONE = 0,
    CURRENT_OR_FUTURE_GEAR = 1,
    COMMITMENT = 2,
    OWNER_PROTECTED = 3,
    AMBIGUOUS_FAIL_CLOSED = 4,
};

enum class DispositionAction : uint8_t
{
    DEFER_TO_ORDINARY = 0, // Not protected by tiers 0-3; caller applies ordinary sell/bank/stash rules
    KEEP = 1,
    BANK = 2,
    STASH = 3,
};

struct ItemContext
{
    uint32_t itemEntry = 0;
    uint32_t count = 1;
    uint32_t botLevel = 1;
    uint32_t requiredLevel = 0;
    uint32_t quality = 1;              // 0=Poor, 1=Normal, 2=Uncommon, 3=Rare, 4=Epic, 7=Heirloom
    uint32_t permEnchantId = 0;
    bool isEquipment = false;          // armor or weapon
    bool isHeirloom = false;
    bool isHearthstone = false;
    bool isQuestItem = false;
    bool isProjectileOrQuiver = false;
    bool isTabard = false;
    bool isProfessionTool = false;
    bool isSoulbound = false;
    bool isBopTradable = false;
    bool isRefundable = false;
    bool isOwnerProtected = false;     // explicit owner-keep / class-keep consumable
    bool isNeededTankShield = false;   // shield in bags while a shield tank does not yet have a shield equipped
    bool isAlternateRoleGear = false;  // kept for secondary/alternate role
    bool isUsableByBotClass = true;    // class can legally use this armor/weapon type

    // Active guild / craft commitments
    bool isPendingOrderDelivery = false;
    bool pendingDeliveryIsBankRouted = false;
    bool isReceivedByMail = false;
    bool isCommissionedGear = false;
    bool isWantedOrderMat = false;
    bool isPlannedCraftMat = false;
    bool isGuildBankTransferable = true;

    // Inventory pressure & ambiguity
    bool bagsTight = false;
    bool ambiguousState = false;
};

struct DispositionDecision
{
    DispositionAction action = DispositionAction::DEFER_TO_ORDINARY;
    ProtectionTier tier = ProtectionTier::NONE;
    bool allowSell = true;
    bool allowDisenchant = true;
    bool allowGuildBank = true;
    bool allowPersonalStash = true;
};

// Future-level gear lookahead window (levels above bot's current level to keep in bags before stashing).
inline constexpr uint32_t FUTURE_GEAR_BAG_LOOKAHEAD = 6;
inline constexpr uint32_t QUALITY_UNCOMMON = 2;

// Evaluates centralized item-instance protection precedence.
// Any protected tier strictly forbids destructive actions (allowSell = false, allowDisenchant = false).
inline DispositionDecision EvaluateProtection(ItemContext const& ctx)
{
    DispositionDecision out;

    // 0. Fail closed on ambiguous or invalid item state: never sell or disenchant.
    if (ctx.ambiguousState || ctx.itemEntry == 0 || ctx.count == 0)
    {
        out.action = DispositionAction::KEEP;
        out.tier = ProtectionTier::AMBIGUOUS_FAIL_CLOSED;
        out.allowSell = false;
        out.allowDisenchant = false;
        out.allowGuildBank = false;
        out.allowPersonalStash = false;
        return out;
    }

    // 1. Active bank-routed or mail work-order commitments (checked before tools/keep-list so guild stock
    //    orders like crafted tools/consumables/shields still deposit to the bank instead of stalling).
    bool const hasOrderCommitment =
        !ctx.isSoulbound && ctx.isGuildBankTransferable &&
        (ctx.isPendingOrderDelivery || ctx.isReceivedByMail || ctx.isCommissionedGear || ctx.isWantedOrderMat);

    // 2. Owner / core protected items.
    bool const coreProtected =
        ctx.isOwnerProtected || ctx.isHeirloom || ctx.isHearthstone || ctx.isQuestItem ||
        ctx.isProjectileOrQuiver || ctx.isTabard || ctx.isProfessionTool ||
        ctx.isBopTradable || ctx.isRefundable || ctx.isNeededTankShield;

    bool const enchantedGear = ctx.isEquipment && ctx.permEnchantId != 0;

    if (hasOrderCommitment)
    {
        out.tier = coreProtected ? ProtectionTier::OWNER_PROTECTED : ProtectionTier::COMMITMENT;
        out.action = (ctx.isPendingOrderDelivery && ctx.pendingDeliveryIsBankRouted && !ctx.isHeirloom && !ctx.isHearthstone && !ctx.isQuestItem)
                         ? DispositionAction::BANK
                         : DispositionAction::KEEP;
        out.allowSell = false;
        out.allowDisenchant = false;
        out.allowGuildBank = (out.action == DispositionAction::BANK);
        out.allowPersonalStash = false; // never stash an item committed to delivery/mail
        return out;
    }

    if (coreProtected)
    {
        out.action = DispositionAction::KEEP;
        out.tier = ProtectionTier::OWNER_PROTECTED;
        out.allowSell = false;
        out.allowDisenchant = false;
        out.allowGuildBank = false;
        out.allowPersonalStash = false;
        return out;
    }

    if (enchantedGear)
    {
        // Enchanted equipment is never sold or disenchanted; stashes only if bags are tight.
        out.action = ctx.bagsTight ? DispositionAction::STASH : DispositionAction::KEEP;
        out.tier = ProtectionTier::OWNER_PROTECTED;
        out.allowSell = false;
        out.allowDisenchant = false;
        out.allowGuildBank = false;
        out.allowPersonalStash = true;
        return out;
    }

    if (ctx.isPlannedCraftMat)
    {
        out.action = DispositionAction::KEEP;
        out.tier = ProtectionTier::COMMITMENT;
        out.allowSell = false;
        out.allowDisenchant = false;
        out.allowGuildBank = false;
        out.allowPersonalStash = false;
        return out;
    }

    // 3. Current / future gear (uncommon+ usable future-level upgrades & alternate-role sets): never sell or disenchant.
    if (ctx.isEquipment && ctx.isAlternateRoleGear)
    {
        out.action = ctx.bagsTight ? DispositionAction::STASH : DispositionAction::KEEP;
        out.tier = ProtectionTier::CURRENT_OR_FUTURE_GEAR;
        out.allowSell = false;
        out.allowDisenchant = false;
        out.allowGuildBank = false;
        out.allowPersonalStash = true;
        return out;
    }

    if (ctx.isEquipment && ctx.quality >= QUALITY_UNCOMMON && ctx.isUsableByBotClass &&
        ctx.requiredLevel > ctx.botLevel)
    {
        bool const nearFuture = (ctx.requiredLevel - ctx.botLevel) <= FUTURE_GEAR_BAG_LOOKAHEAD;
        if (ctx.isSoulbound || nearFuture)
        {
            out.action = (ctx.bagsTight || !nearFuture) ? DispositionAction::STASH : DispositionAction::KEEP;
            out.tier = ProtectionTier::CURRENT_OR_FUTURE_GEAR;
            out.allowSell = false;
            out.allowDisenchant = false;
            out.allowGuildBank = false;
            out.allowPersonalStash = true;
            return out;
        }
        // Far-future BoE uncommon+ gear defers to ordinary guild-bank/stash rules (never sold by strict policy).
    }

    // 4. Ordinary disposition: defer to caller's standard rules.
    return out;
}

// Execution-time revalidation before any destructive vendor/disenchant action.
inline bool CanExecuteSell(ItemContext const& ctx, uint32_t expectedEntry, uint32_t expectedCount)
{
    if (expectedEntry == 0 || expectedCount == 0)
        return false;
    if (ctx.itemEntry != expectedEntry || ctx.count < expectedCount)
        return false;
    return EvaluateProtection(ctx).allowSell;
}

inline bool CanExecuteDisenchant(ItemContext const& ctx, uint32_t expectedEntry)
{
    if (expectedEntry == 0 || ctx.itemEntry != expectedEntry || ctx.count == 0)
        return false;
    return EvaluateProtection(ctx).allowDisenchant;
}

// #300: Off-spec / alternate-role gear classification (behind AiPlayerbot.Companion.ProtectOffSpecGear, default off).
enum class BotRole : uint8_t
{
    TANK = 0,
    HEALER = 1,
    MELEE_DPS = 2,
    CASTER_DPS = 3,
};

struct AlternateRoleItemInfo
{
    uint8_t playerClass = 0;           // 1=War,2=Pal,3=Hun,4=Rog,5=Pri,6=DK,7=Sha,8=Mag,9=Loc,11=Dru
    BotRole activeRole = BotRole::MELEE_DPS;
    uint32_t botLevel = 1;
    uint32_t requiredLevel = 0;
    uint32_t quality = 1;
    uint32_t itemLevel = 0;
    uint32_t equippedItemLevel = 0;    // itemLevel of currently equipped item in this slot (0 if empty)
    bool isEquipment = false;
    bool isUsableByBotClass = false;
    bool isSoulbound = false;
    bool isShield = false;
    bool isTwoHandWeapon = false;
    bool hasTankStats = false;         // Defense / Dodge / Parry / Block rating
    bool hasHealerCasterStats = false; // Intellect+Spirit or Spell Power / MP5
    bool hasMeleeStats = false;        // Strength / Agility / Attack Power / Crit
    bool hasFeralTankStats = false;    // Stamina + Agility (Druid leather)
};

inline bool IsHybridClass(uint8_t cls)
{
    // Warrior(1), Paladin(2), DeathKnight(6), Shaman(7), Druid(11).
    // Priest(5) is excluded: healer and shadow share caster stats so an off-spec stat rule would protect main-role trash.
    return cls == 1 || cls == 2 || cls == 6 || cls == 7 || cls == 11;
}

inline bool IsAlternateRoleGearCandidate(AlternateRoleItemInfo const& in)
{
    if (!in.isEquipment || in.quality < QUALITY_UNCOMMON || !in.isUsableByBotClass)
        return false;
    if (!in.isSoulbound && in.requiredLevel > in.botLevel + FUTURE_GEAR_BAG_LOOKAHEAD)
        return false;
    // Never protect an off-spec item strictly worse in itemLevel than what is already equipped in that slot,
    // and drop stale low-level soulbound pieces (> 10 itemLevels below botLevel when slot is empty).
    if (in.equippedItemLevel > 0 && in.itemLevel < in.equippedItemLevel)
        return false;
    if (in.equippedItemLevel == 0 && in.itemLevel + 10 < in.botLevel)
        return false;
    if (!IsHybridClass(in.playerClass))
        return false;

    // 1. Tank alt-role (Warrior, Paladin, DK, Druid when not currently Tank)
    if (in.activeRole != BotRole::TANK)
    {
        if (in.playerClass == 1 || in.playerClass == 2 || in.playerClass == 6)
        {
            if (in.isShield || in.hasTankStats)
                return true;
        }
        else if (in.playerClass == 11)
        {
            // For Healer/Caster Druids, feral leather (Stamina+Agility) serves both Bear and Cat off-spec.
            if (in.hasTankStats || (in.hasFeralTankStats && !in.hasHealerCasterStats))
                return true;
        }
    }

    // 2. Healer / Caster alt-role (Paladin, Druid, Shaman when currently Tank or Melee DPS)
    if (in.hasHealerCasterStats && !in.hasTankStats)
    {
        if ((in.playerClass == 2 || in.playerClass == 7 || in.playerClass == 11) &&
            in.activeRole != BotRole::HEALER && in.activeRole != BotRole::CASTER_DPS)
            return true;
    }

    // 3. Melee / Physical DPS alt-role:
    //    - Active Tanks (War/Pal/DK/Druid): ONLY 2H weapons (never 1H/armor with plain Str/AP, which is tank main-stat).
    //    - Active Healers (Pal/Shaman/Druid): 2H weapons OR pure melee-stat gear lacking healer/caster stats.
    if (in.activeRole == BotRole::TANK)
    {
        if ((in.playerClass == 1 || in.playerClass == 2 || in.playerClass == 6 || in.playerClass == 11) &&
            in.isTwoHandWeapon)
            return true;
    }
    else if (in.activeRole == BotRole::HEALER)
    {
        if ((in.playerClass == 2 || in.playerClass == 7 || in.playerClass == 11) &&
            (in.isTwoHandWeapon || (in.hasMeleeStats && !in.hasHealerCasterStats)))
            return true;
    }

    return false;
}

// Per-slot 1-item cap: returns true only for the exact winning verified alternate-role candidate
// stored in bestAltRoleByInvType (so a higher-iLvl non-candidate trash item in the same slot is NEVER protected).
inline bool IsSelectedAltRoleItem(uint32_t itemEntry, uint32_t itemLevel,
                                  uint32_t bestItemEntry, uint32_t bestItemLevel)
{
    return bestItemEntry != 0 && itemEntry == bestItemEntry && itemLevel == bestItemLevel;
}

// Non-upgrade white armor/weapons (e.g. skill-up crafts like Handstitched Leather Boots, Linen Cloak,
// Copper Chain Pants, starter white drops) that already passed EvaluateProtection (so NOT equipped,
// enchanted, heirloom, profession tool, quest item, or work-order commitment) and are not EQUIP/REPLACE
// upgrades should be vendored immediately instead of hoarding until bags hit <= 2 free slots.
inline bool ShouldSellNonUpgradeWhiteGear(uint32_t quality, bool isEquipment, uint32_t sellPrice, bool isBankWanted)
{
    return isEquipment && quality == 1u && sellPrice > 0u && !isBankWanted;
}

// Ordinary white/grey raw cooking meats (ITEM_CLASS_TRADE_GOODS=7, ITEM_SUBCLASS_MEAT=8) that are not
// bank-wanted: sell a stack only when the other stacks still hold 1 full stack for Cooking skill-ups, instead of
// filling 20+ bag/personal-bank slots with Chunk of Boar Meat / Small Egg / Spider Legs.
inline bool ShouldSellExcessCookingMeat(uint32_t itemClass, uint32_t itemSubClass, uint32_t quality,
                                        uint32_t sellPrice, bool isBankWanted,
                                        uint32_t bagCount, uint32_t maxStack, uint32_t thisStack)
{
    return itemClass == 7u && itemSubClass == 8u && quality <= 1u && sellPrice > 0u && !isBankWanted &&
           maxStack > 0u && bagCount >= thisStack && (bagCount - thisStack) >= maxStack;
}

// Safe orphaned quest-item cleanup:
// Only returns true for ITEM_CLASS_QUEST or BIND_QUEST_ITEM items that are NOT equipped, NOT keys/epic+,
// NOT a starter for an uncompleted quest, NOT referenced (SrcItem / RequiredItem / ItemDrop) by ANY active quest in
// the bot's quest log, AND whose every known quest is over for this bot (see IsQuestOverForBot). An item with no known
// quest is kept: it can be a tool, a token or a hand-in that the quest table does not list.
inline constexpr int32_t ORPHAN_QUEST_LEVELS_BELOW = 15;

inline bool IsQuestOverForBot(bool rewarded, bool repeatable, int32_t questLevel, int32_t botLevel)
{
    if (repeatable)
        return false;
    return rewarded || (questLevel > 0 && questLevel + ORPHAN_QUEST_LEVELS_BELOW <= botLevel);
}

struct OrphanedQuestItemInput
{
    bool isQuestClassOrBinding = false;
    bool startsUnrewardedQuest = false;
    bool neededByActiveQuest = false;
    bool isKeyOrSpecial = false;
    bool isEquipped = false;
    uint32_t knownQuests = 0;      // quests in the quest table that use this item
    uint32_t knownQuestsOver = 0;  // ... of which over for this bot
};

inline bool IsOrphanedQuestItem(OrphanedQuestItemInput const& in)
{
    if (!in.isQuestClassOrBinding || in.isKeyOrSpecial || in.isEquipped)
        return false;
    if (in.startsUnrewardedQuest || in.neededByActiveQuest)
        return false;
    return in.knownQuests > 0 && in.knownQuestsOver == in.knownQuests;
}

}  // namespace CompanionItemDisposition

#endif  // HEARTHCORE_COMPANION_ITEM_DISPOSITION_H
