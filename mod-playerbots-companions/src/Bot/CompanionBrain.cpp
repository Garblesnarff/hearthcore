/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#include "CompanionBrain.h"
#include "CompanionChatFilterLogic.h"
#include "CompanionEvalContextLogic.h"
#include "CompanionItemDisposition.h"
#include "CompanionPoisonLogic.h"
#include "CompanionBotMgr.h"
#include "CompanionClassStrategy.h"
#include "CompanionCoopAdmissionLogic.h"
#include "CompanionCoopAuthLogic.h"
#include "CompanionCoopDrainLogic.h"
#include "CompanionCoopLifecycleLogic.h"
#include "CompanionLfgBridgeLogic.h"
#include "CompanionDuty.h"
#include "CompanionCraft.h"
#include "CompanionEnchantLogic.h"
#include "CompanionLife.h"
#include "CompanionStateMergeLogic.h"
#include "CompanionWorkOrderLogic.h"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <sstream>
#include <unordered_map>
#include <unordered_set>

#include "AiObjectContext.h"
#include "Bag.h"
#include "Config.h"
#include "Creature.h"
#include "DBCStores.h"
#include "DatabaseEnv.h"
#include "GameTime.h"
#include "Group.h"
#include "GroupMgr.h"
#include "Item.h"
#include "ItemTemplate.h"
#include "ItemUsageValue.h"
#include "LFGMgr.h"
#include "Log.h"
#include "Mail.h"
#include "Map.h"
#include "MapMgr.h"
#include "ObjectAccessor.h"
#include "Opcodes.h"
#include "Player.h"
#include "Playerbots.h"
#include "PlayerbotAI.h"
#include "PlayerbotAIConfig.h"
#include "RandomPlayerbotMgr.h"
#include "SpellInfo.h"
#include "SpellMgr.h"
#include "StringFormat.h"
#include "WorldPacket.h"
#include "WorldSessionMgr.h"

namespace
{
// Hearthstone item entry. Never sold, banked or destroyed (B13).
constexpr uint32 ITEM_HEARTHSTONE_ENTRY = CompanionBrain::ITEM_HEARTHSTONE;

std::mutex gBankReqMutex;
std::unordered_map<uint32, CompanionBrain::BankRequest> gBankRequests;
bool gBankReqMissingLogged = false;

struct ActiveOrderProp
{
    uint64 proposalId = 0;
    uint64 orderId = 0;
    uint32 itemEntry = 0;
    uint32 snapshotRev = 1;
    uint32 expiresAt = 0;
    std::string status;
};
std::mutex gPropMutex;
std::unordered_map<uint32, ActiveOrderProp> gActiveOrderProps;  // lowGuid -> active validated work-order proposal
CompanionWorkOrderLogic::BoundedIdSet gTerminalPropIds;         // prevents stale ReloadProposals from resurrecting terminal proposals (Issue #37)
bool gPropMissingLogged = false;
bool gOverrideMissingLogged = false;
bool gChatOutboxTableChecked = false;
bool gChatOutboxTablePresent = false;

std::mutex gCoopMutex;
CompanionCoopAuth::Registry gCoopRegistry;  // Issue #11: exact native group & roster authorization registry
bool gCoopSchemaMissingLogged = false;

std::mutex gGroupTokenMutex;
std::unordered_map<Group const*, uint64> gGroupTokens;
uint64 gNextGroupToken = 1;

struct PendingCoopBind
{
    uint64 opportunityId = 0;
    uint32 revision = 0;
    uint32 previousGroupId = 0;
    uint32 instanceId = 0;
    bool isLfgRebind = false;
    CompanionCoopAuth::NativeGroupSnapshot snap;
};
struct PendingCoopDisband
{
    uint32 groupId = 0;
    bool hadDrainedOpp = false;
    std::vector<CompanionCoopAuth::Registry::DisbandTransition> transitions;
};
struct PendingCoopExit
{
    uint64 opportunityId = 0;
    std::vector<uint32> exitedMemberGuids;
    CompanionCoopDrain::DrainReason reason = CompanionCoopDrain::DrainReason::None;
    bool groupFullyExited = false;
    uint8 retryCount = 0;
};
constexpr uint8 COOP_EXIT_MAX_RETRIES = 5;
std::mutex gCoopQueueMutex;
std::unordered_map<uint64, PendingCoopBind> gPendingCoopBinds;  // oppId -> latest queued bind
std::vector<PendingCoopDisband> gPendingCoopDisbands;
std::vector<PendingCoopExit> gPendingCoopExits;
std::unordered_set<uint64> gPendingDrainedOpps;                 // retained until DB reload confirms opp is no longer active/assembling
std::unordered_map<uint64, uint32> gFailedBindCooldown;         // oppId -> unix time when retry allowed
std::unordered_map<uint64, uint32> gAdmissionBlockedOpps;       // oppId -> blocked until unix time (stops 15s retry loop)
constexpr uint32 COOP_BIND_FAIL_BACKOFF_SEC = 15;

// Issue #22: Accepted native group ownership & safe-boundary drain coordinator (strictly separated from admission mode).
std::mutex gDrainMutex;
CompanionCoopDrain::DrainCoordinator gDrainCoordinator;
std::atomic<bool> gCoopBootProbeDone{false};
std::atomic<bool> gCoopDbHealthy{true};

// Issue #20: Native WotLK RDF/LFG voluntary queue bridge & world-thread DB outcome persistence.
std::mutex gLfgBridgeMutex;
CompanionLfgBridge::LfgBridgeController gLfgBridge;
std::vector<CompanionLfgBridge::LfgLifecycleEvent> gPendingLfgEvents;  // guarded by gCoopQueueMutex
std::unordered_set<uint64> gRecordedRunEnteredOpps;                     // guarded by gLfgBridgeMutex
std::atomic<bool> gHasNativeLfgColumns{false};
bool gNativeLfgColumnsProbed = false;
uint32 gCoopLfgTickTimer = 0;
constexpr uint32 COOP_LFG_TICK_MS = 2000;

// Issue #21: Native bot-only dungeon lifecycle, boss/loot evidence & bounded wipe recovery.
struct PendingCoopOutcome
{
    uint64 opportunityId = 0;
    std::string state;   // "completed" or "aborted"
    std::string reason;  // compact <= 64 char token
    uint8 retryCount = 0;
};
std::mutex gLifecycleMutex;
CompanionCoopLifecycle::LifecycleController gLifecycleController;
std::atomic<bool> gHasActiveLifecycleRuns{false};
std::vector<PendingCoopOutcome> gPendingCoopOutcomes;  // guarded by gCoopQueueMutex
std::unordered_set<uint64> gPendingCompletedOpps;      // guarded by gCoopQueueMutex (pruned on DB confirm!)

std::string SanitizeSqlToken(std::string const& raw, size_t maxLen = 64)
{
    std::string out;
    out.reserve(std::min(raw.size(), maxLen));
    for (unsigned char c : raw)
    {
        if (out.size() >= maxLen)
            break;
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '_' || c == '-' ||
            c == ':')
            out.push_back(static_cast<char>(c));
        else
            out.push_back('_');
    }
    return out;
}

// Issue #12: Native admission controller, world-tick p99 ring buffer & host telemetry sampler.
std::mutex gAdmissionMutex;
CompanionCoopAdmission::AdmissionController gAdmissionController;
CompanionCoopAdmission::TickRingBuffer gTickRing;
uint32 gTelemetrySampleTimer = 0;
constexpr uint32 COOP_TELEMETRY_SAMPLE_MS = 5000;
uint64 gPrevSwapPages = 0;
uint32 gPrevSwapSampleSec = 0;
bool gHasPrevSwap = false;
bool gHysteresisLoaded = false;
bool gHysteresisPersistDirty = false;
bool gHysteresisPersistPaused = false;
uint32 gHysteresisPersistTs = 0;
std::vector<std::string> gHysteresisPersistReasons;
std::atomic<bool> gValidatedDungeonDbc{false};

void ValidateSupportedDungeonTableAgainstDbcOnce()
{
    if (sLFGDungeonStore.GetNumRows() == 0)
        return;
    bool expected = false;
    if (!gValidatedDungeonDbc.compare_exchange_strong(expected, true))
        return;
    uint32 mismatches = 0;
    for (auto const& d : CompanionLfgBridge::SupportedDungeonTable())
    {
        LFGDungeonEntry const* entry = sLFGDungeonStore.LookupEntry(d.lfgDungeonId);
        if (!entry)
        {
            LOG_WARN("playerbots",
                     "[CompanionCoop] SupportedDungeonTable entry {} ({}) missing from LFGDungeons.dbc!",
                     d.lfgDungeonId, d.slug);
            ++mismatches;
            continue;
        }
        if (entry->MapID != d.mapId || entry->Difficulty != d.difficulty)
        {
            LOG_WARN("playerbots",
                     "[CompanionCoop] SupportedDungeonTable entry {} ({}) DBC mismatch: table(map={}, diff={}) != dbc(map={}, diff={})",
                     d.lfgDungeonId, d.slug, d.mapId, d.difficulty, entry->MapID, entry->Difficulty);
            ++mismatches;
        }
    }
    if (mismatches == 0)
        LOG_INFO("playerbots", "[CompanionCoop] Verified all {} supported 5-player RDF dungeons against LFGDungeons.dbc.",
                 CompanionLfgBridge::SupportedDungeonTable().size());
}

CompanionCoopAdmission::AdmissionConfig LoadNativeAdmissionConfig()
{
    CompanionCoopAdmission::AdmissionConfig cfg;
    cfg.coopEnabled = CompanionBrain::CoopEnabled();
    cfg.enabledDungeonMaps = CompanionLfgBridge::ParseSupportedDungeonMapFilter(
        sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Coop.EnabledDungeonMaps", "", false));
    cfg.enabledLfgDungeons = CompanionLfgBridge::ParseSupportedLfgDungeonFilter(
        sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Coop.EnabledLfgDungeons", "", false));
    cfg.maxManagedGroups = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.MaxManagedGroups", CompanionCoopAdmission::DEFAULT_MAX_MANAGED_GROUPS, false);
    cfg.maxTotalInstances = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.MaxTotalInstances", CompanionCoopAdmission::DEFAULT_MAX_TOTAL_INSTANCES, false);
    cfg.maxOnlinePopulation = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.MaxOnlinePopulation", CompanionCoopAdmission::DEFAULT_MAX_ONLINE_POPULATION, false);
    cfg.minAvailRamMib = sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Coop.MinAvailRamMib", 512.0f, false);
    cfg.recoverAvailRamMib =
        sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Coop.RecoverAvailRamMib", 640.0f, false);
    cfg.maxTickP99Ms = sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Coop.MaxTickP99Ms", 45.0f, false);
    cfg.recoverTickP99Ms = sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Coop.RecoverTickP99Ms", 38.0f, false);
    cfg.maxSwapIoPagesPerSec =
        sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Coop.MaxSwapIoPagesPerSec", 25.0f, false);
    cfg.recoverSwapIoPagesPerSec =
        sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Coop.RecoverSwapIoPagesPerSec", 10.0f, false);
    cfg.maxCpuPsiSomeAvg10 =
        sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Coop.MaxCpuPsiSomeAvg10", 20.0f, false);
    cfg.recoverCpuPsiSomeAvg10 =
        sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Coop.RecoverCpuPsiSomeAvg10", 10.0f, false);
    cfg.maxTelemetryAgeSec = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.MaxTelemetryAgeSec", CompanionCoopAdmission::DEFAULT_MAX_TELEMETRY_AGE_SEC, false);
    cfg.tokenTtlSec = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.AdmissionTokenTtlSec", CompanionCoopAdmission::DEFAULT_TOKEN_TTL_SEC, false);
    return cfg;
}

std::string NativeHeadroomStatePath()
{
    return sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Coop.HeadroomStateFile",
                                              CompanionCoopAdmission::DEFAULT_HEADROOM_STATE_FILE, false);
}

bool PersistHysteresisStateOnWorldThread(bool paused, uint32 nowSec, std::vector<std::string> const& reasons)
{
    std::string const path = NativeHeadroomStatePath();
    if (path.empty())
        return true;
    std::string const tmp = path + ".tmp";
    std::ofstream out(tmp, std::ios::trunc);
    if (!out)
    {
        LOG_WARN("playerbots", "[CompanionCoop] Failed opening headroom state temp file '{}'", tmp);
        return false;
    }
    out << CompanionCoopAdmission::FormatHeadroomStateJson(paused, nowSec, reasons);
    out.flush();
    if (!out.good())
    {
        LOG_WARN("playerbots", "[CompanionCoop] Failed writing headroom state temp file '{}'", tmp);
        return false;
    }
    out.close();
    if (std::rename(tmp.c_str(), path.c_str()) != 0)
    {
        LOG_WARN("playerbots", "[CompanionCoop] Failed renaming headroom state '{}' -> '{}'", tmp, path);
        return false;
    }
    return true;
}

void FlushHysteresisPersistenceOnWorldThread()
{
    bool paused = false;
    uint32 ts = 0;
    std::vector<std::string> reasons;
    {
        std::lock_guard<std::mutex> lock(gAdmissionMutex);
        if (!gHysteresisPersistDirty)
            return;
        paused = gHysteresisPersistPaused;
        ts = gHysteresisPersistTs;
        reasons = gHysteresisPersistReasons;
        gHysteresisPersistDirty = false;
    }
    if (!PersistHysteresisStateOnWorldThread(paused, ts, reasons))
    {
        // Fail closed in memory if state file cannot be persisted!
        std::lock_guard<std::mutex> lock(gAdmissionMutex);
        gAdmissionController.LoadHysteresisState(true);
    }
}

void EnsureHysteresisLoaded()
{
    if (gHysteresisLoaded)
        return;
    gHysteresisLoaded = true;
    std::string const path = NativeHeadroomStatePath();
    if (path.empty())
        return;
    std::error_code ec;
    bool const exists = std::filesystem::exists(path, ec);
    if (ec)
    {
        LOG_WARN("playerbots", "[CompanionCoop] Unable to stat headroom state '{}'; failing closed (paused=true)", path);
        std::lock_guard<std::mutex> lock(gAdmissionMutex);
        gAdmissionController.LoadHysteresisState(true);
        return;
    }
    if (!exists)
        return;

    std::ifstream in(path);
    if (!in)
    {
        LOG_WARN("playerbots", "[CompanionCoop] Headroom state '{}' unreadable; failing closed (paused=true)", path);
        std::lock_guard<std::mutex> lock(gAdmissionMutex);
        gAdmissionController.LoadHysteresisState(true);
        return;
    }
    std::ostringstream ss;
    ss << in.rdbuf();
    bool paused = true;
    if (!CompanionCoopAdmission::ParseHeadroomPausedJson(ss.str(), paused))
    {
        LOG_WARN("playerbots", "[CompanionCoop] Corrupt headroom state '{}'; failing closed (paused=true)", path);
        paused = true;
    }
    std::lock_guard<std::mutex> lock(gAdmissionMutex);
    gAdmissionController.LoadHysteresisState(paused);
}

void SampleCoopHostTelemetry(uint32 nowSec)
{
    CompanionCoopAdmission::TelemetrySnapshot snap;
    snap.valid = true;
    snap.sampledAt = nowSec;

    // 1. /proc/meminfo -> MemAvailable (MiB)
    {
        std::ifstream mem("/proc/meminfo");
        double mib = 0.0;
        if (mem && CompanionCoopAdmission::ParseMemAvailableMib(mem, mib))
        {
            snap.hasMemAvail = true;
            snap.memAvailMib = mib;
        }
    }

    // 2. /proc/vmstat -> delta (pswpin + pswpout) / dt -> swap pages/sec
    {
        std::ifstream vm("/proc/vmstat");
        std::uint64_t totalPages = 0;
        if (vm && CompanionCoopAdmission::ParseVmstatSwapPages(vm, totalPages))
        {
            if (gHasPrevSwap && nowSec > gPrevSwapSampleSec && totalPages >= gPrevSwapPages)
            {
                double const dt = static_cast<double>(nowSec - gPrevSwapSampleSec);
                snap.hasSwapIo = true;
                snap.swapIoPagesPerSec = static_cast<double>(totalPages - gPrevSwapPages) / dt;
            }
            gPrevSwapPages = totalPages;
            gPrevSwapSampleSec = nowSec;
            gHasPrevSwap = true;
        }
    }

    // 3. /proc/pressure/cpu -> "some avg10=..."
    {
        std::ifstream psi("/proc/pressure/cpu");
        double avg10 = 0.0;
        if (psi && CompanionCoopAdmission::ParseCpuPsiSomeAvg10(psi, avg10))
        {
            snap.hasCpuPsi = true;
            snap.cpuPsiSomeAvg10 = avg10;
        }
    }

    // 4. World-thread tick p99 latency (ms)
    double p99 = 0.0;
    if (gTickRing.Percentile(99.0, p99))
    {
        snap.hasTickP99 = true;
        snap.tickP99Ms = p99;
    }

    // 5. Real active instance count (managed + ordinary/human dungeon/BG/arena instances) & online population
    uint32 dungeons = 0;
    uint32 bgs = 0;
    uint32 arenas = 0;
    sMapMgr->GetNumInstances(dungeons, bgs, arenas);
    snap.hasInstances = true;
    snap.activeInstances = dungeons + bgs + arenas;

    snap.hasPopulation = true;
    snap.onlinePopulation = sWorldSessionMgr->GetPlayerCount();

    CompanionCoopAdmission::AdmissionConfig const cfg = LoadNativeAdmissionConfig();
    std::vector<std::string> reasons;
    {
        std::lock_guard<std::mutex> lock(gAdmissionMutex);
        bool const prevPaused = gAdmissionController.IsHeadroomPaused();
        gAdmissionController.UpdateTelemetry(snap);
        (void)gAdmissionController.EvaluateHeadroom(cfg, snap, nowSec, reasons);
        bool const newPaused = gAdmissionController.IsHeadroomPaused();
        if (newPaused != prevPaused)
        {
            gHysteresisPersistPaused = newPaused;
            gHysteresisPersistTs = nowSec;
            gHysteresisPersistReasons = reasons;
            gHysteresisPersistDirty = true;
        }
    }
    FlushHysteresisPersistenceOnWorldThread();
}

// WotLK 3.3.5a (1-450) profession leveling-guide materials whitelist (Mining/BS, Eng, JC, Herb/Alch, Inscription,
// Skinning/LW, Tailoring, Enchanting, First Aid, and guide-standard Cooking meats/fish).
std::unordered_set<uint32> const& LevelingGuideMats()
{
    static std::unordered_set<uint32> const kMats = {
        // Ores & Bars (Classic, TBC, WotLK)
        2770, 2840, 2771, 3576, 2841, 2775, 2842, 2772, 3575, 3859, 2776, 3577, 3858, 3860, 7911, 6037,
        10620, 12359, 11370, 11371, 12655, 23424, 23445, 23425, 23446, 23426, 23449, 23427, 23447, 23448,
        23573, 36909, 36916, 36912, 36913, 36910, 41163, 37663,
        // Stone, Flux, Coal, Blasting Powder & Engineering Parts
        2835, 2836, 2838, 7912, 12365, 3857, 2880, 3466, 18567,
        4357, 4364, 4377, 10505, 15992, 23781,
        4359, 4361, 4363, 4371, 4375, 4382, 4404, 4389, 4387, 10558, 10559, 10560, 10561, 15994, 16000,
        23782, 23783, 39681, 39682, 39683, 39690,
        // Elementals, Essences, Motes, Primals, Crystallized, Eternals
        7067, 7068, 7069, 7070, 7075, 7076, 7077, 7078, 7079, 7080, 7081, 7082, 12803, 12808, 12809,
        22572, 22573, 22574, 22575, 22576, 22577, 22578,
        21884, 21885, 21886, 22451, 22452, 22456, 22457,
        37700, 37701, 37702, 37703, 37704, 37705,
        35622, 35623, 35624, 35625, 35627, 36860,
        // Herbs (Classic, TBC, WotLK)
        2447, 765, 2449, 785, 2450, 2452, 3820, 2453, 3355, 3369, 3356, 3357, 3818, 3821, 3358, 3819,
        4625, 8831, 8836, 8838, 8839, 8845, 8846, 13464, 13463, 13465, 13466, 13467, 13468,
        22785, 22786, 22787, 22788, 22789, 22790, 22791, 22792, 22793, 22794,
        36901, 36903, 36904, 36905, 36906, 36907, 36908, 39970, 37921,
        // Alchemy Oils & Inscription Pigments / Inks
        6370, 6371, 13423,
        39151, 39334, 43103, 39338, 43104, 39339, 43105, 39340, 43106, 39341, 43107, 39342, 43108, 39343, 43109,
        37101, 39469, 39774, 43116, 43117, 43118, 43119, 43120, 43121, 43122, 43123, 43124, 43125, 43126, 43127,
        // Leather, Hides, Scales
        2934, 2318, 2319, 4234, 4304, 8170, 25649, 21887, 23793, 33567, 33568, 38425, 44128,
        783, 4232, 4235, 8169, 8171, 4231, 4233, 4236, 8172, 15407,
        8368, 8146, 8165, 25700, 38557, 38558, 38561,
        // Cloth, Bolts, Silks
        2589, 2996, 2592, 2997, 4306, 4305, 4338, 4339, 14047, 14048, 21877, 21840, 33470, 41510, 41511,
        3182, 4337, 10285, 14227, 14256, 14342,
        // Enchanting Dusts, Essences, Shards, Crystals, Pearls
        10940, 11083, 11137, 11176, 16204, 22445, 34054,
        10938, 10939, 10998, 11082, 11134, 11135, 11174, 11175, 16202, 16203, 22447, 22446, 34056, 34055,
        10978, 11084, 11138, 11139, 11177, 11178, 14343, 14344, 22448, 22449, 34053, 34052, 20725, 22450, 34057,
        5498, 5500, 7971, 13926,
        // Gems (Classic, TBC, WotLK uncut)
        774, 818, 1210, 1206, 1705, 1529, 3864, 7909, 7910, 12361, 12364, 12799, 12800,
        23077, 23079, 23112, 23117, 21929, 23107, 23436, 23437, 23438, 23439, 23440, 23441,
        36917, 36920, 36923, 36926, 36929, 36932, 36918, 36921, 36924, 36927, 36930, 36933,
        // Cooking leveling-guide meats & fish (standard 1-450 guide ingredients only)
        2672, 769, 2673, 3173, 3731, 12184, 12208, 12037, 12207, 7974,
        6291, 6289, 6308, 8365, 21071, 21153, 6358, 6359, 13422, 13759, 13760, 4603,
        27674, 27671, 27677, 27678, 27682, 27681, 27422, 27438, 27437, 27435,
        43013, 43012, 43011, 43010, 43009, 41810, 41809, 41813, 41806, 41807, 41814, 41805, 41802
    };
    return kMats;
}
}  // namespace

std::mutex CompanionBrain::_weightMutex;
std::unordered_map<uint32, std::unordered_map<std::string, float>> CompanionBrain::_weights;
// Code defaults. LoadDefaults() replaces them with the AiPlayerbot.Companion.Weight.* config values.
std::unordered_map<std::string, float> CompanionBrain::_dutyDefaults = {
    {"sell", 1.0f},
    {"repair", 1.0f},
    {"bank", 1.0f},
    {"mail", 1.0f},
    {"poison", 1.0f},
    {"stash", 1.0f},
    {"train", 1.0f},
    {"craft", 1.0f},
    {"fish", 1.0f},
    {"gather", 1.0f},
    {"travel", 1.0f},
    {"hearth", 1.0f},   // B13 hearthstone duty (no config key; per-companion row in companion_weights works)
    {"switch_margin", 20.0f},
    {"activity", 30.0f},
};
uint32 CompanionBrain::_timer = 0;
uint32 CompanionBrain::_proposalTimer = 0;
bool CompanionBrain::_defaultsLoaded = false;
bool CompanionBrain::_weightsLoaded = false;
bool CompanionBrain::_missingLogged = false;
std::atomic<uint32> CompanionBrain::_withdrawCapStacks{1};
std::atomic<float> CompanionBrain::_searchRange{300.0f};
std::atomic<uint32> CompanionBrain::_bankMaxStacks{3};

// Item class rule (applied in this order; the first match wins; anything unmatched is KEEP):
//
// Protected, never SELL or BANK (checked first, from the item template):
//   1. Quality 7 (heirloom).
//   2. Entry 6948 (hearthstone).
//   3. Class QUEST, or Bonding BIND_QUEST_ITEM, or StartQuest != 0 (quest items).
//   4. Class PROJECTILE (ammo), QUIVER or CONTAINER.
//   5. Profession tool: TotemCategory != 0, or weapon subclass MISC or FISHING_POLE.
// Usage, from the bot's "item usage" value (qualifier "itemId,randomProperty"):
//   6. EQUIP, REPLACE (equipment upgrade candidate; this includes soulbound upgrades), QUEST, SKILL (needed by
//      this bot's professions), KEEP (needed amount), USE (consumable or key within need), AMMO or GUILD_TASK -> KEEP.
// Then:
//   7. SELL: grey (quality 0) with SellPrice > 0.
//   8. SELL: white (quality 1) with SellPrice > 0 and usage VENDOR.
//   9. KEEP: food, drink and bandages (consumable subclass FOOD or BANDAGE). With Craft.Enabled this is checked
//      before step 6: KEEP up to Craft.KeepStacks stacks, BANK above (not soulbound).
//  10. Soulbound items are never banked: anything that reaches here and is soulbound -> KEEP.
//  11. BANK: trade goods (ITEM_CLASS_TRADE_GOODS: herbs, ore, bars, leather, cloth, dusts, ...) and gems.
//  12. BANK: consumable potion, elixir or flask above the bot's own need (usage other than USE or KEEP).
//  13. BANK: armour or weapon of quality 2 or better, Bonding BIND_WHEN_EQUIPPED, not an upgrade (usage other
//      than EQUIP or REPLACE; any usage such as AH, DISENCHANT, NONE, BAD_EQUIP or BROKEN_EQUIP).
//  14. KEEP: everything else.
namespace
{
CompanionItemDisposition::AlternateRoleItemInfo BuildAltRoleInfo(Player* bot, Item* item, ItemTemplate const* proto,
                                                                 bool usable, uint32 equippedItemLevel);
}  // namespace

CompanionEvalContext::InventoryEvalContext CompanionBrain::BuildInventoryEvalContext(Player* bot)
{
    CompanionEvalContext::InventoryEvalContext ctx;
    if (!bot)
        return ctx;

    uint32 backpackFree = 0;
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        if (!bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
            ++backpackFree;

    std::vector<CompanionEvalContext::GeneralBagSummary> bags;
    bags.reserve(INVENTORY_SLOT_BAG_END - INVENTORY_SLOT_BAG_START);
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
    {
        Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot));
        if (!bag || !bag->GetTemplate())
            continue;
        bool const isGeneral = (bag->GetTemplate()->Class == ITEM_CLASS_CONTAINER &&
                                bag->GetTemplate()->SubClass == ITEM_SUBCLASS_CONTAINER);
        if (!isGeneral)
            continue;
        uint32 freeSlots = 0;
        uint32 const bagSize = bag->GetBagSize();
        for (uint32 i = 0; i < bagSize; ++i)
            if (!bag->GetItemByPos(i))
                ++freeSlots;
        bags.push_back(CompanionEvalContext::GeneralBagSummary{true, bagSize, freeSlots});
    }

    Item* const equippedOffhand = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, EQUIPMENT_SLOT_OFFHAND);
    bool const alreadyHasShieldEquipped = equippedOffhand && CompanionBotMgr::IsShield(equippedOffhand->GetTemplate());
    bool const tankKeepsShield = !alreadyHasShieldEquipped && sCompanionBotMgr.TankKeepsShield(bot);
    auto evalCtx = CompanionEvalContext::InventoryEvalContext::Build(bot->GetGUID().GetCounter(), backpackFree, bags,
                                                                     alreadyHasShieldEquipped, tankKeepsShield);
    evalCtx.protectOffSpecGear = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.ProtectOffSpecGear", false);
    if (evalCtx.protectOffSpecGear && CompanionItemDisposition::IsHybridClass(bot->getClass()))
    {
        auto recordCandidate = [&](Item* bagItem) {
            if (!bagItem)
                return;
            ItemTemplate const* op = bagItem->GetTemplate();
            if (!op || (op->Class != ITEM_CLASS_ARMOR && op->Class != ITEM_CLASS_WEAPON) ||
                op->Quality < CompanionItemDisposition::QUALITY_UNCOMMON)
                return;
            bool const usable =
                (sCompanionBotMgr.ArmorTypeAllowed(bot, op) || sCompanionBotMgr.CanEquip(bot, op)) &&
                (op->Class != ITEM_CLASS_WEAPON || bot->CanUseItem(op) == EQUIP_ERR_OK ||
                 op->RequiredLevel > bot->GetLevel());
            if (!usable)
                return;
            uint32 eqILvl = 0;
            for (uint8 eslot = EQUIPMENT_SLOT_START; eslot < EQUIPMENT_SLOT_END; ++eslot)
            {
                if (Item* eq = bot->GetItemByPos(INVENTORY_SLOT_BAG_0, eslot))
                    if (ItemTemplate const* ep = eq->GetTemplate(); ep && ep->InventoryType == op->InventoryType)
                        eqILvl = std::max(eqILvl, ep->ItemLevel);
            }
            auto info = BuildAltRoleInfo(bot, bagItem, op, usable, eqILvl);
            if (!CompanionItemDisposition::IsAlternateRoleGearCandidate(info))
                return;
            auto& slotBest = evalCtx.bestAltRoleByInvType[static_cast<uint8>(op->InventoryType)];
            if (op->ItemLevel > slotBest.first || (op->ItemLevel == slotBest.first && op->ItemId > slotBest.second))
                slotBest = {op->ItemLevel, op->ItemId};
        };
        for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
            recordCandidate(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot));
        for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
        {
            Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot));
            if (!bag)
                continue;
            for (uint32 i = 0; i < bag->GetBagSize(); ++i)
                recordCandidate(bag->GetItemByPos(i));
        }
    }

    // #367: Single-pass O(N) scan to identify canonical keeper (lowest GUID) + count of soulbound stack=1
    // profession tools in bags (e.g. duplicate Runed Copper Rods). Always protects the keeper copy.
    auto recordSoulboundTool = [&](Item* bagItem) {
        if (!bagItem || bagItem->IsEquipped() || !bagItem->IsSoulBound())
            return;
        ItemTemplate const* tp = bagItem->GetTemplate();
        if (!tp || tp->Stackable != 1 || tp->Quality == ITEM_QUALITY_HEIRLOOM || tp->Class == ITEM_CLASS_QUEST ||
            bagItem->GetEnchantmentId(PERM_ENCHANTMENT_SLOT) != 0 || !IsProfessionTool(tp))
            return;
        evalCtx.RecordSoulboundTool(tp->ItemId, bagItem->GetGUID().GetRawValue());
    };
    for (uint8 slot = INVENTORY_SLOT_ITEM_START; slot < INVENTORY_SLOT_ITEM_END; ++slot)
        recordSoulboundTool(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, slot));
    for (uint8 bagSlot = INVENTORY_SLOT_BAG_START; bagSlot < INVENTORY_SLOT_BAG_END; ++bagSlot)
    {
        Bag* bag = static_cast<Bag*>(bot->GetItemByPos(INVENTORY_SLOT_BAG_0, bagSlot));
        if (!bag)
            continue;
        for (uint32 i = 0; i < bag->GetBagSize(); ++i)
            recordSoulboundTool(bag->GetItemByPos(i));
    }
    return evalCtx;
}

namespace
{
CompanionItemDisposition::BotRole ActiveRoleForBot(Player* bot)
{
    if (PlayerbotAI::IsTank(bot))
        return CompanionItemDisposition::BotRole::TANK;
    if (PlayerbotAI::IsHeal(bot))
        return CompanionItemDisposition::BotRole::HEALER;
    if (PlayerbotAI::IsCaster(bot))
        return CompanionItemDisposition::BotRole::CASTER_DPS;
    return CompanionItemDisposition::BotRole::MELEE_DPS;
}

CompanionItemDisposition::AlternateRoleItemInfo BuildAltRoleInfo(Player* bot, Item* item, ItemTemplate const* proto,
                                                                 bool usable, uint32 equippedItemLevel)
{
    CompanionItemDisposition::AlternateRoleItemInfo info;
    info.playerClass = bot->getClass();
    info.activeRole = ActiveRoleForBot(bot);
    info.botLevel = bot->GetLevel();
    info.requiredLevel = proto->RequiredLevel;
    info.quality = proto->Quality;
    info.itemLevel = proto->ItemLevel;
    info.equippedItemLevel = equippedItemLevel;
    info.isEquipment = (proto->Class == ITEM_CLASS_ARMOR || proto->Class == ITEM_CLASS_WEAPON);
    info.isUsableByBotClass = usable;
    info.isSoulbound = item->IsSoulBound();
    info.isShield = CompanionBotMgr::IsShield(proto);
    info.isTwoHandWeapon = (proto->Class == ITEM_CLASS_WEAPON && proto->InventoryType == INVTYPE_2HWEAPON);

    bool hasInt = false;
    bool hasSpi = false;
    bool hasSta = false;
    bool hasAgi = false;
    for (uint8 i = 0; i < proto->StatsCount && i < MAX_ITEM_PROTO_STATS; ++i)
    {
        if (proto->ItemStat[i].ItemStatValue <= 0)
            continue;
        switch (proto->ItemStat[i].ItemStatType)
        {
            case ITEM_MOD_DEFENSE_SKILL_RATING:
            case ITEM_MOD_DODGE_RATING:
            case ITEM_MOD_PARRY_RATING:
            case ITEM_MOD_BLOCK_RATING:
            case ITEM_MOD_BLOCK_VALUE:
                info.hasTankStats = true;
                break;
            case ITEM_MOD_INTELLECT:
                hasInt = true;
                break;
            case ITEM_MOD_SPIRIT:
                hasSpi = true;
                break;
            case ITEM_MOD_SPELL_POWER:
            case ITEM_MOD_SPELL_HEALING_DONE:
            case ITEM_MOD_SPELL_DAMAGE_DONE:
            case ITEM_MOD_MANA_REGENERATION:
                info.hasHealerCasterStats = true;
                break;
            case ITEM_MOD_STRENGTH:
            case ITEM_MOD_ATTACK_POWER:
            case ITEM_MOD_CRIT_MELEE_RATING:
                info.hasMeleeStats = true;
                break;
            case ITEM_MOD_AGILITY:
                hasAgi = true;
                info.hasMeleeStats = true;
                break;
            case ITEM_MOD_STAMINA:
                hasSta = true;
                break;
            default:
                break;
        }
    }
    if (hasInt && hasSpi)
        info.hasHealerCasterStats = true;
    if (hasSta && hasAgi && proto->Class == ITEM_CLASS_ARMOR && proto->SubClass == ITEM_SUBCLASS_ARMOR_LEATHER)
        info.hasFeralTankStats = true;
    return info;
}

// #300: O(1) lookup against the precomputed per-slot best alternate-role map in InventoryEvalContext
// (config read once per batch in BuildInventoryEvalContext; zero O(N^2) bag rescan).
bool IsProtectedAlternateRoleGear(ItemTemplate const* proto, CompanionEvalContext::InventoryEvalContext const& evalCtx)
{
    if (!evalCtx.protectOffSpecGear || !proto)
        return false;
    auto it = evalCtx.bestAltRoleByInvType.find(static_cast<uint8>(proto->InventoryType));
    if (it == evalCtx.bestAltRoleByInvType.end())
        return false;
    return CompanionItemDisposition::IsSelectedAltRoleItem(proto->ItemId, proto->ItemLevel, it->second.second,
                                                           it->second.first);
}

// item entry -> ids of the quests that use it. Built once on first use; ids only, so a quest reload cannot dangle.
std::unordered_map<uint32, std::vector<uint32>> const& QuestsByItem()
{
    static std::unordered_map<uint32, std::vector<uint32>> const index = []
    {
        std::unordered_map<uint32, std::vector<uint32>> out;
        for (auto const& [id, quest] : sObjectMgr->GetQuestTemplates())
        {
            if (!quest)
                continue;
            auto add = [&out, questId = id](uint32 entry)
            {
                if (!entry)
                    return;
                auto& ids = out[entry];
                if (ids.empty() || ids.back() != questId)
                    ids.push_back(questId);
            };
            add(quest->GetSrcItemId());
            for (uint8 i = 0; i < QUEST_ITEM_OBJECTIVES_COUNT; ++i)
                add(quest->RequiredItemId[i]);
            for (uint8 i = 0; i < QUEST_SOURCE_ITEM_IDS_COUNT; ++i)
                add(quest->ItemDrop[i]);
        }
        return out;
    }();
    return index;
}
}  // namespace

bool CompanionBrain::IsNeededByActiveQuest(Player const* bot, uint32 entry)
{
    if (!bot || !entry)
        return false;
    for (uint16 slot = 0; slot < MAX_QUEST_LOG_SIZE; ++slot)
    {
        Quest const* q = sObjectMgr->GetQuestTemplate(bot->GetQuestSlotQuestId(slot));
        if (!q)
            continue;
        if (q->GetSrcItemId() == entry)
            return true;
        for (uint8 i = 0; i < QUEST_ITEM_OBJECTIVES_COUNT; ++i)
            if (q->RequiredItemId[i] == entry)
                return true;
        for (uint8 i = 0; i < QUEST_SOURCE_ITEM_IDS_COUNT; ++i)
            if (q->ItemDrop[i] == entry)
                return true;
    }
    return false;
}

bool CompanionBrain::IsOrphanedQuestItemForBot(Player const* bot, Item const* item)
{
    if (!bot || !item)
        return false;
    ItemTemplate const* proto = item->GetTemplate();
    if (!proto)
        return false;
    bool const isQuestItem = (proto->Class == ITEM_CLASS_QUEST || proto->Bonding == BIND_QUEST_ITEM);
    if (!isQuestItem)
        return false;

    CompanionItemDisposition::OrphanedQuestItemInput in;
    in.isQuestClassOrBinding = true;
    in.isEquipped = item->IsEquipped();
    in.isKeyOrSpecial = (proto->Class == ITEM_CLASS_KEY || proto->Quality >= ITEM_QUALITY_EPIC);
    in.startsUnrewardedQuest = (proto->StartQuest != 0 && !bot->GetQuestRewardStatus(proto->StartQuest));

    in.neededByActiveQuest = IsNeededByActiveQuest(bot, proto->ItemId);

    auto const& byItem = QuestsByItem();
    if (auto it = byItem.find(proto->ItemId); it != byItem.end())
    {
        for (uint32 const questId : it->second)
        {
            ++in.knownQuests;
            Quest const* q = sObjectMgr->GetQuestTemplate(questId);
            if (q && CompanionItemDisposition::IsQuestOverForBot(bot->GetQuestRewardStatus(questId), q->IsRepeatable(),
                                                                 q->GetQuestLevel(), static_cast<int32>(bot->GetLevel())))
                ++in.knownQuestsOver;
        }
    }
    return CompanionItemDisposition::IsOrphanedQuestItem(in);
}

CompanionBrain::ItemClass CompanionBrain::ClassifyItem(PlayerbotAI* botAI, Item* item,
                                                       CompanionEvalContext::InventoryEvalContext const* invCtx)
{
    if (!botAI || !item)
        return ItemClass::KEEP;
    ItemTemplate const* proto = item->GetTemplate();
    if (!proto)
        return ItemClass::KEEP;

    // Fast-path zero-cost core protections (hearthstone B13a, heirlooms, quest items, ammo/quivers, tabards).
    if (proto->ItemId == ITEM_HEARTHSTONE_ENTRY || proto->Quality == ITEM_QUALITY_HEIRLOOM)
        return ItemClass::KEEP;
    if (proto->Class == ITEM_CLASS_QUEST || proto->Bonding == BIND_QUEST_ITEM || proto->StartQuest != 0)
    {
        Player* const qBot = botAI->GetBot();
        if (qBot && IsOrphanedQuestItemForBot(qBot, item))
            return ItemClass::SELL;
        return ItemClass::KEEP;
    }
    if (proto->Class == ITEM_CLASS_PROJECTILE || proto->Class == ITEM_CLASS_QUIVER)
        return ItemClass::KEEP;
    if (proto->InventoryType == INVTYPE_TABARD)
        return ItemClass::KEEP;

    Player* const bot = botAI->GetBot();
    if (!bot)
        return ItemClass::KEEP;

    // Issue #45: Reuse caller's immutable per-batch inventory context only when valid for this exact bot.
    uint32 const botLow = bot->GetGUID().GetCounter();
    CompanionEvalContext::InventoryEvalContext localCtx;
    CompanionEvalContext::InventoryEvalContext const* ctx =
        (invCtx && invCtx->IsValidForBot(botLow)) ? invCtx : nullptr;
    if (!ctx)
    {
        localCtx = BuildInventoryEvalContext(bot);
        ctx = &localCtx;
    }
    bool const bagsTight = ctx->BagsTight();

    // Issue #40: Centralized item-instance protection & precedence contract:
    //   ambiguous fail-closed > owner/core protected > active commitments > current/future gear > ordinary.
    CompanionItemDisposition::ItemContext dctx;
    dctx.itemEntry = proto->ItemId;
    dctx.count = item->GetCount();
    dctx.botLevel = bot->GetLevel();
    dctx.requiredLevel = proto->RequiredLevel;
    dctx.quality = proto->Quality;
    dctx.permEnchantId = item->GetEnchantmentId(PERM_ENCHANTMENT_SLOT);
    dctx.isEquipment = (proto->Class == ITEM_CLASS_ARMOR || proto->Class == ITEM_CLASS_WEAPON);
    bool const isDupSoulboundTool =
        IsProfessionTool(proto) && item->IsSoulBound() && proto->Stackable == 1 &&
        proto->Quality != ITEM_QUALITY_HEIRLOOM && proto->Class != ITEM_CLASS_QUEST &&
        item->GetEnchantmentId(PERM_ENCHANTMENT_SLOT) == 0 &&
        ctx->IsDuplicateSoulboundTool(proto->ItemId, item->GetGUID().GetRawValue());
    dctx.isProfessionTool = IsProfessionTool(proto) && !isDupSoulboundTool;
    dctx.isSoulbound = item->IsSoulBound();
    dctx.isBopTradable = item->IsBOPTradable();
    dctx.isRefundable = item->IsRefundable();
    dctx.isOwnerProtected = CompanionClass::IsKeepItem(bot, proto->ItemId);
    dctx.isNeededTankShield = ctx->tankKeepsShield && CompanionBotMgr::IsShield(proto);
    dctx.isUsableByBotClass = dctx.isEquipment &&
                              (sCompanionBotMgr.ArmorTypeAllowed(bot, proto) || sCompanionBotMgr.CanEquip(bot, proto)) &&
                              (proto->Class != ITEM_CLASS_WEAPON || bot->CanUseItem(proto) == EQUIP_ERR_OK ||
                               proto->RequiredLevel > bot->GetLevel());
    dctx.isAlternateRoleGear =
        dctx.isEquipment && dctx.quality >= CompanionItemDisposition::QUALITY_UNCOMMON && dctx.isUsableByBotClass &&
        IsProtectedAlternateRoleGear(proto, *ctx);
    dctx.isGuildBankTransferable = CompanionLife::IsGuildBankTransferable(proto);
    uint32 const low = bot->GetGUID().GetCounter();
    dctx.isPendingOrderDelivery = CompanionLife::HasPendingDeliveryFor(low, proto->ItemId);
    dctx.pendingDeliveryIsBankRouted = dctx.isPendingOrderDelivery && CompanionLife::PendingDeliveryIsBankRouted(low, proto->ItemId);
    dctx.isReceivedByMail = CompanionLife::ReceivedByMail(low, proto->ItemId);
    dctx.isCommissionedGear = CompanionLife::GearForRequester(low, proto->ItemId);
    dctx.isWantedOrderMat = CompanionLife::WantsMats(low, proto->ItemId);
    dctx.isPlannedCraftMat = CompanionCraft::IsPlannedMaterial(low, proto->ItemId);
    dctx.bagsTight = bagsTight;
    dctx.ambiguousState = (item->GetOwnerGUID() != bot->GetGUID());

    auto const protection = CompanionItemDisposition::EvaluateProtection(dctx);
    if (protection.action == CompanionItemDisposition::DispositionAction::KEEP)
        return ItemClass::KEEP;
    if (protection.action == CompanionItemDisposition::DispositionAction::BANK)
        return ItemClass::BANK;
    if (protection.action == CompanionItemDisposition::DispositionAction::STASH)
        return ItemClass::STASH;

    // A glyph this companion can still socket stays with it.
    if (proto->Class == ITEM_CLASS_GLYPH && GlyphSlotFor(bot, proto) >= 0)
        return ItemClass::KEEP;
    // Protect containers UNLESS the companion already has 4 larger general bags equipped (sell obsolete small bags).
    if (proto->Class == ITEM_CLASS_CONTAINER)
    {
        if (proto->SubClass == ITEM_SUBCLASS_CONTAINER && proto->SellPrice > 0 &&
            ctx->IsObsoleteGeneralBag(proto->ContainerSlots))
            return ItemClass::SELL;
        return ItemClass::KEEP;
    }
    // A recipe this companion can learn now stays until it is used (it is otherwise banked or sold).
    if (proto->Class == ITEM_CLASS_RECIPE && botAI->IsCompanion() &&
        bot->BotCanUseItem(proto) == EQUIP_ERR_OK)
        for (auto const& spell : proto->Spells)
            if (spell.SpellTrigger == ITEM_SPELLTRIGGER_LEARN_SPELL_ID && spell.SpellId > 0 &&
                !bot->HasSpell(static_cast<uint32>(spell.SpellId)))
                return ItemClass::KEEP;
    // A rogue's poisons are bought for use, never sold or banked.
    if (bot->getClass() == CLASS_ROGUE && proto->Class == ITEM_CLASS_CONSUMABLE &&
        (CompanionPoison::IsRank(proto->Name1, CompanionPoison::INSTANT) ||
         CompanionPoison::IsRank(proto->Name1, CompanionPoison::DEADLY)))
        return ItemClass::KEEP;

    // Non-mana classes (Warrior, Rogue, Death Knight) never need drinks: sell them instead of wasting bag slots.
    if (bot && bot->getPowerType() != POWER_MANA && proto->Class == ITEM_CLASS_CONSUMABLE &&
        proto->SubClass == ITEM_SUBCLASS_FOOD && proto->Spells[0].SpellCategory == 59 && proto->SellPrice > 0)
        return ItemClass::SELL;

    // Excess raw cooking meats (non-bank-wanted ITEM_SUBCLASS_MEAT): keep at most 1 full stack in bags
    // for Cooking skill-ups and sell surplus stacks so 20+ stacks of Boar Meat / Small Egg don't jam bags/bank.
    bool const isExcessCookingMeat = CompanionItemDisposition::ShouldSellExcessCookingMeat(
        proto->Class, proto->SubClass, proto->Quality, proto->SellPrice, IsBankWantedItem(proto),
        bot->GetItemCount(proto->ItemId, false), proto->GetMaxStackSize(), item->GetCount());
    if (isExcessCookingMeat && !IsNeededByActiveQuest(bot, proto->ItemId))
        return ItemClass::SELL;

    // Craft.KeepReagents (companions): a reagent of a known craft recipe that is not at its skill cap (ore for a smelt,
    // bars and stone for a blacksmith recipe) is not sold or banked, whatever the usage value says.
    // When bags are nearly full (<=2 free slots), only protect actual bank-wanted/leveling-guide mats so low-level
    // cooking scraps (e.g. spider legs, eggs, meats) don't deadlock quest turn-ins.
    if (botAI->IsCompanion() && CompanionCraft::Option("AiPlayerbot.Companion.Craft.KeepReagents", 1.0f) > 0.5f &&
        CompanionCraft::IsKnownReagent(bot, proto->ItemId))
    {
        if (!bagsTight || IsBankWantedItem(proto))
            return ItemClass::KEEP;
    }
    // Phase 2 (Craft.Enabled): food and bandages are kept up to Craft.KeepStacks stacks. With Bank.StrictPolicy=1,
    // excess or badly outdated low-level food/drinks are SOLD to vendors rather than clogging bags/guild bank.
    if (proto->Class == ITEM_CLASS_CONSUMABLE &&
        (proto->SubClass == ITEM_SUBCLASS_FOOD || proto->SubClass == ITEM_SUBCLASS_BANDAGE) &&
        CompanionCraft::AreaEnabled("Craft"))
    {
        if (bot && proto->SubClass == ITEM_SUBCLASS_FOOD && !IsRequestedMat(proto->ItemId) &&
            proto->SellPrice > 0 && bot->GetLevel() >= 18 &&
            static_cast<uint32>(proto->RequiredLevel) + 12 < bot->GetLevel())
        {
            bool wantedConsumable = false;
            for (auto const& [wEntry, wCount] : CompanionClass::WantedConsumables(bot))
            {
                if (wEntry == proto->ItemId && wCount > 0)
                {
                    wantedConsumable = true;
                    break;
                }
            }
            if (!wantedConsumable)
                return ItemClass::SELL;
        }
        if (!CompanionCraft::OverKeepStacks(bot, proto))
            return ItemClass::KEEP;
        if (sPlayerbotAIConfig.companionBankStrictPolicy && !IsRequestedMat(proto->ItemId))
            return proto->SellPrice > 0 ? ItemClass::SELL : ItemClass::KEEP;
        return !item->IsSoulBound() ? ItemClass::BANK : ItemClass::KEEP;
    }

    // 6: usage. The qualifier carries the random property so enchanted equipment is judged with its stats.
    std::string const qualifier =
        std::to_string(proto->ItemId) + "," + std::to_string(item->GetItemRandomPropertyId());
    ItemUsage const usage = botAI->GetAiObjectContext()->GetValue<ItemUsage>("item usage", qualifier)->Get();
    if (usage == ITEM_USAGE_EQUIP || usage == ITEM_USAGE_REPLACE || usage == ITEM_USAGE_QUEST ||
        usage == ITEM_USAGE_KEEP || usage == ITEM_USAGE_AMMO || usage == ITEM_USAGE_GUILD_TASK)
        return ItemClass::KEEP;
    if (usage == ITEM_USAGE_SKILL || usage == ITEM_USAGE_USE)
    {
        // Never hoard white non-upgrade skill-up armor/weapons (e.g. Handstitched Leather Boots, Linen Cloak,
        // Copper Chain Pants) once EvaluateProtection and EQUIP/REPLACE already cleared them.
        if (CompanionItemDisposition::ShouldSellNonUpgradeWhiteGear(
                proto->Quality, proto->Class == ITEM_CLASS_ARMOR || proto->Class == ITEM_CLASS_WEAPON,
                proto->SellPrice, IsBankWantedItem(proto)) &&
            !IsNeededByActiveQuest(bot, proto->ItemId))
            return ItemClass::SELL;
        // When bags are almost full, release ordinary white non-guide drops (common meats/starter weapons) so the
        // sell duty can actually clear bag space.
        if (!bagsTight || proto->Quality >= ITEM_QUALITY_UNCOMMON || proto->SellPrice == 0 ||
            IsBankWantedItem(proto) ||
            (proto->Class == ITEM_CLASS_CONSUMABLE &&
             (proto->SubClass == ITEM_SUBCLASS_FOOD || proto->SubClass == ITEM_SUBCLASS_BANDAGE ||
              proto->SubClass == ITEM_SUBCLASS_POTION)))
            return ItemClass::KEEP;
        return IsStorableSupply(proto) ? ItemClass::STASH : ItemClass::SELL;
    }

    // 7-8: SELL. SellPrice > 0 is required, otherwise the vendor will not take it and it stays in the bags.
    if (proto->Quality == ITEM_QUALITY_POOR && proto->SellPrice > 0)
        return ItemClass::SELL;
    // White non-upgrade armor/weapons (skill-up crafts & starter drops) always sell instead of clogging bags.
    if (CompanionItemDisposition::ShouldSellNonUpgradeWhiteGear(
            proto->Quality, proto->Class == ITEM_CLASS_ARMOR || proto->Class == ITEM_CLASS_WEAPON,
            proto->SellPrice, IsBankWantedItem(proto)) &&
            !IsNeededByActiveQuest(bot, proto->ItemId))
        return ItemClass::SELL;
    // Raw materials are never sold: they go on to the bank or storage rules below.
    if (proto->Quality == ITEM_QUALITY_NORMAL && proto->SellPrice > 0 && !IsStorableSupply(proto) &&
        usage == ITEM_USAGE_VENDOR)
        return ItemClass::SELL;

    // 9: food, drink and bandages stay with the companion.
    bool const consumable = proto->Class == ITEM_CLASS_CONSUMABLE;
    if (consumable && (proto->SubClass == ITEM_SUBCLASS_FOOD || proto->SubClass == ITEM_SUBCLASS_BANDAGE))
        return ItemClass::KEEP;

    // 10: a soulbound item cannot be deposited in the guild bank. Sell non-upgrade soulbound gear
    // (heuristics above already protected heirlooms, tools, and EQUIP/REPLACE upgrades!) so old
    // quest rewards & dungeon drops never fill bags to 100/112 and deadlock crafting/milling.
    // NEVER sell BoP-tradeable dungeon loot, refundable items, or gear above the bot's current level.
    if (item->IsSoulBound())
    {
        if (!item->IsBOPTradable() && !item->IsRefundable() &&
            (!bot || proto->RequiredLevel <= bot->GetLevel()) &&
            (proto->Class == ITEM_CLASS_ARMOR || proto->Class == ITEM_CLASS_WEAPON) &&
            proto->Quality <= ITEM_QUALITY_RARE && proto->SellPrice > 0)
            return ItemClass::SELL;
        return ItemClass::KEEP;
    }

    // 11-13: BANK, unless strict bank policy rejects non-guide clutter (then SELL) or the guild bank already holds
    // BankMaxStacks stacks (or requested minCount) of the item.
    if (IsBankWantedItem(proto))
    {
        uint32 const guildId = botAI->GetBot()->GetGuildId();
        uint32 reqMin = 0;
        bool const requested = IsRequestedMat(proto->ItemId, &reqMin);
        uint64 limit = static_cast<uint64>(BankMaxStacks()) * std::max<uint32>(1, proto->GetMaxStackSize());
        if (proto->Class == ITEM_CLASS_RECIPE)
            limit = 1;
        if (requested && reqMin > limit)
            limit = reqMin;
        if (guildId && CompanionDuty::BankStock(guildId, proto->ItemId) >= limit)
            return ItemClass::STASH;   // the guild bank has enough: the surplus is stored, never sold
        return ItemClass::BANK;
    }

    // Strict policy: vendor non-guide white trade goods and low-quality BoE gear instead of hoarding them.
    if (sPlayerbotAIConfig.companionBankStrictPolicy && proto->SellPrice > 0)
    {
        if (proto->Class == ITEM_CLASS_TRADE_GOODS && proto->Quality <= ITEM_QUALITY_NORMAL)
            return ItemClass::STASH;
        if ((proto->Class == ITEM_CLASS_ARMOR || proto->Class == ITEM_CLASS_WEAPON) &&
            proto->Quality >= ITEM_QUALITY_UNCOMMON && proto->Bonding == BIND_WHEN_EQUIPPED)
        {
            // If Disenchant is enabled and this bot is an enchanter who can DE an obsolete/duplicate green BoE,
            // classify as SELL so CompanionCraft::FindDisenchantTarget disenchants it directly in-bag (no ping-pong).
            if (bot && proto->Quality == ITEM_QUALITY_UNCOMMON && CompanionCraft::DisenchantEnabled() &&
                bot->HasSkill(SKILL_ENCHANTING))
            {
                CompanionEnchantLogic::BoEDisenchantRouteInput deIn;
                deIn.featureEnabled = true;
                deIn.isArmorOrWeapon = true;
                deIn.quality = proto->Quality;
                deIn.isBoE = true;
                deIn.isEquipped = item->IsEquipped();
                deIn.isQuestItem = (proto->StartQuest != 0 || proto->Bonding == BIND_QUEST_ITEM);
                deIn.isProtected = !protection.allowDisenchant;
                deIn.isPlannedMaterial = dctx.isPlannedCraftMat;
                deIn.permEnchantId = item->GetEnchantmentId(PERM_ENCHANTMENT_SLOT);
                deIn.maxCount = proto->MaxCount;
                deIn.disenchantId = proto->DisenchantID;
                deIn.requiredLevel = proto->RequiredLevel;
                deIn.guildBankStock = bot->GetGuildId() ? CompanionDuty::BankStock(bot->GetGuildId(), proto->ItemId) : 0u;
                deIn.senderCanDisenchant =
                    (bot->GetSkillValue(SKILL_ENCHANTING) >= static_cast<uint32>(proto->RequiredDisenchantSkill));
                if (CompanionEnchantLogic::DecideBoEDisenchantRoute(deIn) ==
                    CompanionEnchantLogic::BoEDisenchantRoute::DisenchantSelf)
                    return ItemClass::SELL;
            }
            return ItemClass::STASH;   // tradable gear another companion may grow into
        }
    }

    // 14: default.
    return ItemClass::KEEP;
}

bool CompanionBrain::WouldStash(ItemTemplate const* proto)
{
    if (!IsStorableSupply(proto))
        return false;
    // Strict policy stores white-or-lower trade goods and any surplus of a bank-wanted supply (see ClassifyItem);
    // other rarer supplies stay in the guild bank.
    return !sPlayerbotAIConfig.companionBankStrictPolicy || IsBankWantedItem(proto) ||
           (proto->SellPrice > 0 && proto->Class == ITEM_CLASS_TRADE_GOODS && proto->Quality <= ITEM_QUALITY_NORMAL);
}

bool CompanionBrain::IsStorableSupply(ItemTemplate const* proto)
{
    return proto && (proto->Class == ITEM_CLASS_TRADE_GOODS || proto->Class == ITEM_CLASS_GEM ||
                     proto->Class == ITEM_CLASS_REAGENT);
}

bool CompanionBrain::IsProfessionTool(ItemTemplate const* proto)
{
    if (proto->TotemCategory != 0)
        return true;
    return proto->Class == ITEM_CLASS_WEAPON &&
           (proto->SubClass == ITEM_SUBCLASS_WEAPON_MISC || proto->SubClass == ITEM_SUBCLASS_WEAPON_FISHING_POLE);
}

void CompanionBrain::Update(uint32 elapsed)
{
    if (!_defaultsLoaded)
        LoadDefaults();

    // Issue #12: Record world tick duration (ms) and sample host/server telemetry on the world thread.
    gTickRing.Record(elapsed);
    if (CoopEnabled())
    {
        EnsureHysteresisLoaded();
        gTelemetrySampleTimer += elapsed;
        if (gTelemetrySampleTimer >= COOP_TELEMETRY_SAMPLE_MS)
        {
            gTelemetrySampleTimer = 0;
            SampleCoopHostTelemetry(static_cast<uint32>(GameTime::GetGameTime().count()));
        }
        FlushHysteresisPersistenceOnWorldThread();
    }

    FlushCoopGroupMutations();

    // Issue #20 (P1-9): Drive cooperative LFG join/leave/confirmed-queue/deferred-proposal lifecycle exclusively on
    // the world thread every 2s (ZERO map-thread sLFGMgr calls; ZERO work when coop is OFF and nothing is tracked!).
    gCoopLfgTickTimer += elapsed;
    if (gCoopLfgTickTimer >= COOP_LFG_TICK_MS)
    {
        gCoopLfgTickTimer = 0;
        TickCoopLfgOnWorldThread();
    }

    _timer += elapsed;
    _proposalTimer += elapsed;
    if (!_weightsLoaded || _timer >= WEIGHT_REFRESH_MS)
    {
        _timer = 0;
        _weightsLoaded = true;
        ReloadWeights();
        ReloadBankRequests();
        _proposalTimer = 0;
        ReloadProposals();
        ReloadCoopMemberships();
        return;
    }
    if (_proposalTimer >= PROPOSAL_REFRESH_MS)
    {
        _proposalTimer = 0;
        ReloadProposals();
        ReloadCoopMemberships();
        ProcessChatOutbox();
    }
}

bool CompanionBrain::IsLevelingGuideMat(uint32 entry)
{
    return LevelingGuideMats().count(entry) > 0;
}

void CompanionBrain::ProcessChatOutbox()
{
    // Kill switch: stops all delivery immediately when 0 (default OFF).
    if (!sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.ChatOutbox.Enabled", false, false))
        return;

    if (!gChatOutboxTableChecked)
    {
        gChatOutboxTableChecked = true;
        QueryResult tbl = CharacterDatabase.Query("SHOW TABLES LIKE 'companion_chat_outbox'");
        gChatOutboxTablePresent = (tbl != nullptr);
        if (!gChatOutboxTablePresent)
            LOG_INFO("playerbots", "Companion chat outbox: companion_chat_outbox table absent, skipping");
    }
    if (!gChatOutboxTablePresent)
        return;

    uint32 const nowSec = static_cast<uint32>(GameTime::GetGameTime().count());
    CharacterDatabase.Execute(
        "UPDATE companion_chat_outbox SET status = 'expired', fail_reason = 'ttl_expired' "
        "WHERE status = 'queued' AND expires_at <= {}",
        nowSec);

    QueryResult rows = CharacterDatabase.Query(
        "SELECT id, sender_guid, channel, target_guid, subject, body, use_case "
        "FROM companion_chat_outbox "
        "WHERE status = 'queued' AND expires_at > {} "
        "ORDER BY id ASC LIMIT 3",
        nowSec);
    if (!rows)
        return;

    // Defaults (owner decision 2026-12-14): guild channel only, adult audience unless ChildModeAll or ChildAccounts is set.
    bool const childModeAll =
        sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.ChatOutbox.ChildModeAll", false, false);
    bool const allowWhisper =
        sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.ChatOutbox.AllowWhisper", false, false);
    bool const allowMail =
        sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.ChatOutbox.AllowMail", false, false);
    std::string const allowedRecipientsCsv =
        sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.ChatOutbox.AllowedRecipients", "", false);
    std::string const childAccountsCsv =
        sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.ChatOutbox.ChildAccounts", "", false);

    auto parseLowerSet = [](std::string const& csv) {
        std::unordered_set<std::string> out;
        std::stringstream ss(csv);
        std::string tok;
        while (std::getline(ss, tok, ','))
        {
            std::string clean;
            for (unsigned char ch : tok)
                if (!std::isspace(ch))
                    clean.push_back(static_cast<char>(std::tolower(ch)));
            if (!clean.empty())
                out.insert(clean);
        }
        return out;
    };
    auto const allowedRecipients = parseLowerSet(allowedRecipientsCsv);
    auto const childAccounts = parseLowerSet(childAccountsCsv);

    // Build forbidden player/child character names so child-audience messages never address a player by name.
    std::vector<std::string> forbiddenNames;
    forbiddenNames.reserve(childAccounts.size() + 4);
    for (std::string const& nm : childAccounts)
        forbiddenNames.push_back(nm);
    for (auto const& [guid, pl] : ObjectAccessor::GetPlayers())
    {
        if (!pl || !pl->IsInWorld() || sCompanionBotMgr.IsCompanion(pl))
            continue;
        std::string lowName;
        for (unsigned char ch : pl->GetName())
            lowName.push_back(static_cast<char>(std::tolower(ch)));
        if (!lowName.empty() && childAccounts.count(lowName) == 0)
            forbiddenNames.push_back(lowName);
    }

    auto isRecipientAllowed = [&](Player const* target) -> bool {
        if (!target)
            return false;
        std::string lowName;
        for (unsigned char ch : target->GetName())
            lowName.push_back(static_cast<char>(std::tolower(ch)));
        if (!allowedRecipients.empty())
            return allowedRecipients.count(lowName) > 0;
        // Default: only configured owners may receive whispers/mail when no explicit allowlist is set.
        return sCompanionBotMgr.FindOwnerOnline() == target;
    };

    auto anyChildOnline = [&]() -> bool {
        if (childModeAll)
            return true;
        if (childAccounts.empty())
            return false;
        for (auto const& [guid, pl] : ObjectAccessor::GetPlayers())
        {
            if (!pl || !pl->IsInWorld() || sCompanionBotMgr.IsCompanion(pl))
                continue;
            std::string lowName;
            for (unsigned char ch : pl->GetName())
                lowName.push_back(static_cast<char>(std::tolower(ch)));
            if (childAccounts.count(lowName) > 0)
                return true;
        }
        return false;
    };

    CompanionChatFilter::Audience const guildAudience =
        anyChildOnline() ? CompanionChatFilter::Audience::CHILD : CompanionChatFilter::Audience::ADULT;

    auto audienceForRecipient = [&](Player const* target) -> CompanionChatFilter::Audience {
        if (childModeAll)
            return CompanionChatFilter::Audience::CHILD;
        if (childAccounts.empty() || !target)
            return CompanionChatFilter::Audience::ADULT;
        std::string lowName;
        for (unsigned char ch : target->GetName())
            lowName.push_back(static_cast<char>(std::tolower(ch)));
        return childAccounts.count(lowName) > 0 ? CompanionChatFilter::Audience::CHILD
                                                : CompanionChatFilter::Audience::ADULT;
    };

    auto markRow = [&](uint64 id, char const* st, char const* reason) {
        CharacterDatabase.Execute(
            "UPDATE companion_chat_outbox SET status = '{}', sent_at = {}, fail_reason = '{}' WHERE id = {}",
            st, (std::string(st) == "sent" ? nowSec : 0u), reason, id);
    };

    do
    {
        Field* f = rows->Fetch();
        uint64 const id = f[0].Get<uint64>();
        uint32 const senderGuid = f[1].Get<uint32>();
        std::string const channel = f[2].Get<std::string>();
        uint32 const targetGuid = f[3].Get<uint32>();
        std::string const subject = f[4].Get<std::string>();
        std::string const body = f[5].Get<std::string>();

        Player* sender = ObjectAccessor::FindPlayerByLowGUID(senderGuid);
        if (!sender || !sender->IsInWorld() || !sCompanionBotMgr.IsCompanion(sender))
        {
            markRow(id, "skipped", "sender_offline");
            continue;
        }
        PlayerbotAI* botAI = PlayerbotsMgr::instance().GetPlayerbotAI(sender);
        if (!botAI)
        {
            markRow(id, "skipped", "no_bot_ai");
            continue;
        }

        if (channel == "guild")
        {
            // Consumer independently enforces hard safety filter (never trusts producer).
            auto const filt = CompanionChatFilter::CheckMessage(body, guildAudience, forbiddenNames);
            if (!filt.allowed)
            {
                markRow(id, "rejected", filt.reason);
                continue;
            }
            if (!sender->IsAlive() || sender->IsInCombat())
            {
                markRow(id, "skipped", "sender_busy");
                continue;
            }
            if (!sCompanionBotMgr.FindOwnerOnline() && !sCompanionBotMgr.FindOwnerOnlineFor(sender))
            {
                markRow(id, "skipped", "no_owner_online");
                continue;
            }
            // Mark sent BEFORE dispatching so a crash can never double-send.
            markRow(id, "sent", "");
            botAI->SayToGuild(body);
            LOG_INFO("playerbots", "[CompanionChat] {} sent guild message id={}", sender->GetName(), id);
        }
        else if (channel == "whisper")
        {
            if (!allowWhisper)
            {
                markRow(id, "rejected", "whisper_disabled");
                continue;
            }
            if (!sender->IsAlive() || sender->IsInCombat())
            {
                markRow(id, "skipped", "sender_busy");
                continue;
            }
            Player* target = targetGuid ? ObjectAccessor::FindPlayerByLowGUID(targetGuid) : nullptr;
            if (!target || !target->IsInWorld())
            {
                markRow(id, "skipped", "target_offline");
                continue;
            }
            if (!isRecipientAllowed(target))
            {
                markRow(id, "rejected", "recipient_not_allowed");
                continue;
            }
            auto const filt = CompanionChatFilter::CheckMessage(body, audienceForRecipient(target), forbiddenNames);
            if (!filt.allowed)
            {
                markRow(id, "rejected", filt.reason);
                continue;
            }
            markRow(id, "sent", "");
            botAI->Whisper(body, target->GetName());
            LOG_INFO("playerbots", "[CompanionChat] {} whispered {} id={}", sender->GetName(), target->GetName(), id);
        }
        else if (channel == "mail")
        {
            if (!allowMail)
            {
                markRow(id, "rejected", "mail_disabled");
                continue;
            }
            Player* target = targetGuid ? ObjectAccessor::FindPlayerByLowGUID(targetGuid) : nullptr;
            if (!target || !target->IsInWorld())
            {
                markRow(id, "skipped", "target_offline");
                continue;
            }
            if (!isRecipientAllowed(target))
            {
                markRow(id, "rejected", "recipient_not_allowed");
                continue;
            }
            CompanionChatFilter::Audience const recAudience = audienceForRecipient(target);
            auto const filt = CompanionChatFilter::CheckMessage(body, recAudience, forbiddenNames);
            if (!filt.allowed)
            {
                markRow(id, "rejected", filt.reason);
                continue;
            }
            auto const subjFilt =
                subject.empty() ? CompanionChatFilter::FilterResult{true, ""}
                                : CompanionChatFilter::CheckMessage(subject, recAudience, forbiddenNames);
            if (!subjFilt.allowed)
            {
                markRow(id, "rejected", subjFilt.reason);
                continue;
            }
            markRow(id, "sent", "");
            CharacterDatabaseTransaction trans = CharacterDatabase.BeginTransaction();
            MailDraft draft(subject.empty() ? "A note from a guildmate" : subject, body);
            draft.SendMailTo(trans, MailReceiver(target, targetGuid), MailSender(sender));
            CharacterDatabase.CommitTransaction(trans);
            LOG_INFO("playerbots", "[CompanionChat] {} sent mail note id={} to {}", sender->GetName(), id,
                     target->GetName());
        }
        else
        {
            markRow(id, "rejected", "unknown_channel");
        }
    } while (rows->NextRow());
}

bool CompanionBrain::IsRequestedMat(uint32 entry, uint32* outMinCount)
{
    std::lock_guard<std::mutex> lock(gBankReqMutex);
    auto it = gBankRequests.find(entry);
    if (it == gBankRequests.end())
        return false;
    if (outMinCount)
        *outMinCount = it->second.minCount;
    return true;
}

bool CompanionBrain::IsSingleStackEnhancement(ItemTemplate const* proto)
{
    if (!proto || proto->Class != ITEM_CLASS_CONSUMABLE)
        return false;
    if (proto->SubClass == ITEM_SUBCLASS_ITEM_ENHANCEMENT)
        return true;
    if (proto->SubClass != ITEM_SUBCLASS_CONSUMABLE_OTHER)
        return false;
    std::string lower = proto->Name1;
    std::transform(lower.begin(), lower.end(), lower.begin(),
                   [](unsigned char c) { return static_cast<char>(std::tolower(c)); });
    return lower.find("sharpening stone") != std::string::npos ||
           lower.find("weightstone") != std::string::npos ||
           lower.find("wizard oil") != std::string::npos ||
           lower.find("mana oil") != std::string::npos;
}

bool CompanionBrain::IsBankWantedItem(ItemTemplate const* proto)
{
    if (!proto)
        return false;
    if (IsRequestedMat(proto->ItemId))
        return true;

    bool const strict = sPlayerbotAIConfig.companionBankStrictPolicy;
    if (proto->Class == ITEM_CLASS_GEM)
        return true;
    if (proto->Class == ITEM_CLASS_TRADE_GOODS)
        return !strict || IsLevelingGuideMat(proto->ItemId);
    if (proto->Class == ITEM_CLASS_RECIPE && proto->Bonding != BIND_WHEN_PICKED_UP)
        return true;
    if (proto->Class == ITEM_CLASS_CONSUMABLE)
    {
        if (proto->SubClass == ITEM_SUBCLASS_POTION || proto->SubClass == ITEM_SUBCLASS_ELIXIR ||
            proto->SubClass == ITEM_SUBCLASS_FLASK)
            return true;
        // Sharpening stones, weightstones, weapon oils, and armor kits only (strictly excludes
        // healthstones, fishing lures, magic dust/candles, basilisk spines, fireworks, and novelties).
        if (IsSingleStackEnhancement(proto))
            return true;
        return !strict && (proto->SubClass == ITEM_SUBCLASS_FOOD || proto->SubClass == ITEM_SUBCLASS_BANDAGE);
    }
    if ((proto->Class == ITEM_CLASS_ARMOR || proto->Class == ITEM_CLASS_WEAPON) &&
        proto->Bonding == BIND_WHEN_EQUIPPED)
    {
        uint32 const minQ = strict ? sPlayerbotAIConfig.companionBankMinBoeQuality : ITEM_QUALITY_UNCOMMON;
        return proto->Quality >= minQ;
    }
    return false;
}

uint8 CompanionBrain::PreferredBankTab(ItemTemplate const* proto, uint8 tabCount)
{
    if (!proto || tabCount < 2)
        return 0;
    // Tab 0: Profession leveling mats, gems, and explicitly requested mats.
    // Tab 1: Combat consumables (potions/elixirs/flasks), recipes/plans/patterns, and BoE gear.
    if (proto->Class == ITEM_CLASS_TRADE_GOODS || proto->Class == ITEM_CLASS_GEM || IsRequestedMat(proto->ItemId))
        return 0;
    return 1;
}

void CompanionBrain::ReloadBankRequests()
{
    QueryResult probe = CharacterDatabase.Query(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
        "AND table_name = 'companion_bank_requests'");
    if (!probe || probe->Fetch()[0].Get<uint64>() == 0)
    {
        if (!gBankReqMissingLogged)
        {
            gBankReqMissingLogged = true;
            LOG_WARN("playerbots", "Companion bank requests: table companion_bank_requests is missing");
        }
        std::lock_guard<std::mutex> lock(gBankReqMutex);
        gBankRequests.clear();
        return;
    }

    std::unordered_map<uint32, BankRequest> rows;
    QueryResult result = CharacterDatabase.Query(
        "SELECT `item_entry`, `requested_by`, `min_count`, `note` FROM `companion_bank_requests`");
    if (result)
    {
        do
        {
            Field* fields = result->Fetch();
            BankRequest req;
            req.itemEntry = fields[0].Get<uint32>();
            req.requestedBy = fields[1].Get<std::string>();
            req.minCount = fields[2].Get<uint32>();
            req.note = fields[3].Get<std::string>();
            rows[req.itemEntry] = std::move(req);
        } while (result->NextRow());
    }

    std::lock_guard<std::mutex> lock(gBankReqMutex);
    gBankRequests.swap(rows);
}

std::vector<CompanionBrain::BankRequest> CompanionBrain::ListBankRequests()
{
    std::lock_guard<std::mutex> lock(gBankReqMutex);
    std::vector<BankRequest> out;
    out.reserve(gBankRequests.size());
    for (auto const& [entry, req] : gBankRequests)
        out.push_back(req);
    std::sort(out.begin(), out.end(), [](BankRequest const& a, BankRequest const& b) { return a.itemEntry < b.itemEntry; });
    return out;
}

void CompanionBrain::UpsertBankRequest(BankRequest const& req)
{
    std::lock_guard<std::mutex> lock(gBankReqMutex);
    gBankRequests[req.itemEntry] = req;
}

void CompanionBrain::RemoveBankRequest(uint32 itemEntry)
{
    std::lock_guard<std::mutex> lock(gBankReqMutex);
    gBankRequests.erase(itemEntry);
}

void CompanionBrain::LoadDefaults()
{
    _defaultsLoaded = true;
    // Non-finite or negative config values fall back to the code default.
    auto read = [](char const* option, float fallback)
    {
        float value = sConfigMgr->GetOption<float>(option, fallback);
        return std::isfinite(value) && value >= 0.0f ? value : fallback;
    };

    std::lock_guard<std::mutex> lock(_weightMutex);
    _dutyDefaults["sell"] = read("AiPlayerbot.Companion.Weight.Sell", 1.0f);
    _dutyDefaults["repair"] = read("AiPlayerbot.Companion.Weight.Repair", 1.0f);
    _dutyDefaults["bank"] = read("AiPlayerbot.Companion.Weight.Bank", 1.0f);
    _dutyDefaults["train"] = read("AiPlayerbot.Companion.Weight.Train", 1.0f);
    _dutyDefaults["craft"] = read("AiPlayerbot.Companion.Weight.Craft", 1.0f);
    _dutyDefaults["fish"] = read("AiPlayerbot.Companion.Weight.Fish", 1.0f);
    _dutyDefaults["gather"] = read("AiPlayerbot.Companion.Weight.Gather", 1.0f);
    _dutyDefaults["travel"] = read("AiPlayerbot.Companion.Weight.Travel", 1.0f);
    _dutyDefaults["switch_margin"] = read("AiPlayerbot.Companion.Weight.SwitchMargin", 20.0f);
    _dutyDefaults["activity"] = read("AiPlayerbot.Companion.Weight.Activity", 30.0f);
    _withdrawCapStacks.store(std::max(1u, sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Bank.WithdrawCap", 1u)));
    _bankMaxStacks.store(std::max(1u, sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Bank.MaxStacksPerItem", 3u)));
    float range = sConfigMgr->GetOption<float>("AiPlayerbot.Companion.Duty.SearchRange", 300.0f);
    _searchRange.store(std::isfinite(range) && range > 0.0f ? range : 300.0f);
}

uint32 CompanionBrain::WithdrawCapStacks()
{
    return _withdrawCapStacks.load();
}

uint32 CompanionBrain::BankMaxStacks()
{
    return _bankMaxStacks.load();
}

float CompanionBrain::SearchRange()
{
    return _searchRange.load();
}

void CompanionBrain::ReloadWeights()
{
    // A SELECT on a missing table makes the core abort (ER_NO_SUCH_TABLE), so probe information_schema first.
    QueryResult probe = CharacterDatabase.Query(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
        "AND table_name = 'companion_weights'");
    if (!probe || probe->Fetch()[0].Get<uint64>() == 0)
    {
        if (!_missingLogged)
        {
            _missingLogged = true;
            LOG_WARN("playerbots", "Companion weights: table companion_weights is missing, using default weights");
        }
        std::lock_guard<std::mutex> lock(_weightMutex);
        _weights.clear();
        return;
    }

    // 1. Load canonical persona & manual baseline weights from companion_weights (never overwritten by AI).
    std::unordered_map<uint32, std::unordered_map<std::string, float>> rows;
    std::unordered_map<uint32, std::unordered_set<std::string>> manualKeys;
    QueryResult result = CharacterDatabase.Query("SELECT `guid`, `key`, `value`, COALESCE(`source`, '') FROM `companion_weights`");
    if (result)
    {
        do
        {
            Field* fields = result->Fetch();
            float const value = fields[2].Get<float>();
            if (!std::isfinite(value))
                continue;
            uint32 const guid = fields[0].Get<uint32>();
            std::string const key = fields[1].Get<std::string>();
            std::string const src = fields[3].Get<std::string>();
            rows[guid][key] = value;
            if (src == "manual")
                manualKeys[guid].insert(key);
        } while (result->NextRow());
    }

    // 2. Layer active, non-expired temporary AI overrides from companion_weight_overrides (Issue #6).
    //    Expired/disabled overrides are ignored automatically -> bot falls back to canonical baseline
    //    within WEIGHT_REFRESH_MS even if Python planner stops. Manual baseline edits take precedence.
    bool const overridesEnabled = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.Brain.OverridesEnabled", true, false);
    if (overridesEnabled)
    {
        QueryResult ovProbe = CharacterDatabase.Query(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
            "AND table_name = 'companion_weight_overrides'");
        if (ovProbe && ovProbe->Fetch()[0].Get<uint64>() > 0)
        {
            QueryResult ovRes = CharacterDatabase.Query(
                "SELECT `guid`, `key`, `value` FROM `companion_weight_overrides` "
                "WHERE `enabled` = 1 AND `expires_at` > UNIX_TIMESTAMP()");
            if (ovRes)
            {
                do
                {
                    Field* f = ovRes->Fetch();
                    float const val = f[2].Get<float>();
                    if (!std::isfinite(val))
                        continue;
                    uint32 const guid = f[0].Get<uint32>();
                    std::string const key = f[1].Get<std::string>();
                    auto mit = manualKeys.find(guid);
                    if (mit != manualKeys.end() && mit->second.count(key) > 0)
                        continue;  // Preserve manual configuration precedence
                    rows[guid][key] = std::clamp(val, WEIGHT_MIN_FACTOR, WEIGHT_MAX_FACTOR);
                } while (ovRes->NextRow());
            }
        }
        else if (!gOverrideMissingLogged)
        {
            gOverrideMissingLogged = true;
            LOG_INFO("playerbots", "Companion weights: companion_weight_overrides table absent, using baseline only");
        }
    }

    std::lock_guard<std::mutex> lock(_weightMutex);
    _weights.swap(rows);
}

void CompanionBrain::ReloadProposals()
{
    static std::mutex sReloadPropMutex;
    std::lock_guard<std::mutex> reloadLock(sReloadPropMutex);

    QueryResult probe = CharacterDatabase.Query(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
        "AND table_name = 'companion_proposals'");
    if (!probe || probe->Fetch()[0].Get<uint64>() == 0)
    {
        if (!gPropMissingLogged)
        {
            gPropMissingLogged = true;
            LOG_INFO("playerbots", "Companion proposals: table companion_proposals absent");
        }
        std::lock_guard<std::mutex> lock(gPropMutex);
        gActiveOrderProps.clear();
        return;
    }

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::unordered_map<uint32, ActiveOrderProp> nextOrders;

    QueryResult res = CharacterDatabase.Query(
        "SELECT `id`, `guid`, `goal_type`, `target_id`, `advisory_only`, `status`, `expires_at`, `snapshot_rev` "
        "FROM `companion_proposals` "
        "WHERE `status` IN ('proposed', 'accepted', 'executing') "
        "ORDER BY `id` DESC LIMIT 80");
    if (res)
    {
        std::unordered_set<uint32> seenGuid;
        do
        {
            Field* f = res->Fetch();
            uint64 const propId = f[0].Get<uint64>();
            uint32 const guid = f[1].Get<uint32>();
            std::string const goalType = f[2].Get<std::string>();
            uint32 const targetId = f[3].Get<uint32>();
            bool const advisory = f[4].Get<uint8>() != 0;
            std::string const status = f[5].Get<std::string>();
            uint32 const expiresAt = f[6].Get<uint32>();
            uint32 const snapshotRev = f[7].Get<uint32>();

            // Expire past-TTL proposals natively FIRST (even if tombstoned locally or Python planner is stopped)
            // so a failed/raced terminal write can never leave a DB row stuck non-terminal past TTL (Issue #37).
            if (expiresAt <= now)
            {
                {
                    std::lock_guard<std::mutex> lock(gPropMutex);
                    gTerminalPropIds.Insert(propId);
                }
                CharacterDatabase.Execute(
                    "UPDATE companion_proposals SET status = 'expired', outcome_reason = 'ttl_expired', "
                    "ended_at = {} WHERE id = {} AND status IN ('proposed', 'accepted', 'executing')",
                    now, propId);
                continue;
            }

            // Skip proposals that already reached a native terminal state before this DB read landed (Issue #27/#37).
            {
                std::lock_guard<std::mutex> lock(gPropMutex);
                if (gTerminalPropIds.Contains(propId) ||
                    CompanionStateMergeLogic::IsTerminalProposalStatus(status))
                    continue;
            }
            if (!seenGuid.insert(guid).second)
                continue;  // Only latest active proposal per companion

            if (advisory)
                continue;  // Advisory goals stay soft-weight only, never falsely marked executing

            Player* bot = ObjectAccessor::FindConnectedPlayer(ObjectGuid::Create<HighGuid::Player>(guid));
            if (bot && bot->GetGroup())
            {
                // Native group/owner commitment ALWAYS takes precedence (Issue #3)
                if (CompanionStateMergeLogic::CanTransitionProposal(status, "interrupted") &&
                    (status == "accepted" || status == "executing"))
                {
                    {
                        std::lock_guard<std::mutex> lock(gPropMutex);
                        gTerminalPropIds.Insert(propId);
                    }
                    CharacterDatabase.Execute(
                        "UPDATE companion_proposals SET status = 'interrupted', outcome_reason = 'owner_group_priority', "
                        "ended_at = {} WHERE id = {} AND status IN ('accepted', 'executing')",
                        now, propId);
                }
                continue;
            }

            if (goalType == "guild_order")
            {
                uint32 itemEntry = 0;
                if (!CompanionLife::HasOpenWorkOrderById(targetId, guid, itemEntry) || itemEntry == 0)
                {
                    {
                        std::lock_guard<std::mutex> lock(gPropMutex);
                        gTerminalPropIds.Insert(propId);
                    }
                    CharacterDatabase.Execute(
                        "UPDATE companion_proposals SET status = 'rejected', outcome_reason = 'order_unavailable', "
                        "ended_at = {} WHERE id = {} AND status IN ('proposed', 'accepted', 'executing')",
                        now, propId);
                    continue;
                }
                std::string effectiveStatus = status;
                if (CompanionStateMergeLogic::CanTransitionProposal(status, "executing") && status == "proposed")
                {
                    // Synchronous DirectExecute on world thread so proposed->executing is durably ordered BEFORE
                    // gActiveOrderProps exposes this proposal to MarkProposalCompleted (Issue #37).
                    CharacterDatabase.DirectExecute(Acore::StringFormat(
                        "UPDATE companion_proposals SET status = 'executing', outcome_reason = 'native_order_bound', "
                        "started_at = IF(started_at = 0, {}, started_at) "
                        "WHERE id = {} AND status = 'proposed' AND expires_at > {}",
                        now, propId, now));
                    effectiveStatus = "executing";
                }
                nextOrders[guid] = ActiveOrderProp{propId, targetId, itemEntry, snapshotRev, expiresAt, effectiveStatus};
            }
            else if (bot && CompanionStateMergeLogic::CanTransitionProposal(status, "accepted") && status == "proposed")
            {
                CharacterDatabase.Execute(
                    "UPDATE companion_proposals SET status = 'accepted', outcome_reason = 'native_weight_bound', "
                    "started_at = IF(started_at = 0, {}, started_at) "
                    "WHERE id = {} AND status = 'proposed' AND expires_at > {}",
                    now, propId, now);
            }
        } while (res->NextRow());
    }

    std::lock_guard<std::mutex> lock(gPropMutex);
    // Filter out any proposal that reached a terminal state while ReloadProposals was running (Issue #37).
    for (auto it = nextOrders.begin(); it != nextOrders.end();)
    {
        if (CompanionStateMergeLogic::ShouldIgnoreLoadedProposal(it->second.proposalId, it->second.status,
                                                                 it->second.expiresAt, now, gTerminalPropIds))
            it = nextOrders.erase(it);
        else
            ++it;
    }
    gActiveOrderProps.swap(nextOrders);
}

bool CompanionBrain::ActiveOrderProposal(uint32 lowGuid, uint64& outProposalId, uint64& outOrderId, uint32& outItemEntry,
                                         uint32* outSnapshotRev)
{
    outProposalId = 0;
    outOrderId = 0;
    outItemEntry = 0;
    if (outSnapshotRev)
        *outSnapshotRev = 0;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> lock(gPropMutex);
    auto it = gActiveOrderProps.find(lowGuid);
    if (it == gActiveOrderProps.end() || it->second.expiresAt <= now)
        return false;
    outProposalId = it->second.proposalId;
    outOrderId = it->second.orderId;
    outItemEntry = it->second.itemEntry;
    if (outSnapshotRev)
        *outSnapshotRev = it->second.snapshotRev;
    return true;
}

bool CompanionBrain::MarkProposalCompleted(uint32 lowGuid, uint64 proposalId, uint32 progressDelta,
                                           uint64 expectedOrderId, uint32 expectedSnapshotRev)
{
    if (!lowGuid || !proposalId || !progressDelta)
        return false;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    ActiveOrderProp prop;
    {
        std::lock_guard<std::mutex> lock(gPropMutex);
        auto it = gActiveOrderProps.find(lowGuid);
        if (it == gActiveOrderProps.end() || it->second.proposalId != proposalId)
            return false;
        prop = it->second;
        uint64 const orderIdToCheck = expectedOrderId ? expectedOrderId : prop.orderId;
        CompanionWorkOrderLogic::ProposalState pstate{
            prop.proposalId, lowGuid, prop.orderId, prop.itemEntry, prop.snapshotRev, prop.status, prop.expiresAt};
        if (!CompanionWorkOrderLogic::CanCompleteProposal(pstate, orderIdToCheck, lowGuid, now))
            return false;
        if (expectedSnapshotRev && prop.snapshotRev != expectedSnapshotRev)
            return false;
        if (!CompanionStateMergeLogic::CanTransitionProposal(prop.status, "completed"))
            return false;
        gActiveOrderProps.erase(it);
    }

    // Synchronous conditional SQL update + DB confirmation (Issue #27/#37): strictly ordered before any
    // subsequent ReloadProposals; accepts 'proposed'/'accepted'/'executing' in case an earlier transition raced,
    // and confirms DB status == 'completed' before returning true.
    uint64 const boundOrderId = expectedOrderId ? expectedOrderId : prop.orderId;
    uint32 const boundRev = expectedSnapshotRev ? expectedSnapshotRev : prop.snapshotRev;
    CharacterDatabase.DirectExecute(Acore::StringFormat(
        "UPDATE companion_proposals SET status = 'completed', outcome_reason = 'order_delivered', "
        "ended_at = {}, progress_delta = {} "
        "WHERE id = {} AND guid = {} AND target_id = {} AND snapshot_rev = {} "
        "AND status IN ('proposed', 'accepted', 'executing') AND expires_at > {}",
        now, progressDelta, proposalId, lowGuid, boundOrderId, boundRev, now));

    std::string dbStatus;
    if (QueryResult chk = CharacterDatabase.Query("SELECT `status` FROM `companion_proposals` WHERE `id` = {}",
                                                  proposalId))
        dbStatus = chk->Fetch()[0].Get<std::string>();

    bool const confirmed = (dbStatus == "completed");
    if (confirmed || CompanionStateMergeLogic::IsTerminalProposalStatus(dbStatus))
    {
        std::lock_guard<std::mutex> lock(gPropMutex);
        gTerminalPropIds.Insert(proposalId);
    }
    return confirmed;
}

CompanionCoopDrain::CoopMode CompanionBrain::GetCoopMode()
{
    // Issue #22: 3-state admission mode (Off / Draining / Enabled), safe default OFF.
    bool const enabledFlag = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.Coop.Enabled", false, false);
    std::string const modeRaw = sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Coop.Mode", "", false);
    return CompanionCoopDrain::ParseCoopMode(enabledFlag, modeRaw);
}

bool CompanionBrain::CoopEnabled()
{
    // Safe default OFF; returns true ONLY when mode == Enabled (Draining & Off block new admissions).
    return CompanionCoopDrain::AllowsNewAdmissions(GetCoopMode());
}

bool CompanionBrain::IsCoopBootProbeDone()
{
    return gCoopBootProbeDone.load();
}

bool CompanionBrain::RequestCoopOwnerRecall(uint32 botGuid)
{
    if (!botGuid)
        return false;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint32 const drainGraceSec = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.DrainGraceSeconds", CompanionCoopDrain::DEFAULT_DRAIN_GRACE_SEC, false);
    std::lock_guard<std::mutex> lock(gDrainMutex);
    return gDrainCoordinator.RequestOwnerRecall(botGuid, now, drainGraceSec);
}

void CompanionBrain::ClearCoopOwnerRecall(uint32 botGuid)
{
    if (!botGuid)
        return;
    std::lock_guard<std::mutex> lock(gDrainMutex);
    gDrainCoordinator.ClearOwnerRecall(botGuid);
}

bool CompanionBrain::IsCoopGroupHoldingForDrain(Player const* bot, Group const* group)
{
    if (!bot || !group)
        return false;
    bool hasHuman = false;
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        if (sCompanionBotMgr.IsAnyOwnerLow(slot.guid.GetCounter()) ||
            !sCompanionBotMgr.IsCompanionSlot(slot.guid, slot.name))
        {
            hasHuman = true;
            break;
        }
    }
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    CompanionCoopDrain::CoopMode const mode = GetCoopMode();
    std::lock_guard<std::mutex> lock(gDrainMutex);
    return gDrainCoordinator.IsHoldingForDrain(bot->GetGUID().GetCounter(), group->GetGUID().GetCounter(),
                                               GroupTokenFor(group), hasHuman, mode, now);
}

CompanionCoopDrain::DrainDecision CompanionBrain::EvaluateCoopDrain(Player const* bot, Group const* group,
                                                                    bool shiftEnded, bool ownerRecalled)
{
    CompanionCoopDrain::DrainDecision empty;
    if (!bot || !group)
        return empty;

    CompanionCoopDrain::MemberBoundaryInput in;
    in.botGuid = bot->GetGUID().GetCounter();
    in.groupId = group->GetGUID().GetCounter();
    in.groupToken = GroupTokenFor(group);
    in.botInCombat = bot->IsInCombat();
    in.botDead = bot->isDead();
    in.inDungeonInstance = (bot->GetMap() && bot->GetMap()->IsNonRaidDungeon());
    in.isLfgGroup = group->isLFGGroup();
    in.lfgDungeonFinished = (in.isLfgGroup && sLFGMgr->GetState(group->GetGUID()) == lfg::LFG_STATE_FINISHED_DUNGEON);
    in.hasLfgDeserter = bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_DESERTER);
    in.hasLfgCooldown = bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_COOLDOWN);
    in.shiftEnded = shiftEnded;
    in.ownerRecalled = ownerRecalled;

    // Inspect ALL MemberSlots for human presence (never touch human groups!).
    std::unordered_set<uint32> groupGuids;
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        uint32 const low = slot.guid.GetCounter();
        if (sCompanionBotMgr.IsAnyOwnerLow(low) || !sCompanionBotMgr.IsCompanionSlot(slot.guid, slot.name))
        {
            in.hasHumanMember = true;
            break;
        }
        groupGuids.insert(low);
    }

    // Check combat ONLY across players on bot's OWN map (owned by current map thread — ZERO cross-map-thread read!).
    in.groupInCombat = in.botInCombat;
    if (!in.hasHumanMember && !in.groupInCombat && bot->GetMap())
    {
        for (auto const& ref : bot->GetMap()->GetPlayers())
        {
            Player const* peer = ref.GetSource();
            if (peer && groupGuids.count(peer->GetGUID().GetCounter()) > 0 && peer->IsInCombat())
            {
                in.groupInCombat = true;
                break;
            }
        }
    }

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint32 const drainGraceSec = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.DrainGraceSeconds", CompanionCoopDrain::DEFAULT_DRAIN_GRACE_SEC, false);
    CompanionCoopDrain::CoopMode const mode = GetCoopMode();

    std::lock_guard<std::mutex> lock(gDrainMutex);
    return gDrainCoordinator.EvaluateMember(mode, in, now, drainGraceSec);
}

void CompanionBrain::MarkCoopExitInitiated(uint64 opportunityId, uint32 botGuid,
                                           CompanionCoopDrain::DrainReason reason)
{
    if (!opportunityId || !botGuid)
        return;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> lock(gDrainMutex);
    (void)gDrainCoordinator.MarkExitInitiated(opportunityId, botGuid, reason, now);
}

uint64 CompanionBrain::GroupTokenFor(Group const* group)
{
    if (!group)
        return 0;
    std::lock_guard<std::mutex> lock(gGroupTokenMutex);
    auto it = gGroupTokens.find(group);
    if (it != gGroupTokens.end())
        return it->second;
    uint64 const token = gNextGroupToken++;
    gGroupTokens.emplace(group, token);
    return token;
}

uint64 CompanionBrain::OnNativeGroupCreated(Group const* group)
{
    if (!group)
        return 0;
    std::lock_guard<std::mutex> lock(gGroupTokenMutex);
    uint64 const token = gNextGroupToken++;
    gGroupTokens[group] = token;
    return token;
}

bool CompanionBrain::TryAdmitCoopQueue(uint64 opportunityId, uint32 targetMapId, bool allMembersEnrolled,
                                       uint32 additionalLoginsNeeded, std::string* outReason, uint32 lfgDungeonId)
{
    if (outReason)
        outReason->clear();

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::unordered_set<uint64_t> committedOppIds;
    std::unordered_set<uint64_t> assemblingOppIds;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        for (auto const& r : gCoopRegistry.Runs())
        {
            if (r.isShadow || !CompanionCoopAuth::IsActiveRunState(r.runState) || r.expiresAt <= now)
                continue;
            if (r.opportunityId == opportunityId && lfgDungeonId == 0)
            {
                if (auto const* spec =
                        CompanionLfgBridge::ResolveSupportedLfgDungeon(r.targetMapId, r.difficulty, r.lfgDungeonId))
                    lfgDungeonId = spec->lfgDungeonId;
            }
            if (r.boundToNativeGroup)
                committedOppIds.insert(r.opportunityId);
            else
                assemblingOppIds.insert(r.opportunityId);
        }
    }

    CompanionCoopAdmission::AdmissionConfig const cfg = LoadNativeAdmissionConfig();
    CompanionCoopAdmission::AdmissionDecision dec;
    {
        std::lock_guard<std::mutex> lock(gAdmissionMutex);
        bool const prevPaused = gAdmissionController.IsHeadroomPaused();
        dec = gAdmissionController.TryAdmitNewQueueOrProposal(
            cfg, gAdmissionController.LastTelemetry(), opportunityId, targetMapId, committedOppIds, assemblingOppIds,
            allMembersEnrolled, additionalLoginsNeeded, now, lfgDungeonId);
        bool const newPaused = gAdmissionController.IsHeadroomPaused();
        if (newPaused != prevPaused)
        {
            // Queue persistence to world thread ONLY (single writer, zero interleaved temp files!).
            gHysteresisPersistPaused = newPaused;
            gHysteresisPersistTs = now;
            gHysteresisPersistReasons = dec.detailReasons;
            gHysteresisPersistDirty = true;
        }
    }
    if (outReason)
        *outReason = dec.reason;
    return dec.admitted;
}

namespace
{
bool ResolveBotCoopRunForAdmission(uint32 botGuid, uint32 nowSec, uint64& outOppId, uint32& outTargetMap,
                                   uint8& outDifficulty, uint32& outLfgDungeonId, bool& outAllEnrolled,
                                   uint32& outOfflineCount)
{
    outOppId = 0;
    outTargetMap = 0;
    outDifficulty = 0;
    outLfgDungeonId = 0;
    outAllEnrolled = false;
    outOfflineCount = 0;
    std::vector<uint32> rosterGuids;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        for (auto const& r : gCoopRegistry.Runs())
        {
            if (r.isShadow || !CompanionCoopAuth::IsActiveRunState(r.runState) || r.expiresAt <= nowSec)
                continue;
            bool foundSelf = false;
            bool allEnr = !r.roster.empty();
            for (auto const& rm : r.roster)
            {
                if (rm.characterGuid == botGuid)
                    foundSelf = true;
                if (!rm.enrolledCoop || !CompanionCoopAuth::IsConfirmedInterestState(rm.interestState) ||
                    rm.interestRevision != r.revision)
                    allEnr = false;
            }
            if (foundSelf)
            {
                outOppId = r.opportunityId;
                outTargetMap = r.targetMapId;
                outDifficulty = r.difficulty;
                if (auto const* spec =
                        CompanionLfgBridge::ResolveSupportedLfgDungeon(r.targetMapId, r.difficulty, r.lfgDungeonId))
                    outLfgDungeonId = spec->lfgDungeonId;
                outAllEnrolled = allEnr;
                for (auto const& rm : r.roster)
                    rosterGuids.push_back(rm.characterGuid);
                break;
            }
        }
    }
    if (!outOppId)
        return false;
    // Count offline roster members outside gCoopMutex (prevents forced mass logins for coop admission!).
    for (uint32 g : rosterGuids)
    {
        if (!ObjectAccessor::FindConnectedPlayer(ObjectGuid::Create<HighGuid::Player>(g)))
            ++outOfflineCount;
    }
    return true;
}
}  // namespace

bool CompanionBrain::TryAdmitCompanionLfgJoin(Player const* bot, std::vector<uint32> const& targetMapIds,
                                              std::string* outReason)
{
    if (outReason)
        outReason->clear();
    if (!bot)
    {
        if (outReason)
            *outReason = "invalid_bot";
        return false;
    }
    // Issue #22: Reject new LFG queue admission while native LFG Deserter or Cooldown penalty aura is active!
    if (bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_DESERTER))
    {
        if (outReason)
            *outReason = "lfg_deserter_active";
        return false;
    }
    if (bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_COOLDOWN))
    {
        if (outReason)
            *outReason = "lfg_cooldown_active";
        return false;
    }
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint64 oppId = 0;
    uint32 runMap = 0;
    uint8 runDiff = 0;
    uint32 runLfgId = 0;
    bool allEnrolled = false;
    uint32 offlineCount = 0;
    if (!ResolveBotCoopRunForAdmission(bot->GetGUID().GetCounter(), now, oppId, runMap, runDiff, runLfgId, allEnrolled,
                                       offlineCount))
    {
        if (outReason)
            *outReason = CoopEnabled() ? "no_authorized_opportunity" : "coop_disabled";
        return false;
    }
    if (targetMapIds.empty() || runMap == 0 || runLfgId == 0)
    {
        if (outReason)
            *outReason = "empty_or_unknown_target_map";
        return false;
    }
    // Validate EVERY dungeon in the LFG join list (never allow extra or random dungeons to slip past!)
    for (uint32 mId : targetMapIds)
    {
        if (mId == 0 || mId != runMap)
        {
            if (outReason)
                *outReason = "map_mismatch";
            return false;
        }
    }
    return TryAdmitCoopQueue(oppId, runMap, allEnrolled, offlineCount, outReason, runLfgId);
}

bool CompanionBrain::TryAdmitCompanionLfgProposal(Player const* bot, uint32 /*proposalId*/, uint32 rawLfgDungeonEntry,
                                                  std::string* outReason)
{
    if (outReason)
        outReason->clear();
    if (!bot)
    {
        if (outReason)
            *outReason = "invalid_bot";
        return false;
    }
    // Issue #22: Reject new LFG queue admission while native LFG Deserter or Cooldown penalty aura is active!
    if (bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_DESERTER))
    {
        if (outReason)
            *outReason = "lfg_deserter_active";
        return false;
    }
    if (bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_COOLDOWN))
    {
        if (outReason)
            *outReason = "lfg_cooldown_active";
        return false;
    }
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint64 oppId = 0;
    uint32 runMap = 0;
    uint8 runDiff = 0;
    uint32 runLfgId = 0;
    bool allEnrolled = false;
    uint32 offlineCount = 0;
    if (!ResolveBotCoopRunForAdmission(bot->GetGUID().GetCounter(), now, oppId, runMap, runDiff, runLfgId, allEnrolled,
                                       offlineCount))
    {
        if (outReason)
            *outReason = CoopEnabled() ? "no_authorized_opportunity" : "coop_disabled";
        return false;
    }
    // SMSG_LFG_PROPOSAL_UPDATE encodes dungeon as (id | type << 24); mask low 24 bits before DBC lookup!
    uint32 const dungeonId = rawLfgDungeonEntry & 0x00FFFFFFu;
    if (dungeonId == 0)
    {
        if (outReason)
            *outReason = "unknown_proposal_dungeon";
        return false;
    }
    LFGDungeonEntry const* entry = sLFGDungeonStore.LookupEntry(dungeonId);
    if (!entry || entry->TypeID == 6 /* LFG_TYPE_RANDOM */ || entry->MapID <= 0)
    {
        if (outReason)
            *outReason = "unsupported_or_random_proposal_dungeon";
        return false;
    }
    auto const* propSpec = CompanionLfgBridge::LookupSupportedLfgDungeonById(dungeonId);
    uint32 const propMap = static_cast<uint32>(entry->MapID);
    if (!propSpec || runMap == 0 || runLfgId == 0 || propMap != runMap || propSpec->mapId != runMap ||
        propSpec->difficulty != runDiff || propSpec->lfgDungeonId != runLfgId)
    {
        if (outReason)
            *outReason = "proposal_dungeon_mismatch";
        return false;
    }
    return TryAdmitCoopQueue(oppId, runMap, allEnrolled, offlineCount, outReason, runLfgId);
}

void CompanionBrain::ReleaseCoopAdmissionToken(uint64 opportunityId)
{
    if (!opportunityId)
        return;
    std::lock_guard<std::mutex> lock(gAdmissionMutex);
    (void)gAdmissionController.ReleaseToken(opportunityId);
}

bool CompanionBrain::CoopHeadroomPaused()
{
    std::lock_guard<std::mutex> lock(gAdmissionMutex);
    return gAdmissionController.IsHeadroomPaused();
}

bool CompanionBrain::IsCoopLfgTrackedBot(uint32 botGuid)
{
    if (!botGuid)
        return false;
    std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
    return gLfgBridge.HasTrackedBot(botGuid);
}

bool CompanionBrain::AllowBotOnlyLfgProposal(std::vector<uint32> const& candidateGuids)
{
    if (!CoopEnabled())
        return false;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::vector<CompanionCoopAuth::AuthorizedRun> runsCopy;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        runsCopy = gCoopRegistry.Runs();
    }
    CompanionLfgBridge::BotOnlyMatchResult const match =
        CompanionLfgBridge::CanMatchBotOnlyProposal(true, runsCopy, candidateGuids, now);
    if (!match.allowed)
        return false;

    // Count offline members outside locks (Issue #12: zero forced mass logins!)
    uint32 offlineCount = 0;
    for (uint32 g : candidateGuids)
    {
        if (!ObjectAccessor::FindConnectedPlayer(ObjectGuid::Create<HighGuid::Player>(g)))
            ++offlineCount;
    }
    std::string admitReason;
    if (!TryAdmitCoopQueue(match.opportunityId, match.targetMapId, /*allMembersEnrolled=*/true, offlineCount,
                           &admitReason, match.lfgDungeonId))
    {
        LOG_INFO("playerbots", "[CompanionCoop] Bot-only LFG proposal blocked for opp #{} ({})", match.opportunityId,
                 admitReason);
        return false;
    }
    return true;
}

bool CompanionBrain::TryBuildCompanionLfgJoin(Player const* bot, bool shiftEnded,
                                              CompanionLfgBridge::JoinDecision& outDecision)
{
    outDecision = CompanionLfgBridge::JoinDecision{};
    if (!bot || !CoopEnabled())
    {
        outDecision.reason = "coop_disabled";
        return false;
    }

    uint32 const botLow = bot->GetGUID().GetCounter();
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());

    std::vector<CompanionCoopAuth::AuthorizedRun> runsCopy;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        runsCopy = gCoopRegistry.Runs();
    }

    CompanionLfgBridge::JoinEligibilityInput in;
    in.botGuid = botLow;
    in.botLevel = bot->GetLevel();
    in.botClass = bot->getClass();
    in.isAlliance = (bot->GetTeamId() == TEAM_ALLIANCE);
    in.nativeLfgState = static_cast<uint8>(sLFGMgr->GetState(bot->GetGUID()));
    in.inGroup = (bot->GetGroup() != nullptr);
    in.groupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(bot);
    in.inCombat = bot->IsInCombat();
    in.isDead = bot->isDead();
    in.inBattlegroundOrQueue = (bot->InBattleground() || bot->InBattlegroundQueue());
    in.inInstance = (bot->GetMap() && bot->GetMap()->Instanceable());
    in.hasLfgDeserter = bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_DESERTER);
    in.hasLfgCooldown = bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_COOLDOWN);
    in.shiftEnded = shiftEnded;
    {
        std::lock_guard<std::mutex> dlock(gDrainMutex);
        in.ownerRecalled = gDrainCoordinator.HasPendingRecall(botLow);
    }
    // Preserve core AzerothCore locked dungeon rules (level/gear/quest/heroic lockout; LfgLockMap value != 0).
    for (auto const& [rawEntry, lockStatus] : sLFGMgr->GetLockedDungeons(bot->GetGUID()))
    {
        if (lockStatus != 0)
            in.lockedLfgDungeonIds.insert(rawEntry & 0x00FFFFFFu);
    }
    // P2-5: Populate live DBC level bounds from sLFGDungeonStore for this bot's assembling dungeon!
    for (auto const& run : runsCopy)
    {
        if (run.isShadow || run.runState != "assembling" || run.boundToNativeGroup)
            continue;
        bool hasSelf = false;
        for (auto const& m : run.roster)
            if (m.characterGuid == botLow)
                hasSelf = true;
        if (!hasSelf)
            continue;
        if (auto const* spec = CompanionLfgBridge::ResolveSupportedLfgDungeon(run.targetMapId, run.difficulty,
                                                                          run.lfgDungeonId))
        {
            if (LFGDungeonEntry const* dbc = sLFGDungeonStore.LookupEntry(spec->lfgDungeonId))
            {
                in.dbcMinLevel = static_cast<uint8>(dbc->MinLevel);
                in.dbcMaxLevel = static_cast<uint8>(dbc->MaxLevel);
            }
        }
        break;
    }

    in.allowCrossFactionRdf =
        sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.Coop.AllowCrossFactionRdf", false, false);

    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        outDecision = gLfgBridge.EvaluateJoinEligibility(true, runsCopy, in, now);
    }
    if (!outDecision.canJoin)
        return false;

    // Enforce Issue #12 native admission flags, allowlist, headroom + hysteresis, and caps BEFORE queueing!
    std::string admitReason;
    if (!TryAdmitCompanionLfgJoin(bot, {outDecision.targetMapId}, &admitReason))
    {
        outDecision.canJoin = false;
        outDecision.reason = admitReason.empty() ? "admission_gate_blocked" : admitReason;
        return false;
    }
    return true;
}

bool CompanionBrain::SendCompanionLfgJoin(Player* bot, PlayerbotAI* botAI, bool shiftEnded)
{
    if (!bot || !botAI || !CoopEnabled())
        return false;
    CompanionLfgBridge::JoinDecision joinDec;
    if (!TryBuildCompanionLfgJoin(bot, shiftEnded, joinDec))
    {
        if (joinDec.reason != "no_assembling_opportunity" && joinDec.reason != "coop_disabled" &&
            joinDec.reason != "join_packet_in_flight" && joinDec.reason != "already_in_native_lfg")
            LOG_INFO("playerbots", "[CompanionCoop] {} native LFG join skipped ({})", bot->GetName(), joinDec.reason);
        return false;
    }
    LFGDungeonEntry const* entry = sLFGDungeonStore.LookupEntry(joinDec.lfgDungeonId);
    if (!entry || entry->TypeID == lfg::LFG_TYPE_RANDOM || entry->MapID <= 0 ||
        static_cast<uint32>(entry->MapID) != joinDec.targetMapId)
        return false;

    std::string const gs = std::to_string(botAI->GetEquipGearScore(bot));
    WorldPacket* data = new WorldPacket(CMSG_LFG_JOIN);
    *data << static_cast<uint32>(joinDec.roleMask);
    *data << static_cast<bool>(false);
    *data << static_cast<bool>(false);
    *data << static_cast<uint8>(1);
    *data << static_cast<uint32>(joinDec.lfgDungeonId);
    *data << static_cast<uint8>(3) << static_cast<uint8>(0) << static_cast<uint8>(0) << static_cast<uint8>(0);
    *data << gs;
    bot->GetSession()->QueuePacket(data);
    MarkCompanionLfgJoinSent(bot->GetGUID().GetCounter(), joinDec.opportunityId, joinDec.lfgDungeonId);
    LOG_INFO("playerbots",
             "[CompanionCoop] {} sent native RDF join for opp #{} (lfgId={}, map={}, roleMask={})",
             bot->GetName(), joinDec.opportunityId, joinDec.lfgDungeonId, joinDec.targetMapId, joinDec.roleMask);
    return true;
}

void CompanionBrain::MarkCompanionLfgJoinSent(uint32 botGuid, uint64 opportunityId, uint32 lfgDungeonId)
{
    if (!botGuid || !opportunityId || !lfgDungeonId)
        return;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
    // P1-5: Do NOT emit Queued to MySQL on packet send; emit only once core confirms LFG_STATE_QUEUED!
    gLfgBridge.MarkJoinPacketSent(botGuid, opportunityId, lfgDungeonId, now);
}

bool CompanionBrain::ShouldCompanionLeaveLfgQueue(Player const* bot, bool shiftEnded, std::string* outReason)
{
    if (outReason)
        outReason->clear();
    if (!bot)
        return false;
    uint32 const botLow = bot->GetGUID().GetCounter();
    uint8 const lfgState = static_cast<uint8>(sLFGMgr->GetState(bot->GetGUID()));
    bool const groupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(bot);
    bool const inBgOrInst =
        bot->InBattleground() || bot->InBattlegroundQueue() || (bot->GetMap() && bot->GetMap()->Instanceable());
    bool recalled = false;
    {
        std::lock_guard<std::mutex> dlock(gDrainMutex);
        recalled = gDrainCoordinator.HasPendingRecall(botLow);
    }
    std::vector<CompanionCoopAuth::AuthorizedRun> runsCopy;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        runsCopy = gCoopRegistry.Runs();
    }
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
    return gLfgBridge.ShouldLeaveQueue(CoopEnabled(), runsCopy, botLow, lfgState, groupedWithOwner, recalled,
                                       shiftEnded, inBgOrInst, now, outReason);
}

void CompanionBrain::OnCompanionLfgQueueLeft(uint32 botGuid, std::string const& reason, bool isStaleRequeue)
{
    if (!botGuid)
        return;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    CompanionLfgBridge::LfgLifecycleEvent ev;
    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        ev = gLfgBridge.OnQueueCancelled(botGuid, reason, now, isStaleRequeue);
    }
    if (ev.opportunityId == 0)
        return;
    std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
    gPendingLfgEvents.push_back(std::move(ev));
}

void CompanionBrain::OnCompanionJoinedOwnerGroup(uint32 botGuid)
{
    if (!botGuid)
        return;
    // P0-2 & P2-6: Only clear & release if this bot ACTUALLY had a solo coop LFG queue tracked by the bridge!
    // Use forceRelease=true so an in-flight leave packet never drops the release/cancel event!
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    CompanionLfgBridge::LfgLifecycleEvent ev;
    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        if (!gLfgBridge.HasTrackedBot(botGuid))
            return;
        ev = gLfgBridge.OnQueueCancelled(botGuid, "grouped_with_owner", now, false, /*forceRelease=*/true);
        gLfgBridge.ClearBot(botGuid);
    }
    if (ev.opportunityId == 0)
        return;
    std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
    gPendingLfgEvents.push_back(std::move(ev));
}

void CompanionBrain::OnCompanionLogout(uint32 botGuid)
{
    if (!botGuid)
        return;
    // P2-6: Emit release/cancel event before pruning offline tracked bot so remaining 4 bots don't sit queued!
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    CompanionLfgBridge::LfgLifecycleEvent ev;
    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        if (gLfgBridge.HasTrackedBot(botGuid))
            ev = gLfgBridge.OnQueueCancelled(botGuid, "bot_offline", now, false, /*forceRelease=*/true);
        gLfgBridge.ClearBot(botGuid);
    }
    if (ev.opportunityId == 0)
        return;
    std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
    gPendingLfgEvents.push_back(std::move(ev));
}

void CompanionBrain::OnCoopCreatureKilled(Player const* killer, Creature const* killed)
{
    // Fast lock-free early exit when coop is OFF or no cooperative dungeon run is active (Must-Verify #2!).
    if (!gHasActiveLifecycleRuns.load() || !killer || !killed || !sCompanionBotMgr.IsCompanion(killer) ||
        sCompanionBotMgr.IsGroupedWithOwner(killer))
        return;
    Group const* group = killer->GetGroup();
    if (!group || !killer->GetMap() || !killer->GetMap()->IsNonRaidDungeon())
        return;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint32 const groupId = group->GetGUID().GetCounter();
    uint32 const mapId = killer->GetMapId();
    uint32 const entry = killed->GetEntry();
    bool const isBoss = killed->IsDungeonBoss();
    bool completedFinalBoss = false;
    {
        std::lock_guard<std::mutex> lock(gLifecycleMutex);
        completedFinalBoss = gLifecycleController.RecordCreatureKill(groupId, mapId, entry, isBoss, now);
    }
    if (completedFinalBoss)
        LOG_INFO("playerbots", "[CompanionCoop] Group {} defeated final boss {} (entry {}) on map {} — starting loot grace",
                 groupId, killed->GetName(), entry, mapId);
}

void CompanionBrain::OnCoopLootReceived(Player const* looter, uint32 itemEntry, uint32 count)
{
    if (!gHasActiveLifecycleRuns.load() || !looter || !itemEntry || !count || !sCompanionBotMgr.IsCompanion(looter) ||
        sCompanionBotMgr.IsGroupedWithOwner(looter))
        return;
    Group const* group = looter->GetGroup();
    if (!group || !looter->GetMap() || !looter->GetMap()->IsNonRaidDungeon())
        return;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> lock(gLifecycleMutex);
    (void)gLifecycleController.RecordLootItem(group->GetGUID().GetCounter(), looter->GetMapId(), itemEntry, count, now);
}

void CompanionBrain::OnCoopMemberDied(Player const* victim)
{
    if (!gHasActiveLifecycleRuns.load() || !victim || !sCompanionBotMgr.IsCompanion(victim) ||
        sCompanionBotMgr.IsGroupedWithOwner(victim))
        return;
    Group const* group = victim->GetGroup();
    if (!group)
        return;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> lock(gLifecycleMutex);
    gLifecycleController.RecordMemberDeath(group->GetGUID().GetCounter(), victim->GetGUID().GetCounter(), now);
}

bool CompanionBrain::IsCoopGroupReadyForPull(Group const* group)
{
    if (!group || !gHasActiveLifecycleRuns.load())
        return false;
    std::lock_guard<std::mutex> lock(gLifecycleMutex);
    return gLifecycleController.IsGroupReadyForPull(group->GetGUID().GetCounter());
}

bool CompanionBrain::PeekCoopProgressionWaypoint(Player const* bot, float& outX, float& outY, float& outZ)
{
    if (!gHasActiveLifecycleRuns.load() || !bot || !bot->GetMap() || !bot->GetMap()->IsNonRaidDungeon() ||
        sCompanionBotMgr.IsGroupedWithOwner(bot))
        return false;
    Group const* group = bot->GetGroup();
    if (!group)
        return false;
    std::lock_guard<std::mutex> lock(gLifecycleMutex);
    return gLifecycleController.PeekProgressionWaypoint(group->GetGUID().GetCounter(), bot->GetMapId(),
                                                        bot->GetPositionX(), bot->GetPositionY(), bot->GetPositionZ(),
                                                        outX, outY, outZ);
}

bool CompanionBrain::NextCoopProgressionWaypoint(Player const* bot, float& outX, float& outY, float& outZ)
{
    if (!gHasActiveLifecycleRuns.load() || !bot || !bot->GetMap() || !bot->GetMap()->IsNonRaidDungeon() ||
        sCompanionBotMgr.IsGroupedWithOwner(bot))
        return false;
    Group const* group = bot->GetGroup();
    if (!group)
        return false;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    bool reanchored = false;
    bool ok = false;
    {
        std::lock_guard<std::mutex> lock(gLifecycleMutex);
        ok = gLifecycleController.NextProgressionWaypoint(group->GetGUID().GetCounter(), bot->GetMapId(),
                                                          bot->GetPositionX(), bot->GetPositionY(), bot->GetPositionZ(),
                                                          now, outX, outY, outZ, &reanchored);
    }
    if (ok && reanchored)
    {
        LOG_INFO("playerbots", "[CompanionCoop] {} waypoint re-anchored to ({:.0f},{:.0f},{:.0f}) (dist={:.0f})",
                 bot->GetName(), outX, outY, outZ, bot->GetDistance(outX, outY, outZ));
    }
    return ok;
}

bool CompanionBrain::AbortCoopRun(Player const* bot, char const* reason)
{
    if (!gHasActiveLifecycleRuns.load() || !bot || !bot->GetMap() || !bot->GetMap()->IsNonRaidDungeon() ||
        sCompanionBotMgr.IsGroupedWithOwner(bot))
        return false;
    Group const* group = bot->GetGroup();
    if (!group)
        return false;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::string const r = (reason && *reason) ? reason : "coop_run_aborted";
    bool aborted = false;
    {
        std::lock_guard<std::mutex> lock(gLifecycleMutex);
        aborted = gLifecycleController.RequestAbort(group->GetGUID().GetCounter(), r, now);
    }
    if (aborted)
        LOG_INFO("playerbots", "[CompanionCoop] {} requested fast abort reason={} pos=({:.1f},{:.1f},{:.1f})",
                 bot->GetName(), r, bot->GetPositionX(), bot->GetPositionY(), bot->GetPositionZ());
    return aborted;
}

bool CompanionBrain::HasCoopKilledBoss(Player const* bot, uint32 bossEntry)
{
    if (!gHasActiveLifecycleRuns.load() || !bot || bossEntry == 0 || !bot->GetMap() ||
        !bot->GetMap()->IsNonRaidDungeon() || sCompanionBotMgr.IsGroupedWithOwner(bot))
        return false;
    Group const* group = bot->GetGroup();
    if (!group)
        return false;
    std::lock_guard<std::mutex> lock(gLifecycleMutex);
    return gLifecycleController.HasKilledBoss(group->GetGUID().GetCounter(), bossEntry);
}

bool CompanionBrain::SelectCoopRejoinWaypoint(Player const* bot, Player const* tank, float& outX, float& outY,
                                              float& outZ, std::size_t* outWpIdx, std::size_t minWpIdx)
{
    if (!bot || !tank || !bot->GetMap() || !bot->GetMap()->IsNonRaidDungeon() ||
        sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
        return false;
    uint32 lfgDungeonId = 0;
    if (Group const* group = bot->GetGroup())
    {
        std::lock_guard<std::mutex> lock(gLifecycleMutex);
        lfgDungeonId = gLifecycleController.GetGroupLfgDungeonId(group->GetGUID().GetCounter());
    }
    auto const* route = CompanionCoopLifecycle::LookupDungeonRoute(bot->GetMapId(), lfgDungeonId);
    if (!route)
        return false;
    return CompanionCoopLifecycle::SelectRejoinWaypointTowardsTank(
        *route, bot->GetPositionX(), bot->GetPositionY(), bot->GetPositionZ(),
        tank->GetPositionX(), tank->GetPositionY(), tank->GetPositionZ(), outX, outY, outZ, outWpIdx, minWpIdx);
}

bool CompanionBrain::SelectCoopPreviousSafeWaypoint(Player const* bot, float& outX, float& outY, float& outZ,
                                                    std::size_t* outSegmentIdx)
{
    if (!bot || !bot->GetMap() || !bot->GetMap()->IsNonRaidDungeon() ||
        sCompanionBotMgr.IsGroupedWithOwner(bot) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(bot))
        return false;
    uint32 lfgDungeonId = 0;
    if (Group const* group = bot->GetGroup())
    {
        std::lock_guard<std::mutex> lock(gLifecycleMutex);
        lfgDungeonId = gLifecycleController.GetGroupLfgDungeonId(group->GetGUID().GetCounter());
    }
    auto const* route = CompanionCoopLifecycle::LookupDungeonRoute(bot->GetMapId(), lfgDungeonId);
    if (!route)
        return false;
    return CompanionCoopLifecycle::SelectPreviousSafeWaypoint(
        *route, bot->GetPositionX(), bot->GetPositionY(), bot->GetPositionZ(), outX, outY, outZ, outSegmentIdx);
}

CompanionCoopLifecycle::MemberControlDecision CompanionBrain::EvaluateCoopLifecycleMember(
    Player const* bot, Group const* group, uint64 opportunityId, uint32 targetMapId, uint32 electedTankLeadGuid)
{
    CompanionCoopLifecycle::MemberControlDecision empty;
    if (!bot || !group || !opportunityId || !targetMapId)
        return empty;

    CompanionCoopLifecycle::MemberControlInput in;
    in.botGuid = bot->GetGUID().GetCounter();
    in.opportunityId = opportunityId;
    in.groupId = group->GetGUID().GetCounter();
    in.targetMapId = targetMapId;
    uint8 expectedDifficulty = 0;
    uint32 expectedInstanceId = 0;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        for (auto const& run : gCoopRegistry.Runs())
        {
            if (run.opportunityId == opportunityId)
            {
                in.lfgDungeonId = run.lfgDungeonId;
                in.difficulty = run.difficulty;
                expectedDifficulty = run.difficulty;
                expectedInstanceId = run.expectedInstanceId;
                break;
            }
        }
    }
    in.isLfgGroup = group->isLFGGroup();
    in.groupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(bot);
    Map const* botMap = bot->FindMap();
    in.botInTargetDungeon = (botMap && botMap->IsNonRaidDungeon() && bot->GetMapId() == targetMapId &&
                             static_cast<uint8>(botMap->GetDifficulty()) == expectedDifficulty &&
                             (expectedInstanceId == 0 || bot->GetInstanceId() == expectedInstanceId));
    in.botInCombat = bot->IsInCombat();
    in.botDead = bot->isDead();
    in.nativeLeaderGuid = group->GetLeaderGUID().GetCounter();
    in.electedTankLeadGuid = electedTankLeadGuid;

    // P0-5 & P1-1: Resolve ONLY the <=5 group slots via map-local ObjectAccessor::GetPlayer(*bot, slot.guid) —
    // O(5) cost, ZERO continent-wide GetPlayers() scans, and ZERO cross-map-thread Player* dereferences!
    in.groupInCombat = in.botInCombat;
    for (Group::MemberSlot const& slot : group->GetMemberSlots())
    {
        uint32 const low = slot.guid.GetCounter();
        if (sCompanionBotMgr.IsAnyOwnerLow(low) || !sCompanionBotMgr.IsCompanionSlot(slot.guid, slot.name))
        {
            in.hasHumanMember = true;
            break;
        }
        in.memberSlotGuids.push_back(low);
        if (!in.groupInCombat)
        {
            if (Player* peer = ObjectAccessor::GetPlayer(*bot, slot.guid))
            {
                if (peer->IsInCombat())
                    in.groupInCombat = true;
            }
        }
    }
    in.totalMemberSlots = static_cast<uint32>(in.memberSlotGuids.size());

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    static CompanionCoopLifecycle::LifecycleConfig const kCfg = []()
    {
        CompanionCoopLifecycle::LifecycleConfig c;
        c.entryTimeoutSec = sConfigMgr->GetOption<uint32>(
            "AiPlayerbot.Companion.Coop.EntryTimeoutSeconds", CompanionCoopLifecycle::DEFAULT_ENTRY_TIMEOUT_SEC, false);
        c.postBossLootGraceSec = sConfigMgr->GetOption<uint32>(
            "AiPlayerbot.Companion.Coop.PostBossLootGraceSeconds",
            CompanionCoopLifecycle::DEFAULT_POST_BOSS_LOOT_GRACE_SEC, false);
        c.maxWipes = sConfigMgr->GetOption<uint32>(
            "AiPlayerbot.Companion.Coop.MaxWipes", CompanionCoopLifecycle::DEFAULT_MAX_COOP_WIPES, false);
        c.wipeRecoveryTimeoutSec = sConfigMgr->GetOption<uint32>(
            "AiPlayerbot.Companion.Coop.WipeRecoveryTimeoutSeconds",
            CompanionCoopLifecycle::DEFAULT_WIPE_RECOVERY_TIMEOUT_SEC, false);
        c.stallTimeoutSec = sConfigMgr->GetOption<uint32>(
            "AiPlayerbot.Companion.Coop.StallTimeoutSeconds", CompanionCoopLifecycle::DEFAULT_STALL_TIMEOUT_SEC, false);
        c.exitRetrySec = sConfigMgr->GetOption<uint32>(
            "AiPlayerbot.Companion.Coop.ExitRetrySeconds", CompanionCoopLifecycle::DEFAULT_EXIT_RETRY_SEC, false);
        return c;
    }();

    CompanionCoopLifecycle::MemberControlDecision dec;
    std::string dbState;
    std::string dbReason;
    bool queueOutcomeWrite = false;
    {
        std::lock_guard<std::mutex> lock(gLifecycleMutex);
        dec = gLifecycleController.EvaluateMember(in, now, kCfg);
        gHasActiveLifecycleRuns.store(gLifecycleController.HasActiveRuns());
        if (dec.action == CompanionCoopLifecycle::MemberAction::ExitCompleted ||
            dec.action == CompanionCoopLifecycle::MemberAction::ExitAborted)
        {
            queueOutcomeWrite = gLifecycleController.ClaimTerminalDbWrite(opportunityId, dbState, dbReason);
        }
    }
    if (queueOutcomeWrite)
    {
        // Admission token is released on the world thread in FlushCoopGroupMutations / OnNativeGroupDisbanded
        // (never early from a map thread while members are still inside the dungeon!).
        std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
        gPendingCoopOutcomes.push_back(PendingCoopOutcome{opportunityId, dbState, dbReason, 0});
        if (dbState == "completed")
            gPendingCompletedOpps.insert(opportunityId);
    }
    return dec;
}

void CompanionBrain::TickCoopLfgOnWorldThread()
{
    // Issue #21: Poll native LFG_STATE_FINISHED_DUNGEON for active cooperative groups SAFELY on the world thread
    // (ZERO map-thread sLFGMgr reads!). Requires real in-instance kill evidence inside ObserveLfgDungeonFinished.
    {
        std::vector<uint32> activeGroupIds;
        {
            std::lock_guard<std::mutex> lock(gLifecycleMutex);
            activeGroupIds = gLifecycleController.ActiveGroupIds();
        }
        if (!activeGroupIds.empty())
        {
            uint32 const nowSec = static_cast<uint32>(GameTime::GetGameTime().count());
            for (uint32 gid : activeGroupIds)
            {
                Group const* grp = sGroupMgr->GetGroupByGUID(gid);
                if (!grp || !grp->isLFGGroup())
                    continue;
                if (sLFGMgr->GetState(grp->GetGUID()) == lfg::LFG_STATE_FINISHED_DUNGEON)
                {
                    bool newlyCompleted = false;
                    {
                        std::lock_guard<std::mutex> lock(gLifecycleMutex);
                        newlyCompleted = gLifecycleController.ObserveLfgDungeonFinished(gid, nowSec);
                    }
                    if (newlyCompleted)
                        LOG_INFO("playerbots",
                                 "[CompanionCoop] World thread observed native LFG_STATE_FINISHED_DUNGEON for group {}",
                                 gid);
                }
            }
        }
    }

    bool const enabled = CoopEnabled();
    bool hasTracked = false;
    std::unordered_set<uint32> candidateGuids;
    std::vector<CompanionCoopAuth::AuthorizedRun> runsCopy;
    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        hasTracked = gLfgBridge.HasAnyTrackedState();
        for (uint32 g : gLfgBridge.TrackedBotGuids())
            candidateGuids.insert(g);
    }
    if (!enabled && !hasTracked)
        return;  // P0-2 & P1-9: Zero sLFGMgr reads and zero work when coop is OFF and nothing is tracked!

    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        runsCopy = gCoopRegistry.Runs();
    }
    // #350: While an authorized bot-only coop run is assembling, evict any solo queued random bots
    // from that dungeon's LFG queue so they cannot starve the 5-bot premade proposal.
    std::set<uint32> const assemblingDungeons =
        CompanionLfgBridge::CollectAssemblingCoopDungeons(enabled, runsCopy);
    if (!assemblingDungeons.empty())
    {
        for (auto const& [rGuidLow, rBot] : sRandomPlayerbotMgr.GetAllBots())
        {
            (void)rGuidLow;
            if (!rBot || !rBot->IsInWorld() || rBot->GetGroup() != nullptr)
                continue;
            bool const isQueued = (sLFGMgr->GetState(rBot->GetGUID()) == lfg::LFG_STATE_QUEUED);
            if (!isQueued)
                continue;
            // GetAllBots() also holds the companions (CompanionBotMgr logs them in with AddPlayerBot(guid, 0)), so the
            // premade's own members are in this list. Never evict them.
            bool const isRandomBot = !sCompanionBotMgr.IsCompanion(rBot) && sRandomPlayerbotMgr.IsRandomBot(rBot);
            lfg::LfgDungeonSet const& queued = sLFGMgr->GetSelectedDungeons(rBot->GetGUID());
            if (CompanionLfgBridge::ShouldEvictRandomBotFromLfgQueue(
                    isRandomBot, false, isQueued, queued, assemblingDungeons))
            {
                sLFGMgr->LeaveLfg(rBot->GetGUID());
                LOG_INFO("playerbots",
                         "[CompanionCoop] #350 evicted random bot {} from LFG queue for assembling coop dungeon",
                         rBot->GetName());
            }
        }
    }
    if (enabled)
    {
        for (auto const& run : runsCopy)
        {
            if (run.isShadow || run.runState != "assembling" || run.boundToNativeGroup)
                continue;
            for (auto const& m : run.roster)
                candidateGuids.insert(m.characterGuid);
        }
    }
    if (candidateGuids.empty())
        return;

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    for (uint32 botLow : candidateGuids)
    {
        Player* bot = ObjectAccessor::FindConnectedPlayer(ObjectGuid::Create<HighGuid::Player>(botLow));
        if (!bot || !bot->IsInWorld())
        {
            // Prune offline tracked bot cleanly (P2-7)
            if (!bot)
                OnCompanionLogout(botLow);
            continue;
        }
        PlayerbotAI* botAI = GET_PLAYERBOT_AI(bot);
        if (!botAI || !sCompanionBotMgr.IsCompanion(bot))
            continue;

        if (sCompanionBotMgr.IsGroupedWithOwner(bot))
        {
            OnCompanionJoinedOwnerGroup(botLow);
            continue;
        }
        if (bot->GetGroup() != nullptr)
            continue;  // Already in a native group; managed by AuthorizeCoopGroup & EvaluateCoopDrain

        bool const shiftEnded = !sCompanionBotMgr.IsScheduledOnline(bot->GetName(), bot);
        lfg::LfgState const lfgState = sLFGMgr->GetState(bot->GetGUID());

        // 1. Re-evaluate any combat/unsafe-boundary deferred native LFG proposal safely on the world thread (P1-2!)
        uint32 const deferredPropId = botAI->GetAiObjectContext()->GetValue<uint32>("lfg proposal")->Get();
        if (deferredPropId != 0)
        {
            if (lfgState != lfg::LFG_STATE_PROPOSAL)
            {
                // P1-2: Proposal already expired/failed/completed in LFGMgr — NEVER send packet or record false accept!
                botAI->GetAiObjectContext()->GetValue<uint32>("lfg proposal")->Set(0);
                OnCompanionLfgProposalFinished(botLow, deferredPropId, CompanionLfgBridge::PROPOSAL_STATE_FAILED);
                continue;
            }
            CompanionLfgBridge::ProposalDecision const pdec = EvaluateCompanionLfgProposal(
                bot, deferredPropId, /*rawDungeonEntry=*/0, CompanionLfgBridge::PROPOSAL_STATE_INITIATING, shiftEnded);
            if (pdec.action == CompanionLfgBridge::ProposalAction::ClearStoredOnly)
            {
                botAI->GetAiObjectContext()->GetValue<uint32>("lfg proposal")->Set(0);
                OnCompanionLfgProposalFinished(botLow, deferredPropId, CompanionLfgBridge::PROPOSAL_STATE_FAILED);
            }
            else if (pdec.action == CompanionLfgBridge::ProposalAction::Decline)
            {
                botAI->GetAiObjectContext()->GetValue<uint32>("lfg proposal")->Set(0);
                WorldPacket* pkt = new WorldPacket(CMSG_LFG_PROPOSAL_RESULT);
                *pkt << deferredPropId << false;
                bot->GetSession()->QueuePacket(pkt);
                OnCompanionLfgProposalDeclined(botLow, deferredPropId, pdec.reason);
                LOG_INFO("playerbots", "[CompanionCoop] {} deferred LFG proposal {} declined ({})", bot->GetName(),
                         deferredPropId, pdec.reason);
            }
            else if (pdec.action == CompanionLfgBridge::ProposalAction::Accept)
            {
                botAI->GetAiObjectContext()->GetValue<uint32>("lfg proposal")->Set(0);
                WorldPacket* pkt = new WorldPacket(CMSG_LFG_PROPOSAL_RESULT);
                *pkt << deferredPropId << true;
                bot->GetSession()->QueuePacket(pkt);
                OnCompanionLfgProposalAccepted(botLow, pdec.opportunityId, deferredPropId, pdec.lfgDungeonId);
                LOG_INFO("playerbots",
                         "[CompanionCoop] {} accepted deferred LFG proposal {} at safe boundary for opp #{}",
                         bot->GetName(), deferredPropId, pdec.opportunityId);
            }
            continue;
        }

        // 2. When core confirms LFG_STATE_QUEUED: record real queue confirmation (P1-5) & evaluate clean leave/requeue
        if (lfgState == lfg::LFG_STATE_QUEUED)
        {
            CompanionLfgBridge::LfgLifecycleEvent qEv;
            {
                std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
                qEv = gLfgBridge.ObserveNativeQueued(botLow, now, runsCopy);
            }
            if (qEv.kind == CompanionLfgBridge::LfgLifecycleEventKind::Queued && qEv.opportunityId != 0)
            {
                std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
                gPendingLfgEvents.push_back(std::move(qEv));
            }

            bool const inBgOrInst =
                bot->InBattleground() || bot->InBattlegroundQueue() || (bot->GetMap() && bot->GetMap()->Instanceable());
            bool recalled = false;
            {
                std::lock_guard<std::mutex> dlock(gDrainMutex);
                recalled = gDrainCoordinator.HasPendingRecall(botLow);
            }
            CompanionLfgBridge::LeaveQueueDecision ldec;
            {
                std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
                ldec = gLfgBridge.EvaluateLeaveQueue(enabled, runsCopy, botLow, static_cast<uint8>(lfgState),
                                                     /*groupedWithOwner=*/false, recalled, shiftEnded, inBgOrInst, now);
            }
            if (ldec.shouldLeave)
            {
                WorldPacket* leavePkt = new WorldPacket(CMSG_LFG_LEAVE);
                bot->GetSession()->QueuePacket(leavePkt);
                OnCompanionLfgQueueLeft(botLow, ldec.reason, ldec.isStaleRequeue);
                LOG_INFO("playerbots", "[CompanionCoop] {} left native LFG queue ({}, requeue={})", bot->GetName(),
                         ldec.reason, ldec.isStaleRequeue ? "yes" : "no");
            }
            continue;
        }

        // 3. When idle in LFG_STATE_NONE: prune stale post-timeout/post-failure tracking (P2-A) and, if coop is
        //    Enabled, queue eligible specific dungeon natively!
        if (lfgState == lfg::LFG_STATE_NONE)
        {
            {
                std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
                gLfgBridge.PruneIfIdleInNone(botLow, runsCopy, now);
            }
            if (enabled)
                SendCompanionLfgJoin(bot, botAI, shiftEnded);
        }
    }
}

CompanionLfgBridge::ProposalDecision CompanionBrain::EvaluateCompanionLfgProposal(Player const* bot, uint32 proposalId,
                                                                                  uint32 rawDungeonEntry,
                                                                                  uint8 proposalState, bool shiftEnded)
{
    CompanionLfgBridge::ProposalDecision empty;
    if (!bot || !proposalId)
        return empty;
    uint32 const botLow = bot->GetGUID().GetCounter();
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());

    bool hasHuman = false;
    if (Group const* grp = bot->GetGroup())
    {
        for (Group::MemberSlot const& slot : grp->GetMemberSlots())
        {
            if (sCompanionBotMgr.IsAnyOwnerLow(slot.guid.GetCounter()))
            {
                hasHuman = true;
                break;
            }
            if (Player* member = ObjectAccessor::FindConnectedPlayer(slot.guid))
            {
                if (!GET_PLAYERBOT_AI(member))
                {
                    hasHuman = true;
                    break;
                }
            }
            else if (!sCompanionBotMgr.IsCompanionSlot(slot.guid, slot.name))
            {
                hasHuman = true;
                break;
            }
        }
    }

    uint32 effectiveRawDungeon = rawDungeonEntry;
    if (effectiveRawDungeon == 0)
    {
        uint32 trackedProp = 0;
        uint32 trackedDungeon = 0;
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        if (gLfgBridge.HasTrackedProposal(botLow, trackedProp, trackedDungeon) && trackedProp == proposalId)
            effectiveRawDungeon = trackedDungeon;
    }

    CompanionLfgBridge::ProposalInput in;
    in.botGuid = botLow;
    in.proposalId = proposalId;
    in.rawDungeonEntry = effectiveRawDungeon;
    in.proposalState = proposalState;
    in.groupedWithOwner = sCompanionBotMgr.IsGroupedWithOwner(bot);
    in.hasHumanMember = hasHuman;
    in.inCombat = bot->IsInCombat();
    in.inUnsafeBoundary =
        bot->IsInFlight() || bot->GetVehicle() != nullptr || bot->IsNonMeleeSpellCast(false) || bot->IsFalling();
    in.isDead = bot->isDead();
    in.hasLfgDeserter = bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_DESERTER);
    in.hasLfgCooldown = bot->HasAura(CompanionCoopDrain::SPELL_LFG_DUNGEON_COOLDOWN);
    in.shiftEnded = shiftEnded;
    {
        std::lock_guard<std::mutex> dlock(gDrainMutex);
        in.ownerRecalled = gDrainCoordinator.HasPendingRecall(botLow);
    }

    if (proposalState == CompanionLfgBridge::PROPOSAL_STATE_INITIATING && !in.groupedWithOwner && !in.hasHumanMember)
    {
        std::string admitReason;
        in.admissionAllowed = TryAdmitCompanionLfgProposal(bot, proposalId, effectiveRawDungeon, &admitReason);
        in.admissionReason = std::move(admitReason);
    }

    std::vector<CompanionCoopAuth::AuthorizedRun> runsCopy;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        runsCopy = gCoopRegistry.Runs();
    }
    std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
    return gLfgBridge.EvaluateProposal(CoopEnabled(), runsCopy, in, now);
}

void CompanionBrain::OnCompanionLfgProposalAccepted(uint32 botGuid, uint64 opportunityId, uint32 proposalId,
                                                    uint32 lfgDungeonId)
{
    if (!botGuid || !opportunityId || !proposalId)
        return;
    CompanionLfgBridge::LfgLifecycleEvent ev;
    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        ev = gLfgBridge.MarkProposalAccepted(botGuid, opportunityId, proposalId, lfgDungeonId);
    }
    std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
    gPendingLfgEvents.push_back(std::move(ev));
}

void CompanionBrain::OnCompanionLfgProposalDeclined(uint32 botGuid, uint32 proposalId, std::string const& reason)
{
    if (!botGuid)
        return;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    CompanionLfgBridge::LfgLifecycleEvent ev;
    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        ev = gLfgBridge.OnProposalDeclinedOrFailed(botGuid, proposalId, /*wasDecline=*/true, reason, now);
    }
    if (ev.opportunityId == 0)
        return;
    std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
    gPendingLfgEvents.push_back(std::move(ev));
}

void CompanionBrain::OnCompanionLfgProposalFinished(uint32 botGuid, uint32 proposalId, uint8 proposalState)
{
    if (!botGuid)
        return;
    if (proposalState == CompanionLfgBridge::PROPOSAL_STATE_SUCCESS)
    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        gLfgBridge.OnProposalSucceeded(botGuid, proposalId);
        return;
    }
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    CompanionLfgBridge::LfgLifecycleEvent ev;
    {
        std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
        ev = gLfgBridge.OnProposalDeclinedOrFailed(botGuid, proposalId, /*wasDecline=*/false, "native_proposal_failed",
                                                   now);
    }
    if (ev.opportunityId == 0)
        return;
    std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
    gPendingLfgEvents.push_back(std::move(ev));
}

void CompanionBrain::OnNativeGroupMemberRemoved(Group const* group, uint32 memberLowGuid)
{
    if (!group || !memberLowGuid)
        return;
    uint32 const groupId = group->GetGUID().GetCounter();
    uint64 const token = GroupTokenFor(group);
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint32 const drainGraceSec = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.DrainGraceSeconds", CompanionCoopDrain::DEFAULT_DRAIN_GRACE_SEC, false);

    uint64 oppId = 0;
    CompanionCoopDrain::DrainReason reason = CompanionCoopDrain::DrainReason::None;
    bool groupFullyExited = false;
    bool wasDrain = false;
    bool wasOwned = false;
    {
        std::lock_guard<std::mutex> lock(gDrainMutex);
        wasOwned = gDrainCoordinator.OnActualMemberRemoved(groupId, token, memberLowGuid, now, drainGraceSec, oppId,
                                                           reason, groupFullyExited, wasDrain);
    }
    if (!wasOwned || !oppId)
        return;
    if (groupFullyExited)
        ReleaseCoopAdmissionToken(oppId);
    // Only record a 'drained' DB transition when this exit was actually a drain (mode/expiry/recall/shift/outage);
    // normal post-completion leaves leave the opportunity to its normal completion/disband path!
    if (!wasDrain)
        return;

    std::lock_guard<std::mutex> lock(gCoopQueueMutex);
    PendingCoopExit ex;
    ex.opportunityId = oppId;
    ex.exitedMemberGuids.push_back(memberLowGuid);
    ex.reason = reason;
    ex.groupFullyExited = groupFullyExited;
    gPendingCoopExits.push_back(std::move(ex));
    if (groupFullyExited)
        gPendingDrainedOpps.insert(oppId);
}

void CompanionBrain::OnNativeGroupDisbanded(Group const* group)
{
    if (!group)
        return;
    uint32 const groupId = group->GetGUID().GetCounter();
    uint64 token = 0;
    {
        std::lock_guard<std::mutex> lock(gGroupTokenMutex);
        auto it = gGroupTokens.find(group);
        if (it != gGroupTokens.end())
        {
            token = it->second;
            gGroupTokens.erase(it);
        }
    }
    if (!groupId)
        return;

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::vector<CompanionCoopDrain::DisbandDrainResult> drainResults;
    {
        std::lock_guard<std::mutex> lock(gDrainMutex);
        drainResults = gDrainCoordinator.OnGroupDisbanded(groupId, token);
    }
    std::unordered_set<uint64> drainedOppIds;
    for (auto const& dr : drainResults)
    {
        ReleaseCoopAdmissionToken(dr.opportunityId);
        if (dr.wasDraining)
            drainedOppIds.insert(dr.opportunityId);
    }

    // P0-4: Force-claim any unclaimed CompletedLootGrace / CompletedExitPending / AbortedExitPending outcome BEFORE
    // RemoveGroup so a disband during loot grace NEVER leaves companion_opportunities stuck in 'active'!
    uint64 completedOppId = 0;
    uint64 forcedOppId = 0;
    std::string forcedState;
    std::string forcedReason;
    bool forcedClaimed = false;
    {
        std::lock_guard<std::mutex> lock(gLifecycleMutex);
        (void)gLifecycleController.IsCompletedGroup(groupId, &completedOppId);
        forcedClaimed = gLifecycleController.ForceClaimTerminalOnDisband(groupId, forcedOppId, forcedState, forcedReason);
        gLifecycleController.RemoveGroup(groupId);
        gHasActiveLifecycleRuns.store(gLifecycleController.HasActiveRuns());
    }
    if (completedOppId != 0)
        drainedOppIds.insert(completedOppId);
    if (forcedClaimed && forcedOppId != 0)
    {
        // P2-4: Admission token is released by FlushCoopGroupMutations after DB readback confirms; shield BOTH
        // completed AND aborted forced outcomes in drainedOppIds so disband fallback never overwrites the specific reason!
        drainedOppIds.insert(forcedOppId);
        std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
        gPendingCoopOutcomes.push_back(PendingCoopOutcome{forcedOppId, forcedState, forcedReason, 0});
        if (forcedState == "completed")
            gPendingCompletedOpps.insert(forcedOppId);
    }
    {
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        for (uint64 oid : gPendingDrainedOpps)
            drainedOppIds.insert(oid);
        for (uint64 oid : gPendingCompletedOpps)
            drainedOppIds.insert(oid);
    }

    if (!CoopEnabled() && drainResults.empty() && drainedOppIds.empty())
        return;

    std::vector<CompanionCoopAuth::Registry::DisbandTransition> transitions;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        (void)gCoopRegistry.OnGroupDisbanded(groupId, token, now, &transitions);
    }

    // Filter out opportunities already closed neutrally as 'drained' so disband cleanup NEVER overwrites them
    // as 'aborted' (covers BOTH 2nd-to-last-member auto-disband AND LFG last-member OnRemoveMember -> Disband!).
    bool hadDrainedOpp = false;
    std::vector<CompanionCoopAuth::Registry::DisbandTransition> nonDrainTransitions;
    for (auto const& tr : transitions)
    {
        if (drainedOppIds.count(tr.opportunityId) > 0)
            hadDrainedOpp = true;
        else
            nonDrainTransitions.push_back(tr);
    }
    if (!drainResults.empty())
    {
        for (auto const& dr : drainResults)
            if (dr.wasDraining)
                hadDrainedOpp = true;
    }

    std::lock_guard<std::mutex> lock(gCoopQueueMutex);
    for (auto const& dr : drainResults)
    {
        if (!dr.wasDraining)
            continue;
        PendingCoopExit ex;
        ex.opportunityId = dr.opportunityId;
        ex.exitedMemberGuids = dr.remainingMembers;
        ex.reason = dr.reason;
        ex.groupFullyExited = true;
        gPendingCoopExits.push_back(std::move(ex));
        gPendingDrainedOpps.insert(dr.opportunityId);
    }
    bool removedPending = false;
    for (auto it = gPendingCoopBinds.begin(); it != gPendingCoopBinds.end();)
    {
        if (it->second.snap.groupId == groupId)
        {
            it = gPendingCoopBinds.erase(it);
            removedPending = true;
        }
        else
            ++it;
    }
    if (!nonDrainTransitions.empty() || removedPending)
        gPendingCoopDisbands.push_back(PendingCoopDisband{groupId, hadDrainedOpp, std::move(nonDrainTransitions)});
}

void CompanionBrain::FlushCoopGroupMutations()
{
    CompanionCoopDrain::CoopMode const mode = GetCoopMode();
    std::vector<PendingCoopDisband> disbands;
    std::vector<PendingCoopBind> binds;
    std::vector<PendingCoopExit> exits;
    std::vector<PendingCoopOutcome> outcomes;
    std::vector<CompanionLfgBridge::LfgLifecycleEvent> lfgEvents;
    {
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        // When mode != Enabled (Draining or Off), cancel all pending uncommitted binds immediately while
        // STILL retaining disbands, safe-boundary exit releases, terminal outcomes, and LFG decline/cancel events!
        if (!CompanionCoopDrain::AllowsNewAdmissions(mode))
        {
            gPendingCoopBinds.clear();
            gFailedBindCooldown.clear();
        }
        if (gPendingCoopDisbands.empty() && gPendingCoopBinds.empty() && gPendingCoopExits.empty() &&
            gPendingCoopOutcomes.empty() && gPendingLfgEvents.empty())
            return;
        disbands.swap(gPendingCoopDisbands);
        exits.swap(gPendingCoopExits);
        outcomes.swap(gPendingCoopOutcomes);
        lfgEvents.swap(gPendingLfgEvents);
        binds.reserve(gPendingCoopBinds.size());
        for (auto& [oppId, req] : gPendingCoopBinds)
            binds.push_back(std::move(req));
        gPendingCoopBinds.clear();
    }

    // Issue #22: Defer exits, outcomes, disbands, LFG events AND binds while DB is unhealthy so no writes are lost
    // during outages and disbands can never race ahead of deferred drained/completed outcomes!
    auto restoreDeferred = [&](std::vector<PendingCoopExit>& remExits)
    {
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        if (!remExits.empty())
            gPendingCoopExits.insert(gPendingCoopExits.begin(), std::make_move_iterator(remExits.begin()),
                                     std::make_move_iterator(remExits.end()));
        if (!outcomes.empty())
            gPendingCoopOutcomes.insert(gPendingCoopOutcomes.begin(), std::make_move_iterator(outcomes.begin()),
                                        std::make_move_iterator(outcomes.end()));
        if (!disbands.empty())
            gPendingCoopDisbands.insert(gPendingCoopDisbands.begin(), std::make_move_iterator(disbands.begin()),
                                        std::make_move_iterator(disbands.end()));
        if (!lfgEvents.empty())
            gPendingLfgEvents.insert(gPendingLfgEvents.begin(), std::make_move_iterator(lfgEvents.begin()),
                                     std::make_move_iterator(lfgEvents.end()));
        if (CompanionCoopDrain::AllowsNewAdmissions(mode))
        {
            for (auto& b : binds)
                if (gPendingCoopBinds.find(b.opportunityId) == gPendingCoopBinds.end())
                    gPendingCoopBinds.emplace(b.opportunityId, std::move(b));
        }
    };

    if (!gCoopDbHealthy.load())
    {
        restoreDeferred(exits);
        return;
    }

    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint32 const graceSec = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Coop.ExitGraceMinutes", 10, false) * 60;

    // Issue #21: Persist terminal dungeon completion / bounded abort outcomes BEFORE disbands, with DB readback
    // confirmation (P2), <=64-char reason_code truncation (Must-Verify #8), and gPendingCompletedOpps pruning (P0-6)!
    std::unordered_set<uint64> confirmedTerminalOpps;
    std::vector<PendingCoopOutcome> retryOutcomes;
    bool dbFailedDuringOutcomes = false;
    for (size_t idx = 0; idx < outcomes.size(); ++idx)
    {
        PendingCoopOutcome& out = outcomes[idx];
        if (!out.opportunityId)
            continue;
        if (dbFailedDuringOutcomes)
        {
            // P2-3: DB already failed in this pass; defer remaining outcomes without hammering a dead DB!
            retryOutcomes.push_back(std::move(out));
            continue;
        }
        bool const isComp = (out.state == "completed");
        char const* dbState = isComp ? "completed" : "aborted";
        char const* memberState = isComp ? "completed" : "released";
        std::string const safeReasonCode = SanitizeSqlToken(out.reason, 64);
        std::string const safeOutcomeReason = SanitizeSqlToken(out.reason, 110);
        CharacterDatabase.DirectExecute(Acore::StringFormat(
            "UPDATE companion_opportunity_interests SET state = '{}', reason_code = '{}', "
            "reserved_until = 0, updated_at = {} "
            "WHERE opportunity_id = {} AND state IN ('reserved', 'accepted', 'active')",
            memberState, safeReasonCode, now, out.opportunityId));
        CharacterDatabase.DirectExecute(Acore::StringFormat(
            "UPDATE companion_opportunities SET state = '{}', group_guid = 0, outcome_reason = '{}' "
            "WHERE id = {} AND is_shadow = 0 AND state IN ('assembling', 'active')",
            dbState, safeOutcomeReason, out.opportunityId));
        QueryResult oConfirm = CharacterDatabase.Query(Acore::StringFormat(
            "SELECT state FROM companion_opportunities WHERE id = {}", out.opportunityId));
        bool persisted = false;
        if (oConfirm)
        {
            persisted = !CompanionCoopAuth::IsActiveRunState(oConfirm->Fetch()[0].Get<std::string>());
        }
        else if (CharacterDatabase.Query("SELECT 1"))
        {
            persisted = true;  // DB healthy, row pruned/deleted
        }
        else
        {
            dbFailedDuringOutcomes = true;
        }
        if (persisted)
        {
            confirmedTerminalOpps.insert(out.opportunityId);
            ReleaseCoopAdmissionToken(out.opportunityId);
            LOG_INFO("playerbots", "[CompanionCoop] Opportunity #{} finalized as '{}' ({})", out.opportunityId, dbState,
                     safeOutcomeReason);
        }
        else if (dbFailedDuringOutcomes || out.retryCount < COOP_EXIT_MAX_RETRIES)
        {
            if (dbFailedDuringOutcomes)
                gCoopDbHealthy.store(false);
            else
                ++out.retryCount;
            retryOutcomes.push_back(std::move(out));
        }
        else
        {
            // P2-3: Unconfirmable row after max retries on a healthy DB — release token, prune completed guard & warn!
            confirmedTerminalOpps.insert(out.opportunityId);
            ReleaseCoopAdmissionToken(out.opportunityId);
            LOG_WARN("playerbots",
                     "[CompanionCoop] Dropping unconfirmable terminal outcome '{}' for opp #{} after {} retries",
                     dbState, out.opportunityId, COOP_EXIT_MAX_RETRIES);
        }
    }
    if (!confirmedTerminalOpps.empty())
    {
        // P0-6: Prune confirmed IDs from gPendingCompletedOpps so it never grows unboundedly!
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        for (uint64 oid : confirmedTerminalOpps)
            gPendingCompletedOpps.erase(oid);
    }
    if (!retryOutcomes.empty())
    {
        if (dbFailedDuringOutcomes)
        {
            outcomes = std::move(retryOutcomes);
            restoreDeferred(exits);
            return;
        }
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        gPendingCoopOutcomes.insert(gPendingCoopOutcomes.begin(), std::make_move_iterator(retryOutcomes.begin()),
                                    std::make_move_iterator(retryOutcomes.end()));
    }

    // Issue #22: Flush BOTH partial and full member exits BEFORE disbands and verify DB persistence!
    // Distinguish real DB outage (`SELECT 1` fails) from missing/poisoned row (bounded COOP_EXIT_MAX_RETRIES) so
    // a single deleted/unconfirmable row can NEVER stall all subsequent disbands indefinitely!
    std::vector<PendingCoopExit> retryExits;
    std::unordered_set<uint64> confirmedDrainedOpps;
    bool dbFailedDuringExits = false;
    for (PendingCoopExit& ex : exits)
    {
        char const* tag = CompanionCoopDrain::DrainOutcomeTag(ex.reason);
        if (!tag || !*tag)
            tag = "coop_drained";
        if (ex.groupFullyExited)
        {
            // Release ALL remaining active/accepted/reserved member interest rows for this opportunity (also catches
            // any earlier partial exit whose interest row missed!).
            CharacterDatabase.DirectExecute(Acore::StringFormat(
                "UPDATE companion_opportunity_interests SET state = 'released', reason_code = '{}', "
                "reserved_until = 0, updated_at = {} "
                "WHERE opportunity_id = {} AND state IN ('reserved', 'accepted', 'active')",
                tag, now, ex.opportunityId));
            CharacterDatabase.DirectExecute(Acore::StringFormat(
                "UPDATE companion_opportunities SET state = 'drained', group_guid = 0, outcome_reason = '{}' "
                "WHERE id = {} AND is_shadow = 0 AND state IN ('assembling', 'active')",
                tag, ex.opportunityId));
            QueryResult confirm = CharacterDatabase.Query(Acore::StringFormat(
                "SELECT state FROM companion_opportunities WHERE id = {}", ex.opportunityId));
            bool persisted = false;
            if (confirm)
            {
                std::string const st = confirm->Fetch()[0].Get<std::string>();
                persisted = !CompanionCoopAuth::IsActiveRunState(st);
            }
            else if (CharacterDatabase.Query("SELECT 1"))
            {
                // DB is healthy, row simply does not exist (deleted/pruned): treat as closed, never wedge queue!
                persisted = true;
            }
            else
            {
                dbFailedDuringExits = true;
            }
            if (!persisted)
            {
                if (dbFailedDuringExits)
                {
                    gCoopDbHealthy.store(false);
                    retryExits.push_back(std::move(ex));
                }
                else if (ex.retryCount < COOP_EXIT_MAX_RETRIES)
                {
                    ++ex.retryCount;
                    retryExits.push_back(std::move(ex));
                }
                else
                {
                    LOG_WARN("playerbots",
                             "[CompanionCoop] Dropping unconfirmable drain exit for opp #{} after {} retries",
                             ex.opportunityId, COOP_EXIT_MAX_RETRIES);
                }
            }
            else
            {
                confirmedDrainedOpps.insert(ex.opportunityId);
                LOG_INFO("playerbots", "[CompanionCoop] Opportunity #{} drained cleanly on actual exit ({})",
                         ex.opportunityId, tag);
            }
        }
        else if (!ex.exitedMemberGuids.empty())
        {
            std::ostringstream inList;
            for (size_t i = 0; i < ex.exitedMemberGuids.size(); ++i)
            {
                if (i > 0)
                    inList << ",";
                inList << ex.exitedMemberGuids[i];
                CharacterDatabase.DirectExecute(Acore::StringFormat(
                    "UPDATE companion_opportunity_interests SET state = 'released', reason_code = '{}', "
                    "reserved_until = 0, updated_at = {} "
                    "WHERE opportunity_id = {} AND character_guid = {} AND state IN ('reserved', 'accepted', 'active')",
                    tag, now, ex.opportunityId, ex.exitedMemberGuids[i]));
            }
            // Verify partial member exit persisted (if DB failed mid-flush, re-queue for retry!).
            QueryResult pConfirm = CharacterDatabase.Query(Acore::StringFormat(
                "SELECT COUNT(*) FROM companion_opportunity_interests "
                "WHERE opportunity_id = {} AND character_guid IN ({}) AND state IN ('reserved', 'accepted', 'active')",
                ex.opportunityId, inList.str()));
            if (!pConfirm)
            {
                dbFailedDuringExits = true;
                gCoopDbHealthy.store(false);
                retryExits.push_back(std::move(ex));
            }
            else if (pConfirm->Fetch()[0].Get<uint64>() > 0 && ex.retryCount < COOP_EXIT_MAX_RETRIES)
            {
                ++ex.retryCount;
                retryExits.push_back(std::move(ex));
            }
        }
    }
    if (!retryExits.empty())
    {
        if (dbFailedDuringExits)
        {
            // Real DB outage: defer disbands AND binds too so nothing is dropped or raced!
            restoreDeferred(retryExits);
            return;
        }
        // DB is healthy (only an isolated row failed confirmation): re-queue ONLY retryExits without blocking
        // unrelated disbands or binds!
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        gPendingCoopExits.insert(gPendingCoopExits.begin(), std::make_move_iterator(retryExits.begin()),
                                 std::make_move_iterator(retryExits.end()));
    }

    std::unordered_set<uint64> drainedGuard;
    {
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        drainedGuard = gPendingDrainedOpps;
        for (uint64 oid : gPendingCompletedOpps)
            drainedGuard.insert(oid);
    }
    for (uint64 oid : confirmedDrainedOpps)
        drainedGuard.insert(oid);
    for (uint64 oid : confirmedTerminalOpps)
        drainedGuard.insert(oid);

    for (PendingCoopDisband const& d : disbands)
    {
        if (!d.groupId)
            continue;
        bool skippedAnyDrained = d.hadDrainedOpp;
        for (auto const& tr : d.transitions)
        {
            if (drainedGuard.count(tr.opportunityId) > 0)
            {
                skippedAnyDrained = true;
                continue;
            }
            if (tr.aborted)
            {
                ReleaseCoopAdmissionToken(tr.opportunityId);
                CharacterDatabase.DirectExecute(Acore::StringFormat(
                    "UPDATE companion_opportunities SET group_guid = 0, state = 'aborted', "
                    "outcome_reason = 'native_group_disbanded' "
                    "WHERE id = {} AND group_guid = {} AND is_shadow = 0 AND state IN ('assembling', 'active')",
                    tr.opportunityId, d.groupId));
            }
            else
            {
                // Pre-made group disbanded prior to dungeon entry (e.g. transitioning to native LFG group):
                // revert to 'assembling' with group_guid = 0 (bounded by LFG_REBIND_GRACE_SEC in registry).
                CharacterDatabase.DirectExecute(Acore::StringFormat(
                    "UPDATE companion_opportunities SET group_guid = 0, state = 'assembling' "
                    "WHERE id = {} AND group_guid = {} AND is_shadow = 0 AND state IN ('assembling', 'active')",
                    tr.opportunityId, d.groupId));
            }
        }
        // Fallback sweep for any remaining row still referencing this disbanded group_guid (no zombie active+0!),
        // skipped when this group belonged to a drained opportunity so drained rows are NEVER overwritten as aborted!
        if (!skippedAnyDrained)
        {
            CharacterDatabase.DirectExecute(Acore::StringFormat(
                "UPDATE companion_opportunities SET group_guid = 0, state = 'aborted', "
                "outcome_reason = 'native_group_disbanded' "
                "WHERE group_guid = {} AND is_shadow = 0 AND state IN ('assembling', 'active')",
                d.groupId));
        }
        LOG_INFO("playerbots", "[CompanionCoop] Cleared DB group_guid {} after native group disband", d.groupId);
    }

    // Issue #20: Persist pre-bind native WotLK RDF/LFG queue, proposal, decline, failure, and cancel events to MySQL!
    // RunEntered events run AFTER binds below (P1-3) so state='active' AND group_guid are already committed!
    // P2-7: If the boot column probe has not yet run, defer Queued/ProposalAccepted/RunEntered instead of dropping!
    bool const colsProbed = gNativeLfgColumnsProbed;
    bool const hasLfgCols = gHasNativeLfgColumns.load();
    std::vector<CompanionLfgBridge::LfgLifecycleEvent> runEnteredEvents;
    std::vector<CompanionLfgBridge::LfgLifecycleEvent> deferredPreProbeEvents;
    bool cancelledAnyAssemblingOpp = false;
    for (CompanionLfgBridge::LfgLifecycleEvent const& ev : lfgEvents)
    {
        if (!ev.opportunityId)
            continue;
        if (!colsProbed && (ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::Queued ||
                            ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::ProposalAccepted ||
                            ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::RunEntered))
        {
            deferredPreProbeEvents.push_back(ev);
            continue;
        }
        if (ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::RunEntered)
        {
            runEnteredEvents.push_back(ev);
            continue;
        }
        std::string const safeReason = SanitizeSqlToken(ev.reason, 64);
        std::string const safeQueueId = SanitizeSqlToken(ev.nativeQueueId, 64);
        if (ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::Queued && hasLfgCols && !safeQueueId.empty())
        {
            CharacterDatabase.DirectExecute(Acore::StringFormat(
                "UPDATE companion_opportunities SET lfg_dungeon_id = {}, "
                "native_queue_id = IF(native_queue_id = '', '{}', native_queue_id) "
                "WHERE id = {} AND is_shadow = 0 AND state IN ('assembling', 'active')",
                ev.lfgDungeonId, safeQueueId, ev.opportunityId));
        }
        else if (ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::ProposalAccepted && hasLfgCols)
        {
            CharacterDatabase.DirectExecute(Acore::StringFormat(
                "UPDATE companion_opportunities SET lfg_dungeon_id = {}, native_proposal_id = {} "
                "WHERE id = {} AND is_shadow = 0 AND state IN ('assembling', 'active')",
                ev.lfgDungeonId, ev.proposalId, ev.opportunityId));
        }
        else if (ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::ProposalDeclined ||
                 ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::ProposalFailed ||
                 ev.kind == CompanionLfgBridge::LfgLifecycleEventKind::QueueCancelled)
        {
            // Release declining/recalled/timed-out/cancelled bot's reservation cleanly in authoritative MySQL!
            if (ev.botGuid != 0)
            {
                CharacterDatabase.DirectExecute(Acore::StringFormat(
                    "UPDATE companion_opportunity_interests SET state = 'released', reason_code = '{}', "
                    "reserved_until = 0, updated_at = {} "
                    "WHERE opportunity_id = {} AND character_guid = {} AND state IN ('reserved', 'accepted')",
                    safeReason, now, ev.opportunityId, ev.botGuid));
            }
            // P1-1 & P1-4 & P1-8: When a member declines, times out, fails proposal, or is recalled while
            // assembling, cancel the assembling opportunity AND release its admission token so the other 4 bots
            // leave the native queue cleanly instead of sitting queued until expiresAt!
            if (ev.cancelOpportunity)
            {
                ReleaseCoopAdmissionToken(ev.opportunityId);
                {
                    std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
                    gRecordedRunEnteredOpps.erase(ev.opportunityId);
                }
                if (hasLfgCols && ev.proposalId > 0)
                {
                    CharacterDatabase.DirectExecute(Acore::StringFormat(
                        "UPDATE companion_opportunities SET state = 'cancelled', "
                        "native_proposal_id = IF(native_proposal_id = 0, {}, native_proposal_id), "
                        "outcome_reason = '{}' "
                        "WHERE id = {} AND is_shadow = 0 AND state = 'assembling'",
                        ev.proposalId, safeReason, ev.opportunityId));
                }
                else
                {
                    CharacterDatabase.DirectExecute(Acore::StringFormat(
                        "UPDATE companion_opportunities SET state = 'cancelled', outcome_reason = '{}' "
                        "WHERE id = {} AND is_shadow = 0 AND state = 'assembling'",
                        safeReason, ev.opportunityId));
                }
                cancelledAnyAssemblingOpp = true;
            }
        }
    }
    if (!deferredPreProbeEvents.empty())
    {
        std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
        gPendingLfgEvents.insert(gPendingLfgEvents.begin(),
                                 std::make_move_iterator(deferredPreProbeEvents.begin()),
                                 std::make_move_iterator(deferredPreProbeEvents.end()));
    }
    if (cancelledAnyAssemblingOpp)
        _proposalTimer = PROPOSAL_REFRESH_MS;  // Trigger immediate membership reload so remaining 4 bots leave queue!

    for (PendingCoopBind const& req : binds)
    {
        if (!req.opportunityId || !req.snap.groupId)
            continue;

        // Verify the native Group still exists with the EXACT same monotonic lifecycle token before touching DB!
        Group const* liveGrp = sGroupMgr->GetGroupByGUID(req.snap.groupId);
        if (!liveGrp || GroupTokenFor(liveGrp) != req.snap.groupToken)
        {
            LOG_INFO("playerbots",
                     "[CompanionCoop] Dropped stale queued bind for opp #{} (group {} already disbanded)",
                     req.opportunityId, req.snap.groupId);
            continue;
        }

        // Issue #12: Enforce native admission flags, dungeon allowlist, enrollment, no forced mass logins,
        // fail-closed headroom + hysteresis, and atomic group/instance/population caps BEFORE committing a new
        // managed group! Already-committed groups pass through safely without disruption.
        uint32 runTargetMap = 0;
        uint32 runLfgId = 0;
        bool runAllEnrolled = false;
        bool alreadyCommitted = false;
        std::vector<uint32> rosterGuids;
        {
            std::lock_guard<std::mutex> lock(gCoopMutex);
            for (auto const& r : gCoopRegistry.Runs())
            {
                if (r.opportunityId != req.opportunityId || r.revision != req.revision)
                    continue;
                runTargetMap = r.targetMapId;
                if (auto const* spec =
                        CompanionLfgBridge::ResolveSupportedLfgDungeon(r.targetMapId, r.difficulty, r.lfgDungeonId))
                    runLfgId = spec->lfgDungeonId;
                alreadyCommitted = r.boundToNativeGroup;
                runAllEnrolled = !r.roster.empty();
                for (auto const& rm : r.roster)
                {
                    rosterGuids.push_back(rm.characterGuid);
                    if (!rm.enrolledCoop || !CompanionCoopAuth::IsConfirmedInterestState(rm.interestState) ||
                        rm.interestRevision != r.revision)
                        runAllEnrolled = false;
                }
                break;
            }
        }
        uint32 offlineRosterCount = 0;
        for (uint32 g : rosterGuids)
        {
            if (!ObjectAccessor::FindConnectedPlayer(ObjectGuid::Create<HighGuid::Player>(g)))
                ++offlineRosterCount;
        }
        bool mintedNewToken = false;
        if (!alreadyCommitted)
        {
            std::string admitReason;
            if (!TryAdmitCoopQueue(req.opportunityId, runTargetMap, runAllEnrolled, offlineRosterCount, &admitReason,
                                   runLfgId))
            {
                std::lock_guard<std::mutex> lock(gCoopQueueMutex);
                gFailedBindCooldown[req.opportunityId] = now + COOP_BIND_FAIL_BACKOFF_SEC;
                gAdmissionBlockedOpps[req.opportunityId] = now + COOP_BIND_FAIL_BACKOFF_SEC;
                LOG_WARN("playerbots",
                         "[CompanionCoop] Admission gate blocked opp #{} (map {}, group {}): {}",
                         req.opportunityId, runTargetMap, req.snap.groupId, admitReason);
                continue;
            }
            mintedNewToken = true;
        }

        std::string const groupGuard =
            req.isLfgRebind && req.previousGroupId != 0
                ? Acore::StringFormat("(group_guid = 0 OR group_guid = {} OR group_guid = {})", req.previousGroupId,
                                      req.snap.groupId)
                : Acore::StringFormat("(group_guid = 0 OR group_guid = {})", req.snap.groupId);

        // Single atomic guarded UPDATE (Issue #11): checks revision, kind, non-shadow, non-expired, group_guid
        // ownership, AND verifies zero OTHER non-expired active/assembling opportunities own this group_guid.
        CharacterDatabase.DirectExecute(Acore::StringFormat(
            "UPDATE companion_opportunities SET group_guid = {}, state = 'active' "
            "WHERE id = {} AND revision = {} AND is_shadow = 0 AND kind = 'dungeon_run' "
            "AND state IN ('assembling', 'active') "
            "AND (recruit_until + estimated_minutes * 60 + {}) > {} "
            "AND {} "
            "AND NOT EXISTS ("
            "  SELECT 1 FROM ("
            "    SELECT id FROM companion_opportunities "
            "    WHERE group_guid = {} AND id <> {} AND is_shadow = 0 "
            "    AND state IN ('assembling', 'active') "
            "    AND (recruit_until + estimated_minutes * 60 + {}) > {}"
            "  ) AS active_conflict"
            ")",
            req.snap.groupId, req.opportunityId, req.revision, graceSec, now, groupGuard, req.snap.groupId,
            req.opportunityId, graceSec, now));

        QueryResult confirm = CharacterDatabase.Query(Acore::StringFormat(
            "SELECT group_guid, state, revision FROM companion_opportunities WHERE id = {}", req.opportunityId));
        bool dbConfirmed = false;
        std::string dbState;
        if (confirm)
        {
            Field* cf = confirm->Fetch();
            uint32 const dbGroupId = cf[0].Get<uint32>();
            dbState = cf[1].Get<std::string>();
            uint32 const dbRev = cf[2].Get<uint32>();
            dbConfirmed =
                (dbGroupId == req.snap.groupId && dbRev == req.revision && CompanionCoopAuth::IsActiveRunState(dbState));
        }

        if (!dbConfirmed)
        {
            if (mintedNewToken)
                ReleaseCoopAdmissionToken(req.opportunityId);
            std::lock_guard<std::mutex> lock(gCoopQueueMutex);
            gFailedBindCooldown[req.opportunityId] = now + COOP_BIND_FAIL_BACKOFF_SEC;
            LOG_WARN("playerbots",
                     "[CompanionCoop] Atomic DB bind rejected for opportunity #{} (rev {}, group {})",
                     req.opportunityId, req.revision, req.snap.groupId);
            continue;
        }

        std::string bindReason;
        bool boundOk = false;
        {
            std::lock_guard<std::mutex> lock(gCoopMutex);
            boundOk = gCoopRegistry.BindNativeGroup(req.opportunityId, req.revision, req.snap, req.instanceId, now,
                                                    dbState == "active", req.isLfgRebind, &bindReason);
        }
        if (boundOk)
        {
            {
                std::lock_guard<std::mutex> lock(gAdmissionMutex);
                (void)gAdmissionController.MarkCommitted(req.opportunityId);
            }
            {
                // Register accepted native group ownership in DrainCoordinator (separated from admission mode!).
                std::vector<uint32_t> memGuids;
                memGuids.reserve(req.snap.members.size());
                for (auto const& nm : req.snap.members)
                    memGuids.push_back(nm.guid);
                uint32 runExpiresAt = 0;
                {
                    std::lock_guard<std::mutex> lock(gCoopMutex);
                    for (auto const& r : gCoopRegistry.Runs())
                    {
                        if (r.opportunityId == req.opportunityId)
                        {
                            runExpiresAt = r.expiresAt;
                            break;
                        }
                    }
                }
                std::lock_guard<std::mutex> dlock(gDrainMutex);
                gDrainCoordinator.RegisterCommittedGroup(req.opportunityId, req.revision, req.snap.groupId,
                                                         req.snap.groupToken, runTargetMap, req.snap.isLfg, memGuids,
                                                         now, runExpiresAt);
            }
            std::lock_guard<std::mutex> lock(gCoopQueueMutex);
            gFailedBindCooldown.erase(req.opportunityId);
            LOG_INFO("playerbots",
                     "[CompanionCoop] {} opportunity #{} (rev {}) to native {}group {} ({} members)",
                     req.isLfgRebind ? "Rebound" : "Bound", req.opportunityId, req.revision,
                     req.snap.isLfg ? "LFG " : "", req.snap.groupId, req.snap.members.size());
            // Issue #284 diagnostic: who ran this attempt. name:class:level:average item level/slots counted (shirt and
            // tabard excluded). Logged once per bind, so a run's party strength is on record next to its outcome.
            std::string roster;
            for (auto const& nm : req.snap.members)
            {
                Player* m = ObjectAccessor::FindConnectedPlayer(ObjectGuid::Create<HighGuid::Player>(nm.guid));
                if (!m)
                {
                    roster += " " + std::to_string(nm.guid) + ":offline";
                    continue;
                }
                uint32 sum = 0, n = 0;
                for (uint8 slot = EQUIPMENT_SLOT_START; slot < EQUIPMENT_SLOT_END; ++slot)
                {
                    if (slot == EQUIPMENT_SLOT_BODY || slot == EQUIPMENT_SLOT_TABARD)
                        continue;
                    if (Item* it = m->GetItemByPos(INVENTORY_SLOT_BAG_0, slot))
                        if (ItemTemplate const* t = it->GetTemplate())
                        {
                            sum += t->ItemLevel;
                            ++n;
                        }
                }
                roster += Acore::StringFormat(" {}:c{}:l{}:ilvl{:.1f}/{}", m->GetName(), uint32(m->getClass()),
                                              uint32(m->GetLevel()), n ? float(sum) / float(n) : 0.0f, n);
            }
            LOG_INFO("playerbots", "[CompanionCoop] roster opp #{} (rev {}):{}", req.opportunityId, req.revision, roster);
        }
        else
        {
            if (mintedNewToken)
                ReleaseCoopAdmissionToken(req.opportunityId);
            // Roll back DB group_guid so a rejected registry bind never leaves an orphaned group_guid in MySQL!
            CharacterDatabase.DirectExecute(Acore::StringFormat(
                "UPDATE companion_opportunities SET group_guid = {}, state = 'assembling' "
                "WHERE id = {} AND revision = {} AND group_guid = {}",
                req.previousGroupId, req.opportunityId, req.revision, req.snap.groupId));
            std::lock_guard<std::mutex> lock(gCoopQueueMutex);
            gFailedBindCooldown[req.opportunityId] = now + COOP_BIND_FAIL_BACKOFF_SEC;
            LOG_WARN("playerbots",
                     "[CompanionCoop] Registry bind rejected after DB update for opp #{} ({}); rolled back DB",
                     req.opportunityId, bindReason);
        }
    }

    // Issue #20 (P1-3): Persist native_run_id AFTER binds commit so state='active' AND group_guid are guaranteed
    // present; confirm DB row persisted BEFORE recording in gRecordedRunEnteredOpps so writes are never lost!
    if (hasLfgCols && !runEnteredEvents.empty())
    {
        for (CompanionLfgBridge::LfgLifecycleEvent const& ev : runEnteredEvents)
        {
            std::string const safeRunId = SanitizeSqlToken(ev.nativeRunId, 64);
            if (!ev.opportunityId || !ev.groupId || safeRunId.empty())
                continue;
            CharacterDatabase.DirectExecute(Acore::StringFormat(
                "UPDATE companion_opportunities SET native_run_id = IF(native_run_id = '', '{}', native_run_id) "
                "WHERE id = {} AND group_guid = {} AND is_shadow = 0 AND state = 'active'",
                safeRunId, ev.opportunityId, ev.groupId));
            QueryResult rConfirm = CharacterDatabase.Query(Acore::StringFormat(
                "SELECT 1 FROM companion_opportunities WHERE id = {} AND native_run_id != ''",
                ev.opportunityId));
            if (rConfirm)
            {
                std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
                gRecordedRunEnteredOpps.insert(ev.opportunityId);
            }
        }
    }
}

std::set<uint32> CompanionBrain::GetAssemblingCoopLfgDungeons()
{
    bool const enabled = CoopEnabled();
    if (!enabled)
        return {};
    std::vector<CompanionCoopAuth::AuthorizedRun> runsCopy;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        runsCopy = gCoopRegistry.Runs();
    }
    return CompanionLfgBridge::CollectAssemblingCoopDungeons(enabled, runsCopy);
}

void CompanionBrain::ReloadCoopMemberships()
{
    ValidateSupportedDungeonTableAgainstDbcOnce();
    CompanionCoopDrain::CoopMode const mode = GetCoopMode();
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    uint32 const drainGraceSec = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.DrainGraceSeconds", CompanionCoopDrain::DEFAULT_DRAIN_GRACE_SEC, false);
    uint32 const outageGraceSec = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.OutageGraceSeconds", CompanionCoopDrain::DEFAULT_OUTAGE_GRACE_SEC, false);

    if (!CompanionCoopDrain::AllowsNewAdmissions(mode))
    {
        // Issue #22: Toggle OFF or Draining MUST NOT wipe already-committed groups mid-pull!
        // On startup (gCoopBootProbeDone == false), ALWAYS probe DB once even in Off mode so pre-existing
        // committed groups survive a restart and drain safely instead of being disbanded as strays!
        bool hasOwned = false;
        {
            std::lock_guard<std::mutex> lock(gDrainMutex);
            gDrainCoordinator.TriggerGlobalDrain(mode, now, drainGraceSec);
            hasOwned = gDrainCoordinator.HasOwnedGroups();
        }
        bool hasPendingWrites = false;
        {
            std::lock_guard<std::mutex> lock(gCoopQueueMutex);
            gPendingCoopBinds.clear();
            gFailedBindCooldown.clear();
            hasPendingWrites = (!gPendingCoopExits.empty() || !gPendingCoopDisbands.empty() ||
                                !gPendingDrainedOpps.empty() || !gPendingLfgEvents.empty());
        }
        if (mode == CompanionCoopDrain::CoopMode::Off && !hasOwned && !hasPendingWrites && gCoopBootProbeDone.load())
        {
            std::lock_guard<std::mutex> lock(gCoopMutex);
            if (!gCoopRegistry.Runs().empty())
                gCoopRegistry.Clear();
            return;
        }
    }

    // Issue #22 (P1-2): ALWAYS probe DB health BEFORE flushing mutations so exit/disband writes are NEVER
    // attempted into a just-failed DB and lost!
    QueryResult probe = CharacterDatabase.Query(
        "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = DATABASE() "
        "AND table_name IN ('companion_opportunities', 'companion_opportunity_interests', "
        "'companion_personas', 'companion_persona_characters')");
    if (!probe)
    {
        // Real DB outage (COUNT(*) returned nullptr)! NEVER clear committed group ownership mid-pull;
        // mark DB unhealthy so exit/disband writes stay queued until recovery, and drain at safe boundary past grace.
        gCoopDbHealthy.store(false);
        std::lock_guard<std::mutex> lock(gDrainMutex);
        gDrainCoordinator.NoteDbOutage(now, outageGraceSec, drainGraceSec);
        LOG_WARN("playerbots", "[CompanionCoop] DB probe failed (transient outage); preserving committed groups");
        return;
    }
    gCoopBootProbeDone.store(true);
    gCoopDbHealthy.store(true);
    if (probe->Fetch()[0].Get<uint64>() < 4)
    {
        if (!gCoopSchemaMissingLogged)
        {
            gCoopSchemaMissingLogged = true;
            LOG_WARN("playerbots",
                     "[CompanionCoop] Cooperative authorization disabled: required Phase II tables missing");
        }
        bool hasOwned = false;
        {
            std::lock_guard<std::mutex> lock(gDrainMutex);
            hasOwned = gDrainCoordinator.HasOwnedGroups();
        }
        if (!hasOwned)
        {
            std::lock_guard<std::mutex> lock(gCoopMutex);
            gCoopRegistry.Clear();
        }
        return;
    }

    {
        std::lock_guard<std::mutex> lock(gDrainMutex);
        gDrainCoordinator.NoteDbHealthy();
    }
    // Issue #20: Probe once whether optional native RDF tracking columns exist on companion_opportunities
    // so unmigrated live DBs never throw ER_BAD_FIELD_ERROR!
    if (!gNativeLfgColumnsProbed)
    {
        QueryResult colProbe = CharacterDatabase.Query(
            "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = DATABASE() "
            "AND table_name = 'companion_opportunities' "
            "AND column_name IN ('lfg_dungeon_id', 'native_queue_id', 'native_proposal_id', 'native_run_id', 'correlation_key')");
        if (colProbe)
        {
            uint64 const colCount = colProbe->Fetch()[0].Get<uint64>();
            gHasNativeLfgColumns.store(colCount >= 5);
            gNativeLfgColumnsProbed = true;
            if (colCount < 5)
            {
                LOG_WARN("playerbots",
                         "[CompanionCoop] companion_opportunities is missing Issue #20 native LFG columns ({}/5 found); "
                         "native queue/proposal/run ID persistence disabled until ops/sql/migrations/2026_11_27_issue20_native_lfg_columns.sql is applied",
                         colCount);
            }
        }
    }
    // DB is confirmed healthy right now — flush pending exits, disbands (and binds if Enabled) before reading DB!
    FlushCoopGroupMutations();

    uint64 startGen = 0;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        startGen = gCoopRegistry.BindGeneration();
    }

    uint32 const graceSec = sConfigMgr->GetOption<uint32>("AiPlayerbot.Companion.Coop.ExitGraceMinutes", 10, false) * 60;
    uint32 const assemblyGraceSec = sConfigMgr->GetOption<uint32>(
        "AiPlayerbot.Companion.Coop.AssemblyGraceSeconds", CompanionCoopAuth::DEFAULT_ASSEMBLY_GRACE_SEC, false);

    // Issue #11 & #22: When mode != Enabled (Draining/Off), load ONLY already-bound active runs (for safe drain /
    // restart resilience) and NEVER load new assembling runs!
    std::string const stateFilter =
        CompanionCoopDrain::AllowsNewAdmissions(mode)
            ? "(state = 'assembling' OR (state = 'active' AND group_guid > 0))"
            : "(state = 'active' AND group_guid > 0)";

    std::unordered_map<uint64, CompanionCoopAuth::AuthorizedRun> runsByOpp;
    QueryResult res = CharacterDatabase.Query(Acore::StringFormat(
        "SELECT o.id, o.revision, o.dungeon_map_id, o.difficulty, o.group_guid, o.state, "
        "o.recruit_until, o.estimated_minutes, o.is_shadow, o.roles_json, "
        "i.character_guid, i.role, i.state, i.opportunity_revision, "
        "p.enrolled_coop, p.state, "
        "EXISTS(SELECT 1 FROM companion_persona_characters pc "
        "  WHERE pc.persona_id = i.persona_id AND pc.character_guid = i.character_guid AND pc.active = 1), "
        "o.lfg_dungeon_id "
        "FROM companion_opportunities o "
        "JOIN ("
        "  SELECT id FROM companion_opportunities "
        "  WHERE is_shadow = 0 AND kind = 'dungeon_run' "
        "  AND {} "
        "  AND (recruit_until + estimated_minutes * 60 + {}) > {} "
        "  ORDER BY id ASC LIMIT 50"
        ") active_ops ON active_ops.id = o.id "
        "JOIN companion_opportunity_interests i ON i.opportunity_id = o.id AND i.opportunity_revision = o.revision "
        "LEFT JOIN companion_personas p ON p.persona_id = i.persona_id "
        "WHERE i.state IN ('accepted', 'active') "
        "ORDER BY o.id ASC, i.character_guid ASC",
        stateFilter, graceSec, now));
    if (res)
    {
        do
        {
            Field* f = res->Fetch();
            uint64 const oppId = f[0].Get<uint64>();
            uint32 const rev = f[1].Get<uint32>();
            uint32 const mapId = f[2].Get<uint32>();
            uint8 const diff = f[3].Get<uint8>();
            uint32 const grpGuid = f[4].Get<uint32>();
            std::string const runState = f[5].Get<std::string>();
            uint32 const baseUntil = f[6].Get<uint32>();
            uint32 const estMin = f[7].Get<uint32>();
            bool const isShadow = f[8].Get<uint8>() != 0;
            std::string const rolesJson = f[9].Get<std::string>();
            uint32 const charGuid = f[10].Get<uint32>();
            std::string const role = f[11].Get<std::string>();
            std::string const interestState = f[12].Get<std::string>();
            uint32 const interestRev = f[13].Get<uint32>();
            bool const enrolledCoop = !f[14].IsNull() && f[14].Get<uint8>() == 1 &&
                                      !f[15].IsNull() && f[15].Get<std::string>() == "active" &&
                                      f[16].Get<uint64>() != 0;

            uint32 const expAt = baseUntil + estMin * 60 + graceSec;
            if (expAt <= now)
                continue;

            auto& run = runsByOpp[oppId];
            if (run.opportunityId == 0)
            {
                run.opportunityId = oppId;
                run.revision = rev;
                run.targetMapId = mapId;
                run.difficulty = diff;
                run.lfgDungeonId = f[17].Get<uint32>();
                run.expectedGroupId = grpGuid;
                run.runState = runState;
                run.assemblyDeadline = baseUntil + assemblyGraceSec;
                run.expiresAt = expAt;
                run.isShadow = isShadow;
                run.boundToNativeGroup = (grpGuid != 0);
                if (!CompanionCoopAuth::ParseRoleRequirements(rolesJson, run.requiredRoles))
                    run.requiredRoles = CompanionCoopAuth::RoleRequirements{};
            }
            CompanionCoopAuth::AuthorizedMember mem;
            mem.characterGuid = charGuid;
            mem.role = role;
            mem.interestState = interestState;
            mem.interestRevision = interestRev;
            mem.enrolledCoop = enrolledCoop;
            run.roster.push_back(std::move(mem));
        } while (res->NextRow());
    }

    // Confirm gPendingDrainedOpps cleanup ONLY once DB query proves the row is no longer active/assembling
    // and no pending exit remains queued for that oppId!
    std::unordered_set<uint64> skipDrained;
    std::unordered_set<uint64_t> pendingExitOppIds;
    {
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        for (auto const& ex : gPendingCoopExits)
            pendingExitOppIds.insert(ex.opportunityId);
        for (auto it = gPendingDrainedOpps.begin(); it != gPendingDrainedOpps.end();)
        {
            if (runsByOpp.find(*it) == runsByOpp.end() && pendingExitOppIds.count(*it) == 0)
                it = gPendingDrainedOpps.erase(it);
            else
                ++it;
        }
        skipDrained = gPendingDrainedOpps;
    }

    std::unordered_set<uint64_t> liveOppIds;
    std::unordered_set<uint32_t> liveGroupIds;
    std::vector<CompanionCoopAuth::AuthorizedRun> nextRuns;
    std::vector<PendingCoopExit> orphanCleanupExits;
    nextRuns.reserve(runsByOpp.size());

    for (auto& [oppId, run] : runsByOpp)
    {
        if (skipDrained.count(oppId) > 0)
            continue;  // Already drained in memory; awaiting confirmed DB persistence — never revive!

        // Issue #22 (P1-1): Verify any DB 'active' row with group_guid > 0 actually has a live native Group!
        // If the native group is already gone (e.g. crash/shutdown orphan), clean it up cleanly instead of
        // re-registering ownership and leaking its admission token forever!
        if (!run.isShadow && run.boundToNativeGroup && run.expectedGroupId != 0 && run.runState == "active")
        {
            Group const* nativeGrp = sGroupMgr->GetGroupByGUID(run.expectedGroupId);
            if (!nativeGrp)
            {
                std::vector<uint32> memGuids;
                memGuids.reserve(run.roster.size());
                for (auto const& m : run.roster)
                    memGuids.push_back(m.characterGuid);
                ReleaseCoopAdmissionToken(oppId);
                PendingCoopExit ex;
                ex.opportunityId = oppId;
                ex.exitedMemberGuids = std::move(memGuids);
                ex.reason = (mode == CompanionCoopDrain::CoopMode::Off) ? CompanionCoopDrain::DrainReason::ToggleOff
                                                                        : CompanionCoopDrain::DrainReason::RunExpired;
                ex.groupFullyExited = true;
                orphanCleanupExits.push_back(std::move(ex));
                LOG_INFO("playerbots",
                         "[CompanionCoop] Swept orphaned DB active opp #{} (native group {} no longer exists)",
                         oppId, run.expectedGroupId);
                continue;
            }
            liveGroupIds.insert(run.expectedGroupId);
            std::vector<uint32_t> memGuids;
            memGuids.reserve(run.roster.size());
            for (auto const& m : run.roster)
                memGuids.push_back(m.characterGuid);
            uint64 const liveToken = GroupTokenFor(nativeGrp);
            std::lock_guard<std::mutex> dlock(gDrainMutex);
            gDrainCoordinator.RegisterCommittedGroup(run.opportunityId, run.revision, run.expectedGroupId, liveToken,
                                                     run.targetMapId, nativeGrp->isLFGGroup() || run.isLfgBound,
                                                     memGuids, now, run.expiresAt);
        }
        liveOppIds.insert(oppId);
        nextRuns.push_back(std::move(run));
    }

    // Check liveness of ALL currently owned groups (world thread safe via sGroupMgr->GetGroupByGUID) AND query
    // their EXACT DB states directly (`WHERE id IN (...)`) — NEVER infer DB closure from the time-filtered/LIMIT-50
    // reload query, or RunExpired runs would get swept mid-pull right when their time window expires!
    std::vector<uint32_t> ownedGroupIds;
    std::vector<uint64_t> ownedOppIds;
    {
        std::lock_guard<std::mutex> dlock(gDrainMutex);
        ownedGroupIds = gDrainCoordinator.OwnedGroupIds();
        ownedOppIds = gDrainCoordinator.OwnedOpportunityIds();
    }
    for (uint32_t gid : ownedGroupIds)
    {
        if (sGroupMgr->GetGroupByGUID(gid) != nullptr)
            liveGroupIds.insert(gid);
    }
    std::unordered_set<uint64_t> dbClosedOppIds;
    if (!ownedOppIds.empty())
    {
        std::ostringstream idList;
        for (size_t i = 0; i < ownedOppIds.size(); ++i)
        {
            if (i > 0)
                idList << ",";
            idList << ownedOppIds[i];
        }
        std::unordered_map<uint64_t, std::string> exactDbStates;
        QueryResult stateRes = CharacterDatabase.Query(
            Acore::StringFormat("SELECT id, state FROM companion_opportunities WHERE id IN ({})", idList.str()));
        bool stateQueryOk = (stateRes != nullptr);
        if (stateRes)
        {
            do
            {
                Field* sf = stateRes->Fetch();
                exactDbStates[sf[0].Get<uint64>()] = sf[1].Get<std::string>();
            } while (stateRes->NextRow());
        }
        else if (CharacterDatabase.Query("SELECT 1"))
        {
            // DB is healthy and returned 0 rows (all owned IDs deleted from DB).
            stateQueryOk = true;
        }
        if (stateQueryOk)
        {
            for (uint64_t oid : ownedOppIds)
            {
                auto sit = exactDbStates.find(oid);
                if (sit == exactDbStates.end() || !CompanionCoopAuth::IsActiveRunState(sit->second))
                    dbClosedOppIds.insert(oid);
            }
        }
    }
    std::vector<CompanionCoopDrain::StaleGroupCleanup> staleCleaned;
    {
        std::lock_guard<std::mutex> dlock(gDrainMutex);
        staleCleaned = gDrainCoordinator.SweepOrphanedOrExpiredGroups(dbClosedOppIds, liveGroupIds, pendingExitOppIds, now);
        if (!CompanionCoopDrain::AllowsNewAdmissions(mode))
            gDrainCoordinator.TriggerGlobalDrain(mode, now, drainGraceSec);
    }
    for (auto const& item : staleCleaned)
    {
        ReleaseCoopAdmissionToken(item.opportunityId);
        if (item.needsDbDrainWrite)
        {
            PendingCoopExit ex;
            ex.opportunityId = item.opportunityId;
            ex.exitedMemberGuids = item.remainingMembers;
            ex.reason = item.reason;
            ex.groupFullyExited = true;
            orphanCleanupExits.push_back(std::move(ex));
        }
        LOG_INFO("playerbots", "[CompanionCoop] Swept stale owned opp #{} (group {}, db_write={})",
                 item.opportunityId, item.groupId, item.needsDbDrainWrite ? "yes" : "no");
    }
    if (!orphanCleanupExits.empty())
    {
        {
            std::lock_guard<std::mutex> lock(gCoopQueueMutex);
            for (auto& ex : orphanCleanupExits)
            {
                gPendingDrainedOpps.insert(ex.opportunityId);
                gPendingCoopExits.push_back(std::move(ex));
            }
        }
        FlushCoopGroupMutations();
    }

    bool reloaded = false;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        // Generation guard: if a bind or disband committed while this SQL read was running, do NOT clobber it!
        reloaded = gCoopRegistry.ReloadRuns(std::move(nextRuns), startGen);
    }
    if (reloaded)
    {
        // Prune committed tokens & recorded RunEntered opp IDs ONLY for runs neither live nor still draining (P2-7)!
        std::unordered_set<uint64_t> keepOppIds = liveOppIds;
        {
            std::lock_guard<std::mutex> dlock(gDrainMutex);
            for (uint64_t oid : gDrainCoordinator.OwnedOpportunityIds())
                keepOppIds.insert(oid);
        }
        {
            std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
            for (auto it = gRecordedRunEnteredOpps.begin(); it != gRecordedRunEnteredOpps.end();)
            {
                if (keepOppIds.count(*it) == 0)
                    it = gRecordedRunEnteredOpps.erase(it);
                else
                    ++it;
            }
        }
        // P2: Sweep any orphaned lifecycle runs whose native group no longer exists!
        {
            std::lock_guard<std::mutex> lcLock(gLifecycleMutex);
            (void)gLifecycleController.SweepOrphanedGroups(liveGroupIds);
            gHasActiveLifecycleRuns.store(gLifecycleController.HasActiveRuns());
        }
        std::lock_guard<std::mutex> lock(gAdmissionMutex);
        (void)gAdmissionController.PruneCommittedTokensNotIn(keepOppIds);
    }
}

bool CompanionBrain::IsAuthorizedCoopMember(uint32 lowGuid, uint64& outOppId, uint32& outTargetMap, uint32& outGroupId)
{
    outOppId = 0;
    outTargetMap = 0;
    outGroupId = 0;
    if (!CoopEnabled() || !lowGuid)
        return false;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> lock(gCoopMutex);
    return gCoopRegistry.LookupBoundMember(lowGuid, now, outOppId, outTargetMap, outGroupId);
}

bool CompanionBrain::IsAcceptedCoopRole(uint32 lowGuid, char const* role)
{
    if (!CoopEnabled() || !lowGuid || !role || !*role)
        return false;
    uint64 oppId = 0;
    uint32 targetMap = 0;
    uint32 groupId = 0;
    std::string memberRole;
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());
    std::lock_guard<std::mutex> lock(gCoopMutex);
    if (!gCoopRegistry.LookupBoundMember(lowGuid, now, oppId, targetMap, groupId, &memberRole))
        return false;
    return memberRole == role;
}

bool CompanionBrain::AuthorizeCoopGroup(Player const* bot, CompanionCoopAuth::NativeGroupSnapshot const& snap,
                                        bool allowQueueBind, bool* outAssemblyInProgress, std::string* outReason)
{
    if (outAssemblyInProgress)
        *outAssemblyInProgress = false;
    if (outReason)
        outReason->clear();
    if (!bot || !CoopEnabled())
    {
        if (outReason)
            *outReason = "coop_disabled";
        return false;
    }

    uint32 const botGuid = bot->GetGUID().GetCounter();
    uint32 const botMapId = bot->GetMapId();
    uint32 const botInstanceId = bot->GetInstanceId();
    Map const* map = bot->GetMap();
    uint8 const botDifficulty = map ? static_cast<uint8>(map->GetDifficulty()) : 0;
    bool const botInNonRaidDungeon = map && map->IsNonRaidDungeon();
    bool const botInRaid = map && map->IsRaid();
    bool const botInBgOrArena = map && map->IsBattlegroundOrArena();
    uint32 const now = static_cast<uint32>(GameTime::GetGameTime().count());

    CompanionCoopAuth::AuthDecision dec;
    {
        std::lock_guard<std::mutex> lock(gCoopMutex);
        dec = gCoopRegistry.Authorize(true, botGuid, botMapId, botInstanceId, botDifficulty, botInNonRaidDungeon,
                                      botInRaid, botInBgOrArena, snap, now);
        if (dec.authorized)
        {
            bool const pinned = gCoopRegistry.PinRuntimeBindings(
                dec.opportunityId, dec.revision, snap.groupId, snap.groupToken, snap.leaderGuid, dec.leaderFailover,
                snap.isLfg, botInNonRaidDungeon ? botMapId : 0, botInNonRaidDungeon ? botInstanceId : 0);
            if (!pinned)
            {
                if (outReason)
                    *outReason = "runtime_pin_mismatch";
                return false;
            }
        }
    }

    // Issue #20 (P1-3): Enqueue RunEntered without pre-marking gRecordedRunEnteredOpps (FlushCoopGroupMutations
    // marks it ONLY after DB confirms native_run_id persisted, after binds commit!).
    if (dec.authorized && botInNonRaidDungeon && botInstanceId != 0 && snap.groupId != 0)
    {
        bool alreadyRecorded = false;
        {
            std::lock_guard<std::mutex> llock(gLfgBridgeMutex);
            alreadyRecorded = (gRecordedRunEnteredOpps.count(dec.opportunityId) > 0);
        }
        if (!alreadyRecorded)
        {
            std::lock_guard<std::mutex> qlock(gCoopQueueMutex);
            bool alreadyQueued = false;
            for (auto const& pev : gPendingLfgEvents)
            {
                if (pev.kind == CompanionLfgBridge::LfgLifecycleEventKind::RunEntered &&
                    pev.opportunityId == dec.opportunityId)
                {
                    alreadyQueued = true;
                    break;
                }
            }
            if (!alreadyQueued)
            {
                CompanionLfgBridge::LfgLifecycleEvent ev;
                ev.kind = CompanionLfgBridge::LfgLifecycleEventKind::RunEntered;
                ev.opportunityId = dec.opportunityId;
                ev.botGuid = botGuid;
                ev.groupId = snap.groupId;
                ev.instanceId = botInstanceId;
                ev.nativeRunId = CompanionLfgBridge::FormatNativeRunId(snap.groupId, botInstanceId, botMapId);
                ev.reason = "native_instance_entered";
                gPendingLfgEvents.push_back(std::move(ev));
            }
        }
    }

    if (dec.readyToBind && allowQueueBind)
    {
        // Queue atomic DB bind for the world thread (ZERO blocking DB I/O on map threads!).
        // If this opportunity was already rejected by the admission gate, fail closed cleanly so TickBot
        // disbands the blocked unbound group instead of retrying every 15s forever.
        std::lock_guard<std::mutex> lock(gCoopQueueMutex);
        auto blkIt = gAdmissionBlockedOpps.find(dec.opportunityId);
        if (blkIt != gAdmissionBlockedOpps.end() && blkIt->second > now)
        {
            if (outAssemblyInProgress)
                *outAssemblyInProgress = false;
            if (outReason)
                *outReason = "admission_gate_blocked";
            return false;
        }
        auto failIt = gFailedBindCooldown.find(dec.opportunityId);
        if (failIt == gFailedBindCooldown.end() || failIt->second <= now)
        {
            PendingCoopBind req;
            req.opportunityId = dec.opportunityId;
            req.revision = dec.revision;
            req.previousGroupId = dec.previousGroupId;
            req.instanceId = botInNonRaidDungeon ? botInstanceId : 0;
            req.isLfgRebind = dec.isLfgRebind;
            req.snap = snap;
            gPendingCoopBinds[dec.opportunityId] = std::move(req);
        }
        if (outAssemblyInProgress)
            *outAssemblyInProgress = true;
        if (outReason)
            *outReason = dec.isLfgRebind ? "lfg_rebind_queued" : "bind_queued";
        return false;
    }

    if (outAssemblyInProgress)
        *outAssemblyInProgress = dec.assemblyInProgress;
    if (outReason)
        *outReason = dec.reason;
    return dec.authorized;
}

float CompanionBrain::Weight(uint32 lowGuid, std::string const& key, float defaultValue)
{
    if (!std::isfinite(defaultValue) || defaultValue < 0.0f)
        return defaultValue;

    std::lock_guard<std::mutex> lock(_weightMutex);
    auto guidIt = _weights.find(lowGuid);
    if (guidIt == _weights.end())
        return defaultValue;
    auto keyIt = guidIt->second.find(key);
    if (keyIt == guidIt->second.end())
        return defaultValue;

    float const low = defaultValue * WEIGHT_MIN_FACTOR;
    float const high = defaultValue * WEIGHT_MAX_FACTOR;
    return std::clamp(keyIt->second, low, high);
}

float CompanionBrain::RawWeight(uint32 lowGuid, std::string const& key, float defaultValue)
{
    std::lock_guard<std::mutex> lock(_weightMutex);
    auto guidIt = _weights.find(lowGuid);
    if (guidIt == _weights.end())
        return defaultValue;
    auto keyIt = guidIt->second.find(key);
    return keyIt == guidIt->second.end() ? defaultValue : keyIt->second;
}

float CompanionBrain::DutyDefault(std::string const& key)
{
    std::lock_guard<std::mutex> lock(_weightMutex);
    auto it = _dutyDefaults.find(key);
    return it == _dutyDefaults.end() ? 0.0f : it->second;
}

int32 CompanionBrain::GlyphSlotFor(Player* bot, ItemTemplate const* proto)
{
    if (!bot || !proto || proto->Class != ITEM_CLASS_GLYPH || proto->SubClass != bot->getClass() ||
        proto->RequiredLevel > bot->GetLevel() || proto->Spells[0].SpellId <= 0)
        return -1;
    SpellInfo const* use = sSpellMgr->GetSpellInfo(proto->Spells[0].SpellId);
    if (!use)
        return -1;
    uint32 glyph = 0;
    for (uint8 i = 0; i < MAX_SPELL_EFFECTS; ++i)
        if (use->Effects[i].Effect == SPELL_EFFECT_APPLY_GLYPH)
            glyph = use->Effects[i].MiscValue;
    GlyphPropertiesEntry const* properties = glyph ? sGlyphPropertiesStore.LookupEntry(glyph) : nullptr;
    if (!properties)
        return -1;
    for (uint8 slot = 0; slot < MAX_GLYPH_SLOT_INDEX; ++slot)
        if (bot->GetGlyph(slot) == glyph)
            return -1;
    uint32 const unlocked = bot->GetUInt32Value(PLAYER_GLYPHS_ENABLED);
    for (uint8 slot = 0; slot < MAX_GLYPH_SLOT_INDEX; ++slot)
    {
        if (!(unlocked & (1u << slot)) || bot->GetGlyph(slot))
            continue;
        GlyphSlotEntry const* entry = sGlyphSlotStore.LookupEntry(bot->GetGlyphSlot(slot));
        if (entry && entry->TypeFlags == properties->TypeFlags)
            return slot;
    }
    return -1;
}

bool CompanionBrain::WearNow(Player* bot, Item* item)
{
    if (!bot || !item || !bot->IsAlive() || bot->IsInCombat() || item->GetTemplate()->InventoryType == INVTYPE_NON_EQUIP ||
        !sCompanionBotMgr.CanEquip(bot, item->GetTemplate()))
        return false;
    uint16 dest = 0;
    if (bot->CanEquipItem(NULL_SLOT, dest, item, true) != EQUIP_ERR_OK)
        return false;
    // A shield tank keeps its shield: no weapon goes into the off hand.
    if ((dest & 255) == EQUIPMENT_SLOT_OFFHAND && !CompanionBotMgr::IsShield(item->GetTemplate()) &&
        sCompanionBotMgr.TankKeepsShield(bot))
        return false;
    uint32 const entry = item->GetEntry();
    bot->SwapItem(item->GetPos(), dest);
    Item const* worn = bot->GetItemByPos(dest);
    return worn && worn->GetEntry() == entry;
}

void CompanionBrain::AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out)
{
    std::size_t bankReq = 0, props = 0, grpTok = 0;
    std::size_t binds = 0, disbands = 0, exits = 0, drained = 0, failCd = 0, admBlk = 0;
    std::size_t lfgEv = 0, outcomes = 0, completed = 0, recEntered = 0, weights = 0;
    {
        std::lock_guard<std::mutex> lk(gBankReqMutex);
        bankReq = gBankRequests.size();
    }
    {
        std::lock_guard<std::mutex> lk(gPropMutex);
        props = gActiveOrderProps.size();
    }
    {
        std::lock_guard<std::mutex> lk(gGroupTokenMutex);
        grpTok = gGroupTokens.size();
    }
    {
        std::lock_guard<std::mutex> lk(gCoopQueueMutex);
        binds = gPendingCoopBinds.size();
        disbands = gPendingCoopDisbands.size();
        exits = gPendingCoopExits.size();
        drained = gPendingDrainedOpps.size();
        failCd = gFailedBindCooldown.size();
        admBlk = gAdmissionBlockedOpps.size();
        lfgEv = gPendingLfgEvents.size();
        outcomes = gPendingCoopOutcomes.size();
        completed = gPendingCompletedOpps.size();
    }
    {
        std::lock_guard<std::mutex> lk(gLfgBridgeMutex);
        recEntered = gRecordedRunEnteredOpps.size();
    }
    {
        std::lock_guard<std::mutex> lk(_weightMutex);
        weights = _weights.size();
    }
    out.emplace_back("brain_bank_req", bankReq);
    out.emplace_back("brain_props", props);
    out.emplace_back("brain_grp_tok", grpTok);
    out.emplace_back("brain_coop_binds", binds);
    out.emplace_back("brain_coop_disbands", disbands);
    out.emplace_back("brain_coop_exits", exits);
    out.emplace_back("brain_coop_drained", drained);
    out.emplace_back("brain_coop_failcd", failCd);
    out.emplace_back("brain_coop_admblk", admBlk);
    out.emplace_back("brain_coop_lfg", lfgEv);
    out.emplace_back("brain_coop_out", outcomes);
    out.emplace_back("brain_coop_done", completed);
    out.emplace_back("brain_coop_entered", recEntered);
    out.emplace_back("brain_weights", weights);
}

