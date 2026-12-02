/*
 * Hearthcore Atlas: server glue for the companion perf facility (see CompanionPerf.h).
 *
 * Config (all read once, on the first Tick after startup):
 *   AiPlayerbot.Companion.Perf.Enable        0|1   default 0  (off: scopes cost one relaxed load)
 *   AiPlayerbot.Companion.Perf.FlushSeconds  uint  default 60 (clamped to 5..3600)
 *   AiPlayerbot.Companion.Perf.File          str   default "companion_perf.jsonl" under LogsDir
 *
 * Tick() is called from CompanionBotMgr::Update (world thread). The only I/O is one appended line per flush.
 * No SQL. A failed write increments a counter; it never throws and never blocks gameplay beyond one small
 * append per interval.
 */
#include "CompanionPerf.h"

#include "Config.h"
#include "Log.h"

#include <chrono>
#include <fstream>

namespace hc_perf
{
namespace
{
bool gLoaded = false;
uint32_t gFlushMs = 60000;
uint32_t gAccumMs = 0;
std::string gPath;
}  // namespace

void Tick(uint32_t elapsedMs)
{
    if (!gLoaded)
    {
        gLoaded = true;
        bool const enable = sConfigMgr->GetOption<bool>("AiPlayerbot.Companion.Perf.Enable", false, false);
        uint32_t secs = sConfigMgr->GetOption<uint32_t>("AiPlayerbot.Companion.Perf.FlushSeconds", 60, false);
        secs = std::min<uint32_t>(std::max<uint32_t>(secs, 5), 3600);
        gFlushMs = secs * 1000;
        std::string const dir = sConfigMgr->GetOption<std::string>("LogsDir", "", false);
        std::string const file =
            sConfigMgr->GetOption<std::string>("AiPlayerbot.Companion.Perf.File", "companion_perf.jsonl", false);
        gPath = dir.empty() ? file : dir + "/" + file;
        EnabledFlag().store(enable, std::memory_order_relaxed);
        if (enable)
            LOG_INFO("server.loading", "Companion perf telemetry ENABLED: flush every {}s to {}", secs, gPath);
        return;
    }

    if (!Enabled())
        return;

    gAccumMs += elapsedMs;
    if (gAccumMs < gFlushMs)
        return;

    uint32_t const interval = gAccumMs;
    gAccumMs = 0;

    Drained const d = Registry::Instance().Drain();
    uint64_t const wallMs = static_cast<uint64_t>(
        std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::system_clock::now().time_since_epoch())
            .count());
    std::string const line = FormatJsonLine(d, wallMs, interval);

    std::ofstream out(gPath, std::ios::app);
    if (!out)
    {
        Registry::Instance().Add(CTR_FLUSH_ERRORS);
        return;
    }
    out << line << '\n';
    Registry::Instance().Add(CTR_FLUSHES);
}

}  // namespace hc_perf
