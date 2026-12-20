/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_COOP_CAST_LOGIC_H
#define PLAYERBOTS_COMPANION_COOP_CAST_LOGIC_H

// #360 Phase 2a (approved): cast-start log for the bot-only coop healer. Logging only.
// A new cast starts when the current generic spell object changes; repeats of the same object are not new.
namespace CompanionCoopCast
{
inline bool IsNewCastStart(void const* prevCast, void const* curCast)
{
    return curCast != nullptr && curCast != prevCast;
}
}   // namespace CompanionCoopCast

#endif   // PLAYERBOTS_COMPANION_COOP_CAST_LOGIC_H
