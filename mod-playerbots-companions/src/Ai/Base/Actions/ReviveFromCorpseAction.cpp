/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "ReviveFromCorpseAction.h"
#include "Battlefield.h"
#include "BattlefieldMgr.h"
#include "CompanionBotMgr.h"
#include "CompanionCoopCorpseLogic.h"
#include "CompanionLease.h"
#include "Corpse.h"
#include "DBCStores.h"
#include "Event.h"
#include "FleeManager.h"
#include "GameGraveyard.h"
#include "Group.h"
#include "LFGMgr.h"
#include "MapMgr.h"
#include "PlayerbotTextMgr.h"
#include "Playerbots.h"
#include "RandomPlayerbotMgr.h"
#include "ServerFacade.h"

#include <mutex>
#include <unordered_map>

namespace
{
    std::mutex gCoopGhostWaitMutex;
    std::unordered_map<uint32, CompanionCoopCorpse::BoundedWaitSample> gCoopGhostWait;

    void ClearCoopGhostWait(uint32 lowGuid)
    {
        std::lock_guard<std::mutex> lock(gCoopGhostWaitMutex);
        gCoopGhostWait.erase(lowGuid);
    }

    int64 TrackCoopGhostSeconds(uint32 lowGuid, time_t now)
    {
        std::lock_guard<std::mutex> lock(gCoopGhostWaitMutex);
        return CompanionCoopCorpse::AdvanceWaitSample(gCoopGhostWait[lowGuid], static_cast<int64>(now));
    }
    // WG and other outdoor Battlefields are not Battlegrounds (Player::InBattleground() is false),
    // but deaths there should resolve via the battlefield spirit-healer mass-res, not a corpse-run.
    bool InActiveBattlefield(Player* bot)
    {
        Battlefield* bf = sBattlefieldMgr->GetBattlefieldToZoneId(bot->GetZoneId());
        return bf && bf->IsWarTime();
    }

    // Protected guild/companion bots skip RandomPlayerbotMgr::Refresh() so their gear, bags, and talents
    // are never wiped; calling sRandomPlayerbotMgr.Revive(bot) on them is therefore a no-op that leaves
    // them stuck dead as ghosts in an infinite escape loop. Resurrect directly via Player APIs instead.
    void ReviveProtectedBotCleanly(Player* bot, AiObjectContext* context)
    {
        if (!bot || !bot->IsInWorld() || bot->IsBeingTeleported())
            return;
        if (bot->isDead())
        {
            bot->ResurrectPlayer(0.5f);
            if (bot->FindMap() && bot->GetCorpse())
                bot->SpawnCorpseBones();
        }
        bot->CombatStop(true);
        if (context)
            context->GetValue<Unit*>("current target")->Set(nullptr);
        bot->SetSelection(ObjectGuid::Empty);
    }

    // Cooperative LFG dungeon ghost recovery (Issue #17 live pilot fix):
    // When a companion releases spirit from an active LFG dungeon to an outdoor graveyard, Player::GetCorpse()
    // returns nullptr (map-local) while Player::HasCorpse() / GetCorpseLocation() holds the dungeon map ID.
    // After a realistic corpse-run delay, verify LFG teleport preconditions, revive cleanly, and use
    // AzerothCore's native LFG TeleportPlayer(bot, false) to re-enter the active dungeon instance.
    bool TryCompanionCoopLfgCorpseReturn(Player* bot, PlayerbotAI* botAI, AiObjectContext* context)
    {
        if (!bot || !botAI || !bot->IsInWorld() || bot->IsBeingTeleported() || !botAI->IsCompanion())
            return false;
        Group* group = bot->GetGroup();
        if (!group || !group->isLFGGroup() || !bot->HasPlayerFlag(PLAYER_FLAGS_GHOST))
            return false;

        uint32 const low = bot->GetGUID().GetCounter();
        uint32 lfgDungeonMapId = 0;
        if (lfg::LFGDungeonData const* dungeon = sLFGMgr->GetLFGDungeon(sLFGMgr->GetDungeon(group->GetGUID())))
            lfgDungeonMapId = static_cast<uint32>(dungeon->map);
        bool const lfgFinished = (sLFGMgr->GetState(group->GetGUID()) == lfg::LFG_STATE_FINISHED_DUNGEON);

        bool const hasCorpse = bot->HasCorpse();
        uint32 const corpseMapId = hasCorpse ? bot->GetCorpseLocation().GetMapId() : 0;
        MapEntry const* corpseMap = hasCorpse ? sMapStore.LookupEntry(corpseMapId) : nullptr;

        CompanionCoopCorpse::GhostReturnInput in;
        in.isCompanion = true;
        in.inLfgGroup = true;
        in.isGhost = true;
        in.hasCorpse = hasCorpse;
        in.corpseInDungeon = (corpseMap && corpseMap->IsDungeon());
        in.lfgDungeonFinished = lfgFinished;
        in.botMapId = bot->GetMapId();
        in.corpseMapId = corpseMapId;
        in.lfgDungeonMapId = lfgDungeonMapId;
        in.ghostSeconds = TrackCoopGhostSeconds(low, time(nullptr));

        auto const decision = CompanionCoopCorpse::DecideCoopLfgGhostReturn(in);
        if (decision == CompanionCoopCorpse::GhostReturnDecision::NOT_APPLICABLE)
            return false;
        if (decision == CompanionCoopCorpse::GhostReturnDecision::WAIT_CORPSE_RUN)
        {
            botAI->SetNextCheckDelay(2000);
            return true;
        }

        // Verify LFGMgr::TeleportPlayer preconditions before reviving so we never grant a free outdoor revive
        // when teleport is blocked.
        if (bot->IsFalling() || bot->HasUnitState(UNIT_STATE_JUMPING) || bot->GetVehicle() || bot->GetCharm() ||
            bot->IsInCombat())
        {
            botAI->SetNextCheckDelay(2000);
            return true;
        }

        bot->GetMotionMaster()->Clear();
        bot->StopMoving();
        botAI->rpgInfo.ChangeToIdle();
        ReviveProtectedBotCleanly(bot, context);
        if (!bot->IsAlive())
        {
            botAI->SetNextCheckDelay(5000);
            LOG_WARN("playerbots", "[CompanionCoop] {} failed to revive at graveyard (map={}); backing off",
                     bot->GetName(), in.botMapId);
            return false;
        }

        bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
        sLFGMgr->TeleportPlayer(bot, false);
        ClearCoopGhostWait(low);
        if (bot->IsBeingTeleported() || bot->GetMapId() == lfgDungeonMapId)
        {
            LOG_INFO("playerbots",
                     "[CompanionCoop] {} revived from graveyard (map={}) and returned to LFG dungeon (map={}, wait={}s)",
                     bot->GetName(), in.botMapId, lfgDungeonMapId, in.ghostSeconds);
        }
        else
        {
            botAI->SetNextCheckDelay(5000);
            LOG_WARN("playerbots",
                     "[CompanionCoop] {} revived at graveyard (map={}) but LFG TeleportPlayer to map={} did not start",
                     bot->GetName(), in.botMapId, lfgDungeonMapId);
        }
        return true;
    }

    // Orphaned cross-map corpse recovery: if an ungrouped companion ghost (e.g. dungeon group disbanded or
    // server restarted after dungeon death) has its corpse on another map, Player::GetCorpse() returns nullptr
    // forever. Revive cleanly at the graveyard after a brief grace window.
    bool TryCompanionOrphanedCrossMapGhostRecovery(Player* bot, PlayerbotAI* botAI, AiObjectContext* context)
    {
        if (!bot || !botAI || !bot->IsInWorld() || bot->IsBeingTeleported() || !botAI->IsCompanion() ||
            !bot->HasPlayerFlag(PLAYER_FLAGS_GHOST) || !bot->HasCorpse() || bot->GetGroup() != nullptr)
            return false;

        uint32 const low = bot->GetGUID().GetCounter();
        CompanionCoopCorpse::OrphanedGhostInput in;
        in.isCompanion = true;
        in.isGhost = true;
        in.hasCorpse = true;
        in.inAnyGroup = false;
        in.botMapId = bot->GetMapId();
        in.corpseMapId = bot->GetCorpseLocation().GetMapId();
        in.ghostSeconds = TrackCoopGhostSeconds(low, time(nullptr));

        auto const dec = CompanionCoopCorpse::DecideOrphanedCrossMapGhostRecovery(in);
        if (dec == CompanionCoopCorpse::OrphanedGhostDecision::NOT_APPLICABLE)
            return false;
        if (dec == CompanionCoopCorpse::OrphanedGhostDecision::WAIT_GRACE)
        {
            botAI->SetNextCheckDelay(2000);
            return true;
        }

        bot->GetMotionMaster()->Clear();
        bot->StopMoving();
        botAI->rpgInfo.ChangeToIdle();
        ReviveProtectedBotCleanly(bot, context);
        if (bot->IsAlive())
        {
            ClearCoopGhostWait(low);
            LOG_INFO("playerbots",
                     "Companion {}: revived from orphaned cross-map corpse (ghostMap={}, corpseMap={}, wait={}s)",
                     bot->GetName(), in.botMapId, in.corpseMapId, in.ghostSeconds);
        }
        else
        {
            botAI->SetNextCheckDelay(5000);
            LOG_WARN("playerbots",
                     "Companion {}: failed to revive from orphaned cross-map corpse (ghostMap={}, corpseMap={}); backing off",
                     bot->GetName(), in.botMapId, in.corpseMapId);
        }
        return true;
    }

    // Companion danger-death escape: when a companion died in a danger fight or a zone far above its level
    // (e.g. Burning Steppes at level 27, or Darkshore at level 12), revive cleanly and teleport to its
    // homebind instead of corpse-looping.
    bool TryCompanionDangerDeathEscape(Player* bot, PlayerbotAI* botAI, AiObjectContext* context, Corpse* corpse)
    {
        if (!bot || !botAI || !bot->IsInWorld() || bot->IsBeingTeleported() || !botAI->IsCompanion() ||
            !sPlayerbotAIConfig.companionDangerSpiritHealer)
            return false;
        if (Map* map = bot->FindMap(); map && map->Instanceable())
            return false;
        uint32 const low = bot->GetGUID().GetCounter();
        uint32 corpseZone = corpse ? corpse->GetZoneId() : 0;
        if (!corpseZone && corpse)
            corpseZone = sCompanionBotMgr.CachedZoneAt(corpse->GetMapId(), corpse->GetPositionX(), corpse->GetPositionY());
        uint32 botZone = bot->GetZoneId();
        if (!botZone)
            botZone = sCompanionBotMgr.CachedZoneAt(bot->GetMapId(), bot->GetPositionX(), bot->GetPositionY());
        if (!corpseZone)
            corpseZone = botZone;
        bool const dangerZone =
            sCompanionBotMgr.IsZoneTooDangerous(bot, corpseZone) || sCompanionBotMgr.IsZoneTooDangerous(bot, botZone);
        if (!CompanionLease::NeedsDangerDeathEscape(low) && !dangerZone)
            return false;

        CompanionLease::ClearDangerDeathEscape(low);
        if (context)
            context->GetValue<uint32>("death count")->Set(0);
        bot->GetMotionMaster()->Clear();
        bot->StopMoving();
        botAI->rpgInfo.ChangeToIdle();
        ReviveProtectedBotCleanly(bot, context);
        corpse = nullptr; // SpawnCorpseBones may invalidate the corpse pointer.
        bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);

        GraveyardStruct const* grave = sGraveyard->GetClosestGraveyard(bot, bot->GetTeamId());
        uint32 const gyZone = grave ? sCompanionBotMgr.CachedZoneAt(grave->Map, grave->x, grave->y) : 0;
        bool const gyDangerous = !grave || (gyZone && sCompanionBotMgr.IsZoneTooDangerous(bot, gyZone));
        bool const validHomebind = bot->m_homebindMapId != MAPID_INVALID &&
                                   MapMgr::IsValidMapCoord(bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY,
                                                           bot->m_homebindZ);

        if ((dangerZone || gyDangerous) && validHomebind)
        {
            bool const ok =
                bot->TeleportTo(bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY, bot->m_homebindZ, 0.0f);
            if (ok)
                LOG_INFO("playerbots",
                         "Companion {}: danger death escape revived from zone={} (gyZone={}) to homebind map={} ({:.1f},{:.1f},{:.1f})",
                         bot->GetName(), corpseZone, gyZone, bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY,
                         bot->m_homebindZ);
            else
                LOG_WARN("playerbots",
                         "Companion {}: danger death escape revived in place (homebind teleport failed, map={} zone={})",
                         bot->GetName(), bot->m_homebindMapId, corpseZone);
        }
        else if (grave && MapMgr::IsValidMapCoord(grave->Map, grave->x, grave->y, grave->z))
        {
            bool const ok = bot->TeleportTo(grave->Map, grave->x, grave->y, grave->z, 0.0f);
            if (ok)
                LOG_INFO("playerbots",
                         "Companion {}: corpse-camp escape revived safely at graveyard map={} ({:.1f},{:.1f},{:.1f}) (zone={} gyZone={})",
                         bot->GetName(), grave->Map, grave->x, grave->y, grave->z, corpseZone, gyZone);
            else
                LOG_WARN("playerbots",
                         "Companion {}: corpse-camp escape revived in place (graveyard teleport failed, map={} zone={})",
                         bot->GetName(), grave->Map, corpseZone);
        }
        else if (validHomebind)
        {
            bool const ok =
                bot->TeleportTo(bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY, bot->m_homebindZ, 0.0f);
            if (ok)
                LOG_INFO("playerbots",
                         "Companion {}: corpse-camp escape revived at homebind (zone={})",
                         bot->GetName(), corpseZone);
            else
                LOG_WARN("playerbots",
                         "Companion {}: corpse-camp escape revived in place (homebind teleport failed, map={} zone={})",
                         bot->GetName(), bot->m_homebindMapId, corpseZone);
        }
        else
            LOG_INFO("playerbots", "Companion {}: danger death escape revived via spirit healer (zone={})",
                     bot->GetName(), corpseZone);
        return true;
    }
}

bool ReviveFromCorpseAction::Execute(Event event)
{
    // Wintergrasp/battlefield: revival is handled by the spirit-healer mass-res — don't reclaim
    // the corpse (which would resurrect the bot out in enemy territory where it died).
    if (!bot->InBattleground() && InActiveBattlefield(bot))
        return false;

    Player* groupLeader = botAI->GetGroupLeader();
    Corpse* corpse = bot->GetCorpse();

    // follow group Leader when group Leader revives
    WorldPacket& p = event.getPacket();
    if (!p.empty() && p.GetOpcode() == CMSG_RECLAIM_CORPSE && groupLeader && !corpse && bot->IsAlive())
    {
        if (ServerFacade::instance().IsDistanceLessThan(AI_VALUE2(float, "distance", "group leader"),
                                              sPlayerbotAIConfig.farDistance))
        {
            if (!botAI->HasStrategy("follow", BOT_STATE_NON_COMBAT))
            {
                botAI->TellMasterNoFacing("Welcome back!");
                botAI->ChangeStrategy("+follow,-stay", BOT_STATE_NON_COMBAT);
                return true;
            }
        }
    }

    if (!corpse)
        return false;

    if (TryCompanionDangerDeathEscape(bot, botAI, context, corpse))
        return true;

    // if (corpse->GetGhostTime() + bot->GetCorpseReclaimDelay(corpse->GetType() == CORPSE_RESURRECTABLE_PVP) >
    // time(nullptr))
    //     return false;

    if (groupLeader)
    {
        if (!GET_PLAYERBOT_AI(groupLeader) && groupLeader->isDead() && groupLeader->GetCorpse() &&
            ServerFacade::instance().IsDistanceLessThan(AI_VALUE2(float, "distance", "group leader"),
                                              sPlayerbotAIConfig.farDistance))
            return false;
    }

    bool const autonomousCompanion =
        botAI->IsCompanion() && botAI->GetCompanionMode() == PlayerbotAI::COMPANION_AUTONOMY;
    bool const cooperativeCompanion =
        botAI->IsCompanion() && bot->GetGroup() != nullptr &&
        botAI->GetCompanionMode() == PlayerbotAI::COMPANION_COOPERATIVE;
    if (!cooperativeCompanion && (!botAI->HasGameClientMaster() || autonomousCompanion))
    {
        uint32 dCount = AI_VALUE(uint32, "death count");

        if (dCount >= (autonomousCompanion ? 3u : 5u))
            return botAI->DoSpecificAction("spirit healer");
    }

    LOG_DEBUG("playerbots", "Bot {} {}:{} <{}> revives at body", bot->GetGUID().ToString().c_str(),
              bot->GetTeamId() == TEAM_ALLIANCE ? "A" : "H", bot->GetLevel(), bot->GetName().c_str());

    bot->GetMotionMaster()->Clear();
    bot->StopMoving();

    WorldPacket packet(CMSG_RECLAIM_CORPSE);
    packet << bot->GetGUID();
    bot->GetSession()->HandleReclaimCorpseOpcode(packet);

    return true;
}

bool FindCorpseAction::Execute(Event /*event*/)
{
    if (bot->InBattleground() || InActiveBattlefield(bot))
        return false;

    Player* groupLeader = botAI->GetGroupLeader();
    if (TryCompanionCoopLfgCorpseReturn(bot, botAI, context))
        return true;
    if (TryCompanionOrphanedCrossMapGhostRecovery(bot, botAI, context))
        return true;
    Corpse* corpse = bot->GetCorpse();
    if (!corpse)
        return false;

    if (TryCompanionDangerDeathEscape(bot, botAI, context, corpse))
        return true;

    // if (groupLeader)
    // {
    //     if (!GET_PLAYERBOT_AI(groupLeader) &&
    //         ServerFacade::instance().IsDistanceLessThan(AI_VALUE2(float, "distance", "group leader"),
    //         sPlayerbotAIConfig.farDistance)) return false;
    // }

    uint32 dCount = AI_VALUE(uint32, "death count");

    if (!botAI->HasGameClientMaster())
    {
        if (dCount >= 5)
        {
            if (!bot->IsInWorld() || bot->IsBeingTeleported())
                return false;
            context->GetValue<uint32>("death count")->Set(0);
            if (sCompanionBotMgr.IsProtectedGuildMember(bot))
            {
                bot->GetMotionMaster()->Clear();
                bot->StopMoving();
                botAI->rpgInfo.ChangeToIdle();
                ReviveProtectedBotCleanly(bot, context);
                corpse = nullptr; // SpawnCorpseBones may invalidate the corpse pointer.
                Map* botMap = bot->FindMap();
                bool const validHomebind =
                    bot->m_homebindMapId != MAPID_INVALID &&
                    MapMgr::IsValidMapCoord(bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY, bot->m_homebindZ);
                bool const safeToTeleportHome =
                    !bot->GetGroup() && !(botMap && botMap->Instanceable()) && validHomebind;
                if (safeToTeleportHome)
                {
                    bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
                    bool const ok = bot->TeleportTo(bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY,
                                                    bot->m_homebindZ, 0.0f);
                    if (ok)
                        LOG_INFO("playerbots",
                                 "Companion {}: death-count escape revived cleanly to homebind map={} ({:.1f},{:.1f},{:.1f})",
                                 bot->GetName(), bot->m_homebindMapId, bot->m_homebindX, bot->m_homebindY,
                                 bot->m_homebindZ);
                    else
                        LOG_WARN("playerbots",
                                 "Companion {}: death-count escape revived in place (homebind teleport failed, map={})",
                                 bot->GetName(), bot->m_homebindMapId);
                }
                else
                {
                    LOG_INFO("playerbots", "Companion {}: death-count escape revived cleanly in place", bot->GetName());
                }
            }
            else
            {
                sRandomPlayerbotMgr.Revive(bot);
            }
            return true;
        }
    }

    WorldPosition botPos(bot);
    WorldPosition corpsePos(corpse);
    WorldPosition moveToPos = corpsePos;
    WorldPosition leaderPos(groupLeader);

    float reclaimDist = CORPSE_RECLAIM_RADIUS - 5.0f;
    float corpseDist = botPos.distance(corpsePos);
    int64 deadTime = time(nullptr) - corpse->GetGhostTime();

    bool moveToLeader = groupLeader && groupLeader != bot && leaderPos.fDist(corpsePos) < reclaimDist;

    // Should we ressurect? If so, return false.
    if (corpseDist < reclaimDist)
    {
        if (moveToLeader)  // We are near group leader.
        {
            if (botPos.fDist(leaderPos) < sPlayerbotAIConfig.spellDistance)
                return false;
        }
        else if (deadTime > 8 * MINUTE)  // We have walked too long already.
            return false;
        else
        {
            GuidVector units = AI_VALUE(GuidVector, "possible targets no los");

            if (botPos.getUnitsAggro(units, bot) == 0)  // There are no mobs near.
                return false;
        }
    }

    // If we are getting close move to a save ressurrection spot instead of just the corpse.
    if (corpseDist < sPlayerbotAIConfig.reactDistance)
    {
        if (moveToLeader)
            moveToPos = leaderPos;
        else
        {
            FleeManager manager(bot, reclaimDist, 0.0, urand(0, 1), moveToPos);

            if (manager.isUseful())
            {
                float rx, ry, rz;
                if (manager.CalculateDestination(&rx, &ry, &rz))
                    moveToPos = WorldPosition(moveToPos.GetMapId(), rx, ry, rz, 0.0);
                else if (!moveToPos.GetReachableRandomPointOnGround(bot, reclaimDist, urand(0, 1)))
                    moveToPos = corpsePos;
            }
        }
    }

    // Actual mobing part.
    bool moved = false;

    if (!botAI->AllowActivity(ALL_ACTIVITY))
    {
        uint32 delay = ServerFacade::instance().GetDistance2d(bot, corpse) /
                       bot->GetSpeed(MOVE_RUN);        // Time a bot would take to travel to it's corpse.
        delay = std::min(delay, uint32(10 * MINUTE));  // Cap time to get to corpse at 10 minutes.

        if (deadTime > delay)
        {
            bot->GetMotionMaster()->Clear();
            bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
            bot->TeleportTo(moveToPos.GetMapId(), moveToPos.GetPositionX(), moveToPos.GetPositionY(), moveToPos.GetPositionZ(), 0);
        }

        moved = true;
    }
    else
    {
        if (bot->isMoving())
            moved = true;
        else
        {
            if (deadTime < 10 * MINUTE && dCount < 5)  // Look for corpse up to 30 minutes.
            {
                moved =
                    MoveTo(moveToPos.GetMapId(), moveToPos.GetPositionX(), moveToPos.GetPositionY(), moveToPos.GetPositionZ(), false, false);
            }

            if (!moved)
            {
                moved = botAI->DoSpecificAction("spirit healer", Event(), true);
            }
        }
    }

    return moved;
}

bool FindCorpseAction::isUseful()
{
    if (bot->InBattleground() || InActiveBattlefield(bot))
        return false;

    if (bot->GetCorpse())
        return true;

    if (botAI->IsCompanion() && bot->HasPlayerFlag(PLAYER_FLAGS_GHOST))
    {
        if (bot->GetGroup() && bot->GetGroup()->isLFGGroup())
        {
            if (lfg::LFGDungeonData const* dungeon =
                    sLFGMgr->GetLFGDungeon(sLFGMgr->GetDungeon(bot->GetGroup()->GetGUID())))
            {
                if (sLFGMgr->GetState(bot->GetGroup()->GetGUID()) != lfg::LFG_STATE_FINISHED_DUNGEON &&
                    bot->GetMapId() != static_cast<uint32>(dungeon->map))
                    return true;
            }
        }
        if (!bot->GetGroup() && bot->HasCorpse() && bot->GetCorpseLocation().GetMapId() != bot->GetMapId())
            return true;
    }
    return false;
}

GraveyardStruct const* SpiritHealerAction::GetGrave(bool startZone)
{
    GraveyardStruct const* ClosestGrave = nullptr;
    GraveyardStruct const* NewGrave = nullptr;

    ClosestGrave = sGraveyard->GetClosestGraveyard(bot, bot->GetTeamId());

    if (!startZone && ClosestGrave)
        return ClosestGrave;

    if (botAI->HasStrategy("follow", BOT_STATE_NON_COMBAT) && botAI->GetGroupLeader() && botAI->GetGroupLeader() != bot)
    {
        Player* groupLeader = botAI->GetGroupLeader();
        if (groupLeader && groupLeader != bot)
        {
            ClosestGrave = sGraveyard->GetClosestGraveyard(groupLeader, bot->GetTeamId());

            if (ClosestGrave)
                return ClosestGrave;
        }
    }
    else if (startZone && AI_VALUE(uint8, "durability"))
    {
        TravelTarget* travelTarget = AI_VALUE(TravelTarget*, "travel target");

        if (travelTarget->getPosition())
        {
            WorldPosition travelPos = *travelTarget->getPosition();
            if (travelPos.GetMapId() != uint32(-1))
            {
                uint32 areaId = 0;
                uint32 zoneId = 0;
                sMapMgr->GetZoneAndAreaId(bot->GetPhaseMask(), zoneId, areaId, travelPos.GetMapId(), travelPos.GetPositionX(),
                                          travelPos.GetPositionY(), travelPos.GetPositionZ());
                ClosestGrave = sGraveyard->GetClosestGraveyard(travelPos.GetMapId(), travelPos.GetPositionX(), travelPos.GetPositionY(),
                                                               travelPos.GetPositionZ(), bot->GetTeamId(), areaId, zoneId,
                                                               bot->getClass() == CLASS_DEATH_KNIGHT);

                if (ClosestGrave)
                    return ClosestGrave;
            }
        }
    }

    std::vector<uint32> races;

    if (bot->GetTeamId() == TEAM_ALLIANCE)
        races = {RACE_HUMAN, RACE_DWARF, RACE_GNOME, RACE_NIGHTELF, RACE_DRAENEI};
    else
        races = {RACE_ORC, RACE_TROLL, RACE_TAUREN, RACE_UNDEAD_PLAYER, RACE_BLOODELF};

    float graveDistance = -1;

    WorldPosition botPos(bot);

    for (auto race : races)
    {
        for (uint32 cls = 0; cls < MAX_CLASSES; cls++)
        {
            PlayerInfo const* info = sObjectMgr->GetPlayerInfo(race, cls);
            if (!info)
                continue;

            uint32 areaId = 0;
            uint32 zoneId = 0;
            sMapMgr->GetZoneAndAreaId(bot->GetPhaseMask(), zoneId, areaId, info->mapId, info->positionX,
                                      info->positionY, info->positionZ);

            NewGrave = sGraveyard->GetClosestGraveyard(info->mapId, info->positionX, info->positionY, info->positionZ,
                                                       bot->GetTeamId(), areaId, zoneId, cls == CLASS_DEATH_KNIGHT);
            if (!NewGrave)
                continue;

            WorldPosition gravePos(NewGrave->Map, NewGrave->x, NewGrave->y, NewGrave->z);

            float newDist = botPos.fDist(gravePos);

            if (graveDistance < 0 || newDist < graveDistance)
            {
                ClosestGrave = NewGrave;
                graveDistance = newDist;
            }
        }
    }

    return ClosestGrave;
}

bool SpiritHealerAction::Execute(Event /*event*/)
{
    Corpse* corpse = bot->GetCorpse();
    if (!corpse)
    {
        botAI->TellError("I am not a spirit");
        return false;
    }

    uint32 dCount = AI_VALUE(uint32, "death count");
    int64 deadTime = time(nullptr) - corpse->GetGhostTime();

    GraveyardStruct const* ClosestGrave =
        GetGrave(dCount > 10 || deadTime > 15 * MINUTE || AI_VALUE(uint8, "durability") < 10);

    if (!ClosestGrave)
    {
        return false;
    }

    if (bot->GetDistance2d(ClosestGrave->x, ClosestGrave->y) < sPlayerbotAIConfig.sightDistance)
    {
        GuidVector npcs = AI_VALUE(GuidVector, "nearest npcs");
        for (GuidVector::iterator i = npcs.begin(); i != npcs.end(); i++)
        {
            Unit* unit = botAI->GetUnit(*i);
            if (unit && unit->HasNpcFlag(UNIT_NPC_FLAG_SPIRITHEALER))
            {
                LOG_DEBUG("playerbots", "Bot {} {}:{} <{}> revives at spirit healer", bot->GetGUID().ToString().c_str(),
                          bot->GetTeamId() == TEAM_ALLIANCE ? "A" : "H", bot->GetLevel(), bot->GetName());
                PlayerbotChatHandler ch(bot);
                bot->ResurrectPlayer(0.5f);
                bot->SpawnCorpseBones();
                context->GetValue<Unit*>("current target")->Set(nullptr);
                bot->SetTarget();
                botAI->TellMaster(PlayerbotTextMgr::instance().GetBotTextOrDefault("hello", "Hello", {}));

                if (dCount > 20)
                    context->GetValue<uint32>("death count")->Set(0);

                return true;
            }
        }
    }

    bool moved = false;

    if (bot->IsWithinLOS(ClosestGrave->x, ClosestGrave->y, ClosestGrave->z))
        moved = MoveNear(ClosestGrave->Map, ClosestGrave->x, ClosestGrave->y, ClosestGrave->z, 0.0);
    else
        moved = MoveTo(ClosestGrave->Map, ClosestGrave->x, ClosestGrave->y, ClosestGrave->z, false, false);

    if (moved)
        return true;

    // if (!IsRealPlayer(botAI->GetMaster()))
    // {
    context->GetValue<uint32>("death count")->Set(dCount + 1);
    bot->RemoveAurasWithInterruptFlags(AURA_INTERRUPT_FLAG_TELEPORTED | AURA_INTERRUPT_FLAG_CHANGE_MAP);
    return bot->TeleportTo(ClosestGrave->Map, ClosestGrave->x, ClosestGrave->y, ClosestGrave->z, 0.f);
    // }

    // LOG_INFO("playerbots", "Bot {} {}:{} <{}> can't find a spirit healer", bot->GetGUID().ToString().c_str(),
    //          bot->GetTeamId() == TEAM_ALLIANCE ? "A" : "H", bot->GetLevel(), bot->GetName().c_str());

    // botAI->TellError("Cannot find any spirit healer nearby");
    return false;
}

bool SpiritHealerAction::isUseful() { return bot->HasPlayerFlag(PLAYER_FLAGS_GHOST); }
