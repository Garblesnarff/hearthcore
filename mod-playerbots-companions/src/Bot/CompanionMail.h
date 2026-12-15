/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_MAIL_H
#define PLAYERBOTS_COMPANION_MAIL_H

#include "ObjectGuid.h"

#include <cstddef>
#include <string>
#include <utility>
#include <vector>

class Player;

// Guild work orders by mail. A crafter walks to a mailbox and mails the finished items to the requester; a companion
// with work-order mail walks to a mailbox and takes it. Both moves run on the world thread (PlayerbotWorldThreadProcessor),
// because mail reaches into another player's state.
namespace CompanionMail
{
// Map thread, duty evaluation. The need of the MAIL duty: 0 when there is nothing to send or collect.
float Need(Player* bot);
// Map thread, at a mailbox: queues the send and collect for the world thread. False when it cannot be queued.
bool QueueVisit(Player* bot, ObjectGuid mailbox);
void AppendMemStats(std::vector<std::pair<std::string, std::size_t>>& out);
}  // namespace CompanionMail

#endif
