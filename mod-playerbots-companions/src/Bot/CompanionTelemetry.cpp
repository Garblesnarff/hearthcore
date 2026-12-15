#include "CompanionTelemetry.h"

#include "Chat.h"
#include "CompanionBotMgr.h"
#include "CompanionTelemetryLogic.h"
#include "Config.h"
#include "Creature.h"
#include "GameTime.h"
#include "CryptoHash.h"
#include "GameObject.h"
#include "GitRevision.h"
#include "DatabaseEnv.h"
#include "Group.h"
#include "Item.h"
#include "Log.h"
#include "Map.h"
#include "ObjectAccessor.h"
#include "Player.h"
#include "PlayerbotAI.h"
#include "Spell.h"
#include "SpellInfo.h"
#include "Unit.h"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <mutex>
#include <sstream>
#include <unordered_map>
#include <unordered_set>

namespace CT = CompanionTelemetryLogic;

namespace CompanionTelemetry
{
namespace
{
std::atomic<bool> gActive{false};
std::mutex gMutex;  // guards gBuffer, gCounters, gScenario, gAttempt, gLastFlushMs, gTankTarget, gReady
CT::Buffer gBuffer;
CT::CounterSet gCounters;
CT::EdgeTracker gReady;
CT::CombatAccumulator gAccum;  // lock-free; map threads add, the world thread drains in Poll()
std::string gScenario;
uint32 gAttempt = 0;
uint64 gLastFlushMs = 0;
std::unordered_map<uint32, uint64> gTankTarget;
std::unordered_map<uint64, uint64> gBossEngagedMs;  // boss guid -> last emitted engagement (guarded by gMutex)
std::unordered_set<uint64> gDoorNearSeen;              // (bot, door) pairs already reported this attempt (gMutex)
std::unordered_map<uint32, std::string> gLegPathLast;  // bot -> last reported waypoint "x,y,z" (gMutex)

// World thread only (Update / HandleCommand).
std::unordered_map<uint32, CT::Snapshot> gSnap;
std::unordered_map<uint32, std::pair<float, float>> gPos;
bool gConfigLoaded = false;
CT::Config gCfg;
uint32 gPollAccumMs = 0;
uint32 gHumansMax = 0;  // most real (non-bot) players seen online in one poll this attempt (world thread only)

uint64 NowMs()
{
    return static_cast<uint64>(
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::system_clock::now().time_since_epoch())
            .count());
}

void LoadConfig()
{
    gCfg.enabled = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.Telemetry.Enable", false, false);
    gCfg.ringCapacity = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Telemetry.RingCapacity", 2048, false);
    gCfg.maxRowsPerRun = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Telemetry.MaxRows", 50000, false);
    gCfg.maxRowsPerFlush = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Telemetry.FlushBatch", 200, false);
    gCfg.flushIntervalSec = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Telemetry.FlushSeconds", 10, false);
    gCfg.pollIntervalSec = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Telemetry.PollSeconds", 2, false);
    gCfg.dedupWindowMs = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Telemetry.DedupMs", 1500, false);
    gCfg.perGuidTypePerMin = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Telemetry.PerTypePerMinute", 30, false);
    // Hard ceilings so a bad config cannot turn telemetry into a load generator.
    gCfg.ringCapacity = std::min<size_t>(std::max<size_t>(gCfg.ringCapacity, 64), 16384);
    gCfg.maxRowsPerRun = std::min<size_t>(gCfg.maxRowsPerRun, 200000);
    gCfg.maxRowsPerFlush = std::min<size_t>(std::max<size_t>(gCfg.maxRowsPerFlush, 10), 500);
    gCfg.flushIntervalSec = std::max<uint32>(gCfg.flushIntervalSec, 2);
    gCfg.pollIntervalSec = std::max<uint32>(gCfg.pollIntervalSec, 1);
    gConfigLoaded = true;
}

void Push(CT::EventType type, uint32 guid, uint32 groupId, uint32 instanceId, uint32 mapId, int64 a, int64 b,
          std::string const& detail, float const* pos = nullptr)
{
    if (!gActive.load(std::memory_order_relaxed))
        return;
    CT::Event e;
    e.type = type;
    e.guid = guid;
    e.groupId = groupId;
    e.instanceId = instanceId;
    e.mapId = mapId;
    e.a = a;
    e.b = b;
    e.detail = detail;
    if (pos)
    {
        e.hasPos = true;
        e.x = pos[0];
        e.y = pos[1];
        e.z = pos[2];
    }
    std::lock_guard<std::mutex> lock(gMutex);
    gBuffer.Push(std::move(e), NowMs());
}

void PushFor(CT::EventType type, Player* p, int64 a, int64 b, std::string const& detail, float const* pos = nullptr)
{
    if (!p)
        return;
    Group* g = p->GetGroup();
    Push(type, p->GetGUID().GetCounter(), g ? g->GetGUID().GetCounter() : 0, p->GetInstanceId(), p->GetMapId(), a, b,
         detail, pos);
}

// Bot position as the x,y,z columns.
void PushForAtBot(CT::EventType type, Player* p, int64 a, int64 b, std::string const& detail)
{
    if (!p)
        return;
    float const pos[3] = {p->GetPositionX(), p->GetPositionY(), p->GetPositionZ()};
    PushFor(type, p, a, b, detail, pos);
}

// RESEARCH_PLAN.md section 16 item 8: first 16 lowercase hex chars of SHA-256 over the sorted member guid list.
std::string PartySignature(Group* g)
{
    if (!g)
        return std::string();
    std::vector<uint32_t> guids;
    for (GroupReference* itr = g->GetFirstMember(); itr != nullptr; itr = itr->next())
        if (Player const* m = itr->GetSource())
            guids.push_back(m->GetGUID().GetCounter());
    if (guids.empty())
        return std::string();
    std::string const input = CT::PartyKeyInput(std::move(guids));
    Acore::Crypto::SHA256::Digest const d =
        Acore::Crypto::SHA256::GetDigestOf(reinterpret_cast<uint8 const*>(input.data()), input.size());
    static char const* const hex = "0123456789abcdef";
    std::string out;
    for (size_t i = 0; i < 8; ++i)
    {
        out.push_back(hex[d[i] >> 4]);
        out.push_back(hex[d[i] & 0xf]);
    }
    return out;
}

// Build identity for run_start and run_end: the module revision set at deploy time, the core revision baked into the
// binary, the realm, and the process start (epoch s). A restart inside an attempt shows as a different boot= value.
std::string RevisionTag()
{
    std::string mod = sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Telemetry.BuildRevision", "", false);
    if (mod.empty())
        mod = "unset";
    std::string core = GitRevision::GetHash();
    if (core.size() > 12)
        core.resize(12);
    return "schema1|rev=" + mod.substr(0, 24) + "|core=" + core +
           "|realm=" + std::to_string(sConfigMgr->GetOption<uint32>("RealmID", 1)) +
           "|boot=" + std::to_string(static_cast<uint64>(GameTime::GetStartTime().count()));
}

// Caller holds gMutex.
void FlushLocked(bool all)
{
    do
    {
        std::vector<CT::Event> rows = gBuffer.Drain();
        if (rows.empty())
            break;
        std::string const sql = CT::BuildEventInsert(rows, gScenario, gAttempt);
        if (!sql.empty())
            CharacterDatabase.Execute(sql);  // async queue; one multi-row INSERT
        gBuffer.NoteFlushed(rows.size());
    } while (all);
    std::string const csql = CT::BuildCounterUpsert(gCounters.DrainDeltas(), gScenario, gAttempt);
    if (!csql.empty())
        CharacterDatabase.Execute(csql);
    gLastFlushMs = NowMs();
}

uint64 EquipHash(Player* p)
{
    uint64 h = 1469598103934665603ull;  // FNV-1a over equipped item entries
    for (uint8 slot = EQUIPMENT_SLOT_START; slot < EQUIPMENT_SLOT_END; ++slot)
    {
        Item* it = p->GetItemByPos(INVENTORY_SLOT_BAG_0, slot);
        uint32 const entry = it ? it->GetEntry() : 0;
        h ^= entry + slot * 131u;
        h *= 1099511628211ull;
    }
    return h;
}

// Companion low guid for a unit that is a companion player, or the owner of a companion's pet/guardian/totem.
uint32 CompanionLowGuid(Unit* u, bool* viaOwner)
{
    if (viaOwner)
        *viaOwner = false;
    if (!u)
        return 0;
    Player* p = u->ToPlayer();
    if (!p)
    {
        Unit* owner = u->GetOwner();
        p = owner ? owner->ToPlayer() : nullptr;
        if (viaOwner)
            *viaOwner = p != nullptr;
    }
    if (!p || !sCompanionBotMgr.IsCompanion(p))
        return 0;
    return p->GetGUID().GetCounter();
}

void DrainAccumulator()
{
    std::vector<CT::CombatAccumulator::Row> const rows = gAccum.Drain();
    if (rows.empty())
        return;
    std::lock_guard<std::mutex> lock(gMutex);
    for (auto const& r : rows)
        gCounters.Add(r.guid, CT::CombatAccumulator::FieldKey(r.field), static_cast<int64>(r.value));
}

void Poll()
{
    DrainAccumulator();
    std::unordered_set<uint32> seen;
    HashMapHolder<Player>::MapType const& players = ObjectAccessor::GetPlayers();  // same pattern as live_positions
    bool const baseline = gSnap.empty();  // first poll of a run: logins here were already online
    uint32 humans = 0;
    for (auto const& kv : players)
    {
        Player* p = kv.second;
        if (p && p->IsInWorld() && IsRealPlayer(p))
            ++humans;  // no PlayerbotAI: a person at a client ("unattended" is then a recorded fact)
        if (!p || !p->IsInWorld() || !sCompanionBotMgr.IsCompanion(p))
            continue;
        uint32 const guid = p->GetGUID().GetCounter();
        seen.insert(guid);
        Group* g = p->GetGroup();
        CT::Snapshot cur;
        cur.online = true;
        cur.alive = p->IsAlive();
        cur.inCombat = p->IsInCombat();
        cur.groupId = g ? g->GetGUID().GetCounter() : 0;
        cur.groupSize = g ? g->GetMembersCount() : 0;
        cur.mapId = p->GetMapId();
        cur.instanceId = p->GetInstanceId();
        cur.dungeonMap = p->GetMap() && p->GetMap()->IsDungeon();
        cur.equipHash = EquipHash(p);
        cur.partySig = PartySignature(g);

        auto prevIt = gSnap.find(guid);
        bool const isNew = prevIt == gSnap.end();
        CT::Snapshot const* prev = isNew ? nullptr : &prevIt->second;
        if (isNew)
            Push(CT::EventType::BotLogin, guid, cur.groupId, cur.instanceId, cur.mapId, baseline ? 0 : 1, 0,
                 "poll");
        for (CT::Event& e : CT::DiffSnapshots(guid, prev, cur))
            Push(e.type, e.guid, e.groupId, e.instanceId, e.mapId, e.a, e.b, e.detail);
        if (prev && prev->inCombat && !cur.inCombat)
        {
            std::lock_guard<std::mutex> lock(gMutex);
            gTankTarget.erase(guid);
        }

        // Resource samples while in combat (one per poll): a time-weighted view of health and mana pressure.
        if (cur.inCombat && cur.alive)
        {
            uint32 const maxHp = p->GetMaxHealth();
            uint32 const maxMana = p->GetMaxPower(POWER_MANA);
            std::lock_guard<std::mutex> lock(gMutex);
            gCounters.Add(guid, "hp_samples", 1);
            if (maxHp && p->GetHealth() * 100 < maxHp * 35)
                gCounters.Add(guid, "hp_low_samples", 1);
            if (maxMana)
            {
                uint32 const pct = static_cast<uint32>(static_cast<uint64>(p->GetPower(POWER_MANA)) * 100 / maxMana);
                gCounters.Add(guid, "mana_samples", 1);
                gCounters.Add(guid, "mana_pct_sum", static_cast<int64>(pct));
                if (pct < 20)
                    gCounters.Add(guid, "mana_low_samples", 1);
            }
        }

        // Walked distance in yards between polls. Jumps over 100 yd (teleport, graveyard, summon) are not walking.
        auto pos = std::make_pair(p->GetPositionX(), p->GetPositionY());
        auto pit = gPos.find(guid);
        if (pit != gPos.end() && prev && prev->mapId == cur.mapId)
        {
            float const d = std::hypot(pos.first - pit->second.first, pos.second - pit->second.second);
            if (d > 0.5f && d < 100.0f)
            {
                std::lock_guard<std::mutex> lock(gMutex);
                gCounters.Add(guid, "nav_yards", static_cast<int64>(d));
            }
        }
        gPos[guid] = pos;
        gSnap[guid] = cur;
    }
    gHumansMax = std::max(gHumansMax, humans);
    for (auto it = gSnap.begin(); it != gSnap.end();)
    {
        if (!seen.count(it->first))
        {
            Push(CT::EventType::BotLogout, it->first, it->second.groupId, it->second.instanceId, it->second.mapId, 0,
                 0, "poll");
            gPos.erase(it->first);
            it = gSnap.erase(it);
        }
        else
            ++it;
    }
}

std::vector<std::string> SplitArgs(std::string const& args)
{
    std::vector<std::string> out;
    std::istringstream iss(args);
    std::string w;
    while (iss >> w)
        out.push_back(w);
    return out;
}
}  // namespace

bool Active()
{
    return gActive.load(std::memory_order_relaxed);
}

void Update(uint32 elapsedMs)
{
    if (!gConfigLoaded)
        LoadConfig();
    if (!gActive.load(std::memory_order_relaxed))
        return;
    gPollAccumMs += elapsedMs;
    if (gPollAccumMs >= gCfg.pollIntervalSec * 1000)
    {
        gPollAccumMs = 0;
        Poll();
    }
    std::lock_guard<std::mutex> lock(gMutex);
    if (gBuffer.ShouldFlush(NowMs(), gLastFlushMs))
        FlushLocked(false);
}

void OnBotDeath(Player* victim)
{
    if (!Active() || !victim || !sCompanionBotMgr.IsCompanion(victim))
        return;
    PushForAtBot(CT::EventType::BotDeath, victim, 0, 0, "");  // #284: record x,y,z of victim at death
}

void OnPartyWipe(Player* lastDead)
{
    if (!Active() || !lastDead)
        return;
    Group* g = lastDead->GetGroup();
    PushForAtBot(CT::EventType::PartyWipe, lastDead, g ? g->GetMembersCount() : 0, 0, "evidence_wipe");  // x,y,z = last dead
}

void OnBossKilled(Player* killer, Creature* boss)
{
    if (!Active() || !killer || !boss || !(boss->IsDungeonBoss() || boss->isWorldBoss()))
        return;
    bool const killerIsCompanion = sCompanionBotMgr.IsCompanion(killer);
    std::vector<uint32> partyCompanions;
    if (!killerIsCompanion)
    {
        if (Group* g = killer->GetGroup())
        {
            for (Group::MemberSlot const& slot : g->GetMemberSlots())
            {
                Player* member = ObjectAccessor::GetPlayer(*killer, slot.guid);
                if (member && member->IsInWorld() && member->GetMap() == killer->GetMap() &&
                    member->GetInstanceId() == killer->GetInstanceId() && sCompanionBotMgr.IsCompanion(member))
                    partyCompanions.push_back(member->GetGUID().GetCounter());
            }
        }
    }
    uint32 const creditGuid =
        CT::SelectBossKillCreditGuid(killer->GetGUID().GetCounter(), killerIsCompanion, partyCompanions);
    Group* g = killer->GetGroup();
    float const pos[3] = {boss->GetPositionX(), boss->GetPositionY(), boss->GetPositionZ()};
    Push(CT::EventType::BossKilled, creditGuid, g ? g->GetGUID().GetCounter() : 0, killer->GetInstanceId(),
         killer->GetMapId(), boss->GetEntry(), 0, "", pos);  // x,y,z = the boss
}

void OnPullReadiness(Player* tank, bool ready)
{
    if (!Active() || !tank)
        return;
    uint32 const guid = tank->GetGUID().GetCounter();
    {
        std::lock_guard<std::mutex> lock(gMutex);
        if (!gReady.Changed(guid, ready))
            return;
    }
    PushFor(ready ? CT::EventType::HealerReady : CT::EventType::HealerNotReady, tank, ready ? 1 : 0, 0, "pull_gate");
}

void OnTankPull(Player* tank, Unit* target, bool chain)
{
    if (!Active() || !tank || !target)
        return;
    uint32 const guid = tank->GetGUID().GetCounter();
    uint64 const raw = target->GetGUID().GetRawValue();
    int64 readiness = -1;
    {
        std::lock_guard<std::mutex> lock(gMutex);
        auto it = gTankTarget.find(guid);
        if (it != gTankTarget.end() && it->second == raw)
            return;  // same target: one event per pull, not per tick
        gTankTarget[guid] = raw;
        if (chain)
            readiness = -1;  // the normal pull gate gave no verdict: the chain check allowed this pull
        else
        {
            bool last = false;
            readiness = gReady.Peek(guid, last) ? (last ? 1 : 0) : -1;
        }
    }
    PushForAtBot(CT::EventType::TankPull, tank, target->GetEntry(), readiness, chain ? "chain" : "normal");  // x,y,z = tank
}

void OnLootItem(Player* p, uint32 count)
{
    if (!Active() || !p || !count || !sCompanionBotMgr.IsCompanion(p))
        return;
    std::lock_guard<std::mutex> lock(gMutex);
    gCounters.Add(p->GetGUID().GetCounter(), "loot_items", static_cast<int64>(count));
}

void OnActivitySelected(uint32 lowGuid, std::string const& name)
{
    if (!Active())
        return;
    Push(CT::EventType::ActivitySelected, lowGuid, 0, 0, 0, 0, 0, name);
    std::lock_guard<std::mutex> lock(gMutex);
    gCounters.Add(lowGuid, "act:" + name + ":sel", 1);
}

void OnActivityEnd(uint32 lowGuid, std::string const& name, uint8 how)
{
    if (!Active())
        return;
    CT::EventType const t = how == 0   ? CT::EventType::ActivityCompleted
                            : how == 1 ? CT::EventType::ActivityFailed
                                       : CT::EventType::ActivityInterrupted;
    Push(t, lowGuid, 0, 0, 0, 0, 0, name);
    std::lock_guard<std::mutex> lock(gMutex);
    gCounters.Add(lowGuid, "act:" + name + (how == 0 ? ":done" : how == 1 ? ":fail" : ":int"), 1);
}

void OnStuck(Player* bot, char const* kind)
{
    if (!Active() || !bot)
        return;
    PushFor(CT::EventType::StuckDetected, bot, 0, 0, kind ? kind : "");
}

void OnNavFailure(Player* bot, char const* kind, Unit const* target)
{
    if (!Active() || !bot)
        return;
    int64 const code = (kind && std::string(kind) == "pull_unreachable") ? 1 : 2;
    std::string const to =
        target ? CT::FormatPos(target->GetPositionX(), target->GetPositionY(), target->GetPositionZ()) : "";
    PushForAtBot(CT::EventType::NavFailure, bot, target ? target->GetEntry() : 0, code, to);
}

void OnDoorNear(Player* bot, GameObject const* door)
{
    if (!Active() || !bot || !door)
        return;
    uint64 const key = (static_cast<uint64>(bot->GetGUID().GetCounter()) << 32) ^ door->GetGUID().GetRawValue();
    {
        std::lock_guard<std::mutex> lock(gMutex);
        if (!gDoorNearSeen.insert(key).second)
            return;  // once per (bot, door) per attempt
    }
    uint32 const lockId = door->GetGOInfo() ? door->GetGOInfo()->GetLockId() : 0;
    PushForAtBot(CT::EventType::DoorNear, bot, door->GetEntry(), lockId, "near");
}

void OnLegPath(Player* bot, float wx, float wy, float wz, uint32 pathType, float lengthYards)
{
    if (!Active() || !bot)
        return;
    std::string const wp = CT::FormatPos(wx, wy, wz);
    {
        std::lock_guard<std::mutex> lock(gMutex);
        std::string& last = gLegPathLast[bot->GetGUID().GetCounter()];
        if (last == wp)
            return;  // once per (bot, waypoint)
        last = wp;
    }
    PushForAtBot(CT::EventType::LegPath, bot, static_cast<int64>(pathType),
                 static_cast<int64>(std::lround(lengthYards * 10.0f)), wp);
}

void OnLifeEvent(uint32 lowGuid, std::string const& type, std::string const& summary, uint32 zoneId)
{
    if (!Active())
        return;
    Player* p = ObjectAccessor::FindPlayerByLowGUID(lowGuid);
    CT::EventType t;
    if (type == "quest_done")
        t = CT::EventType::QuestTurnedIn;
    else if (type == "craft_done")
        t = CT::EventType::CraftCompleted;
    else if (type == "work_order" && summary.rfind("Delivered ", 0) == 0)
        t = CT::EventType::OrderDelivered;
    else
        return;
    if (p)
        PushFor(t, p, zoneId, 0, "");
    else
        Push(t, lowGuid, 0, 0, 0, zoneId, 0, "");
}

void OnDamage(Unit* attacker, Unit* victim, uint32 damage)
{
    if (!Active() || !damage)
        return;
    bool pet = false;
    if (uint32 const a = CompanionLowGuid(attacker, &pet))
        gAccum.Add(a, pet ? CT::CombatAccumulator::PetDamageDone : CT::CombatAccumulator::DamageDone, damage);
    if (uint32 const v = CompanionLowGuid(victim, nullptr))
    {
        gAccum.Add(v, CT::CombatAccumulator::DamageTaken, damage);
        if (attacker && attacker->GetTypeId() == TYPEID_UNIT && !attacker->GetOwner())
            gAccum.Add(v, CT::CombatAccumulator::DamageTakenCreature, damage);
    }
}

void OnHeal(Unit* healer, Unit* receiver, uint32 gain)
{
    if (!Active() || !gain)
        return;
    if (uint32 const h = CompanionLowGuid(healer, nullptr))
        gAccum.Add(h, CT::CombatAccumulator::HealDone, gain);
    if (uint32 const r = CompanionLowGuid(receiver, nullptr))
        gAccum.Add(r, CT::CombatAccumulator::HealReceived, gain);
}

void OnSpellCast(Player* caster, Spell* spell)
{
    if (!Active() || !caster || !spell || !sCompanionBotMgr.IsCompanion(caster))
        return;
    SpellInfo const* info = spell->GetSpellInfo();
    if (!info)
        return;
    uint32 const guid = caster->GetGUID().GetCounter();
    gAccum.Add(guid, CT::CombatAccumulator::SpellCasts, 1);
    std::lock_guard<std::mutex> lock(gMutex);
    gCounters.Add(guid, CT::SpellKey(info->Id, "cast"));   // per-spell cast starts; bounded by the counter key cap
}

void OnBossEngaged(Player* player, Unit* enemy)
{
    if (!Active() || !player || !enemy || !sCompanionBotMgr.IsCompanion(player))
        return;
    Creature* boss = enemy->ToCreature();
    if (!boss || !(boss->IsDungeonBoss() || boss->isWorldBoss()))
        return;
    uint64 const key = boss->GetGUID().GetRawValue();
    uint64 const now = NowMs();
    {
        // One event per boss per 30 s: re-entering combat during the same fight is not a new engagement.
        std::lock_guard<std::mutex> lock(gMutex);
        auto it = gBossEngagedMs.find(key);
        if (it != gBossEngagedMs.end() && now - it->second < 30000)
            return;
        gBossEngagedMs[key] = now;
        if (gBossEngagedMs.size() > 256)
            gBossEngagedMs.clear();
    }
    PushFor(CT::EventType::BossEngaged, player, boss->GetEntry(), 0, "");
}

void OnAbility(uint32 lowGuid, uint32 spellId, uint8 outcome, char const* reason)
{
    if (!Active())
        return;
    std::lock_guard<std::mutex> lock(gMutex);
    if (outcome == 0)
        gCounters.Add(lowGuid, CT::SpellKey(spellId, "attempt"));
    else if (outcome == 1)
        gCounters.Add(lowGuid, CT::SpellKey(spellId, "ok"));
    else
        gCounters.Add(lowGuid, CT::SpellKey(spellId, (std::string("fail_") + (reason ? reason : "x")).c_str()));
}

bool HandleCommand(ChatHandler* handler, std::string const& args)
{
    if (!gConfigLoaded)
        LoadConfig();
    std::vector<std::string> a = SplitArgs(args);
    std::string const sub = a.empty() ? "status" : a[0];
    if (sub == "begin")
    {
        if (!gCfg.enabled)
        {
            handler->PSendSysMessage("Telemetry is disabled: set AiPlayerbot.Companion.Telemetry.Enable = 1 and restart.");
            return false;
        }
        if (a.size() != 3 || !CT::ValidScenarioId(a[1]))
        {
            handler->PSendSysMessage("Usage: .companion telemetry begin <scenario_id [a-z0-9_.-]{3,64}> <attempt>");
            return false;
        }
        if (Active())
        {
            handler->PSendSysMessage("A run is already active ({} #{}). End it first.", gScenario, gAttempt);
            return false;
        }
        uint32 const attempt = static_cast<uint32>(std::strtoul(a[2].c_str(), nullptr, 10));
        {
            std::lock_guard<std::mutex> lock(gMutex);
            gBuffer.Configure(gCfg);
            gBuffer.ResetRun();
            gCounters.Reset();
            gCounters.SetMaxKeys(gCfg.maxCounterKeys);
            gReady.Clear();
            gTankTarget.clear();
            gAccum.Reset();
            gBossEngagedMs.clear();
            gDoorNearSeen.clear();
            gLegPathLast.clear();
            gHumansMax = 0;
            gScenario = a[1];
            gAttempt = attempt;
            gLastFlushMs = NowMs();
            // run_start is pushed under the lock BEFORE the gate opens, so it is always row 1: a hook on a map thread
            // cannot add a row ahead of it (the exporter treats rows before run_start as an ambiguous boundary).
            CT::Event start;
            start.type = CT::EventType::RunStart;
            start.a = CT::SCHEMA_VERSION;
            start.b = static_cast<int64>(CT::ImplementedMask());
            start.detail = RevisionTag();  // "schema1|rev=<module>|core=<hash>": the build identity of this attempt
            gBuffer.Push(std::move(start), NowMs());
        }
        gSnap.clear();
        gPos.clear();
        gPollAccumMs = 0;
        gActive.store(true, std::memory_order_relaxed);
        handler->PSendSysMessage("Telemetry run started: {} attempt {}", a[1], attempt);
        LOG_INFO("playerbots", "[Companion] telemetry begin scenario={} attempt={}", a[1], attempt);
        return true;
    }
    if (sub == "end")
    {
        if (!Active())
        {
            handler->PSendSysMessage("No active telemetry run.");
            return false;
        }
        Poll();  // final transitions
        CT::Stats st;
        {
            std::lock_guard<std::mutex> lock(gMutex);
            st = gBuffer.GetStats();
        }
        Push(CT::EventType::RunEnd, 0, 0, 0, 0, static_cast<int64>(st.emitted), static_cast<int64>(st.droppedRing + st.droppedRowCap),
             RevisionTag());  // same build identity as run_start: a different boot= means a restart inside the attempt
        // Close the gate right after run_end: no hook adds rows or counter deltas from here on. Then drain the combat
        // accumulator once more: deltas added between the final Poll() and now would otherwise be lost silently.
        gActive.store(false, std::memory_order_relaxed);
        DrainAccumulator();
        std::lock_guard<std::mutex> lock(gMutex);
        st = gBuffer.GetStats();
        // Integrity counters let the exporter prove that nothing was silently lost. Written even when 0: a zero is a fact.
        // _handed_to_db counts rows given to the async DB queue; the DB does not acknowledge them, so the exporter
        // compares it with COUNT(*) of the stored rows.
        gCounters.AddAlways(0, "_accum_dropped", static_cast<int64>(gAccum.Dropped()));
        gCounters.AddAlways(0, "_emitted", static_cast<int64>(st.emitted));
        gCounters.AddAlways(0, "_deduped", static_cast<int64>(st.deduped));
        gCounters.AddAlways(0, "_rate_limited", static_cast<int64>(st.rateLimited));
        gCounters.AddAlways(0, "_dropped_ring", static_cast<int64>(st.droppedRing));
        gCounters.AddAlways(0, "_dropped_rowcap", static_cast<int64>(st.droppedRowCap));
        gCounters.AddAlways(0, "_dropped_total", static_cast<int64>(st.droppedRing + st.droppedRowCap));  // = run_end.val_b
        gCounters.AddAlways(0, "_counter_overflow", static_cast<int64>(gCounters.Overflow()));
        gCounters.AddAlways(0, "_handed_to_db", static_cast<int64>(st.flushed + gBuffer.Pending()));
        gCounters.AddAlways(0, "_seq_max", static_cast<int64>(gBuffer.LastSeq()));
        gCounters.AddAlways(0, "_humans_online_max", static_cast<int64>(gHumansMax));
        FlushLocked(true);
        handler->PSendSysMessage("Telemetry run ended: emitted={} deduped={} rate_limited={} dropped={}", st.emitted,
                                 st.deduped, st.rateLimited, st.droppedRing + st.droppedRowCap);
        return true;
    }
    if (sub == "mark")
    {
        if (!Active() || a.size() != 2 || !CT::ValidMarkLabel(a[1]))
        {
            handler->PSendSysMessage("Usage (during a run): .companion telemetry mark <label [a-z0-9_]{1,40}>");
            return false;
        }
        Push(CT::EventType::ScenarioMark, 0, 0, 0, 0, 0, 0, a[1]);
        handler->PSendSysMessage("Marked: {}", a[1]);
        return true;
    }
    if (sub == "flush")
    {
        std::lock_guard<std::mutex> lock(gMutex);
        FlushLocked(true);
        handler->PSendSysMessage("Telemetry flushed.");
        return true;
    }
    // status
    std::lock_guard<std::mutex> lock(gMutex);
    CT::Stats const& st = gBuffer.GetStats();
    handler->PSendSysMessage("Telemetry enabled={} active={} scenario={} attempt={} pending={} emitted={} deduped={} "
                             "rate_limited={} dropped_ring={} dropped_rowcap={} flushed={}",
                             gCfg.enabled, Active(), gScenario, gAttempt, gBuffer.Pending(), st.emitted, st.deduped,
                             st.rateLimited, st.droppedRing, st.droppedRowCap, st.flushed);
    return true;
}

void AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out)
{
    std::size_t queue = 0, counters = 0, tank = 0, boss = 0, doors = 0, legPath = 0;
    {
        std::lock_guard<std::mutex> lock(gMutex);
        queue = gBuffer.Pending();
        counters = gCounters.Size();
        tank = gTankTarget.size();
        boss = gBossEngagedMs.size();
        doors = gDoorNearSeen.size();
        legPath = gLegPathLast.size();
    }
    // gSnap and gPos are world-thread-only (same thread as CompanionBotMgr::Update).
    out.emplace_back("telem_queue", queue);
    out.emplace_back("telem_counters", counters);
    out.emplace_back("telem_tank", tank);
    out.emplace_back("telem_boss", boss);
    out.emplace_back("telem_doors", doors);
    out.emplace_back("telem_legpath", legPath);
    out.emplace_back("telem_snap", gSnap.size());
    out.emplace_back("telem_pos", gPos.size());
}
}  // namespace CompanionTelemetry
