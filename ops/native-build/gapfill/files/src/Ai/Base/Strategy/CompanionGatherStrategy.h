/*
 * RECONSTRUCTED COMPILE-ONLY STUB (Hearthcore native-build gap-fill). NOT the installed code.
 * CompanionGatherStrategy.{h,cpp} (dungeon gathering, fishing weapon guard) exist only on the Acer `companions`
 * branch and are not mirrored in this repository. These inline stubs do nothing. A binary built with them lacks
 * gather behaviour and must not be used for gameplay claims.
 */
#ifndef PLAYERBOTS_COMPANIONGATHERSTRATEGY_H
#define PLAYERBOTS_COMPANIONGATHERSTRATEGY_H

#include "Define.h"

class PlayerbotAI;
class Unit;

namespace CompanionGather
{
inline bool IsGathering(uint32 /*lowGuid*/) { return false; }
inline Unit* PriorityPull(PlayerbotAI* /*botAI*/) { return nullptr; }
inline void SyncStrategies(PlayerbotAI* /*botAI*/) {}
}  // namespace CompanionGather

#endif
