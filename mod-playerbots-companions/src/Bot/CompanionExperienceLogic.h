/*
 * Copyright (C) 2016+ AzerothCore <www.azerothcore.org>, released under GNU GPL v2 license, you may redistribute it
 * and/or modify it under version 2 of the License, or (at your option), any later version.
 */

// CompanionExperienceLogic.h — research prototype for experience-informed dungeon navigation (NOT WIRED).
//
// Header-only C++17: no AzerothCore types, no clock, no RNG, no I/O. Parsing and decisions do not allocate;
// PriorsStore (publication) allocates once per reload and takes one mutex per snapshot. The caller passes the
// priors text and the current unix time. Nothing includes this header
// yet; there is no config key and no runtime effect. See docs/experience/RESEARCH_PLAN.md.
//
// What it does when a future adapter calls it:
//   * ParsePriors(): reads the versioned text file that `python3 -m hearthcore.experience.export` writes from
//     the offline ledger. Any malformed, non-finite, out-of-range or over-capacity line rejects the WHOLE file
//     (fail closed). A rejected file means "no priors", which means stock behaviour.
//   * ChooseRoute(): hand-authored routes (LookupDungeonRoute: Stockade 34, Deadmines 36) always win. A learned
//     route is offered only for a map with NO hand-authored route, only when enabled, unexpired, and every
//     waypoint is at or above the confidence floor. Otherwise: no route, exactly as today.
//   * AttemptGuard: a per-attempt circuit breaker. After maxPriorFailures contradictions (unreachable leg,
//     landmark not found, no progress) the attempt stops using priors for the rest of the attempt.
//   * RouteDisagreement(): shadow comparison of a learned route against a hand-authored one (held-out test).
//
// Cost: ParsePriors is O(file) once per reload (any thread). ChooseRoute is O(maps). IsBlockedLeg is
// O(blocked edges of one map), capped at kMaxBlocked. No per-tick allocation; Snapshot() is one mutex + refcount.
// The header is no longer allocation-free: PriorsStore allocates one table per successful reload.

#ifndef MOD_PLAYERBOTS_COMPANION_EXPERIENCE_LOGIC_H
#define MOD_PLAYERBOTS_COMPANION_EXPERIENCE_LOGIC_H

#include <cmath>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <memory>
#include <mutex>

namespace CompanionExperience
{
constexpr std::uint32_t kSchemaVersion = 2;  // 2: blocked edges are directed; corridor waypoints exported
constexpr std::uint32_t kMaxMaps = 16;
constexpr std::uint32_t kMaxWaypoints = 32;
constexpr std::uint32_t kMaxBlocked = 256;
constexpr std::size_t kMaxLine = 160;
constexpr float kCellXY = 8.0f;  // must match hearthcore/experience/topo.py CELL_XY
constexpr float kCellZ = 5.0f;   // must match topo.py CELL_Z
constexpr float kCoordLimit = 20000.0f;

enum class WaypointKind : std::uint8_t
{
    BossKill = 1,
    Lever = 2,
    Door = 3,
    Corridor = 4,
};

struct PriorWaypoint
{
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
    WaypointKind kind = WaypointKind::Corridor;
    std::uint32_t entry = 0;
    float confidence = 0.0f;
};

struct Cell
{
    std::int32_t cx = 0;
    std::int32_t cy = 0;
    std::int32_t cz = 0;
};

inline bool operator==(Cell const& a, Cell const& b)
{
    return a.cx == b.cx && a.cy == b.cy && a.cz == b.cz;
}

// A directed traversal (schema 2): moving from cell a to cell b failed (unreachable) in enough independent
// attempts. The reverse move b -> a is not implied.
struct BlockedEdge
{
    Cell a;
    Cell b;
};

struct MapPriors
{
    std::uint32_t mapId = 0;
    std::uint64_t expiresUnix = 0;
    std::uint32_t sources = 0;  // distinct attempts behind the weakest waypoint
    std::uint32_t waypointCount = 0;
    PriorWaypoint waypoints[kMaxWaypoints];
    std::uint32_t blockedCount = 0;
    BlockedEdge blocked[kMaxBlocked];
};

struct PriorsTable
{
    bool valid = false;
    std::uint32_t mapCount = 0;
    MapPriors maps[kMaxMaps];

    // Clears counts only (O(maps)); no large temporaries. The table is ~110 KB: keep it static or on the heap.
    void Reset()
    {
        valid = false;
        for (std::uint32_t i = 0; i < mapCount; ++i)
        {
            maps[i].waypointCount = 0;
            maps[i].blockedCount = 0;
        }
        mapCount = 0;
    }

    MapPriors* FindMutable(std::uint32_t mapId)
    {
        for (std::uint32_t i = 0; i < mapCount; ++i)
            if (maps[i].mapId == mapId)
                return &maps[i];
        return nullptr;
    }

    MapPriors const* Find(std::uint32_t mapId) const
    {
        if (!valid)
            return nullptr;
        for (std::uint32_t i = 0; i < mapCount; ++i)
            if (maps[i].mapId == mapId)
                return &maps[i];
        return nullptr;
    }
};

enum class ParseError : std::uint8_t
{
    None = 0,
    Empty,
    BadHeader,
    BadVersion,
    LineTooLong,
    UnknownRecord,
    BadNumber,
    NonFinite,
    OutOfRange,
    UnknownMap,
    DuplicateMap,
    TooManyMaps,
    TooManyWaypoints,
    TooManyBlocked,
    MissingEnd,
};

struct ParseResult
{
    ParseError error = ParseError::None;
    std::uint32_t line = 0;  // 1-based line of the first error
};

namespace detail
{
inline bool ParseU64(char const*& p, std::uint64_t& out)
{
    while (*p == ' ')
        ++p;
    if (*p < '0' || *p > '9')
        return false;
    std::uint64_t v = 0;
    int digits = 0;
    while (*p >= '0' && *p <= '9')
    {
        if (++digits > 19)
            return false;
        v = v * 10 + static_cast<std::uint64_t>(*p - '0');
        ++p;
    }
    out = v;
    return *p == ' ' || *p == '\0';
}

inline bool ParseI32(char const*& p, std::int32_t& out)
{
    while (*p == ' ')
        ++p;
    bool neg = false;
    if (*p == '-')
    {
        neg = true;
        ++p;
        if (*p < '0' || *p > '9')
            return false;  // "- 5" is not a number
    }
    std::uint64_t v = 0;
    if (!ParseU64(p, v) || v > 2147483647ull)
        return false;
    out = neg ? -static_cast<std::int32_t>(v) : static_cast<std::int32_t>(v);
    return true;
}

// Locale-independent decimal parser: [-]digits[.digits]. No exponents, no inf/nan, bounded length.
inline bool ParseFloat(char const*& p, float& out)
{
    while (*p == ' ')
        ++p;
    bool neg = false;
    if (*p == '-')
    {
        neg = true;
        ++p;
    }
    if (*p < '0' || *p > '9')
        return false;
    double v = 0.0;
    int digits = 0;
    while (*p >= '0' && *p <= '9')
    {
        if (++digits > 9)
            return false;
        v = v * 10.0 + (*p - '0');
        ++p;
    }
    if (*p == '.')
    {
        ++p;
        double scale = 0.1;
        int frac = 0;
        if (*p < '0' || *p > '9')
            return false;
        while (*p >= '0' && *p <= '9')
        {
            if (++frac > 6)
                return false;
            v += (*p - '0') * scale;
            scale *= 0.1;
            ++p;
        }
    }
    if (*p != ' ' && *p != '\0')
        return false;
    out = static_cast<float>(neg ? -v : v);
    return std::isfinite(out);
}

inline bool AtEnd(char const* p)
{
    while (*p == ' ')
        ++p;
    return *p == '\0';
}
}  // namespace detail

// Text format (one record per line, ASCII, '\n' separated, no comments):
//   HCEXP <schema>
//   M <mapId> <expiresUnix> <sources>
//   W <mapId> <kind 1-4> <entry> <x> <y> <z> <confidence 0-1>
//   B <mapId> <ax> <ay> <az> <bx> <by> <bz>   (blocked DIRECTED edge: moving from cell a to cell b failed)
//   END
// A map must be declared (M) before its W/B lines. Waypoints keep file order (the exporter writes consensus order).
// `out` is filled in place and is only marked valid after END; on any error it is Reset() (fail closed).
inline ParseResult ParsePriors(char const* text, std::size_t len, PriorsTable& out)
{
    out.Reset();
    ParseResult r;
    if (text == nullptr || len == 0)
    {
        r.error = ParseError::Empty;
        return r;
    }
    char line[kMaxLine + 1];
    std::size_t pos = 0;
    std::uint32_t lineNo = 0;
    bool sawHeader = false;
    bool sawEnd = false;
    auto fail = [&](ParseError e) {
        r.error = e;
        r.line = lineNo;
        out.Reset();
        return r;
    };
    while (pos < len)
    {
        std::size_t n = 0;
        while (pos < len && text[pos] != '\n')
        {
            if (text[pos] == '\0')
            {
                ++lineNo;
                return fail(ParseError::BadNumber);  // embedded NUL: never silently truncate a line
            }
            if (n >= kMaxLine)
            {
                ++lineNo;
                return fail(ParseError::LineTooLong);
            }
            line[n++] = text[pos++];
        }
        ++pos;  // skip '\n'
        ++lineNo;
        line[n] = '\0';
        if (n == 0)
            continue;
        if (sawEnd)
            return fail(ParseError::UnknownRecord);  // nothing may follow END
        char const* p = line;
        if (!sawHeader)
        {
            if (std::strncmp(p, "HCEXP ", 6) != 0)
                return fail(ParseError::BadHeader);
            p += 5;
            std::uint64_t v = 0;
            if (!detail::ParseU64(p, v) || !detail::AtEnd(p))
                return fail(ParseError::BadHeader);
            if (v != kSchemaVersion)
                return fail(ParseError::BadVersion);
            sawHeader = true;
            continue;
        }
        if (std::strcmp(p, "END") == 0)
        {
            sawEnd = true;
            continue;
        }
        if (p[1] != ' ')
            return fail(ParseError::UnknownRecord);
        char const tag = p[0];
        p += 1;
        std::uint64_t mapId = 0;
        if (!detail::ParseU64(p, mapId) || mapId > 100000)
            return fail(ParseError::BadNumber);
        if (tag == 'M')
        {
            std::uint64_t expires = 0, sources = 0;
            if (!detail::ParseU64(p, expires) || !detail::ParseU64(p, sources) || !detail::AtEnd(p))
                return fail(ParseError::BadNumber);
            if (out.FindMutable(static_cast<std::uint32_t>(mapId)) != nullptr)
                return fail(ParseError::DuplicateMap);
            if (out.mapCount >= kMaxMaps)
                return fail(ParseError::TooManyMaps);
            if (sources == 0 || sources > 1000000)
                return fail(ParseError::OutOfRange);
            MapPriors& m = out.maps[out.mapCount++];
            m.mapId = static_cast<std::uint32_t>(mapId);
            m.expiresUnix = expires;
            m.sources = static_cast<std::uint32_t>(sources);
            m.waypointCount = 0;
            m.blockedCount = 0;
            continue;
        }
        MapPriors* m = out.FindMutable(static_cast<std::uint32_t>(mapId));
        if (m == nullptr)
            return fail(ParseError::UnknownMap);
        if (tag == 'W')
        {
            std::uint64_t kind = 0, entry = 0;
            PriorWaypoint w;
            if (!detail::ParseU64(p, kind) || !detail::ParseU64(p, entry) || !detail::ParseFloat(p, w.x) ||
                !detail::ParseFloat(p, w.y) || !detail::ParseFloat(p, w.z) || !detail::ParseFloat(p, w.confidence) ||
                !detail::AtEnd(p))
                return fail(ParseError::BadNumber);
            if (kind < 1 || kind > 4 || entry > 0xFFFFFFFFull)
                return fail(ParseError::OutOfRange);
            if (std::fabs(w.x) > kCoordLimit || std::fabs(w.y) > kCoordLimit || std::fabs(w.z) > kCoordLimit ||
                w.confidence < 0.0f || w.confidence > 1.0f)
                return fail(ParseError::OutOfRange);
            if (m->waypointCount >= kMaxWaypoints)
                return fail(ParseError::TooManyWaypoints);
            w.kind = static_cast<WaypointKind>(kind);
            w.entry = static_cast<std::uint32_t>(entry);
            m->waypoints[m->waypointCount++] = w;
            continue;
        }
        if (tag == 'B')
        {
            BlockedEdge c;
            if (!detail::ParseI32(p, c.a.cx) || !detail::ParseI32(p, c.a.cy) || !detail::ParseI32(p, c.a.cz) ||
                !detail::ParseI32(p, c.b.cx) || !detail::ParseI32(p, c.b.cy) || !detail::ParseI32(p, c.b.cz) ||
                !detail::AtEnd(p))
                return fail(ParseError::BadNumber);
            if (c.a == c.b)
                return fail(ParseError::OutOfRange);
            if (m->blockedCount >= kMaxBlocked)
                return fail(ParseError::TooManyBlocked);
            m->blocked[m->blockedCount++] = c;
            continue;
        }
        return fail(ParseError::UnknownRecord);
    }
    if (!sawHeader)
        return fail(ParseError::BadHeader);
    if (!sawEnd)
        return fail(ParseError::MissingEnd);  // truncated file
    out.valid = true;
    return r;
}

struct Config
{
    bool enable = false;            // default OFF; no config key exists yet
    float minConfidence = 0.65f;    // matches ledger Policy.promote_lower_bound
    std::uint32_t minWaypoints = 2;
    std::uint32_t minSources = 5;
    std::uint32_t maxPriorFailures = 2;  // matches failures.py RECOVERY[prior_contradicted]
};

enum class RouteSource : std::uint8_t
{
    None = 0,     // no route: today's behaviour for 90 of 92 supported dungeons
    Stock = 1,    // hand-authored LookupDungeonRoute
    Learned = 2,  // offline-learned priors
};

// `learned` points into the table passed to ChooseRoute and is valid only while that table is alive.
// With PriorsStore, keep the RouteDecision (which owns the snapshot), never the bare pointer.
struct RouteChoice
{
    RouteSource source = RouteSource::None;
    MapPriors const* learned = nullptr;
};

inline RouteChoice ChooseRoute(std::uint32_t mapId, bool hasStockRoute, PriorsTable const& priors,
                               std::uint64_t nowUnix, Config const& cfg)
{
    RouteChoice c;
    if (hasStockRoute)
    {
        c.source = RouteSource::Stock;  // hand-authored data stays authoritative
        return c;
    }
    if (!cfg.enable)
        return c;
    MapPriors const* m = priors.Find(mapId);
    if (m == nullptr || nowUnix >= m->expiresUnix || m->waypointCount < cfg.minWaypoints ||
        m->sources < cfg.minSources)
        return c;
    for (std::uint32_t i = 0; i < m->waypointCount; ++i)
        if (!(m->waypoints[i].confidence >= cfg.minConfidence))
            return c;
    c.source = RouteSource::Learned;
    c.learned = m;
    return c;
}

inline std::int32_t CellOf(float v, float size)
{
    return static_cast<std::int32_t>(std::floor(v / size));
}

inline bool InWorld(float v)
{
    return std::isfinite(v) && std::fabs(v) <= kCoordLimit;  // guards the float->int cast in CellOf
}

inline Cell CellAt(float x, float y, float z)
{
    return Cell{CellOf(x, kCellXY), CellOf(y, kCellXY), CellOf(z, kCellZ)};
}

// True when the learned priors say moving FROM the first position TO the second failed before. Directed (schema 2,
// review finding F3): a one-way drop that failed upward is still allowed downward.
// Non-finite or out-of-world positions are never "blocked" (no prior -> stock behaviour).
inline bool IsBlockedLeg(MapPriors const* m, float fx, float fy, float fz, float tx, float ty, float tz)
{
    if (m == nullptr || !InWorld(fx) || !InWorld(fy) || !InWorld(fz) || !InWorld(tx) || !InWorld(ty) ||
        !InWorld(tz))
        return false;
    Cell const a = CellAt(fx, fy, fz), b = CellAt(tx, ty, tz);
    for (std::uint32_t i = 0; i < m->blockedCount; ++i)
    {
        BlockedEdge const& e = m->blocked[i];
        if (e.a == a && e.b == b)
            return true;
    }
    return false;
}

// Publication (replaces the first draft's two-slot double buffer, which ThreadSanitizer showed racing: after two
// reloads the loader overwrote the slot a slow reader was still reading, and readers saw torn tables).
//
// Invariants, each enforced by the type system or the lock:
//   1. A published table is immutable: it is only reachable as shared_ptr<const PriorsTable>.
//   2. A reader's table lives as long as the reader holds its snapshot, whatever the number of reloads
//      (reference count), so there is no reader-lifetime assumption at all.
//   3. All writes to a new table happen before the mutex unlock that publishes it, and a reader's lock acquire
//      happens after that unlock, so the reader sees a fully parsed table (mutex happens-before).
//   4. A failed parse never publishes: the previous snapshot stays in force with its own expiry.
// Cost: one uncontended mutex lock/unlock and one atomic refcount increment per Snapshot() call (a decision, not
// a tick); one ~110 KB heap allocation per successful reload. The old table is freed by whichever thread drops
// the last reference.
class PriorsStore
{
public:
    std::shared_ptr<PriorsTable const> Snapshot() const
    {
        std::lock_guard<std::mutex> lock(_mutex);
        return _current;  // may be null: no priors -> stock behaviour
    }

    // Any thread. Parsing is outside the lock. Each call takes a ticket at entry; a parse publishes only if no
    // later-started reload has already published, so the newest started reload wins even when two parses finish
    // out of order (a slow old file can never overwrite a faster new one).
    ParseResult Reload(char const* text, std::size_t len)
    {
        std::uint64_t ticket;
        {
            std::lock_guard<std::mutex> lock(_mutex);
            ticket = ++_nextTicket;
        }
        std::shared_ptr<PriorsTable> next = std::make_shared<PriorsTable>();
        ParseResult r = ParsePriors(text, len, *next);
        if (r.error == ParseError::None)
        {
            std::shared_ptr<PriorsTable const> frozen = std::move(next);
            std::lock_guard<std::mutex> lock(_mutex);
            if (ticket > _publishedTicket)
            {
                _current.swap(frozen);
                _publishedTicket = ticket;
                ++_generation;
            }
        }  // `frozen` (the previous or the stale table) is released here, outside the lock
        return r;
    }

    std::uint64_t Generation() const
    {
        std::lock_guard<std::mutex> lock(_mutex);
        return _generation;
    }

private:
    mutable std::mutex _mutex;
    std::shared_ptr<PriorsTable const> _current;
    std::uint64_t _generation = 0;
    std::uint64_t _nextTicket = 0;       // guarded by _mutex
    std::uint64_t _publishedTicket = 0;  // guarded by _mutex
};

// A route decision that owns the snapshot its pointer refers to. Use this rather than a bare RouteChoice when the
// decision outlives the call (e.g. stored with the attempt).
struct RouteDecision
{
    std::shared_ptr<PriorsTable const> snapshot;
    RouteChoice choice;
};

inline RouteDecision Decide(PriorsStore const& store, std::uint32_t mapId, bool hasStockRoute, std::uint64_t nowUnix,
                            Config const& cfg)
{
    RouteDecision d;
    d.snapshot = store.Snapshot();
    if (d.snapshot)
        d.choice = ChooseRoute(mapId, hasStockRoute, *d.snapshot, nowUnix, cfg);
    else if (hasStockRoute)
        d.choice.source = RouteSource::Stock;
    return d;
}

// Per-attempt circuit breaker. Owned by the attempt (opportunity id); never shared across attempts.
struct AttemptGuard
{
    std::uint32_t failures = 0;
    bool disabled = false;

    // Returns true while priors may still be used in this attempt.
    bool NoteFailure(Config const& cfg)
    {
        if (++failures >= cfg.maxPriorFailures)
            disabled = true;
        return !disabled;
    }
    bool Allows() const { return !disabled; }
};

// Shadow-only held-out check: for each hand-authored boss waypoint, distance to the learned waypoint with the
// same boss entry (-1 when the learned route lacks it). Used to grade route recovery on Deadmines/Stockade.
struct StockPoint
{
    float x, y, z;
    std::uint32_t bossEntry;
};

inline std::uint32_t RouteDisagreement(StockPoint const* stock, std::uint32_t stockCount, MapPriors const& learned,
                                       float* outDist, std::uint32_t outCap)
{
    std::uint32_t n = 0;
    for (std::uint32_t i = 0; i < stockCount && n < outCap; ++i)
    {
        if (stock[i].bossEntry == 0)
            continue;
        float best = -1.0f;
        for (std::uint32_t j = 0; j < learned.waypointCount; ++j)
        {
            PriorWaypoint const& w = learned.waypoints[j];
            if (w.kind != WaypointKind::BossKill || w.entry != stock[i].bossEntry)
                continue;
            float const dx = w.x - stock[i].x, dy = w.y - stock[i].y, dz = w.z - stock[i].z;
            float const d = std::sqrt(dx * dx + dy * dy + dz * dz);
            if (best < 0.0f || d < best)
                best = d;
        }
        outDist[n++] = best;
    }
    return n;
}

}  // namespace CompanionExperience

#endif
