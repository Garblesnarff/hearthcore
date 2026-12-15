/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionGatherStrategy.h"

#include <list>
#include <map>
#include <mutex>
#include <set>
#include <unordered_map>

#include "Action.h"
#include "AttackersValue.h"
#include "CellImpl.h"
#include "CompanionBotMgr.h"
#include "CompanionCoopGatherLogic.h"
#include "CompanionCraft.h"
#include "CompanionCraftStrategy.h"
#include "CompanionDuty.h"
#include "CompanionLease.h"
#include "Creature.h"
#include "Event.h"
#include "GameObject.h"
#include "GridNotifiers.h"
#include "GridNotifiersImpl.h"
#include "Group.h"
#include "Log.h"
#include "PlayerbotAIConfig.h"
#include "LootObjectStack.h"
#include "Map.h"
#include "MovementActions.h"
#include "NearestGameObjects.h"
#include "Playerbots.h"
#include "PlayerbotAI.h"
#include "Timer.h"
#include "Trigger.h"

namespace
{
constexpr uint32 SCAN_MS = 1500;              // a companion scans for nodes and corpses at most this often
constexpr uint32 GATHERING_MS = 8000;         // IsGathering stays true this long after the last work tick
constexpr uint32 GUARD_MS = 10000;            // a published guard is valid this long
constexpr uint32 TARGET_TIMEOUT_MS = 25000;   // a node not opened within this time is given up
constexpr float GUARD_EXTRA_YARDS = 5.0f;     // card: aggro range of the unit + 5 yards
constexpr float GUARD_SEARCH_YARDS = 50.0f;   // units searched around a node for the guard check
constexpr float DEFAULT_DUNGEON_RANGE = 40.0f;
constexpr uint32 NEED_MIN_FREE_SLOTS = 3;     // need-mode gathering waits while fewer bag slots are free
constexpr float DEFAULT_NEED_RANGE = 60.0f;   // Gather.NeedRange: mining nodes for a material-blocked craft need
constexpr float DEFAULT_SKIN_RANGE = 30.0f;

struct Guard
{
    ObjectGuid unit;
    ObjectGuid node;
    uint32 atMs = 0;
};

struct GatherState
{
    uint32 scanMs = 0;
    ObjectGuid target;            // node or corpse picked by the last scan
    uint32 lastWorkMs = 0;        // last tick the action worked on "working"
    ObjectGuid working;           // target the action works on
    uint32 workingSinceMs = 0;
    bool logged = false;          // the gather line for "working" was written
    std::map<ObjectGuid, uint32> blacklist;   // guid -> ms it was given up (skipped for Gather.GiveUpMinutes)
    std::set<ObjectGuid> skipLogged;          // blacklisted guids whose skip was already logged (once per node)
};

std::mutex gMutex;
std::unordered_map<uint32, GatherState> gStates;   // low guid -> state
std::unordered_map<uint32, Guard> gGuards;         // gatherer low guid -> guard it saw

// A creature corpse within range of the searcher.
class DeadCreatureInRange
{
public:
    DeadCreatureInRange(WorldObject const* obj, float range) : _obj(obj), _range(range) {}
    bool operator()(Unit* unit) const
    {
        return unit && unit->IsCreature() && !unit->IsAlive() && _obj->IsWithinDistInMap(unit, _range);
    }

private:
    WorldObject const* _obj;
    float _range;
};

bool GroupInCombat(Player* bot)
{
    Group* group = bot->GetGroup();
    if (!group)
        return bot->IsInCombat();
    for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
    {
        Player* member = itr->GetSource();
        if (member && member->IsInWorld() && member->GetMapId() == bot->GetMapId() && member->IsInCombat())
            return true;
    }
    return false;
}

// Dungeon gathering applies to a living companion in a dungeon, grouped with the owner, out of combat, while no group
// member fights, with Gather.Enabled.
// Open world (Craft.GatherForNeed): a companion whose craft need is blocked by reagents it can mine gathers the nodes
// within Gather.NeedRange, when no lease is held (no quest trip, no craft run). Not in a group fight.
bool NeedsGather(Player* bot)
{
    uint32 const low = bot->GetGUID().GetCounter();
    return !CompanionCraft::GatherNeeds(low).empty() && !CompanionLease::Current(low).active;
}

bool Eligible(Player* bot)
{
    if (!bot || !bot->IsInWorld() || !bot->IsAlive() || bot->IsInCombat() || !bot->GetMap())
        return false;
    CompanionBotMgr& mgr = sCompanionBotMgr;
    if (!mgr.IsCompanion(bot) || !CompanionCraft::AreaEnabled("Gather"))
        return false;
    if (bot->GetMap()->IsDungeon())
    {
        if (GroupInCombat(bot))
            return false;
        if (mgr.IsGroupedWithOwner(bot))
            return true;
        if (!mgr.IsInAuthorizedCoopGroup(bot))
            return false;
        Group* grp = bot->GetGroup();
        if (!grp)
            return false;
        std::vector<CompanionCoopGatherLogic::CoopDungeonGatherMember> members;
        for (Group::MemberSlot const& slot : grp->GetMemberSlots())
        {
            Player* m = ObjectAccessor::FindConnectedPlayer(slot.guid);
            CompanionCoopGatherLogic::CoopDungeonGatherMember gm;
            if (m && m->IsInWorld() && m->GetMapId() == bot->GetMapId() &&
                m->GetInstanceId() == bot->GetInstanceId())
            {
                gm.alive = m->IsAlive();
                gm.inSameInstance = true;
                gm.inCombat = m->IsInCombat();
                gm.distToGatherer = (m == bot) ? 0.0f : bot->GetDistance(m);
            }
            members.push_back(gm);
        }
        bool const allowed = CompanionCoopGatherLogic::AllowDungeonGather(false, true, false, members);
        if (!allowed)
        {
            static std::mutex blockLogMutex;
            static std::unordered_map<uint32, uint32> blockLogAt;
            uint32 const low = bot->GetGUID().GetCounter();
            uint32 const nowSec = static_cast<uint32>(GameTime::GetUptime().count());
            bool shouldLog = false;
            {
                std::lock_guard<std::mutex> lk(blockLogMutex);
                auto it = blockLogAt.find(low);
                if (it == blockLogAt.end() || nowSec - it->second >= 15)
                {
                    blockLogAt[low] = nowSec;
                    shouldLog = true;
                }
            }
            if (shouldLog)
                LOG_INFO("playerbots", "Companion {}: coop dungeon gather blocked (party spread > 15 yd or not ready)",
                         bot->GetName());
        }
        return allowed;
    }
    if (!bot->HasSkill(SKILL_MINING) && !bot->HasSkill(SKILL_HERBALISM) && !bot->HasSkill(SKILL_SKINNING))
        return false;
    return NeedsGather(bot) && !GroupInCombat(bot);
}

// Required skinning skill (Spell.cpp, SPELL_EFFECT_SKINNING): (level - 10) x 10 below skill 100, else level x 5.
uint32 SkinningReq(Player* bot, Creature* creature)
{
    uint32 const level = creature->GetLevel();
    uint32 const skill = bot->GetSkillValue(SKILL_SKINNING);
    int32 const req = skill < 100 ? (static_cast<int32>(level) - 10) * 10 : static_cast<int32>(level) * 5;
    return req > 1 ? static_cast<uint32>(req) : 1;
}

// The first unengaged hostile unit within its aggro range + 5 yd of the node. Null when the node is free.
Creature* NodeGuard(Player* bot, GameObject* node, float* guardDist, float* aggro)
{
    std::list<Unit*> units;
    Acore::AnyUnitInObjectRangeCheck check(node, GUARD_SEARCH_YARDS);
    Acore::UnitListSearcher<Acore::AnyUnitInObjectRangeCheck> searcher(node, units, check);
    Cell::VisitObjects(node, searcher, GUARD_SEARCH_YARDS);
    for (Unit* unit : units)
    {
        Creature* creature = unit ? unit->ToCreature() : nullptr;
        if (!creature || !creature->IsAlive() || creature->IsInCombat() || creature->IsCritter() ||
            !bot->IsHostileTo(creature) || !AttackersValue::IsPossibleTarget(creature, bot))
            continue;
        float const range = creature->GetAggroRange(bot) + GUARD_EXTRA_YARDS;
        float const dist = node->GetDistance(creature);
        if (dist > range)
            continue;
        if (guardDist)
            *guardDist = dist;
        if (aggro)
            *aggro = range - GUARD_EXTRA_YARDS;
        return creature;
    }
    return nullptr;
}

// A node or corpse given up on (timeout, gone, not possible) is skipped for Gather.GiveUpMinutes (default 30).
uint32 BlacklistMs()
{
    return std::max<uint32>(1, sPlayerbotAIConfig.companionGatherGiveUpMinutes) * MINUTE * IN_MILLISECONDS;
}

bool Blacklisted(GatherState const& st, ObjectGuid guid, uint32 now)
{
    auto it = st.blacklist.find(guid);
    return it != st.blacklist.end() && getMSTimeDiff(it->second, now) < BlacklistMs();
}

// Picks the nearest corpse to skin or free node to gather. Publishes the first guard seen.
ObjectGuid Scan(PlayerbotAI* botAI)
{
    Player* bot = botAI->GetBot();
    uint32 const low = bot->GetGUID().GetCounter();
    uint32 const now = getMSTime();
    GatherState st;
    {
        std::lock_guard<std::mutex> lock(gMutex);
        GatherState& live = gStates[low];
        for (auto it = live.blacklist.begin(); it != live.blacklist.end();)
        {
            if (getMSTimeDiff(it->second, now) >= BlacklistMs())
            {
                live.skipLogged.erase(it->first);
                it = live.blacklist.erase(it);
            }
            else
                ++it;
        }
        st = live;
    }

    // Skips of this scan that are logged for the first time (written under gMutex at the end).
    std::vector<ObjectGuid> fresh;
    auto skipped = [&st, &fresh, now](ObjectGuid guid)
    {
        if (!Blacklisted(st, guid, now))
            return false;
        if (st.skipLogged.insert(guid).second)
            fresh.push_back(guid);
        return true;
    };

    ObjectGuid best;
    float bestDist = 0.0f;
    // Open-world need: mining nodes only, within Gather.NeedRange, no corpses. A need that no node yields (a cooking
    // reagent, a drop: CompanionCraft::GatherNeeds source 0) walks to no node at all.
    std::vector<CompanionCraft::GatherNeed> const needs = CompanionCraft::GatherNeeds(low);
    bool const needAny = !needs.empty();
    bool need = false;
    for (CompanionCraft::GatherNeed const& n : needs)
        need = need || n.source != 0;
    if (need && bot->GetFreeInventorySpace() < NEED_MIN_FREE_SLOTS)
        return ObjectGuid();

    // Corpses first: they despawn. Always skin nearby corpses even when Leatherworking/Tailoring has gather needs.
    if (bot->HasSkill(SKILL_SKINNING))
    {
        float const skinRange = CompanionCraft::Option("AiPlayerbot.Companion.Gather.SkinRange", DEFAULT_SKIN_RANGE);
        std::list<Unit*> corpses;
        DeadCreatureInRange check(bot, skinRange);
        Acore::UnitListSearcher<DeadCreatureInRange> searcher(bot, corpses, check);
        Cell::VisitObjects(bot, searcher, skinRange);
        uint32 const skill = bot->GetSkillValue(SKILL_SKINNING);
        for (Unit* unit : corpses)
        {
            Creature* creature = unit->ToCreature();
            if (!creature || !creature->HasUnitFlag(UNIT_FLAG_SKINNABLE) || skipped(creature->GetGUID()))
                continue;
            CreatureTemplate const* info = creature->GetCreatureTemplate();
            if (!info || info->GetRequiredLootSkill() != SKILL_SKINNING || skill < SkinningReq(bot, creature))
                continue;
            float const dist = bot->GetDistance(creature);
            if (!best || dist < bestDist)
            {
                best = creature->GetGUID();
                bestDist = dist;
            }
        }
        if (best)
            return best;
    }

    if (needAny && !need)
        return best;
    bool const inDungeon = bot->GetMap() && bot->GetMap()->IsDungeon();
    bool const hasNodeSkill = bot->HasSkill(SKILL_MINING) || bot->HasSkill(SKILL_HERBALISM);
    // Only the group tank (or lowest-GUID companion when no tank is present) scans unlocked dungeon treasure chests,
    // throttled to once per 2s, avoiding redundant GO cell scans across every party member and preventing chest dogpiles.
    bool allowDungeonChests = false;
    if (inDungeon && !need)
    {
        bool designated = PlayerbotAI::IsTank(bot);
        if (!designated)
        {
            if (Group* grp = bot->GetGroup())
            {
                bool hasTank = false;
                uint32 lowestComp = std::numeric_limits<uint32>::max();
                for (GroupReference* itr = grp->GetFirstMember(); itr != nullptr; itr = itr->next())
                {
                    Player* m = itr->GetSource();
                    if (!m || !m->IsAlive() || !m->IsInWorld() || m->GetMapId() != bot->GetMapId() ||
                        !sCompanionBotMgr.IsCompanion(m))
                        continue;
                    if (PlayerbotAI::IsTank(m))
                        hasTank = true;
                    uint32 const ml = m->GetGUID().GetCounter();
                    if (ml < lowestComp)
                        lowestComp = ml;
                }
                designated = (!hasTank && lowestComp == low);
            }
        }
        if (designated)
        {
            static std::unordered_map<uint32, uint32> sLastChestScanMs;
            std::lock_guard<std::mutex> lock(gMutex);
            auto it = sLastChestScanMs.find(low);
            if (it == sLastChestScanMs.end() || getMSTimeDiff(it->second, now) >= 2000u)
            {
                sLastChestScanMs[low] = now;
                allowDungeonChests = true;
            }
        }
    }
    if (!hasNodeSkill && !allowDungeonChests)
        return best;

    float const range =
        need ? CompanionCraft::Option("AiPlayerbot.Companion.Gather.NeedRange", DEFAULT_NEED_RANGE)
             : CompanionCraft::Option("AiPlayerbot.Companion.Gather.DungeonRange", DEFAULT_DUNGEON_RANGE);
    std::list<GameObject*> gos;
    AnyGameObjectInObjectRangeCheck check(bot, range);
    Acore::GameObjectListSearcher<AnyGameObjectInObjectRangeCheck> searcher(bot, gos, check);
    Cell::VisitObjects(bot, searcher, range);
    Guard guard;
    for (GameObject* go : gos)
    {
        if (!go || go->GetGoType() != GAMEOBJECT_TYPE_CHEST ||
            go->GetGoState() != GO_STATE_READY || go->HasGameObjectFlag(GO_FLAG_NOT_SELECTABLE) ||
            skipped(go->GetGUID()))
            continue;
        GameObjectTemplate const* info = go->GetGOInfo();
        if (!info)
            continue;
        uint32 const lockId = info->GetLockId();
        bool const isDungeonTreasureChest = allowDungeonChests && (lockId == 0 || lockId == 57) &&
                                            info->chest.questId == 0 &&
                                            info->name.find("Chest") != std::string::npos;
        if (!isDungeonTreasureChest && (!hasNodeSkill || !lockId))
            continue;
        LootObject loot(bot, go->GetGUID());
        if (loot.IsEmpty())
            continue;
        if (isDungeonTreasureChest)
        {
            if (loot.skillId != SKILL_NONE || loot.reqSkillValue != 0 || !loot.IsLootPossible(bot))
                continue;
        }
        else
        {
            if (loot.skillId != SKILL_MINING && loot.skillId != SKILL_HERBALISM)
                continue;
            if (need && loot.skillId != SKILL_MINING)
                continue;
            if (!bot->HasSkill(loot.skillId) || bot->GetSkillValue(loot.skillId) < loot.reqSkillValue)
                continue;
        }
        float guardDist = 0.0f;
        float aggro = 0.0f;
        if (Creature* holder = NodeGuard(bot, go, &guardDist, &aggro))
        {
            if (!guard.unit)
            {
                guard.unit = holder->GetGUID();
                guard.node = go->GetGUID();
                guard.atMs = now;
                LOG_INFO("playerbots", "Companion {}: gather guarded node={} guard={} guardDist={:.1f} aggro={:.1f}",
                         bot->GetName(), go->GetEntry(), holder->GetEntry(), guardDist, aggro);
            }
            continue;
        }
        float const dist = bot->GetDistance(go);
        if (!best || dist < bestDist)
        {
            best = go->GetGUID();
            bestDist = dist;
        }
    }

    std::lock_guard<std::mutex> lock(gMutex);
    for (ObjectGuid guid : fresh)
    {
        gStates[low].skipLogged.insert(guid);
        LOG_INFO("playerbots", "Companion {}: gather skip kind={} entry={} giveUpMinutes={}", bot->GetName(),
                 guid.IsGameObject() ? "node" : "corpse", guid.GetEntry(),
                 sPlayerbotAIConfig.companionGatherGiveUpMinutes);
    }
    if (guard.unit)
        gGuards[low] = guard;
    else
        gGuards.erase(low);
    return best;
}

void GiveUp(Player* bot, ObjectGuid guid, char const* reason)
{
    uint32 const now = getMSTime();
    {
        std::lock_guard<std::mutex> lock(gMutex);
        GatherState& st = gStates[bot->GetGUID().GetCounter()];
        st.blacklist[guid] = now;
        st.target = ObjectGuid();
        st.working = ObjectGuid();
    }
    LOG_INFO("playerbots", "Companion {}: gather give-up kind={} entry={} reason={}", bot->GetName(),
             guid.IsGameObject() ? "node" : "corpse", guid.GetEntry(), reason);
}

class CompanionGatherTrigger : public Trigger
{
public:
    CompanionGatherTrigger(PlayerbotAI* botAI) : Trigger(botAI, "companion gather ready") {}

    bool IsActive() override
    {
        Player* bot = botAI->GetBot();
        if (!Eligible(bot))
        {
            if (bot)
            {
                std::lock_guard<std::mutex> lock(gMutex);
                auto it = gStates.find(bot->GetGUID().GetCounter());
                if (it != gStates.end() && !it->second.working.IsEmpty())
                {
                    it->second.working.Clear();
                    it->second.workingSinceMs = 0;
                    it->second.logged = false;
                }
            }
            return false;
        }
        uint32 const low = bot->GetGUID().GetCounter();
        uint32 const now = getMSTime();
        {
            std::lock_guard<std::mutex> lock(gMutex);
            GatherState& st = gStates[low];
            if (st.scanMs && getMSTimeDiff(st.scanMs, now) < SCAN_MS)
                return !st.target.IsEmpty();
            st.scanMs = now;
        }
        ObjectGuid const target = Scan(botAI);   // throttled grid scan, cached for SCAN_MS
        std::lock_guard<std::mutex> lock(gMutex);
        GatherState& st = gStates[low];
        st.target = target;
        return !st.target.IsEmpty();
    }
};

// Walks to the picked node or corpse and opens it with the stock "open loot" action (it casts the gathering or
// skinning spell on the "loot target" value). Never runs during a group fight (Eligible).
class CompanionGatherAction : public MovementAction
{
public:
    CompanionGatherAction(PlayerbotAI* botAI) : MovementAction(botAI, "companion gather") {}

    bool Execute(Event /*event*/) override
    {
        Player* bot = botAI->GetBot();
        if (!Eligible(bot))
            return false;
        uint32 const low = bot->GetGUID().GetCounter();
        uint32 const now = getMSTime();
        ObjectGuid guid;
        bool timedOut = false;
        bool firstTick = false;
        {
            std::lock_guard<std::mutex> lock(gMutex);
            GatherState& st = gStates[low];
            guid = st.target;
            if (guid.IsEmpty())
                return false;
            if (st.working != guid)
            {
                st.working = guid;
                st.workingSinceMs = now;
                st.logged = false;
                firstTick = true;
            }
            timedOut = getMSTimeDiff(st.workingSinceMs, now) > TARGET_TIMEOUT_MS;
            st.lastWorkMs = now;
        }
        if (timedOut)
        {
            GiveUp(bot, guid, "timeout");
            return false;
        }

        WorldObject* object = botAI->GetWorldObject(guid);
        if (!object || !object->IsInWorld() || object->GetMapId() != bot->GetMapId())
        {
            GiveUp(bot, guid, "gone");
            return false;
        }
        if (firstTick)
        {
            CompanionLease::ReportBlock(low, "gather", "gathering now (" +
                                                           std::string(guid.IsGameObject() ? "node " : "corpse ") +
                                                           std::to_string(guid.GetEntry()) + ")");
            // Craft.GatherForNeed: the blocked reagent this node is gathered for (the decision line).
            // The first need this node can serve (a node source), so a cooking want does not name a mining pick.
            for (CompanionCraft::GatherNeed const& need : CompanionCraft::GatherNeeds(low))
            {
                if (!need.source || !guid.IsGameObject())
                    continue;
                LOG_INFO("playerbots",
                         "Companion {}: craft gather-for-need skill={} item={} source={} node={} dist={:.1f} map={}",
                         bot->GetName(), need.skill, need.blocked, need.source, guid.GetEntry(),
                         bot->GetDistance(object), bot->GetMapId());
                break;
            }
        }

        float const dist = bot->GetDistance(object);
        if (dist > INTERACTION_DISTANCE - 2.0f)
            return MoveTo(object, INTERACTION_DISTANCE - 2.5f);

        LootObject loot(bot, guid);
        if (loot.IsEmpty() || !loot.IsLootPossible(bot))
        {
            GiveUp(bot, guid, "not-possible");
            return false;
        }

        context->GetValue<LootObject>("loot target")->Set(loot);
        AI_VALUE(LootObjectStack*, "available loot")->Add(guid);
        bool const opened = botAI->DoSpecificAction("open loot", Event(), true);
        if (opened)
        {
            bool log = false;
            {
                std::lock_guard<std::mutex> lock(gMutex);
                GatherState& st = gStates[low];
                log = !st.logged;
                st.logged = true;
            }
            if (log)
            {
                char const* role = PlayerbotAI::IsTank(bot) ? "tank" : loot.skillId == SKILL_SKINNING ? "skinner"
                                                                                                         : "gatherer";
                LOG_INFO("playerbots",
                         "Companion {}: gather kind={} entry={} name=\"{}\" skill={} value={} req={} dist={:.1f} "
                         "map={} role={}",
                         bot->GetName(), guid.IsGameObject() ? "node" : "corpse", guid.GetEntry(), object->GetName(),
                         loot.skillId, bot->GetSkillValue(loot.skillId), loot.reqSkillValue, dist, bot->GetMapId(),
                         role);
            }
        }
        return true;   // hold while the stock action stops, casts and loots (the timeout gives up)
    }
};

class CompanionWeaponsTrigger : public Trigger
{
public:
    CompanionWeaponsTrigger(PlayerbotAI* botAI) : Trigger(botAI, "companion weapons saved") {}

    bool IsActive() override
    {
        Player* bot = botAI->GetBot();
        if (!bot || !botAI->IsCompanion())
            return false;
        uint32 const low = bot->GetGUID().GetCounter();
        ObjectGuid mainHand;
        ObjectGuid offHand;
        if (!CompanionCraft::SavedWeapons(low, mainHand, offHand))
            return false;
        return bot->IsInCombat() || CompanionDuty::ActiveName(low) != "fish";
    }
};

class CompanionRestoreWeaponsAction : public Action
{
public:
    CompanionRestoreWeaponsAction(PlayerbotAI* botAI) : Action(botAI, "companion restore weapons") {}

    bool Execute(Event /*event*/) override { return CompanionRestoreWeapons(botAI); }
};
}  // namespace

namespace CompanionGather
{
void SyncStrategies(PlayerbotAI* botAI)
{
    Player* bot = botAI ? botAI->GetBot() : nullptr;
    if (!bot || !sCompanionBotMgr.IsCompanion(bot))
        return;
    bool const want = CompanionCraft::AreaEnabled("Gather") || CompanionCraft::AreaEnabled("Fish");
    for (BotState state : {BOT_STATE_NON_COMBAT, BOT_STATE_COMBAT})
    {
        bool const has = botAI->HasStrategy("companion prof", state);
        if (want && !has)
            botAI->ChangeStrategy("+companion prof", state);
        else if (!want && has)
            botAI->ChangeStrategy("-companion prof", state);
    }
}

bool IsGathering(uint32 lowGuid)
{
    std::lock_guard<std::mutex> lock(gMutex);
    auto it = gStates.find(lowGuid);
    return it != gStates.end() && !it->second.working.IsEmpty() &&
           getMSTimeDiff(it->second.lastWorkMs, getMSTime()) < GATHERING_MS;
}

Unit* PriorityPull(PlayerbotAI* tankAI)
{
    Player* tank = tankAI ? tankAI->GetBot() : nullptr;
    Group* group = tank ? tank->GetGroup() : nullptr;
    if (!group || !CompanionCraft::AreaEnabled("Gather"))
        return nullptr;
    uint32 const now = getMSTime();
    std::vector<ObjectGuid> guards;
    {
        std::lock_guard<std::mutex> lock(gMutex);
        for (GroupReference* itr = group->GetFirstMember(); itr != nullptr; itr = itr->next())
        {
            Player* member = itr->GetSource();
            if (!member)
                continue;
            auto it = gGuards.find(member->GetGUID().GetCounter());
            if (it != gGuards.end() && getMSTimeDiff(it->second.atMs, now) < GUARD_MS)
                guards.push_back(it->second.unit);
        }
    }
    for (ObjectGuid const& guid : guards)
    {
        Unit* unit = tankAI->GetUnit(guid);
        if (unit && unit->IsAlive() && unit->IsInWorld() && unit->GetMapId() == tank->GetMapId() &&
            !unit->IsInCombat())
            return unit;
    }
    return nullptr;
}

bool IsGuardedNode(ObjectGuid guid)
{
    uint32 const now = getMSTime();
    std::lock_guard<std::mutex> lock(gMutex);
    for (auto const& [low, guard] : gGuards)
        if (guard.node == guid && getMSTimeDiff(guard.atMs, now) < GUARD_MS)
            return true;
    return false;
}
}  // namespace CompanionGather

Trigger* CreateCompanionGatherTrigger(PlayerbotAI* botAI) { return new CompanionGatherTrigger(botAI); }
Action* CreateCompanionGatherAction(PlayerbotAI* botAI) { return new CompanionGatherAction(botAI); }
Trigger* CreateCompanionWeaponsTrigger(PlayerbotAI* botAI) { return new CompanionWeaponsTrigger(botAI); }
Action* CreateCompanionRestoreWeaponsAction(PlayerbotAI* botAI) { return new CompanionRestoreWeaponsAction(botAI); }

void CompanionProfStrategy::InitTriggers(std::vector<TriggerNode*>& triggers)
{
    // Above the companion tank's lead pull (ACTION_DISPEL + 5): the tank gathers a free node between fights, then
    // pulls again. The trigger is off during any group fight.
    triggers.push_back(
        new TriggerNode("companion gather ready", { NextAction("companion gather", ACTION_DISPEL + 8.0f) }));
    // A fishing pole in the hands when a fight starts or the fish duty ends: the real weapons go back first.
    triggers.push_back(new TriggerNode("companion weapons saved",
                                       { NextAction("companion restore weapons", ACTION_EMERGENCY + 5.0f) }));
}

namespace CompanionGather
{
void AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out)
{
    std::size_t states = 0, guards = 0, bl = 0, skipLog = 0;
    {
        std::lock_guard<std::mutex> lk(gMutex);
        states = gStates.size();
        guards = gGuards.size();
        for (auto const& kv : gStates)
        {
            bl += kv.second.blacklist.size();
            skipLog += kv.second.skipLogged.size();
        }
    }
    out.emplace_back("gather_states", states);
    out.emplace_back("gather_guards", guards);
    out.emplace_back("gather_bl", bl);
    out.emplace_back("gather_skiplog", skipLog);
}
}  // namespace CompanionGather
