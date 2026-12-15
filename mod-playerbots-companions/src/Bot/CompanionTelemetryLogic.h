/*
 * Project Crucible: pure, header-only logic for bounded gameplay telemetry (no AzerothCore types).
 *
 * Everything here takes the current time as an argument and holds no globals, so it is deterministic and
 * unit-testable with plain g++ (see tests/test_crucible_telemetry_native.py). CompanionTelemetry.{h,cpp}
 * wraps it with the world-thread plumbing (config, SQL, GM command).
 *
 * Design limits (all enforced here, all counted when hit):
 *   - ring capacity            : events waiting for a flush (newest dropped when full)
 *   - run row cap              : total event rows accepted per scenario attempt
 *   - dedup window             : identical (type, guid, a, b, detail) inside the window collapses
 *   - per (guid, type) rate cap: events per 60 s; milestone types are exempt
 *   - counter key cap          : bounded aggregate keys (spell counters, activity counts)
 *   - flush batch cap          : rows per multi-row INSERT
 * Telemetry reports; it never decides gameplay.
 */
#ifndef PLAYERBOTS_COMPANION_TELEMETRY_LOGIC_H
#define PLAYERBOTS_COMPANION_TELEMETRY_LOGIC_H

#include <algorithm>
#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <deque>
#include <map>
#include <set>
#include <string>
#include <iterator>
#include <unordered_map>
#include <unordered_set>
#include <utility>
#include <vector>

namespace CompanionTelemetryLogic
{
constexpr uint32_t SCHEMA_VERSION = 1;
constexpr size_t MAX_DETAIL_LEN = 96;
constexpr size_t MAX_COUNTER_KEY_LEN = 48;
constexpr size_t MAX_SCENARIO_LEN = 64;

// The order is part of the SQL contract only through Name(); never store the numeric value.
// tests/test_crucible_telemetry_native.py checks that this list equals hearthcore.crucible.telemetry.EVENT_TYPES.
enum class EventType : uint8_t
{
    RunStart,
    RunEnd,
    BotLogin,
    BotLogout,
    BotDeath,
    ActivitySelected,
    ActivityCompleted,
    ActivityFailed,
    ActivityInterrupted,
    CombatEngaged,
    CombatEnded,
    TankPull,
    HealerReady,
    HealerNotReady,
    LfgAdmitted,
    PartyFormed,
    PartyDisbanded,
    DungeonEntered,
    DungeonExited,
    BossEngaged,
    BossKilled,
    PartyWipe,
    StuckDetected,
    NavFailure,
    QuestTurnedIn,
    CraftCompleted,
    CraftFailed,
    OrderDelivered,
    ItemEquipped,
    ScenarioMark,
    DoorNear,  // a closed door the bot cannot open was within reach: observed "near", never proof that it blocked
    LegPath,   // path type and length to the current dungeon waypoint, reused from the path the lead already built
    Count      // bits 0..31 only: counter capabilities start at bit 32 of the run_start mask
};

inline char const* Name(EventType t)
{
    static char const* const kNames[] = {
        "run_start",          "run_end",           "bot_login",        "bot_logout",     "bot_death",
        "activity_selected",  "activity_completed", "activity_failed", "activity_interrupted",
        "combat_engaged",     "combat_ended",      "tank_pull",        "healer_ready",   "healer_not_ready",
        "lfg_admitted",       "party_formed",      "party_disbanded",  "dungeon_entered", "dungeon_exited",
        "boss_engaged",       "boss_killed",       "party_wipe",       "stuck_detected", "nav_failure",
        "quest_turned_in",    "craft_completed",   "craft_failed",     "order_delivered", "item_equipped",
        "scenario_mark",      "door_near",         "leg_path"};
    static_assert(sizeof(kNames) / sizeof(kNames[0]) == static_cast<size_t>(EventType::Count),
                  "event name table must match EventType");
    size_t const i = static_cast<size_t>(t);
    return i < static_cast<size_t>(EventType::Count) ? kNames[i] : "unknown";
}

// Event types this build has an emitter for. A scenario that needs another type is reported
// unsupported_environment by the Python side instead of passing in silence. Keep in step with the hooks in
// docs/crucible/NATIVE_HOOKS.md; tests/test_crucible_telemetry_native.py compares it with the docs table.
constexpr uint64_t ImplementedMask()
{
    uint64_t m = 0;
    EventType const implemented[] = {
        EventType::RunStart,       EventType::RunEnd,           EventType::BotLogin,
        EventType::BotLogout,      EventType::BotDeath,         EventType::ActivitySelected,
        EventType::ActivityCompleted, EventType::ActivityFailed, EventType::ActivityInterrupted,
        EventType::CombatEngaged,  EventType::CombatEnded,      EventType::TankPull,
        EventType::HealerReady,    EventType::HealerNotReady,   EventType::PartyFormed,
        EventType::PartyDisbanded, EventType::DungeonEntered,   EventType::DungeonExited,
        EventType::BossEngaged,    EventType::BossKilled,       EventType::PartyWipe,        EventType::StuckDetected,
        EventType::NavFailure,     EventType::QuestTurnedIn,    EventType::CraftCompleted,
        EventType::OrderDelivered, EventType::ItemEquipped,  EventType::ScenarioMark,
        EventType::DoorNear,       EventType::LegPath};
    for (EventType t : implemented)
        m |= (uint64_t(1) << static_cast<unsigned>(t));
    // Counter capabilities start at bit 32; order matches hearthcore.crucible.telemetry.COUNTER_CAPS.
    // 32 counter:activity (act:<duty>:sel|done|fail|int), 33 counter:nav_yards, 35 counter:damage_healing
    // (CombatAccumulator: damage_done, pet_damage_done, damage_taken, damage_taken_creature, heal_done,
    // heal_received), 39 counter:spell_casts (cast starts only) and 40 counter:resource_samples (hp/mana samples of
    // companions in combat, one per poll) are emitted. 34 abilities (attempt/ok/fail),
    // 36 decision cost, 37 threat table and 38 lease outcomes have no native counter: lease outcomes already exist as
    // a log channel (hearthcore.crucible.logchannel); the others stay unsupported.
    m |= (uint64_t(1) << 32) | (uint64_t(1) << 33) | (uint64_t(1) << 35) | (uint64_t(1) << 39) |
         (uint64_t(1) << 40);
    return m;
}

// Milestone events are never rate-limited or deduplicated: a run cannot be judged without them.
inline bool IsMilestone(EventType t)
{
    switch (t)
    {
        case EventType::RunStart:
        case EventType::RunEnd:
        case EventType::PartyWipe:
        case EventType::BossKilled:
        case EventType::BossEngaged:
        case EventType::DungeonEntered:
        case EventType::DungeonExited:
        case EventType::PartyFormed:
        case EventType::OrderDelivered:
        case EventType::ItemEquipped:
        case EventType::ScenarioMark:
            return true;
        default:
            return false;
    }
}

struct Event
{
    uint64_t seq = 0;
    uint64_t tsMs = 0;
    EventType type = EventType::RunStart;
    uint32_t guid = 0;
    uint32_t groupId = 0;
    uint32_t instanceId = 0;
    uint32_t mapId = 0;
    int64_t a = 0;  // type specific, documented in docs/crucible/NATIVE_TELEMETRY.md
    int64_t b = 0;
    std::string detail;  // short code, never free chat text
    // Optional world position (x, y, z columns; NULL when hasPos is false). Which position it is depends on the type:
    // boss_killed = the boss, nav_failure / leg_path / door_near = the bot (the "from" end).
    bool hasPos = false;
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
};

static_assert(static_cast<unsigned>(EventType::Count) <= 32, "event bits must stay below the counter bits (32+)");

// "x,y,z" with one decimal, for a second position in `detail` (e.g. a nav target). At most 26 characters.
inline std::string FormatPos(float x, float y, float z)
{
    char buf[64];
    std::snprintf(buf, sizeof(buf), "%.1f,%.1f,%.1f", static_cast<double>(x), static_cast<double>(y),
                  static_cast<double>(z));
    return std::string(buf);
}

// Party identity input (RESEARCH_PLAN.md section 16 item 8): member low guids sorted ascending as integers, in decimal,
// joined by ",". The native side hashes this with SHA-256 and keeps the first 16 lowercase hex characters, the same
// key the offline learner computes from #214 identity.participants[].guid.
inline std::string PartyKeyInput(std::vector<uint32_t> guids)
{
    std::sort(guids.begin(), guids.end());
    guids.erase(std::unique(guids.begin(), guids.end()), guids.end());
    std::string out;
    for (uint32_t g : guids)
    {
        if (!out.empty())
            out += ",";
        out += std::to_string(g);
    }
    return out;
}

struct Config
{
    bool enabled = false;  // AiPlayerbot.Companion.Telemetry.Enable (default OFF)
    size_t ringCapacity = 2048;
    size_t maxRowsPerRun = 50000;
    size_t maxRowsPerFlush = 200;
    uint32_t flushIntervalSec = 10;
    uint32_t pollIntervalSec = 2;
    uint32_t dedupWindowMs = 1500;
    uint32_t perGuidTypePerMin = 30;
    size_t maxCounterKeys = 4096;
};

// Remove characters that could end an SQL string or be read as a format placeholder; cap the length.
inline std::string SanitizeText(std::string const& in, size_t maxLen)
{
    std::string out;
    out.reserve(std::min(in.size(), maxLen));
    for (unsigned char c : in)
    {
        if (out.size() >= maxLen)
            break;
        if (c < 0x20 || c == 0x7f || c == '\'' || c == '"' || c == '\\' || c == '{' || c == '}' || c == '`' ||
            c == ';' || c == '%')
            c = '_';
        out.push_back(static_cast<char>(c));
    }
    return out;
}

inline bool ValidScenarioId(std::string const& s)
{
    if (s.size() < 3 || s.size() > MAX_SCENARIO_LEN)
        return false;
    for (size_t i = 0; i < s.size(); ++i)
    {
        char const c = s[i];
        bool const ok = (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || (i > 0 && (c == '_' || c == '.' || c == '-'));
        if (!ok)
            return false;
    }
    return true;
}

inline bool ValidMarkLabel(std::string const& s)
{
    if (s.empty() || s.size() > 40)
        return false;
    for (char c : s)
        if (!((c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '_'))
            return false;
    return true;
}

struct Stats
{
    uint64_t emitted = 0;       // events accepted into the ring
    uint64_t deduped = 0;       // collapsed by the dedup window
    uint64_t rateLimited = 0;   // over the per (guid, type) cap
    uint64_t droppedRing = 0;   // ring full
    uint64_t droppedRowCap = 0; // run row cap reached
    uint64_t counterOverflow = 0;
    uint64_t flushed = 0;       // rows handed to the database
    uint64_t flushErrors = 0;
    bool disabled = false;
};

enum class PushResult : uint8_t
{
    Accepted,
    Deduped,
    RateLimited,
    DroppedRing,
    DroppedRowCap,
    Inactive
};

// Bounded event buffer. Not thread safe: the caller holds one mutex around it.
class Buffer
{
public:
    explicit Buffer(Config cfg = Config()) : _cfg(cfg) {}

    void Configure(Config const& cfg) { _cfg = cfg; }
    Config const& GetConfig() const { return _cfg; }
    Stats const& GetStats() const { return _stats; }
    size_t Pending() const { return _ring.size(); }
    uint64_t AcceptedThisRun() const { return _acceptedRun; }
    uint64_t LastSeq() const { return _seq; }  // highest seq handed out this run (the exporter's _seq_max)

    void ResetRun()
    {
        _ring.clear();
        _dedup.clear();
        _rate.clear();
        _acceptedRun = 0;
        _seq = 0;
        _stats = Stats();
    }

    PushResult Push(Event e, uint64_t nowMs)
    {
        if (!_cfg.enabled)
            return PushResult::Inactive;
        bool const milestone = IsMilestone(e.type);
        // RunEnd may use a small reserve above the cap so a capped run still closes cleanly.
        size_t const reserve = e.type == EventType::RunEnd ? 8 : 0;
        if (_acceptedRun >= _cfg.maxRowsPerRun + reserve)
        {
            ++_stats.droppedRowCap;
            return PushResult::DroppedRowCap;
        }
        if (!milestone)
        {
            std::string const key = DedupKey(e);
            auto it = _dedup.find(key);
            if (it != _dedup.end() && nowMs >= it->second && nowMs - it->second < _cfg.dedupWindowMs)
            {
                ++_stats.deduped;
                return PushResult::Deduped;
            }
            if (_dedup.size() > 8192)
                PruneDedup(nowMs);
            _dedup[key] = nowMs;

            RateWindow& w = _rate[(static_cast<uint64_t>(e.guid) << 8) | static_cast<uint8_t>(e.type)];
            if (nowMs - w.startMs >= 60000 || nowMs < w.startMs)
            {
                w.startMs = nowMs;
                w.count = 0;
            }
            if (w.count >= _cfg.perGuidTypePerMin)
            {
                ++_stats.rateLimited;
                return PushResult::RateLimited;
            }
            ++w.count;
            if (_rate.size() > 8192)
                PruneRate(nowMs);
        }
        if (_ring.size() >= _cfg.ringCapacity + reserve)
        {
            ++_stats.droppedRing;
            return PushResult::DroppedRing;
        }
        e.seq = ++_seq;
        e.tsMs = nowMs;
        e.detail = SanitizeText(e.detail, MAX_DETAIL_LEN);
        _ring.push_back(std::move(e));
        ++_acceptedRun;
        ++_stats.emitted;
        return PushResult::Accepted;
    }

    // Oldest first, at most `max` rows (0 = the configured batch size).
    std::vector<Event> Drain(size_t max = 0)
    {
        size_t const n = std::min(_ring.size(), max ? max : _cfg.maxRowsPerFlush);
        std::vector<Event> out(_ring.begin(), _ring.begin() + static_cast<std::ptrdiff_t>(n));
        _ring.erase(_ring.begin(), _ring.begin() + static_cast<std::ptrdiff_t>(n));
        return out;
    }

    void NoteFlushed(size_t rows) { _stats.flushed += rows; }
    void NoteFlushError() { ++_stats.flushErrors; }

    bool ShouldFlush(uint64_t nowMs, uint64_t lastFlushMs) const
    {
        if (_ring.empty())
            return false;
        if (_ring.size() >= _cfg.maxRowsPerFlush)
            return true;
        return nowMs >= lastFlushMs && nowMs - lastFlushMs >= static_cast<uint64_t>(_cfg.flushIntervalSec) * 1000;
    }

private:
    struct RateWindow
    {
        uint64_t startMs = 0;
        uint32_t count = 0;
    };

    static std::string DedupKey(Event const& e)
    {
        return std::to_string(static_cast<unsigned>(e.type)) + "|" + std::to_string(e.guid) + "|" +
               std::to_string(e.a) + "|" + std::to_string(e.b) + "|" + e.detail;
    }
    void PruneDedup(uint64_t nowMs)
    {
        for (auto it = _dedup.begin(); it != _dedup.end();)
            it = (nowMs >= it->second && nowMs - it->second >= _cfg.dedupWindowMs) ? _dedup.erase(it) : std::next(it);
    }
    void PruneRate(uint64_t nowMs)
    {
        for (auto it = _rate.begin(); it != _rate.end();)
            it = (nowMs >= it->second.startMs && nowMs - it->second.startMs >= 60000) ? _rate.erase(it) : std::next(it);
    }

    Config _cfg;
    Stats _stats;
    std::deque<Event> _ring;
    std::unordered_map<std::string, uint64_t> _dedup;
    std::unordered_map<uint64_t, RateWindow> _rate;
    uint64_t _acceptedRun = 0;
    uint64_t _seq = 0;
};

// Aggregated counters (ability attempts, activity counts). One row per (guid, key) per run, never per tick.
class CounterSet
{
public:
    struct Row
    {
        uint32_t guid;
        std::string key;
        int64_t delta;
    };

    void SetMaxKeys(size_t n) { _maxKeys = n; }
    uint64_t Overflow() const { return _overflow; }
    size_t Size() const { return _values.size(); }

    void Add(uint32_t guid, std::string const& rawKey, int64_t delta = 1)
    {
        std::string const key = SanitizeText(rawKey, MAX_COUNTER_KEY_LEN);
        auto k = std::make_pair(guid, key);
        auto it = _values.find(k);
        if (it == _values.end())
        {
            if (_values.size() >= _maxKeys)
            {
                ++_overflow;
                return;
            }
            it = _values.emplace(k, 0).first;
        }
        it->second += delta;
    }

    // Like Add, but the key is written at the next drain even when its value is 0, so that a zero is a recorded fact
    // and not a missing row (integrity counters at run_end).
    void AddAlways(uint32_t guid, std::string const& rawKey, int64_t delta)
    {
        Add(guid, rawKey, delta);
        auto k = std::make_pair(guid, SanitizeText(rawKey, MAX_COUNTER_KEY_LEN));
        if (_values.count(k))
            _force.insert(k);
    }

    // Returns the increments since the last drain; the set keeps its keys (so the cap is per run).
    std::vector<Row> DrainDeltas()
    {
        std::vector<Row> out;
        for (auto& kv : _values)
        {
            int64_t const d = kv.second - _flushed[kv.first];
            bool const forced = _force.erase(kv.first) > 0;  // erase in every case: a forced key is written once
            if (d != 0 || forced)
            {
                out.push_back(Row{kv.first.first, kv.first.second, d});
                _flushed[kv.first] = kv.second;
            }
        }
        return out;
    }

    int64_t Get(uint32_t guid, std::string const& key) const
    {
        auto it = _values.find(std::make_pair(guid, key));
        return it == _values.end() ? 0 : it->second;
    }

    void Reset()
    {
        _values.clear();
        _flushed.clear();
        _force.clear();
        _overflow = 0;
    }

private:
    std::map<std::pair<uint32_t, std::string>, int64_t> _values;
    std::map<std::pair<uint32_t, std::string>, int64_t> _flushed;
    std::set<std::pair<uint32_t, std::string>> _force;
    size_t _maxKeys = 4096;
    uint64_t _overflow = 0;
};

// Ability outcome codes for CounterSet keys: spell:<id>:attempt, spell:<id>:ok, spell:<id>:fail_<reason>.
inline std::string SpellKey(uint32_t spellId, char const* what)
{
    return "spell:" + std::to_string(spellId) + ":" + (what ? what : "attempt");
}

// Per-companion state sampled on the world thread; transitions between two samples become events.
struct Snapshot
{
    bool online = false;
    bool alive = true;
    bool inCombat = false;
    uint32_t groupId = 0;
    uint32_t mapId = 0;
    uint32_t instanceId = 0;
    bool dungeonMap = false;
    uint64_t equipHash = 0;
    uint32_t groupSize = 0;
    std::string partySig;  // 16 hex of SHA-256 over PartyKeyInput(member guids); empty outside a group
};

// Pure transition detection. `prev` is null for the first sample of a guid.
inline std::vector<Event> DiffSnapshots(uint32_t guid, Snapshot const* prev, Snapshot const& cur)
{
    std::vector<Event> out;
    auto make = [&](EventType t, int64_t a, int64_t b, char const* detail) {
        Event e;
        e.type = t;
        e.guid = guid;
        e.groupId = cur.groupId;
        e.instanceId = cur.instanceId;
        e.mapId = cur.mapId;
        e.a = a;
        e.b = b;
        e.detail = detail ? detail : "";
        out.push_back(std::move(e));
    };
    if (!prev)
    {
        // First sample only establishes a baseline. A run start is not a transition.
        return out;
    }
    if (cur.inCombat && !prev->inCombat)
        make(EventType::CombatEngaged, cur.groupSize, 0, "");
    if (!cur.inCombat && prev->inCombat)
        make(EventType::CombatEnded, cur.alive ? 1 : 0, 0, "");
    if (cur.groupId != prev->groupId)
    {
        if (cur.groupId != 0)
            make(EventType::PartyFormed, cur.groupSize, 0, cur.partySig.c_str());
        else
        {
            Event e;
            e.type = EventType::PartyDisbanded;
            e.guid = guid;
            e.groupId = prev->groupId;
            e.instanceId = prev->instanceId;
            e.mapId = cur.mapId;
            out.push_back(std::move(e));
        }
    }
    else if (cur.groupId != 0 && !cur.partySig.empty() && cur.partySig != prev->partySig)
        make(EventType::PartyFormed, cur.groupSize, 1, cur.partySig.c_str());  // b=1: same group, new composition
    bool const wasIn = prev->dungeonMap;
    bool const isIn = cur.dungeonMap;
    if (isIn && (!wasIn || cur.instanceId != prev->instanceId))
        make(EventType::DungeonEntered, cur.mapId, cur.instanceId, "");
    if (wasIn && (!isIn || cur.instanceId != prev->instanceId))
    {
        Event e;
        e.type = EventType::DungeonExited;
        e.guid = guid;
        e.groupId = prev->groupId;
        e.instanceId = prev->instanceId;
        e.mapId = prev->mapId;
        e.a = prev->mapId;
        e.b = prev->instanceId;
        out.push_back(std::move(e));
    }
    if (cur.equipHash != prev->equipHash)
        make(EventType::ItemEquipped, static_cast<int64_t>(cur.equipHash & 0x7fffffff), 0, "equip_hash_changed");
    return out;
}

// Edge detector for boolean state such as pull readiness: true only when the value changed.
class EdgeTracker
{
public:
    // Returns true when `value` differs from the last stored value (first sight counts).
    bool Changed(uint32_t key, bool value)
    {
        auto it = _last.find(key);
        if (it != _last.end() && it->second == value)
            return false;
        if (it == _last.end() && _last.size() >= 1024)
            _last.clear();  // bounded: forgetting only costs one repeated edge
        _last[key] = value;
        return true;
    }
    // Last stored value, if any. Lets a later event report the readiness seen at the last gate check.
    bool Peek(uint32_t key, bool& out) const
    {
        auto it = _last.find(key);
        if (it == _last.end())
            return false;
        out = it->second;
        return true;
    }
    void Forget(uint32_t key) { _last.erase(key); }
    void Clear() { _last.clear(); }

private:
    std::unordered_map<uint32_t, bool> _last;
};

// Wipe detector for one group+instance: a wipe is "every member dead", counted once until someone lives again.
// This is the definition issue #44 asks for. Two dead bots in town, or one boss kill, never count.
class WipeDetector
{
public:
    // Returns true exactly once when the last living member of a group inside an instance dies.
    bool NoteDeath(uint32_t groupId, uint32_t instanceId, uint32_t livingMembersAfter, bool inDungeon)
    {
        if (!inDungeon || groupId == 0 || instanceId == 0 || livingMembersAfter != 0)
            return false;
        uint64_t const key = (static_cast<uint64_t>(groupId) << 32) | instanceId;
        if (_open.count(key))
            return false;
        if (_open.size() >= 256)
            _open.clear();
        _open.insert(key);
        return true;
    }
    void NoteRecovered(uint32_t groupId, uint32_t instanceId)
    {
        _open.erase((static_cast<uint64_t>(groupId) << 32) | instanceId);
    }
    void Clear() { _open.clear(); }

private:
    std::unordered_set<uint64_t> _open;
};

// ---- SQL text builders (pure) ------------------------------------------------------------------------------

// ",x,y,z" values for the insert: three NULLs without a position. Non-finite values are written as NULL too.
inline std::string PosSql(Event const& e)
{
    auto one = [](float v) -> std::string {
        if (!(v == v) || v > 1.0e7f || v < -1.0e7f)
            return "NULL";
        char buf[32];
        std::snprintf(buf, sizeof(buf), "%.2f", static_cast<double>(v));
        return std::string(buf);
    };
    std::string const x = one(e.x), y = one(e.y), z = one(e.z);
    if (!e.hasPos || x == "NULL" || y == "NULL" || z == "NULL")
        return "NULL,NULL,NULL";  // all three or none: a partial position is not a position
    return x + "," + y + "," + z;
}

inline std::string BuildEventInsert(std::vector<Event> const& events, std::string const& scenario, uint32_t attempt)
{
    if (events.empty())
        return std::string();
    std::string sql =
        "INSERT INTO `companion_telemetry_events` (`scenario_id`,`attempt_id`,`seq`,`ts_ms`,`event_type`,`guid`,"
        "`group_id`,`instance_id`,`map_id`,`val_a`,`val_b`,`detail`,`x`,`y`,`z`) VALUES ";
    bool first = true;
    for (Event const& e : events)
    {
        if (!first)
            sql += ",";
        first = false;
        sql += "('" + SanitizeText(scenario, MAX_SCENARIO_LEN) + "'," + std::to_string(attempt) + "," +
               std::to_string(e.seq) + "," + std::to_string(e.tsMs) + ",'" + Name(e.type) + "'," +
               std::to_string(e.guid) + "," + std::to_string(e.groupId) + "," + std::to_string(e.instanceId) + "," +
               std::to_string(e.mapId) + "," + std::to_string(e.a) + "," + std::to_string(e.b) + ",'" +
               SanitizeText(e.detail, MAX_DETAIL_LEN) + "'," + PosSql(e) + ")";
    }
    return sql;
}

// Counter rows use an additive upsert so repeated flushes of deltas accumulate. Alias syntax needs MySQL >= 8.0.19.
inline std::string BuildCounterUpsert(std::vector<CounterSet::Row> const& rows, std::string const& scenario,
                                      uint32_t attempt)
{
    if (rows.empty())
        return std::string();
    std::string sql =
        "INSERT INTO `companion_telemetry_counters` (`scenario_id`,`attempt_id`,`guid`,`counter_key`,`value`) VALUES ";
    bool first = true;
    for (CounterSet::Row const& r : rows)
    {
        if (!first)
            sql += ",";
        first = false;
        sql += "('" + SanitizeText(scenario, MAX_SCENARIO_LEN) + "'," + std::to_string(attempt) + "," +
               std::to_string(r.guid) + ",'" + SanitizeText(r.key, MAX_COUNTER_KEY_LEN) + "'," +
               std::to_string(r.delta) + ")";
    }
    sql += " AS new_row ON DUPLICATE KEY UPDATE `companion_telemetry_counters`.`value` = `companion_telemetry_counters`.`value` + new_row.`value`";
    return sql;
}

// Lock-free per-companion combat totals for hooks that fire on map threads (damage, heal, spell cast). A fixed
// open-addressing table of kSlots entries: no allocation, no lock, no SQL on the hot path. A guid that finds no free
// slot is counted in Dropped() and not stored. Drain() runs on the world thread at the poll interval and moves the
// totals into the bounded CounterSet, so the SQL volume is the same as for any other counter.
class CombatAccumulator
{
public:
    static constexpr size_t kSlots = 128;
    enum Field : unsigned
    {
        DamageDone = 0,     // player's own damage (spells, melee, DoT ticks) as reported to UnitScript::OnDamage
        PetDamageDone,      // damage by the player's pet or guardian, credited to the owner
        DamageTaken,        // damage taken from any source
        DamageTakenCreature,  // the part of DamageTaken that came from a creature
        HealDone,           // effective healing (UnitScript::OnHeal gain; overheal is not visible there)
        HealReceived,
        SpellCasts,         // spell cast starts (PlayerScript::OnPlayerSpellCast); NOT success or failure
        FieldCount
    };

    static char const* FieldKey(unsigned f)
    {
        static char const* const keys[FieldCount] = {"damage_done", "pet_damage_done", "damage_taken",
                                                     "damage_taken_creature", "heal_done", "heal_received",
                                                     "spell_casts"};
        return f < FieldCount ? keys[f] : "";
    }

    void Add(uint32_t guid, Field f, uint64_t amount)
    {
        if (guid == 0 || f >= FieldCount)
            return;
        Slot* s = Find(guid);
        if (!s)
        {
            _dropped.fetch_add(1, std::memory_order_relaxed);
            return;
        }
        s->v[f].fetch_add(amount, std::memory_order_relaxed);
    }

    struct Row
    {
        uint32_t guid;
        Field field;
        uint64_t value;
    };

    // Returns and clears every non-zero total. Slots stay claimed, so a guid keeps its slot for the run.
    std::vector<Row> Drain()
    {
        std::vector<Row> out;
        for (Slot& s : _slots)
        {
            uint32_t const g = s.guid.load(std::memory_order_acquire);
            if (!g)
                continue;
            for (unsigned f = 0; f < FieldCount; ++f)
            {
                uint64_t const v = s.v[f].exchange(0, std::memory_order_relaxed);
                if (v)
                    out.push_back(Row{g, static_cast<Field>(f), v});
            }
        }
        return out;
    }

    uint64_t Dropped() const { return _dropped.load(std::memory_order_relaxed); }

    void Reset()
    {
        for (Slot& s : _slots)
        {
            for (auto& a : s.v)
                a.store(0, std::memory_order_relaxed);
            s.guid.store(0, std::memory_order_release);
        }
        _dropped.store(0, std::memory_order_relaxed);
    }

private:
    struct Slot
    {
        std::atomic<uint32_t> guid{0};
        std::array<std::atomic<uint64_t>, FieldCount> v{};
    };

    Slot* Find(uint32_t guid)
    {
        size_t const start = (static_cast<size_t>(guid) * 2654435761u) % kSlots;
        for (size_t i = 0; i < kSlots; ++i)
        {
            Slot& s = _slots[(start + i) % kSlots];
            uint32_t cur = s.guid.load(std::memory_order_acquire);
            if (cur == guid)
                return &s;
            if (cur == 0)
            {
                uint32_t expected = 0;
                if (s.guid.compare_exchange_strong(expected, guid, std::memory_order_acq_rel) || expected == guid)
                    return &s;
            }
        }
        return nullptr;
    }

    std::array<Slot, kSlots> _slots;
    std::atomic<uint64_t> _dropped{0};
};

// Pure boss-kill credit selection (#308): when the killer (or pet owner) is a companion, credit that GUID;
// otherwise, if any same-instance party member is a companion, credit the lowest companion GUID so participant-filtered
// telemetry reports never drop a boss kill; otherwise fall back to killerGuid.
inline uint32_t SelectBossKillCreditGuid(uint32_t killerGuid, bool killerIsCompanion,
                                         std::vector<uint32_t> const& partyCompanionGuids)
{
    if (killerIsCompanion && killerGuid != 0)
        return killerGuid;
    uint32_t best = 0;
    for (uint32_t g : partyCompanionGuids)
    {
        if (g != 0 && (best == 0 || g < best))
            best = g;
    }
    return best != 0 ? best : killerGuid;
}

}  // namespace CompanionTelemetryLogic

#endif
