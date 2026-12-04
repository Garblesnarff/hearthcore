/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionDutyStrategy.h"

#include "Action.h"
#include "CompanionBotMgr.h"
#include "CompanionDuty.h"
#include "CompanionLease.h"
#include "CompanionQuest.h"
#include "CompanionRoute.h"
#include "CompanionTrip.h"
#include "Creature.h"
#include "CompanionTransport.h"
#include "Event.h"
#include "GameObject.h"
#include "Log.h"
#include "MovementActions.h"
#include "ObjectDefines.h"
#include "Playerbots.h"
#include "PlayerbotAI.h"
#include "Timer.h"
#include "Trigger.h"

namespace
{
class CompanionDutyActiveTrigger : public Trigger
{
public:
    CompanionDutyActiveTrigger(PlayerbotAI* botAI) : Trigger(botAI, "companion duty active") {}
    bool IsActive() override
    {
        Player* bot = botAI->GetBot();
        if (!bot || !bot->IsAlive())
            return false;
        bool const avoiding = CompanionTrip::AvoidActive(botAI);
        if (bot->IsInCombat() && !avoiding)
            return false;
        return CompanionDuty::HasActiveDuty(bot->GetGUID().GetCounter());
    }
};

// Walks to the duty target, then performs the duty and ends it. Ends the duty when the target is gone, or when its
// lease ends (stall, timeout, owner command; see CompanionLease). Each walk step reports progress (minus the distance)
// to the lease. With the lease off, the legacy far-walk stuck guard (10 yards in 60 s) and timeouts apply.
// A far duty (no spawn in range when it started) walks to the spawn's point on the same map, never teleports, and
// binds the spawn once it is within FAR_SEARCH_YARDS. Walking returns true, so lower-priority RPG moves do not
// fight it.
class CompanionDoDutyAction : public MovementAction
{
public:
    CompanionDoDutyAction(PlayerbotAI* botAI) : MovementAction(botAI, "companion do duty") {}

private:
    // Legacy far-walk progress, lease off only (this action object belongs to one bot and runs on its map thread).
    uint32 _farLow = 0;
    uint32 _farStartMs = 0;
    float _farBestDist = 0.0f;
    float _farX = 0.0f;
    float _farY = 0.0f;
    // Final approach to the bound target (B7): the stand point on the target's floor and the last path check.
    ObjectGuid _apGuid;
    float _apX = 0.0f;
    float _apY = 0.0f;
    float _apZ = 0.0f;
    uint32 _apCheckMs = 0;
    uint32 _apBad = 0;
    int _apLogged = -1;   // last logged result: -1 none, 0 unreachable, 1 ok

    static constexpr float APPROACH_CHECK_YARDS = 60.0f;
    static constexpr uint32 APPROACH_CHECK_MS = 10000;
    static constexpr uint32 APPROACH_MAX_BAD = 2;

    // Walks to a stand point on the target's own floor (CompanionTrip::ApproachPoint) instead of MoveTo(target),
    // which aims at a point on the straight line from the bot (28.5 yd steps, z interpolated between bot and
    // target) and so ends outside the wall or on the floor below an indoor trainer. Within APPROACH_CHECK_YARDS the
    // navmesh path is checked every APPROACH_CHECK_MS; APPROACH_MAX_BAD failed checks in a row end the duty with
    // fail:unreachable (a lease failure: cooldown on that spawn, so the next pick takes another one).
    bool Approach(Player* bot, uint32 low, std::string const& name, WorldObject* target, float targetDist)
    {
        if (_apGuid != target->GetGUID())
        {
            _apGuid = target->GetGUID();
            CompanionTrip::ApproachPoint(bot, target, _apX, _apY, _apZ);
            _apCheckMs = 0;
            _apBad = 0;
            _apLogged = -1;
        }
        uint32 const now = getMSTime();
        if (targetDist <= APPROACH_CHECK_YARDS && (!_apCheckMs || getMSTimeDiff(_apCheckMs, now) >= APPROACH_CHECK_MS))
        {
            _apCheckMs = now;
            float gap = 0.0f;
            uint32 type = 0;
            bool ok = CompanionTrip::CheckApproach(bot, target, _apX, _apY, _apZ, gap, type);
            if (!ok && (_apX != target->GetPositionX() || _apY != target->GetPositionY()))
            {
                // The stand point in front may be behind a counter: try the target's own position.
                float gap2 = 0.0f;
                uint32 type2 = 0;
                if (CompanionTrip::CheckApproach(bot, target, target->GetPositionX(), target->GetPositionY(),
                                                 target->GetPositionZ(), gap2, type2))
                {
                    _apX = target->GetPositionX();
                    _apY = target->GetPositionY();
                    _apZ = target->GetPositionZ();
                    ok = true;
                    gap = gap2;
                    type = type2;
                }
            }
            _apBad = ok ? 0 : _apBad + 1;
            bool const giveUp = !ok && _apBad >= APPROACH_MAX_BAD;
            if (_apLogged != (ok ? 1 : 0) || giveUp)
            {
                _apLogged = ok ? 1 : 0;
                uint32 const spawn = target->ToCreature()   ? target->ToCreature()->GetSpawnId()
                                     : target->ToGameObject() ? target->ToGameObject()->GetSpawnId()
                                                              : 0;
                LOG_INFO("playerbots",
                         "Companion {}: duty approach duty={} target={} spawn={} bot={:.1f},{:.1f},{:.1f} "
                         "point={:.1f},{:.1f},{:.1f} tz={:.1f} dist={:.1f} path=0x{:x} gap={:.1f} result={}",
                         bot->GetName(), name, target->GetEntry(), spawn, bot->GetPositionX(), bot->GetPositionY(),
                         bot->GetPositionZ(), _apX, _apY, _apZ, target->GetPositionZ(), targetDist, type, gap,
                         ok ? "ok" : (giveUp ? "unreachable" : "retry"));
            }
            if (giveUp)
            {
                _apGuid = ObjectGuid::Empty;
                CompanionDuty::CompleteDuty(low, "failed " + name + " (unreachable)", CompanionDuty::DutyEnd::Failed,
                                            "fail:unreachable");
                return false;
            }
        }
        // exact_waypoint: walk to this very point (SearchForBestPath may pick another floor's z).
        MoveTo(target->GetMapId(), _apX, _apY, _apZ, false, false, false, true);
        return true;   // walking (or waiting for the last move): keep lower-priority RPG moves out
    }

public:

    bool Execute(Event /*event*/) override
    {
        Player* bot = botAI->GetBot();
        if (!bot)
            return false;

        uint32 low = bot->GetGUID().GetCounter();
        std::string name;
        ObjectGuid guid;
        CompanionDuty::DutyPoint point;
        if (!CompanionDuty::ActiveTarget(low, name, guid, point))
            return false;
        // Craft, fish and gather-farm walk and work in their own action ("companion craft", CompanionCraftStrategy.cpp).
        if (name == "craft" || name == "fish" || name == "gather")
            return false;

        if (!guid)
        {
            if (!point.valid || point.mapId != bot->GetMapId())
            {
                CompanionDuty::CompleteDuty(low, "failed " + name + " (no target point)",
                                            CompanionDuty::DutyEnd::Failed, "fail:no-point");
                return false;
            }
            // The point on another landmass of this map (Teldrassil, Feathermoon, ...): boat or portal first.
            CompanionTransport::Drive const drive = CompanionTransport::Step(
                botAI, "duty:" + name, point.mapId, point.x, point.y, point.z, point.zone,
                [this](uint32 mapId, float x, float y, float z, float /*dist*/) { return MoveTo(mapId, x, y, z); },
                false);
            if (drive == CompanionTransport::Drive::Busy)
                return true;
            if (drive == CompanionTransport::Drive::Failed)
            {
                CompanionDuty::CompleteDuty(low, "failed " + name + " (no transport)", CompanionDuty::DutyEnd::Failed,
                                            "fail:no-transport");
                return false;
            }
            float const dist = bot->GetDistance(point.x, point.y, point.z);
            if (CompanionLease::Enabled())
                CompanionLease::Progress(low, -dist);   // the lease's stall rule replaces the legacy guard below
            else
            {
                // Legacy stuck guard for far walks: no 10-yard gain toward the point in 60 s ends the duty.
                uint32 const nowMs = getMSTime();
                if (!_farStartMs || _farLow != low || _farX != point.x || _farY != point.y ||
                    dist + 10.0f < _farBestDist)
                {
                    _farLow = low;
                    _farX = point.x;
                    _farY = point.y;
                    _farBestDist = dist;
                    _farStartMs = nowMs;
                }
                else if (getMSTimeDiff(_farStartMs, nowMs) > 60000)
                {
                    _farStartMs = 0;
                    CompanionDuty::CompleteDuty(low, "failed " + name + " (no progress on far walk)",
                                                CompanionDuty::DutyEnd::Failed, "stall");
                    return false;
                }
            }
            if (dist > CompanionDuty::FAR_SEARCH_YARDS)
            {
                if (CompanionQuest::TryMount(botAI, dist))
                    return true;
                float wx = point.x, wy = point.y, wz = point.z;
                CompanionRoute::NextPoint(bot, point.mapId, point.x, point.y, point.z, wx, wy, wz);
                MoveTo(point.mapId, wx, wy, wz);
                return true;
            }
            WorldObject* found = CompanionDuty::FindSpawnNear(botAI, point);
            if (!found)
            {
                // Not there yet, or the spawn is gone. Keep walking until the point itself is reached.
                if (dist > CompanionDuty::FAR_ARRIVE_YARDS)
                {
                    MoveTo(point.mapId, point.x, point.y, point.z);
                    return true;
                }
                CompanionDuty::CompleteDuty(low, "failed " + name + " (target gone)", CompanionDuty::DutyEnd::Failed,
                                            "fail:target-gone");
                return false;
            }
            CompanionDuty::BindTarget(low, found->GetGUID());
            guid = found->GetGUID();
        }

        WorldObject* target = botAI->GetWorldObject(guid);
        if (!target || !target->IsInWorld() || target->GetMapId() != bot->GetMapId())
        {
            CompanionDuty::CompleteDuty(low, "failed " + name + " (target gone)", CompanionDuty::DutyEnd::Failed,
                                        "fail:target-gone");
            return false;
        }

        float const targetDist = bot->GetDistance(target);
        if (targetDist > INTERACTION_DISTANCE)
        {
            CompanionLease::Progress(low, -targetDist);
            if (CompanionTrip::ApproachEnabled())
                return Approach(bot, low, name, target, targetDist);
            return MoveTo(target, INTERACTION_DISTANCE - 2.0f);
        }

        _apGuid = ObjectGuid::Empty;   // next visit starts a fresh approach
        bool done = CompanionDuty::PerformDuty(botAI, name, target);
        CompanionDuty::CompleteDuty(low, (done ? "done " : "failed ") + name,
                                    done ? CompanionDuty::DutyEnd::Done : CompanionDuty::DutyEnd::Failed,
                                    done ? "done" : "fail:perform");
        return done;
    }
};

class CompanionWhyAction : public Action
{
public:
    CompanionWhyAction(PlayerbotAI* botAI) : Action(botAI, "companion why") {}

    bool Execute(Event event) override
    {
        Player* bot = botAI->GetBot();
        Player* from = event.getOwner() ? event.getOwner() : botAI->GetMaster();
        if (!bot || !from || !sCompanionBotMgr.IsOwner(from) || !sCompanionBotMgr.IsCompanion(bot))
            return false;

        // "why" alone: activity, scores, choices and the lease. "why not <activity>" or "why <activity>": the
        // activity's blocking condition, last attempt, failures and retry time.
        uint32 const low = bot->GetGUID().GetCounter();
        std::string const param = event.getParam();
        std::vector<std::string> lines = param.find_first_not_of(' ') != std::string::npos
                                             ? CompanionLease::WhyNot(low, param)
                                             : CompanionDuty::WhyLines(low);
        std::vector<std::string> const quest = CompanionQuest::WhyLines(low);   // B11: quest project lines too
        lines.insert(lines.end(), quest.begin(), quest.end());
        CompanionDuty::ReplyToOwner(botAI, lines);
        return true;
    }
};
}  // namespace

Trigger* CreateCompanionDutyActiveTrigger(PlayerbotAI* botAI) { return new CompanionDutyActiveTrigger(botAI); }
Action* CreateCompanionDoDutyAction(PlayerbotAI* botAI) { return new CompanionDoDutyAction(botAI); }
Action* CreateCompanionWhyAction(PlayerbotAI* botAI) { return new CompanionWhyAction(botAI); }

void CompanionDutyStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    triggers.push_back(new TriggerNode("companion duty active", { NextAction("companion do duty", ACTION_HIGH) }));
    // Phase 2: the craft and fish duties run in their own multi-step action, just above the duty walk.
    triggers.push_back(
        new TriggerNode("companion craft active", { NextAction("companion craft", ACTION_HIGH + 1.0f) }));
}
