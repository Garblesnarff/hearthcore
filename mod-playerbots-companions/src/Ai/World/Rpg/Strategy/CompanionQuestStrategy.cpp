/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionQuestStrategy.h"

#include <cmath>
#include <list>
#include <string>

#include "CellImpl.h"
#include "CompanionBotMgr.h"
#include "CompanionLease.h"
#include "CompanionQuest.h"
#include "CompanionRoute.h"
#include "CompanionTransport.h"
#include "CompanionTrip.h"
#include "Creature.h"
#include "Event.h"
#include "GameObject.h"
#include "GameTime.h"
#include "GridNotifiers.h"
#include "GridNotifiersImpl.h"
#include "Log.h"
#include "Map.h"
#include "NearestGameObjects.h"
#include "NewRpgBaseAction.h"
#include "ObjectMgr.h"
#include "Player.h"
#include "PlayerbotAI.h"
#include "Playerbots.h"
#include "Timer.h"
#include "Trigger.h"
#include "WorldSession.h"

namespace
{
constexpr float TURNIN_NEAR_YARDS = 60.0f;   // within this the ender is searched by its spawn id
constexpr float ARRIVE_YARDS = 40.0f;        // hub, work point and vendor arrival
constexpr uint32 ENDER_WAIT_SECONDS = 60;    // at the ender point without the ender: fail
constexpr uint32 HUB_MAX_SECONDS = 240;      // accepting at a hub ends after this
constexpr uint32 HUB_SETTLE_SECONDS = 15;    // an empty giver search right after arrival is retried this long
constexpr float HUB_SEARCH_YARDS = 160.0f;   // giver search radius at a hub (hub radius 150 + margin)

uint32 NowSec()
{
    return static_cast<uint32>(GameTime::GetGameTime().count());
}

uint32 QuestCount(Player* bot)
{
    uint32 count = 0;
    for (uint8 slot = 0; slot < MAX_QUEST_LOG_SIZE; ++slot)
        if (bot->GetQuestSlotQuestId(slot))
            ++count;
    return count;
}

class CompanionQuestTripTrigger : public Trigger
{
public:
    CompanionQuestTripTrigger(PlayerbotAI* botAI) : Trigger(botAI, "companion quest trip") {}

    bool IsActive() override
    {
        Player* bot = botAI->GetBot();
        if (!bot || !bot->IsAlive())
            return false;
        // Ride-through (TripAvoid, CompanionTrip.h): attacked while mounted, the trip keeps moving in combat.
        // AvoidActive also ends a ride-through once out of combat, so it is called every tick.
        bool const avoiding = CompanionTrip::AvoidActive(botAI);
        if (bot->IsInCombat() && !avoiding)
            return false;
        // Low health out of combat: let food and drink run first (the trip resumes after).
        if (!avoiding && !bot->IsInFlight() && bot->GetHealthPct() < 50.0f)
            return false;
        CompanionQuest::Trip trip;
        return CompanionQuest::ActiveTrip(bot->GetGUID().GetCounter(), trip);
    }
};

// Executes a quest trip: walk (mounted when the leg is long), or walk to a flight master, fly the known route and walk
// the rest; then the stock quest-giver interaction turns in / accepts (InteractWithNpcOrGameObjectForQuest,
// SearchQuestGiverAndAcceptOrReward), or new-rpg DO_QUEST takes over a work point, or the mount is bought. Every step
// reports progress to the lease (its stall rule ends a stuck trip). Returns true while the trip runs, so the
// lower new-rpg, grind and quest actions do not fight its movement.
class CompanionQuestTravelAction : public NewRpgBaseAction
{
public:
    CompanionQuestTravelAction(PlayerbotAI* botAI) : NewRpgBaseAction(botAI, "companion quest travel") {}

    bool Execute(Event /*event*/) override
    {
        uint32 const low = bot->GetGUID().GetCounter();
        CompanionQuest::Trip trip;
        if (!CompanionQuest::ActiveTrip(low, trip))
            return false;
        bool const held = trip.leaseGeneration != 0
                              ? CompanionLease::HoldsGeneration(low, trip.owner, trip.leaseGeneration)
                              : CompanionLease::Holds(low, trip.owner);
        if (!held)
        {
            CompanionQuest::HandleLeaseLost(botAI, trip.leaseGeneration);
            return false;
        }

        float targetDist = bot->GetDistance(trip.x, trip.y, trip.z);
        if (bot->IsInFlight())
        {
            if (trip.phase != CompanionQuest::Phase::Flying)
                CompanionQuest::SetPhase(low, CompanionQuest::Phase::Flying);
            CompanionLease::Progress(low, -(500000.0f + targetDist));
            return true;
        }
        if (trip.phase == CompanionQuest::Phase::Flying)
        {
            // Landed: re-check arrival zone & remaining walk path (Issue #81) before walking the rest.
            CompanionQuest::SetPhase(low, CompanionQuest::Phase::ToTarget);
            trip.phase = CompanionQuest::Phase::ToTarget;
            if (trip.kind != CompanionQuest::TripKind::Travel &&
                (sCompanionBotMgr.IsZoneTooDangerous(bot, bot->GetZoneId(), true) ||
                 sCompanionBotMgr.IsPathTooDangerous(bot, trip.mapId, trip.x, trip.y, trip.z, true)))
            {
                CompanionQuest::EndTrip(botAI, "fail:danger-after-flight", false);
                return false;
            }
        }
        if (bot->IsNonMeleeSpellCast(false))
            return true;   // mounting (or the hearthstone)

        if (!trip.flight)
        {
            // Another map or landmass: walk to the dock, wait for the boat, cross (CompanionTransport).
            CompanionTransport::Drive const drive = CompanionTransport::Step(
                botAI, trip.owner, trip.mapId, trip.x, trip.y, trip.z, trip.zone,
                [this](uint32 mapId, float x, float y, float z, float dist) { return MoveLeg(mapId, x, y, z, dist); });
            if (drive == CompanionTransport::Drive::Busy)
                return true;
            if (drive == CompanionTransport::Drive::Failed)
            {
                CompanionQuest::EndTrip(botAI, "fail:no-transport", false);
                return false;
            }
        }
        if (trip.zUnknown && bot->GetMapId() == trip.mapId && bot->GetMap())
        {
            // Cross-map work (C route): on the target map now, its terrain gives the objective point's height & zone.
            float h = bot->GetMap()->GetHeight(trip.x, trip.y, MAX_HEIGHT);
            trip.z = h > INVALID_HEIGHT ? h : bot->GetPositionZ();
            trip.zone = bot->GetMap()->GetZoneId(bot->GetPhaseMask(), trip.x, trip.y, trip.z);
            trip.zUnknown = false;
            CompanionQuest::SetTripPoint(low, trip.z, trip.zone);
            targetDist = bot->GetDistance(trip.x, trip.y, trip.z);
            // Issue #81: Re-check real resolved zone & final walk path on arrival at target map!
            if (trip.kind != CompanionQuest::TripKind::Travel &&
                (sCompanionBotMgr.IsZoneTooDangerous(bot, trip.zone, true) ||
                 sCompanionBotMgr.IsPathTooDangerous(bot, trip.mapId, trip.x, trip.y, trip.z, true)))
            {
                CompanionQuest::EndTrip(botAI, "fail:danger-zone", false);
                return false;
            }
        }

        if (trip.phase == CompanionQuest::Phase::ToFlightMaster)
            return ToFlightMaster(trip, low);

        // Issue #81: Re-check zone danger once on arrival before interacting with NPCs/hubs (never aborts GM travel
        // or a Work trip already engaging mobs inside an objective area).
        if (trip.kind != CompanionQuest::TripKind::Travel && trip.kind != CompanionQuest::TripKind::Work &&
            !trip.arriveSec && bot->GetMapId() == trip.mapId && targetDist <= ARRIVE_YARDS &&
            sCompanionBotMgr.IsZoneTooDangerous(bot, bot->GetZoneId(), true))
        {
            CompanionQuest::EndTrip(botAI, "fail:danger-arrival", false);
            return false;
        }

        CompanionLease::Progress(low, -targetDist);
        switch (trip.kind)
        {
            case CompanionQuest::TripKind::TurnIn:
                return TurnIn(trip, low, targetDist);
            case CompanionQuest::TripKind::Work:
                return Work(trip, targetDist);
            case CompanionQuest::TripKind::Hub:
                return AtHub(trip, low, targetDist);
            case CompanionQuest::TripKind::Mount:
                return BuyMount(trip, low, targetDist);
            case CompanionQuest::TripKind::Travel:
                if (targetDist > ARRIVE_YARDS)
                    return MoveLeg(trip.mapId, trip.x, trip.y, trip.z, targetDist);
                CompanionQuest::EndTrip(botAI, "arrived", true);
                return true;
            default:
                CompanionQuest::EndTrip(botAI, "fail:no-kind", false);
                return false;
        }
    }

private:
    // Final approach (B7, same as the duty approach in CompanionDutyStrategy): walk to a stand point on the target's
    // own floor (CompanionTrip::ApproachPoint) instead of MoveTo(target), which aims at a point on the straight line
    // from the bot and ends outside the wall or on the floor below an upstairs NPC (Brannoc at Master Mathias Shaw,
    // SI:7, run 3). Within APPROACH_CHECK_YARDS the navmesh path is checked every APPROACH_CHECK_MS;
    // APPROACH_MAX_BAD failed checks in a row end the trip with fail:unreachable. This action object belongs to one
    // bot and runs on its map thread.
    static constexpr float APPROACH_CHECK_YARDS = 60.0f;
    static constexpr uint32 APPROACH_CHECK_MS = 10000;
    static constexpr uint32 APPROACH_MAX_BAD = 2;
    ObjectGuid _apGuid;
    float _apX = 0.0f;
    float _apY = 0.0f;
    float _apZ = 0.0f;
    uint32 _apCheckMs = 0;
    uint32 _apBad = 0;
    int _apLogged = -1;   // last logged result: -1 none, 0 unreachable, 1 ok

    // Moves toward target for kind ("turnin", "hub", "vendor", "flightmaster"). Returns the action result; on an
    // unreachable target the trip ends (fail:unreachable) and false is returned.
    bool Approach(char const* kind, WorldObject* target, float fallbackDistance)
    {
        if (!CompanionTrip::ApproachEnabled())
            return MoveTo(target, fallbackDistance);
        if (_apGuid != target->GetGUID())
        {
            _apGuid = target->GetGUID();
            CompanionTrip::ApproachPoint(bot, target, _apX, _apY, _apZ);
            _apCheckMs = 0;
            _apBad = 0;
            _apLogged = -1;
        }
        float const targetDist = bot->GetDistance(target);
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
                uint32 const spawn = target->ToCreature()     ? target->ToCreature()->GetSpawnId()
                                     : target->ToGameObject() ? target->ToGameObject()->GetSpawnId()
                                                              : 0;
                LOG_INFO("playerbots",
                         "Companion {}: trip approach kind={} target={} spawn={} bot={:.1f},{:.1f},{:.1f} "
                         "point={:.1f},{:.1f},{:.1f} tz={:.1f} dist={:.1f} path=0x{:x} gap={:.1f} result={}",
                         bot->GetName(), kind, target->GetEntry(), spawn, bot->GetPositionX(), bot->GetPositionY(),
                         bot->GetPositionZ(), _apX, _apY, _apZ, target->GetPositionZ(), targetDist, type, gap,
                         ok ? "ok" : (giveUp ? "unreachable" : "retry"));
            }
            if (giveUp)
            {
                _apGuid = ObjectGuid::Empty;
                CompanionQuest::EndTrip(botAI, "fail:unreachable", false);
                return false;
            }
        }
        // exact_waypoint: walk to this very point (SearchForBestPath may pick another floor's z).
        MoveTo(target->GetMapId(), _apX, _apY, _apZ, false, false, false, true);
        return true;   // walking (or waiting for the last move): keep lower-priority moves out
    }

    bool MoveLeg(uint32 mapId, float x, float y, float z, float dist)
    {
        if (CompanionQuest::TryMount(botAI, dist))
            return true;
        // Aggro-aware route (CompanionRoute): a detour waypoint around hostile creatures, else the leg target.
        float wx = x, wy = y, wz = z;
        CompanionRoute::NextPoint(bot, mapId, x, y, z, wx, wy, wz);
        if (MoveFarTo(WorldPosition(mapId, wx, wy, wz)))
            return true;
        MoveRandomNear(10.0f);
        return true;
    }

    void Dismount()
    {
        if (bot->IsMounted())
        {
            CompanionTrip::SelfDismount scope(bot, "quest-strategy");
            bot->RemoveAurasByType(SPELL_AURA_MOUNTED);
        }
    }

    WorldObject* FindSpawn(uint32 spawnId, bool isGo, float range)
    {
        if (isGo)
        {
            std::list<GameObject*> targets;
            AnyGameObjectInObjectRangeCheck check(bot, range);
            Acore::GameObjectListSearcher<AnyGameObjectInObjectRangeCheck> searcher(bot, targets, check);
            Cell::VisitObjects(bot, searcher, range);
            for (GameObject* go : targets)
                if (go->GetSpawnId() == spawnId)
                    return go;
            return nullptr;
        }
        std::list<Unit*> units;
        Acore::AnyUnitInObjectRangeCheck check(bot, range);
        Acore::UnitListSearcher<Acore::AnyUnitInObjectRangeCheck> searcher(bot, units, check);
        Cell::VisitObjects(bot, searcher, range);
        for (Unit* unit : units)
        {
            Creature* creature = unit->ToCreature();
            if (creature && creature->GetSpawnId() == spawnId && creature->IsAlive())
                return creature;
        }
        return nullptr;
    }

    Creature* FindFlightMaster(float range)
    {
        std::list<Unit*> units;
        Acore::AnyUnitInObjectRangeCheck check(bot, range);
        Acore::UnitListSearcher<Acore::AnyUnitInObjectRangeCheck> searcher(bot, units, check);
        Cell::VisitObjects(bot, searcher, range);
        Creature* best = nullptr;
        for (Unit* unit : units)
        {
            Creature* creature = unit->ToCreature();
            if (!creature || !creature->IsAlive() || creature->IsHostileTo(bot) ||
                !creature->HasNpcFlag(UNIT_NPC_FLAG_FLIGHTMASTER))
                continue;
            if (!best || bot->GetDistance(creature) < bot->GetDistance(best))
                best = creature;
        }
        return best;
    }

    bool ToFlightMaster(CompanionQuest::Trip const& trip, uint32 low)
    {
        float const dist = bot->GetDistance(trip.fmX, trip.fmY, trip.fmZ);
        float const rest = std::sqrt((trip.fmX - trip.x) * (trip.fmX - trip.x) + (trip.fmY - trip.y) * (trip.fmY - trip.y));
        CompanionLease::Progress(low, -(1000000.0f + dist + rest));
        if (dist > 30.0f)
            return MoveLeg(trip.mapId, trip.fmX, trip.fmY, trip.fmZ, dist);

        Creature* master = FindFlightMaster(40.0f);
        if (!master)
        {
            if (dist > 8.0f)
                return MoveLeg(trip.mapId, trip.fmX, trip.fmY, trip.fmZ, dist);
            CompanionQuest::EndTrip(botAI, "fail:no-flight-master", false);
            return false;
        }
        if (bot->GetDistance(master) > INTERACTION_DISTANCE)
            return Approach("flightmaster", master, INTERACTION_DISTANCE - 2.0f);

        _apGuid = ObjectGuid::Empty;
        botAI->RemoveShapeshift();
        Dismount();
        // Talking to the flight master learns its node (as for a player); the rest of the route uses known nodes only.
        bot->GetSession()->SendLearnNewTaxiNode(master);
        bool const ok = bot->ActivateTaxiPathTo(trip.nodes, master, 0);
        LOG_INFO("playerbots", "Companion {}: trip flight from={} to={} nodes={} result={}", bot->GetName(),
                 trip.nodes.empty() ? 0 : trip.nodes.front(), trip.nodes.empty() ? 0 : trip.nodes.back(),
                 trip.nodes.size(), ok ? "ok" : "fail");
        if (!ok)
        {
            CompanionQuest::EndTrip(botAI, "fail:taxi", false);
            return false;
        }
        CompanionQuest::SetPhase(low, CompanionQuest::Phase::Flying);
        return true;
    }

    bool TurnIn(CompanionQuest::Trip const& trip, uint32 low, float dist)
    {
        if (bot->GetQuestStatus(trip.questId) != QUEST_STATUS_COMPLETE)
        {
            CompanionQuest::EndTrip(botAI, bot->GetQuestRewardStatus(trip.questId) ? "turned-in" : "quest-gone", true);
            return true;
        }
        if (dist > TURNIN_NEAR_YARDS)
            return MoveLeg(trip.mapId, trip.x, trip.y, trip.z, dist);

        uint32 const now = NowSec();
        WorldObject* ender = FindSpawn(trip.spawnId, trip.spawnIsGo, TURNIN_NEAR_YARDS + 20.0f);
        if (!ender)
        {
            if (dist > 5.0f)
                return MoveLeg(trip.mapId, trip.x, trip.y, trip.z, dist);
            CompanionQuest::NoteArrival(low, now);
            if (trip.arriveSec && now - trip.arriveSec > ENDER_WAIT_SECONDS)
            {
                CompanionQuest::EndTrip(botAI, "fail:ender-missing", false);
                return false;
            }
            return true;   // the ender may be on its patrol or respawning
        }
        if (!IsWithinInteractionDist(ender))
            return Approach("turnin", ender, INTERACTION_DISTANCE - 2.0f);

        _apGuid = ObjectGuid::Empty;
        Dismount();
        InteractWithNpcOrGameObjectForQuest(ender->GetGUID());   // turns in, then accepts what the ender offers
        if (bot->GetQuestStatus(trip.questId) != QUEST_STATUS_COMPLETE)
        {
            CompanionQuest::EndTrip(botAI, "turned-in", true);
            return true;
        }
        CompanionQuest::NoteArrival(low, now);
        if (trip.arriveSec && now - trip.arriveSec > 30)
        {
            CompanionQuest::EndTrip(botAI, "fail:cannot-reward", false);
            return false;
        }
        ForceToWait(2000);
        return true;
    }

    bool Work(CompanionQuest::Trip const& trip, float dist)
    {
        if (bot->GetQuestStatus(trip.questId) != QUEST_STATUS_INCOMPLETE)
        {
            CompanionQuest::EndTrip(botAI, "quest-done", true);
            return true;
        }
        if (dist > ARRIVE_YARDS)
            return MoveLeg(trip.mapId, trip.x, trip.y, trip.z, dist);
        // Arrived in the quest's area: new-rpg DO_QUEST works the objectives (its POI search is per zone).
        CompanionQuest::EndTrip(botAI, "arrived", true);
        if (Quest const* quest = sObjectMgr->GetQuestTemplate(trip.questId))
        {
            botAI->rpgInfo.ChangeToDoQuest(trip.questId, quest);
            CompanionQuest::NoteWorkHere(bot->GetGUID().GetCounter(), trip.questId);
        }
        return true;
    }

    bool AtHub(CompanionQuest::Trip const& trip, uint32 low, float dist)
    {
        if (dist > ARRIVE_YARDS && !trip.arriveSec)
            return MoveLeg(trip.mapId, trip.x, trip.y, trip.z, dist);
        uint32 const now = NowSec();
        CompanionQuest::NoteArrival(low, now);
        uint32 const arrived = trip.arriveSec ? trip.arriveSec : now;
        Dismount();
        uint32 const before = QuestCount(bot);
        // The stock search (SearchQuestGiverAndAcceptOrReward) only looks 80 yd around the bot, but a hub spans
        // Quest.HubRadius (150 yd) around its centre; search the whole hub. The nearby-NPC list is a cached value,
        // so an empty result right after arrival is not final: wait HUB_SETTLE_SECONDS before giving up.
        OrganizeQuestLog();
        if (ObjectGuid giver = ChooseNpcOrGameObjectToInteract(true, HUB_SEARCH_YARDS))
        {
            if (now - arrived < HUB_MAX_SECONDS)
            {
                WorldObject* object = ObjectAccessor::GetWorldObject(*bot, giver);
                if (object && bot->CanInteractWithQuestGiver(object))
                {
                    InteractWithNpcOrGameObjectForQuest(giver);
                    if (QuestCount(bot) > before)
                        CompanionQuest::NoteAccepted(low);
                    ForceToWait(3000);
                    return true;
                }
                if (object && CompanionTrip::ApproachEnabled())
                    return Approach("hub", object, INTERACTION_DISTANCE - 2.0f);
                return MoveWorldObjectTo(giver);
            }
        }
        else if (now - arrived < HUB_SETTLE_SECONDS)
        {
            ForceToWait(2000);
            return true;
        }
        // Nothing more to take within reach (or the time is up).
        std::string const result = "accepted:" + std::to_string(trip.accepted);
        CompanionQuest::EndTrip(botAI, result.c_str(), trip.accepted > 0);
        return true;
    }

    bool BuyMount(CompanionQuest::Trip const& trip, uint32 low, float dist)
    {
        if (CompanionQuest::HasGroundMount(bot))
        {
            CompanionQuest::EndTrip(botAI, "have-mount", true);
            return true;
        }
        if (dist > ARRIVE_YARDS)
            return MoveLeg(trip.mapId, trip.x, trip.y, trip.z, dist);
        uint32 const now = NowSec();
        WorldObject* found = FindSpawn(trip.spawnId, false, 60.0f);
        Creature* vendor = found ? found->ToCreature() : nullptr;
        if (!vendor)
        {
            CompanionQuest::NoteArrival(low, now);
            if (trip.arriveSec && now - trip.arriveSec > ENDER_WAIT_SECONDS)
            {
                CompanionQuest::EndTrip(botAI, "fail:vendor-missing", false);
                return false;
            }
            if (dist > 5.0f)
                return MoveLeg(trip.mapId, trip.x, trip.y, trip.z, dist);
            return true;
        }
        if (bot->GetDistance(vendor) > INTERACTION_DISTANCE)
            return Approach("vendor", vendor, INTERACTION_DISTANCE - 2.0f);
        _apGuid = ObjectGuid::Empty;
        Dismount();
        bool const ok = CompanionQuest::BuyMount(botAI, vendor, trip.itemId);
        CompanionQuest::EndTrip(botAI, ok ? "bought" : "fail:buy", ok);
        return ok;
    }
};
}  // namespace

Trigger* CreateCompanionQuestTripTrigger(PlayerbotAI* botAI) { return new CompanionQuestTripTrigger(botAI); }
Action* CreateCompanionQuestTravelAction(PlayerbotAI* botAI) { return new CompanionQuestTravelAction(botAI); }

void CompanionQuestStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    triggers.push_back(
        new TriggerNode("companion quest trip", { NextAction("companion quest travel", ACTION_HIGH - 1.0f) }));
}
