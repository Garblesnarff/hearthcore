/*
 * This file is part of the mod-playerbots module for AzerothCore. See AUTHORS file for Copyright
 * information; released under GNU GPL v2 license, redistribute/modify under version 2 of the License,
 * or (at your option) any later version.
 */

#ifndef PLAYERBOTS_COMPANION_PARTY_BLACKBOARD_SHADOW_LOGIC_H
#define PLAYERBOTS_COMPANION_PARTY_BLACKBOARD_SHADOW_LOGIC_H

#include <array>
#include <cstddef>
#include <cstdint>

#include "CompanionPartyBlackboardLogic.h"

// Shadow mode comparator (VAL-E). Pure C++17, no AzerothCore types, no allocation, no I/O.
//
// Shadow mode means: the blackboard is built and read, but no bot acts on it. For each bot the adapter records what
// the STOCK per-bot logic chose (StockChoice) and this header compares it with what the snapshot would have
// advised. The adapter logs the counters. Nothing here can change a bot's behaviour.
//
// What a disagreement means: NOT that the snapshot is right. It only marks a situation to inspect (replay, Crucible
// scenario) before any step goes live. A disagreement count of zero in a situation without enough data is also not
// evidence.
namespace CompanionPartyBlackboardShadow
{
namespace BB = CompanionPartyBlackboardLogic;

struct StockChoice
{
    std::uint32_t memberId = BB::NO_ID;
    std::uint32_t primaryTarget = BB::NO_ID;    // what the stock logic attacks now (0 = nothing)
    std::uint32_t interruptEnemy = BB::NO_ID;   // enemy this bot is about to interrupt (0 = none)
    std::uint32_t healTarget = BB::NO_ID;       // member this bot is about to heal (0 = none)
    bool isHealer = false;
    bool isDamageDealer = false;
};

enum class Kind : std::uint8_t { PrimaryTarget = 0, InterruptMissing, InterruptUnassigned, HealTarget, Count };

struct Mismatch
{
    Kind kind = Kind::PrimaryTarget;
    std::uint32_t memberId = BB::NO_ID;
    std::uint32_t stock = BB::NO_ID;
    std::uint32_t advised = BB::NO_ID;
};

struct Report
{
    bool usable = false;                        // false: snapshot not usable, nothing was compared
    std::uint32_t compared = 0;                 // number of bots compared
    std::array<std::uint32_t, static_cast<std::size_t>(Kind::Count)> counts{};
    std::uint32_t doubleBookedInterrupts = 0;   // enemies that more than one stock bot is about to interrupt
    std::uint32_t doubleBookedHeals = 0;        // members that more than one stock healer is about to heal
    std::array<Mismatch, BB::MAX_MEMBERS * 2> sample{};   // first mismatches, bounded
    std::size_t sampleCount = 0;
    std::uint32_t Total() const
    {
        std::uint32_t t = 0;
        for (auto c : counts)
            t += c;
        return t;
    }
};

inline void Note(Report& r, Kind k, std::uint32_t member, std::uint32_t stock, std::uint32_t advised)
{
    ++r.counts[static_cast<std::size_t>(k)];
    if (r.sampleCount < r.sample.size())
        r.sample[r.sampleCount++] = Mismatch{k, member, stock, advised};
}

// Compare the snapshot with the stock choices of `n` bots (n clamped to MAX_MEMBERS). Safe on any input.
inline Report Compare(BB::Snapshot const& snap, StockChoice const* stock, std::size_t n, std::uint32_t nowMs,
                      std::uint32_t groupId, std::uint32_t instanceId, std::uint32_t rosterHash)
{
    Report r;
    if (!stock || !BB::IsUsable(snap, nowMs, groupId, instanceId, rosterHash))
        return r;
    r.usable = true;
    if (n > BB::MAX_MEMBERS)
        n = BB::MAX_MEMBERS;
    for (std::size_t i = 0; i < n; ++i)
    {
        StockChoice const& s = stock[i];
        if (s.memberId == BB::NO_ID)
            continue;
        ++r.compared;
        // Primary target: only damage dealers and only when the snapshot has one and the bot chose one.
        if (s.isDamageDealer && snap.primaryTarget != BB::NO_ID && s.primaryTarget != BB::NO_ID &&
            s.primaryTarget != snap.primaryTarget && !BB::IsProtectedFromDamage(snap, snap.primaryTarget))
            Note(r, Kind::PrimaryTarget, s.memberId, s.primaryTarget, snap.primaryTarget);
        // Interrupt: the snapshot names this bot, the stock logic does not interrupt that enemy (or the opposite).
        std::uint32_t const advisedEnemy = BB::InterruptTargetFor(snap, s.memberId);
        if (advisedEnemy != BB::NO_ID && s.interruptEnemy != advisedEnemy)
            Note(r, Kind::InterruptMissing, s.memberId, s.interruptEnemy, advisedEnemy);
        else if (advisedEnemy == BB::NO_ID && s.interruptEnemy != BB::NO_ID)
            Note(r, Kind::InterruptUnassigned, s.memberId, s.interruptEnemy, BB::NO_ID);
        // Heal target.
        if (s.isHealer)
        {
            std::uint32_t const advised = BB::HealTargetFor(snap, s.memberId);
            if (advised != BB::NO_ID && s.healTarget != BB::NO_ID && s.healTarget != advised)
                Note(r, Kind::HealTarget, s.memberId, s.healTarget, advised);
        }
    }
    // Double booking by the stock logic (the failure the blackboard is meant to remove).
    for (std::size_t i = 0; i < n; ++i)
    {
        if (stock[i].interruptEnemy != BB::NO_ID)
        {
            bool first = true;
            for (std::size_t j = 0; j < i; ++j)
                if (stock[j].interruptEnemy == stock[i].interruptEnemy)
                    first = false;
            if (first)
            {
                std::uint32_t users = 0;
                for (std::size_t j = i; j < n; ++j)
                    if (stock[j].interruptEnemy == stock[i].interruptEnemy)
                        ++users;
                if (users > 1)
                    ++r.doubleBookedInterrupts;
            }
        }
        if (stock[i].isHealer && stock[i].healTarget != BB::NO_ID)
        {
            bool first = true;
            for (std::size_t j = 0; j < i; ++j)
                if (stock[j].isHealer && stock[j].healTarget == stock[i].healTarget)
                    first = false;
            if (first)
            {
                std::uint32_t users = 0;
                for (std::size_t j = i; j < n; ++j)
                    if (stock[j].isHealer && stock[j].healTarget == stock[i].healTarget)
                        ++users;
                if (users > 1)
                    ++r.doubleBookedHeals;
            }
        }
    }
    return r;
}
}  // namespace CompanionPartyBlackboardShadow

#endif
