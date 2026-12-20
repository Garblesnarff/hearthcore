/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "ReleaseSpiritAction.h"
#include "Battlefield.h"
#include "BattlefieldMgr.h"
#include "CompanionCoopCorpseLogic.h"
#include "CompanionBotMgr.h"
#include "Corpse.h"
#include "Event.h"
#include "GameGraveyard.h"
#include "Group.h"
#include "Log.h"
#include "NearestNpcsValue.h"
#include "ObjectDefines.h"
#include "ObjectGuid.h"
#include "PlayerbotTextMgr.h"
#include "Playerbots.h"
#include "ServerFacade.h"
#include "SpellAuraEffects.h"
#include "SpellInfo.h"

#include <mutex>
#include <unordered_map>

namespace
{
    std::mutex gCoopDeathWaitMutex;
    std::unordered_map<uint32, CompanionCoopCorpse::BoundedWaitSample> gCoopDeathWaitStart;
    std::unordered_map<uint32, int64> gCoopCombatEndedAt;

    // #355 Phase 2a: logging state only. Last decision per dead bot, and last rez-attempt log time per (healer, dead member).
    std::mutex gCoopReleaseLogMutex;
    std::unordered_map<uint32, CompanionCoopCorpse::ReleaseDecision> gCoopLastReleaseDecision;
    std::unordered_map<uint64, uint32> gCoopRezLogAt;

    // Drops the logging state for one dead bot: its last decision, and every rez-attempt entry where it is the dead member.
    void ClearCoopReleaseLogFor(uint32 lowGuid)
    {
        std::lock_guard<std::mutex> lock(gCoopReleaseLogMutex);
        gCoopLastReleaseDecision.erase(lowGuid);
        for (auto it = gCoopRezLogAt.begin(); it != gCoopRezLogAt.end();)
        {
            if (static_cast<uint32>(it->first & 0xFFFFFFFFu) == lowGuid)
                it = gCoopRezLogAt.erase(it);
            else
                ++it;
        }
    }

    void ClearCoopDeathWait(uint32 lowGuid)
    {
        {
            std::lock_guard<std::mutex> lock(gCoopDeathWaitMutex);
            gCoopDeathWaitStart.erase(lowGuid);
            gCoopCombatEndedAt.erase(lowGuid);
        }
        ClearCoopReleaseLogFor(lowGuid);
    }

    // The healer's rez spell by class (what the healer would cast). Used for the cooldown check in the log.
    uint32 RezSpellFor(Player* healer)
    {
        switch (healer->getClass())
        {
            case CLASS_PRIEST: return 2006;    // Resurrection
            case CLASS_PALADIN: return 7328;   // Redemption
            case CLASS_SHAMAN: return 2008;    // Ancestral Spirit
            case CLASS_DRUID: return 50769;    // Revive
            default: return 0;
        }
    }

    // Drinking by aura type: the same rule as IsDrinking in CompanionLeadStrategy.cpp (kept in sync by hand).
    bool IsDrinkingUnit(Unit* unit)
    {
        if (!unit)
            return false;
        for (AuraType type : {SPELL_AURA_MOD_POWER_REGEN, SPELL_AURA_OBS_MOD_POWER})
        {
            for (AuraEffect const* eff : unit->GetAuraEffectsByType(type))
            {
                if (!eff)
                    continue;
                SpellInfo const* info = eff->GetSpellInfo();
                if (eff->GetMiscValue() == POWER_MANA && info &&
                    (info->AuraInterruptFlags & AURA_INTERRUPT_FLAG_NOT_SEATED))
                    return true;
            }
        }
        return false;
    }

    char const* HealerStateName(Player* healer)
    {
        if (healer->IsInCombat())
            return "combat";
        if (IsDrinkingUnit(healer))
            return "drinking";
        if (healer->isMoving())
            return "moving";
        return "idle";
    }

    // One line per (healer, dead member) every 5 s: why the healer does or does not rez this member now.
    // Logging only: result=eligible means no blocker was found; the cast itself is not observed here.
    void LogCoopRezAttempt(Player* healer, Player* deadMember)
    {
        PlayerbotAI* healerAI = GET_PLAYERBOT_AI(healer);
        CompanionCoopCorpse::RezAttemptInput in;
        in.healerHasNonCombatStrategy = healerAI && healerAI->HasStrategy("nc", BOT_STATE_NON_COMBAT);
        in.healerInCombat = healer->IsInCombat();
        in.healerDrinking = IsDrinkingUnit(healer);
        in.healerMoving = healer->isMoving();
        in.targetInRange = healer->GetDistance(deadMember) <= 30.0f;
        in.targetInLineOfSight = healer->IsWithinLOSInMap(deadMember);
        uint32 const rezSpell = RezSpellFor(healer);
        in.rezOnCooldown = rezSpell != 0 && healer->HasSpellCooldown(rezSpell);
        auto const reason = CompanionCoopCorpse::DecideRezAttemptReason(in);

        uint64 const key = (static_cast<uint64>(healer->GetGUID().GetCounter()) << 32) |
                           deadMember->GetGUID().GetCounter();
        uint32 const nowMs = getMSTime();
        {
            std::lock_guard<std::mutex> lock(gCoopReleaseLogMutex);
            uint32& last = gCoopRezLogAt[key];
            if (!CompanionCoopCorpse::RezLogDue(last, nowMs))
                return;
            last = nowMs == 0u ? 1u : nowMs;
        }
        LOG_INFO("playerbots",
                 "[CompanionCoop] {} coop_rez target={} result={} reason={} dist={:.1f} engine={}",
                 healer->GetName(), deadMember->GetName(),
                 reason == CompanionCoopCorpse::RezAttemptReason::NONE ? "eligible" : "skip",
                 CompanionCoopCorpse::RezAttemptReasonName(reason), healer->GetDistance(deadMember),
                 in.healerHasNonCombatStrategy ? "nc" : (healerAI ? "other" : "none"));
    }

    int64 TrackCoopDeadSeconds(uint32 lowGuid, time_t now)
    {
        std::lock_guard<std::mutex> lock(gCoopDeathWaitMutex);
        return CompanionCoopCorpse::AdvanceWaitSample(gCoopDeathWaitStart[lowGuid], static_cast<int64>(now));
    }

    int64 TrackCoopPostCombatSeconds(uint32 lowGuid, bool aliveInCombat, time_t now)
    {
        std::lock_guard<std::mutex> lock(gCoopDeathWaitMutex);
        if (aliveInCombat)
        {
            gCoopCombatEndedAt[lowGuid] = 0;   // mark combat observed while dead; timer starts once combat ends
            return -1;
        }
        auto it = gCoopCombatEndedAt.find(lowGuid);
        if (it == gCoopCombatEndedAt.end())
            return -1;
        if (it->second == 0)
            it->second = static_cast<int64>(now);
        return std::max<int64>(0, static_cast<int64>(now) - it->second);
    }

    // Wintergrasp and other outdoor Battlefields are NOT Battlegrounds, so Player::InBattleground()
    // is false in them. A bot dying in an active battlefield should release to the graveyard and
    // wait for the battlefield's periodic mass-resurrection (like a real player), not corpse-run.
    bool InActiveBattlefield(Player* bot)
    {
        Battlefield* bf = sBattlefieldMgr->GetBattlefieldToZoneId(bot->GetZoneId());
        return bf && bf->IsWarTime();
    }
}

namespace CompanionClass
{
void ClearCoopReleaseLogOnLogout(uint32 lowGuid)
{
    ClearCoopReleaseLogFor(lowGuid);
}
}  // namespace CompanionClass

// ReleaseSpiritAction implementation
bool ReleaseSpiritAction::Execute(Event event)
{
    if (bot->IsAlive())
    {
        if (!bot->InBattleground())
        {
            botAI->TellMasterNoFacing(PlayerbotTextMgr::instance().GetBotTextOrDefault(
                "release_spirit_not_dead_wait", "I am not dead, will wait here", {}));
            // -follow in bg is overwriten each tick with +follow
            // +stay in bg causes stuttering effect as bot is cycled between +stay and +follow each tick
            botAI->ChangeStrategy("-follow,+stay", BOT_STATE_NON_COMBAT);
        }

        return false;
    }

    if (bot->GetCorpse() && bot->HasPlayerFlag(PLAYER_FLAGS_GHOST))
    {
        botAI->TellMasterNoFacing(PlayerbotTextMgr::instance().GetBotTextOrDefault(
            "release_spirit_already_spirit", "I am already a spirit", {}));
        return false;
    }

    WorldPacket const& packet = event.getPacket();
    const std::string message = !packet.empty() && packet.GetOpcode() == CMSG_REPOP_REQUEST
        ? PlayerbotTextMgr::instance().GetBotTextOrDefault("release_spirit_releasing", "Releasing...", {})
        : PlayerbotTextMgr::instance().GetBotTextOrDefault("release_spirit_meet_graveyard", "Meet me at the graveyard", {});
    botAI->TellMasterNoFacing(message);

    IncrementDeathCount();
    bot->DurabilityRepairAll(false, 1.0f, false);
    LogRelease("released");

    WorldPacket releasePacket(CMSG_REPOP_REQUEST);
    releasePacket << uint8(0);
    bot->GetSession()->HandleRepopRequestOpcode(releasePacket);

    return true;
}

void ReleaseSpiritAction::IncrementDeathCount() const
{
    // Death Count to prevent skeleton piles
    Player* master = botAI->GetMaster();
    if (!master || GET_PLAYERBOT_AI(master))
    {
        uint32 deathCount = AI_VALUE(uint32, "death count");
        context->GetValue<uint32>("death count")->Set(deathCount + 1);
    }
}

void ReleaseSpiritAction::LogRelease(std::string const& releaseMsg) const
{
    const std::string teamPrefix = bot->GetTeamId() == TEAM_ALLIANCE ? "A" : "H";

    LOG_DEBUG("playerbots", "Bot {} {}:{} <{}> {}",
        bot->GetGUID().ToString().c_str(),
        teamPrefix,
        bot->GetLevel(),
        bot->GetName().c_str(),
        releaseMsg.c_str());
}

// AutoReleaseSpiritAction implementation
bool AutoReleaseSpiritAction::Execute(Event /*event*/)
{
    // Wintergrasp/battlefield: release to the graveyard and queue for the mass-res instead of
    // corpse-running (WG is a Battlefield, not a Battleground, so InBattleground() is false).
    if (!bot->InBattleground() && InActiveBattlefield(bot))
        return HandleBattlefieldSpiritHealer();

    IncrementDeathCount();
    bot->DurabilityRepairAll(false, 1.0f, false);
    LogRelease("auto released");

    WorldPacket packet(CMSG_REPOP_REQUEST);
    packet << uint8(0);
    bot->GetSession()->HandleRepopRequestOpcode(packet);

    LogRelease("releases spirit");

    if (bot->InBattleground())
    {
        return HandleBattlegroundSpiritHealer();
    }

    botAI->SetNextCheckDelay(1000);
    return true;
}

bool AutoReleaseSpiritAction::isUseful()
{
    if (!bot->isDead() || bot->InArena())
    {
        ClearCoopDeathWait(bot->GetGUID().GetCounter());
        return false;
    }

    // Battlefield (WG): stay useful the whole time the bot is dead so we drive
    // release -> spirit-healer queue -> wait (Execute yields the tick, blocking the corpse-run).
    if (!bot->InBattleground() && InActiveBattlefield(bot))
        return true;

    if (bot->InBattleground())
        return ShouldDelayBattlegroundRelease();

    if (bot->HasPlayerFlag(PLAYER_FLAGS_GHOST))
    {
        ClearCoopDeathWait(bot->GetGUID().GetCounter());
        return false;
    }

    return ShouldAutoRelease();
}

bool AutoReleaseSpiritAction::HandleBattlegroundSpiritHealer()
{
    constexpr uint32_t RESURRECT_DELAY = 15;
    const time_t now = time(nullptr);

    if ((now - m_bgGossipTime < RESURRECT_DELAY) &&
        bot->HasAura(SPELL_WAITING_FOR_RESURRECT))
    {
        return false;
    }

    float bgRange = 2000.0f;
    GuidVector npcs = NearestNpcsValue(botAI, bgRange);
    Unit* spiritHealer = nullptr;

    for (auto const& guid : npcs)
    {
        Unit* unit = botAI->GetUnit(guid);
        if (unit && unit->IsFriendlyTo(bot) && unit->IsSpiritService())
        {
            spiritHealer = unit;
            break;
        }
    }

    if (!spiritHealer)
        return false;

    if (bot->GetDistance(spiritHealer) >= INTERACTION_DISTANCE)
    {
        // Bot needs to actually click spirit-healer in BG to get res timer going
        // and in IOC it's not within clicking range when they res in own base

        // Teleport to nearest friendly Spirit Healer when not currently in range of one.
        bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
        bot->TeleportTo(bot->GetMapId(), spiritHealer->GetPositionX(), spiritHealer->GetPositionY(), spiritHealer->GetPositionZ(), 0.f);
        RESET_AI_VALUE(bool, "combat::self target");
        RESET_AI_VALUE(WorldPosition, "current position");
    }
    else if (!IsSelfBot(bot))
    {
        m_bgGossipTime = now;
        WorldPacket packet(CMSG_GOSSIP_HELLO);
        packet << spiritHealer->GetGUID();
        bot->GetSession()->HandleGossipHelloOpcode(packet);
    }

    return true;
}

// Wintergrasp/battlefield death: release to the graveyard, enter the battlefield resurrect queue
// directly (Battlefield::AddPlayerToResurrectQueue casts SPELL_WAITING_FOR_RESURRECT), then wait.
// The battlefield scheduler mass-resurrects every waiting in-zone ghost (~30s), so the bot no
// longer corpse-runs into enemy territory. Playerbots' Battleground spirit-healer path can't be
// reused here: it sends CMSG_GOSSIP_HELLO, which only queues for a Battleground, not a Battlefield.
bool AutoReleaseSpiritAction::HandleBattlefieldSpiritHealer()
{
    if (!bot->isDead())
        return false;

    Battlefield* bf = sBattlefieldMgr->GetBattlefieldToZoneId(bot->GetZoneId());
    if (!bf)
        return false;   // war just ended: fall through to normal (non-battlefield) handling

    // Not released yet: become a ghost. The core relocates the corpse to the nearest team
    // graveyard, where the battlefield spirit heals.
    if (!bot->HasPlayerFlag(PLAYER_FLAGS_GHOST))
    {
        IncrementDeathCount();
        bot->DurabilityRepairAll(false, 1.0f, false);
        WorldPacket packet(CMSG_REPOP_REQUEST);
        packet << uint8(0);
        bot->GetSession()->HandleRepopRequestOpcode(packet);
        LogRelease("releases spirit (battlefield)");
        return true;
    }

    // Ghost at the graveyard: enter the battlefield resurrect queue directly. AddPlayerToResurrectQueue
    // ignores the npc arg and just casts SPELL_WAITING_FOR_RESURRECT — no spirit-NPC search or gossip
    // needed, so the bot can never end up a stuck ghost. The battlefield scheduler then mass-resurrects
    // every waiting in-zone ghost (~30s), at which point isUseful() goes false and the bot fights again.
    if (!bot->HasAura(SPELL_WAITING_FOR_RESURRECT))
    {
        bf->AddPlayerToResurrectQueue(ObjectGuid::Empty, bot->GetGUID());
        LogRelease("queued for battlefield resurrection");
    }
    return true;
}

bool AutoReleaseSpiritAction::ShouldAutoRelease() const
{
    Group* group = bot->GetGroup();
    if (!group)
        return true;

    // Cooperative companion in an active LFG dungeon: wait briefly for an alive party healer to resurrect
    // instead of immediately releasing spirit to the outdoor graveyard (Issue #17 live pilot fix).
    if (botAI->IsCompanion() && group->isLFGGroup() && bot->GetMap() && bot->GetMap()->IsDungeon())
    {
        uint32 aliveSameInstance = 0;
        bool aliveInCombat = false;
        bool aliveRezCapable = false;
        Player* healerForLog = nullptr;   // #355 logging: first alive rez-capable bot healer
        // #355 logging is bot-only coop: owner-led LFG companions and human members are never logged.
        bool const botOnlyCoop = !sCompanionBotMgr.IsGroupedWithOwner(bot);
        for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
        {
            Player* member = itr->GetSource();
            if (!member || member == bot || !member->IsInWorld())
                continue;
            if (member->GetMapId() == bot->GetMapId() && member->GetInstanceId() == bot->GetInstanceId() &&
                member->IsAlive())
            {
                ++aliveSameInstance;
                if (member->IsInCombat())
                    aliveInCombat = true;
                uint8 const cls = member->getClass();
                if (cls == CLASS_PRIEST || cls == CLASS_PALADIN || cls == CLASS_SHAMAN || cls == CLASS_DRUID)
                {
                    aliveRezCapable = true;
                    if (botOnlyCoop && GET_PLAYERBOT_AI(member))   // a human member has no bot AI: not logged
                    {
                        if (!healerForLog)
                            healerForLog = member;
                        LogCoopRezAttempt(member, bot);
                    }
                }
            }
        }
        time_t const nowTime = time(nullptr);
        uint32 const lowGuid = bot->GetGUID().GetCounter();
        CompanionCoopCorpse::ReleaseInput in;
        in.isCompanion = true;
        in.inLfgGroup = true;
        in.inDungeonMap = true;
        in.isGhost = bot->HasPlayerFlag(PLAYER_FLAGS_GHOST);
        in.aliveSameInstanceMembers = aliveSameInstance;
        in.aliveSameInstanceInCombat = aliveInCombat;
        in.botOnlyCoopGroup = !sCompanionBotMgr.IsGroupedWithOwner(bot);   // same value as botOnlyCoop above
        in.aliveRezCapableInInstance = aliveRezCapable;
        int64 const fallbackSec = TrackCoopDeadSeconds(lowGuid, nowTime);
        in.deadSeconds =
            CompanionCoopCorpse::ElapsedDeadSecondsFromDeathTimer(bot->GetDeathTimer(), fallbackSec);
        in.postCombatSeconds = TrackCoopPostCombatSeconds(lowGuid, aliveInCombat, nowTime);
        auto const dec = CompanionCoopCorpse::DecideCoopDungeonRelease(in);
        {
            // #355 Phase 2a: one line per decision change for this dead bot (not per tick).
            std::lock_guard<std::mutex> lock(gCoopReleaseLogMutex);
            auto& last = gCoopLastReleaseDecision[lowGuid];
            if (botOnlyCoop && CompanionCoopCorpse::ReleaseDecisionChanged(last, dec))
            {
                LOG_INFO("playerbots",
                         "[CompanionCoop] {} coop_release decision={} deadSec={} postCombatSec={} aliveInInstance={} aliveInCombat={} rezCapableAlive={} healer={} healerDist={:.1f} healerState={}",
                         bot->GetName(), dec == CompanionCoopCorpse::ReleaseDecision::WAIT_FOR_REZ ? "WAIT" : "ALLOW",
                         in.deadSeconds, in.postCombatSeconds, in.aliveSameInstanceMembers,
                         in.aliveSameInstanceInCombat ? 1 : 0, in.aliveRezCapableInInstance ? 1 : 0,
                         healerForLog ? healerForLog->GetName() : "none",
                         healerForLog ? bot->GetDistance(healerForLog) : -1.0f,
                         healerForLog ? HealerStateName(healerForLog) : "none");
                last = dec;
            }
            if (dec == CompanionCoopCorpse::ReleaseDecision::ALLOW_RELEASE)
                gCoopLastReleaseDecision.erase(lowGuid);   // the next death starts fresh (also cleared by ClearCoopDeathWait)
        }
        if (dec == CompanionCoopCorpse::ReleaseDecision::WAIT_FOR_REZ)
            return false;
        ClearCoopDeathWait(bot->GetGUID().GetCounter());
        return true;
    }

    Player* groupLeader = botAI->GetGroupLeader();
    if (!groupLeader || groupLeader == bot)
        return true;

    if (!IsRealPlayer(botAI->GetMaster()))
        return true;

    if (IsRealPlayer(botAI->GetMaster()) &&
        groupLeader->GetMapId() == bot->GetMapId() &&
        bot->GetMap() &&
        (bot->GetMap()->IsRaid() || bot->GetMap()->IsDungeon()))
    {
        return false;
    }

    return ServerFacade::instance().IsDistanceGreaterThan(
        AI_VALUE2(float, "distance", "group leader"),
        sPlayerbotAIConfig.sightDistance);
}

bool AutoReleaseSpiritAction::ShouldDelayBattlegroundRelease() const
{
    // The below delays release to spirit with 6 seconds.
    // This prevents currently casted (ranged) spells to be re-directed to the died bot's ghost.

    // If the bot already is a spirit, reset release time and return true
    if (bot->HasPlayerFlag(PLAYER_FLAGS_GHOST))
    {
        botAI->bgReleaseAttemptTime = 0;
        return true;
    }

    // Delay release to spirit.
    const time_t now = time(nullptr);
    constexpr time_t RELEASE_DELAY = 6;

    if (botAI->bgReleaseAttemptTime == 0)
        botAI->bgReleaseAttemptTime = now;

    if (now - botAI->bgReleaseAttemptTime < RELEASE_DELAY)
        return false;

    botAI->bgReleaseAttemptTime = 0;
    return true;
}

bool RepopAction::Execute(Event /*event*/)
{
    GraveyardStruct const* graveyard = GetGrave(
        AI_VALUE(uint32, "death count") > 10 ||
        CalculateDeadTime() > 30 * MINUTE
    );

    if (!graveyard)
        return false;

    PerformGraveyardTeleport(graveyard);
    return true;
}

bool RepopAction::isUseful()
{
    return !bot->InBattleground();
}

int64 RepopAction::CalculateDeadTime() const
{
    if (Corpse* corpse = bot->GetCorpse())
        return time(nullptr) - corpse->GetGhostTime();

    return bot->isDead() ? 0 : 60 * MINUTE;
}

void RepopAction::PerformGraveyardTeleport(GraveyardStruct const* graveyard) const
{
    bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
    bot->TeleportTo(graveyard->Map, graveyard->x, graveyard->y, graveyard->z, 0.f);
    RESET_AI_VALUE(bool, "combat::self target");
    RESET_AI_VALUE(WorldPosition, "current position");
}

// SelfResurrectAction implementation for Warlock's Soulstone Resurrection/Shaman's Reincarnation
bool SelfResurrectAction::Execute(Event /*event*/)
{
    if (!bot->IsAlive() && bot->GetUInt32Value(PLAYER_SELF_RES_SPELL))
    {
        WorldPacket packet(CMSG_SELF_RES);
        bot->GetSession()->HandleSelfResOpcode(packet);
        return true;
    }
    return false;
}
bool SelfResurrectAction::isUseful()
{
    return !bot->IsAlive() && bot->GetUInt32Value(PLAYER_SELF_RES_SPELL);
}
