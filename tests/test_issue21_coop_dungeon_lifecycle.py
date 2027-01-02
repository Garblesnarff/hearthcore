"""Issue #21: Native C++17 & wiring tests for bot-only cooperative dungeon lifecycle and leader execution."""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Bot"
STRAT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Strategy"
ACTIONS_DIR = ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Actions"
SCRIPT_DIR = ROOT / "mod-playerbots-companions" / "src" / "Script"


CPP_HARNESS = r"""
#include <cmath>
#include <cstdlib>
#include <iostream>
#include <string>
#include <vector>

#include "CompanionCoopLifecycleLogic.h"

using namespace CompanionCoopLifecycle;

#define CHECK(expr)                                                                                  \
    do                                                                                               \
    {                                                                                                \
        if (!(expr))                                                                                 \
        {                                                                                            \
            std::cerr << "CHECK FAILED at line " << __LINE__ << ": " << #expr << "\n";               \
            std::exit(1);                                                                            \
        }                                                                                            \
    } while (0)

static MemberControlInput MakeStockadeMember(uint32_t botGuid, uint64_t oppId, uint32_t groupId,
                                             uint32_t nativeLeader, uint32_t tankLead,
                                             bool inDungeon = true, bool dead = false, bool combat = false,
                                             bool isLfg = true)
{
    MemberControlInput in;
    in.botGuid = botGuid;
    in.opportunityId = oppId;
    in.groupId = groupId;
    in.targetMapId = 34;
    in.isLfgGroup = isLfg;
    in.groupedWithOwner = false;
    in.hasHumanMember = false;
    in.botInTargetDungeon = inDungeon;
    in.botInCombat = combat;
    in.botDead = dead;
    in.groupInCombat = combat;
    in.totalMemberSlots = 5;
    in.nativeLeaderGuid = nativeLeader;
    in.electedTankLeadGuid = tankLead;
    in.memberSlotGuids = {101, 102, 103, 104, 105};
    return in;
}

int main()
{
    const uint32_t T0 = 100000;

    // 1. Supported dungeon routes (Stockade map 34, Deadmines map 36, SM Graveyard map 189 lfgId 18); unsupported fail closed!
    {
        auto const* stk = LookupDungeonRoute(34);
        CHECK(stk != nullptr && stk->finalBossEntry == 1716 && stk->waypoints.size() == 4);
        CHECK(LookupDungeonRoute(34, 12) == stk);
        CHECK(LookupDungeonRoute(34, 6) == nullptr);  // mismatched lfgDungeonId fails closed
        auto const* dm = LookupDungeonRoute(36);
        CHECK(dm != nullptr && dm->finalBossEntry == 639 && dm->waypoints.size() == 13);
        CHECK(LookupDungeonRoute(36, 6) == dm);
        CHECK(LookupDungeonRoute(36, 12) == nullptr);
        CHECK(dm->waypoints[1].bossEntry == 643);  // Sneed (instance_encounters #162) opens Mast Room door

        // Scarlet Monastery (map 189): all 4 wings keyed by lfgDungeonId; unknown/0 fails closed!
        auto const* smGy = LookupDungeonRoute(189, 18);
        CHECK(smGy != nullptr && smGy->finalBossEntry == 4543 && smGy->waypoints.size() == 10);
        CHECK(smGy->waypoints[2].bossEntry == 3983);  // Interrogator Vishas
        CHECK(smGy->waypoints[9].bossEntry == 4543);  // Bloodmage Thalnos
        auto const* smLib = LookupDungeonRoute(189, 165);
        CHECK(smLib != nullptr && smLib->finalBossEntry == 6487 && smLib->waypoints.size() == 9);
        auto const* smArm = LookupDungeonRoute(189, 163);
        CHECK(smArm != nullptr && smArm->finalBossEntry == 3975 && smArm->waypoints.size() == 9);
        auto const* smCath = LookupDungeonRoute(189, 164);
        CHECK(smCath != nullptr && smCath->finalBossEntry == 3977 && smCath->waypoints.size() == 7);
        CHECK(LookupDungeonRoute(189) == nullptr);       // unspecified wing fails closed
        CHECK(LookupDungeonRoute(189, 0) == nullptr);    // unknown wing fails closed
        CHECK(LookupDungeonRoute(189, 999) == nullptr);  // invalid wing fails closed

        // SM Graveyard lifecycle: lfgDungeonId=18 advances waypoints & completes on Thalnos (4543);
        // unknown wing lfgDungeonId=0 on map 189 gets NO waypoints.
        LifecycleController smCtrl;
        for (uint32_t g : {201u, 202u, 203u, 204u, 205u}) {
            auto m = MakeStockadeMember(g, 888, 666, 201, 201);
            m.targetMapId = 189;
            m.lfgDungeonId = 18;
            m.memberSlotGuids = {201, 202, 203, 204, 205};
            smCtrl.EvaluateMember(m, T0);
        }
        CHECK(smCtrl.GetGroupLfgDungeonId(666) == 18);
        float sx = 0.0f, sy = 0.0f, sz = 0.0f;
        CHECK(smCtrl.PeekProgressionWaypoint(666, 189, 1689.0f, 1053.5f, 18.7f, sx, sy, sz));
        CHECK(sx > 1738.0f && sx < 1742.0f);  // Advances past Entrance to Entrance Corridor
        CHECK(!smCtrl.RecordCreatureKill(666, 189, 3983, true, T0 + 10));  // Vishas
        CHECK(smCtrl.RecordCreatureKill(666, 189, 4543, true, T0 + 20));   // Bloodmage Thalnos completes!

        LifecycleController smUnknownCtrl;
        smUnknownCtrl.RegisterOrRefreshRun(889, 667, 189, T0, true, 0, 0);
        CHECK(!smUnknownCtrl.PeekProgressionWaypoint(667, 189, 1689.0f, 1053.5f, 18.7f, sx, sy, sz));

        // Shadowfang Keep (map 33, lfgId 8) & Razorfen Kraul (map 47, lfgId 16)
        auto const* sfk = LookupDungeonRoute(33);
        CHECK(sfk != nullptr && sfk->finalBossEntry == 4275 && sfk->waypoints.size() == 12);
        CHECK(LookupDungeonRoute(33, 8) == sfk);
        CHECK(LookupDungeonRoute(33, 16) == nullptr);
        auto const* rfk = LookupDungeonRoute(47);
        CHECK(rfk != nullptr && rfk->finalBossEntry == 4421 && rfk->waypoints.size() == 9);
        CHECK(LookupDungeonRoute(47, 16) == rfk);
        CHECK(LookupDungeonRoute(47, 8) == nullptr);

        CHECK(LookupDungeonRoute(43) == nullptr);  // Wailing Caverns unsupported
        CHECK(LookupDungeonRoute(409) == nullptr); // Molten Core raid unsupported

        // Post-wipe spatial walkback (#256): after killing Rhahk'Zor & Sneed and wiping in Foundry,
        // reviving at the entrance walks back through Rhahk'Zor -> Sneed -> Foundry Ramp -> Gilnid.
        LifecycleController wbCtrl;
        for (uint32_t g : {101u, 102u, 103u, 104u, 105u}) {
            auto m = MakeStockadeMember(g, 999, 777, 101, 101);
            m.targetMapId = 36;
            wbCtrl.EvaluateMember(m, T0);
        }
        wbCtrl.RecordCreatureKill(777, 36, 644, true, T0 + 10);  // Rhahk'Zor
        wbCtrl.RecordCreatureKill(777, 36, 643, true, T0 + 20);  // Sneed
        float wx = 0.0f, wy = 0.0f, wz = 0.0f;
        CHECK(wbCtrl.NextProgressionWaypoint(777, 36, -289.0f, -513.0f, 49.7f, T0 + 21, wx, wy, wz));
        CHECK(wx > -245.0f && wx < -241.0f);  // Foundry Door (-243, -578.6, 51.1)
        // Simulate full party wipe -> WipeRecovery -> all 5 revive at entrance
        for (uint32_t g : {101u, 102u, 103u, 104u, 105u}) {
            auto m = MakeStockadeMember(g, 999, 777, 101, 101, true, true, false);
            m.targetMapId = 36;
            wbCtrl.EvaluateMember(m, T0 + 30);
        }
        for (uint32_t g : {101u, 102u, 103u, 104u, 105u}) {
            auto m = MakeStockadeMember(g, 999, 777, 101, 101, true, false, false);
            m.targetMapId = 36;
            wbCtrl.EvaluateMember(m, T0 + 50);
        }
        CHECK(wbCtrl.PeekProgressionWaypoint(777, 36, -16.4f, -383.1f, 61.8f, wx, wy, wz));
        CHECK(wx > -195.0f && wx < -190.0f);  // Re-anchored to Rhahk'Zor (-192.9) first, NOT Gilnid!
        CHECK(wbCtrl.NextProgressionWaypoint(777, 36, -192.9f, -448.2f, 54.4f, T0 + 60, wx, wy, wz));
        CHECK(wx > -291.0f && wx < -288.0f);  // Then Sneed (-289.5)
        CHECK(wbCtrl.NextProgressionWaypoint(777, 36, -289.5f, -513.0f, 49.7f, T0 + 70, wx, wy, wz));
        CHECK(wx > -245.0f && wx < -241.0f);  // Then Foundry Door (-243.0)
        CHECK(wbCtrl.NextProgressionWaypoint(777, 36, -243.0f, -578.6f, 51.1f, T0 + 80, wx, wy, wz));
        CHECK(wx > -217.0f && wx < -213.0f);  // Then Foundry Ramp (-215.0)
        CHECK(wbCtrl.NextProgressionWaypoint(777, 36, -215.0f, -595.0f, 36.0f, T0 + 85, wx, wy, wz));
        CHECK(wx > -179.0f && wx < -176.0f);  // Then Gilnid (-177.4), clearing walkbackActive!
        // Killing Gilnid (1763) auto-advances past Foundry Door/Gilnid straight to Defias Gunpowder (-106.4)!
        CHECK(!wbCtrl.RecordCreatureKill(777, 36, 1763, true, T0 + 90));
        CHECK(wbCtrl.PeekProgressionWaypoint(777, 36, -177.4f, -574.5f, 19.3f, wx, wy, wz));
        CHECK(wx > -108.0f && wx < -105.0f);  // Defias Gunpowder (-106.4)
    }

    // 2. P0-1 & owner-led isolation: targetMapId==0, oppId==0, groupId==0, owner-grouped, or human-member -> Ignore & NO leaked record!
    {
        LifecycleController ctrl;
        auto zeroMap = MakeStockadeMember(101, 901, 700, 101, 101);
        zeroMap.targetMapId = 0;
        CHECK(ctrl.EvaluateMember(zeroMap, T0).action == MemberAction::Ignore);
        CHECK(!ctrl.HasActiveRuns());
        CHECK(ctrl.GetRun(901) == nullptr);

        auto hum = MakeStockadeMember(101, 901, 700, 101, 101);
        hum.groupedWithOwner = true;
        CHECK(ctrl.EvaluateMember(hum, T0).action == MemberAction::Ignore);
        hum.groupedWithOwner = false;
        hum.hasHumanMember = true;
        CHECK(ctrl.EvaluateMember(hum, T0).action == MemberAction::Ignore);
        CHECK(!ctrl.HasActiveRuns());
    }

    // 3. P0-3 regression: mixed in/out-of-dungeon party where nativeLeader (103) != tank (101) MUST NOT flap leaderChanged!
    {
        LifecycleController ctrl;
        LifecycleConfig cfg;
        // 101, 102 inside dungeon (effectiveLeader = tank 101); 103, 104 outside dungeon (effectiveLeader = native 103)
        auto a1 = ctrl.EvaluateMember(MakeStockadeMember(101, 910, 710, 103, 101, true), T0, cfg);
        auto a2 = ctrl.EvaluateMember(MakeStockadeMember(103, 910, 710, 103, 0, false), T0, cfg);
        CHECK(!a1.leaderChanged && a1.effectiveLeaderGuid == 101);
        CHECK(!a2.leaderChanged && a2.effectiveLeaderGuid == 103);
        // Repeat ticks alternating between inside & outside members -> ZERO flapping!
        for (int i = 1; i <= 5; ++i)
        {
            auto r1 = ctrl.EvaluateMember(MakeStockadeMember(101, 910, 710, 103, 101, true), T0 + i, cfg);
            auto r2 = ctrl.EvaluateMember(MakeStockadeMember(103, 910, 710, 103, 0, false), T0 + i, cfg);
            CHECK(!r1.leaderChanged && !r2.leaderChanged);
        }
        CHECK(ctrl.GetRun(910)->leaderFailoverCount == 0);
    }

    // 4. Complete Stockade (map 34) bot-only lifecycle: native readiness -> read-only Peek vs mutating Next ->
    //    real boss kills & loot -> loot grace -> native exit!
    {
        LifecycleController ctrl;
        LifecycleConfig cfg;
        cfg.postBossLootGraceSec = 20;

        for (uint32_t g : {101u, 102u, 103u, 104u})
        {
            auto d = ctrl.EvaluateMember(MakeStockadeMember(g, 901, 700, 103, 101, true), T0, cfg);
            CHECK(d.action == MemberAction::ContinueRun && d.phase == RunPhase::WaitingForGroupEntry && !d.allowNewPulls);
            CHECK(d.effectiveLeaderGuid == 101 && d.isEffectiveLeader == (g == 101));
        }
        CHECK(!ctrl.IsGroupReadyForPull(700));

        auto d5 = ctrl.EvaluateMember(MakeStockadeMember(105, 901, 700, 103, 101, true), T0 + 2, cfg);
        CHECK(d5.phase == RunPhase::Traversing && d5.allowNewPulls);
        CHECK(ctrl.IsGroupReadyForPull(700));

        // P2: PeekProgressionWaypoint is strictly READ-ONLY (does NOT advance waypointIndex even at arrival dist!)
        float wx = 0, wy = 0, wz = 0;
        CHECK(ctrl.PeekProgressionWaypoint(700, 34, 159.5f, 1.2f, -25.6f, wx, wy, wz));
        CHECK(ctrl.GetRun(901)->waypointIndex == 0);  // Unmutated by Peek!
        CHECK(std::fabs(wx - 166.789f) < 0.01f);      // Skips arrived wp0 in read-only peek to show wp1
        // Execute calls NextProgressionWaypoint -> advances waypointIndex!
        CHECK(ctrl.NextProgressionWaypoint(700, 34, 159.5f, 1.2f, -25.6f, T0 + 10, wx, wy, wz));
        CHECK(ctrl.GetRun(901)->waypointIndex == 1);

        // Real boss kills & loot
        CHECK(!ctrl.RecordCreatureKill(700, 34, 1696, true, T0 + 60));
        CHECK(!ctrl.RecordCreatureKill(700, 34, 1663, true, T0 + 120));
        CHECK(ctrl.RecordLootItem(700, 34, 2168, 1, T0 + 125));
        CHECK(ctrl.RecordLootItem(700, 34, 2592, 3, T0 + 126));

        // Final boss Bazil Thredd (1716) killed + real loot -> CompletedLootGrace
        CHECK(ctrl.RecordCreatureKill(700, 34, 1716, true, T0 + 300));
        CHECK(ctrl.RecordLootItem(700, 34, 2942, 1, T0 + 305));
        CHECK(!ctrl.IsGroupReadyForPull(700));
        CHECK(ctrl.IsCompletedGroup(700));

        // P1-B: On native LFG group, holds in CompletedLootGrace until LFG_STATE_FINISHED_DUNGEON is observed
        // so bots NEVER trigger LFG_SPELL_DUNGEON_DESERTER on a real boss clear!
        CHECK(ctrl.EvaluateMember(MakeStockadeMember(101, 901, 700, 103, 101, true), T0 + 325, cfg).action ==
              MemberAction::ContinueRun);
        // World thread observes LFG_STATE_FINISHED_DUNGEON (returns true ONCE, false on duplicate poll — P2-2!)
        CHECK(ctrl.ObserveLfgDungeonFinished(700, T0 + 326));
        CHECK(!ctrl.ObserveLfgDungeonFinished(700, T0 + 328));
        auto exitDec = ctrl.EvaluateMember(MakeStockadeMember(101, 901, 700, 103, 101, true), T0 + 328, cfg);
        CHECK(exitDec.action == MemberAction::ExitCompleted);
        CHECK(exitDec.outcomeState == "completed");
        CHECK(exitDec.outcomeReason == "boss_killed:e1716:b3:l5");
        CHECK(exitDec.outcomeReason.size() <= 64);

        // P0-4 regression: disband during CompletedLootGrace force-claims completed outcome (never stuck in active!)
        LifecycleController ctrlGrace;
        for (uint32_t g : {101u, 102u, 103u, 104u, 105u})
            ctrlGrace.EvaluateMember(MakeStockadeMember(g, 920, 720, 101, 101, true), T0, cfg);
        CHECK(ctrlGrace.RecordCreatureKill(720, 34, 1716, true, T0 + 50));
        uint64_t fOpp = 0;
        std::string fState, fReason;
        CHECK(ctrlGrace.ForceClaimTerminalOnDisband(720, fOpp, fState, fReason));
        CHECK(fOpp == 920 && fState == "completed" && fReason == "boss_killed:e1716:b1:l0");
        CHECK(!ctrlGrace.ForceClaimTerminalOnDisband(720, fOpp, fState, fReason));  // Idempotent!
    }

    // 5. P1-2: ObserveLfgDungeonFinished requires real kill evidence AND NEVER invents finalBossEntryKilled!
    {
        LifecycleController ctrl;
        ctrl.RegisterOrRefreshRun(902, 701, 34, T0, true);
        CHECK(!ctrl.ObserveLfgDungeonFinished(701, T0 + 10));  // 0 kills -> rejected!
        ctrl.RecordCreatureKill(701, 34, 1715, false, T0 + 20);
        CHECK(ctrl.ObserveLfgDungeonFinished(701, T0 + 25));
        auto const* run = ctrl.GetRun(902);
        CHECK(run->finalBossEntryKilled == 0);  // NEVER fabricated!
        CHECK(FormatCompletionOutcomeReason(*run) == "lfg_finished:k1:l0");
    }

    // 6. Bounded wipe recovery, P1-3 stuck-combat stall cap & hard exit cap, P1-5 entry clock gating, and P2 orphan sweep!
    {
        LifecycleController ctrl;
        LifecycleConfig cfg;
        cfg.maxWipes = 2;
        cfg.combatStallCapSec = 100;
        cfg.stallTimeoutSec = 120;
        cfg.exitHardCapSec = 60;

        // P1-5: Pre-LFG assembly outside dungeon (isLfg=false, inDungeon=false) does NOT trip entry_timeout!
        auto pre = ctrl.EvaluateMember(MakeStockadeMember(101, 903, 702, 101, 101, false, false, false, false), T0, cfg);
        CHECK(pre.action == MemberAction::ContinueRun && pre.phase == RunPhase::WaitingForGroupEntry);
        auto preLate = ctrl.EvaluateMember(MakeStockadeMember(101, 903, 702, 101, 101, false, false, false, false), T0 + 500, cfg);
        CHECK(preLate.action == MemberAction::ContinueRun && preLate.phase == RunPhase::WaitingForGroupEntry);

        // Enter dungeon all 5 -> Traversing
        for (uint32_t g : {101u, 102u, 103u, 104u, 105u})
            ctrl.EvaluateMember(MakeStockadeMember(g, 903, 702, 101, 101, true, false, false, true), T0 + 510, cfg);
        CHECK(ctrl.IsGroupReadyForPull(702));

        // P1-3: Continuous stuck combat with ZERO kills STILL trips stall timeout once combatStallCap + stallTimeout passes!
        auto c1 = ctrl.EvaluateMember(MakeStockadeMember(101, 903, 702, 101, 101, true, false, true, true), T0 + 520, cfg);
        CHECK(c1.phase == RunPhase::Traversing);
        auto c2 = ctrl.EvaluateMember(MakeStockadeMember(101, 903, 702, 101, 101, true, false, true, true), T0 + 625, cfg);
        CHECK(c2.phase == RunPhase::Traversing);  // Past combatStallCapSec (100s), lastProgressAt frozen at T0+619!
        auto c3 = ctrl.EvaluateMember(MakeStockadeMember(101, 903, 702, 101, 101, true, false, true, true), T0 + 750, cfg);
        CHECK(c3.phase == RunPhase::AbortedExitPending && c3.action == MemberAction::ContinueRun);  // Held in combat until hard cap!
        // Past exitHardCapSec (60s) -> exits even if combat flag is stuck!
        auto c4 = ctrl.EvaluateMember(MakeStockadeMember(101, 903, 702, 101, 101, true, false, true, true), T0 + 820, cfg);
        CHECK(c4.action == MemberAction::ExitAborted && c4.outcomeReason == "run_stalled");

        // P2: SweepOrphanedGroups cleans up runs whose native group no longer exists!
        CHECK(ctrl.SweepOrphanedGroups({}) == 1);
        CHECK(!ctrl.HasActiveRuns());
    }

    // #367: Shadowfang Keep courtyard door progression (pure state machine + HasKilledBoss).
    {
        LifecycleController sfkCtrl;
        sfkCtrl.RegisterOrRefreshRun(9901, 5501, 33, 1000, true, 8, 0);
        CHECK(!sfkCtrl.HasKilledBoss(5501, SFK_BOSS_RETHILGORE));
        sfkCtrl.RecordCreatureKill(5501, 33, SFK_BOSS_RETHILGORE, true, 1050);
        CHECK(sfkCtrl.HasKilledBoss(5501, SFK_BOSS_RETHILGORE));

        SfkCourtyardDoorState st;
        // 1. Owner-grouped: untouched (None)
        SfkCourtyardDoorInput inOwner{true, true, 33, true, false, true, 12.0f, 1100};
        CHECK(EvaluateSfkCourtyardDoor(inOwner, st) == SfkDoorAction::None);
        CHECK(st.waitStartedAt == 0);

        // 2. Before Rethilgore dies: None
        SfkCourtyardDoorInput inPre{false, true, 33, false, false, true, 12.0f, 1100};
        CHECK(EvaluateSfkCourtyardDoor(inPre, st) == SfkDoorAction::None);

        // 3. Non-SFK map: None
        SfkCourtyardDoorInput inOther{false, true, 36, true, false, true, 12.0f, 1100};
        CHECK(EvaluateSfkCourtyardDoor(inOther, st) == SfkDoorAction::None);

        // 4. After Rethilgore dies, door closed, prisoner 15 yd away -> MoveToPrisoner
        SfkCourtyardDoorInput inFar{false, true, 33, true, false, true, 15.0f, 1100};
        CHECK(EvaluateSfkCourtyardDoor(inFar, st) == SfkDoorAction::MoveToPrisoner);
        CHECK(st.waitStartedAt == 1100);

        // 5. Within 5 yd of prisoner -> TalkToPrisoner
        SfkCourtyardDoorInput inNear{false, true, 33, true, false, true, 3.0f, 1105};
        CHECK(EvaluateSfkCourtyardDoor(inNear, st) == SfkDoorAction::TalkToPrisoner);
        st.gossipSent = true;
        st.gossipSentAt = 1105;

        // 6. Waiting for prisoner walk (< 180s) -> WaitForDoor
        SfkCourtyardDoorInput inWait{false, true, 33, true, false, true, 8.0f, 1200};
        CHECK(EvaluateSfkCourtyardDoor(inWait, st) == SfkDoorAction::WaitForDoor);

        // 7. Door opens -> None and state resets
        SfkCourtyardDoorInput inOpen{false, true, 33, true, true, true, 8.0f, 1220};
        CHECK(EvaluateSfkCourtyardDoor(inOpen, st) == SfkDoorAction::None);
        CHECK(st.waitStartedAt == 0 && !st.gossipSent);

        // 8. Door stays closed for 180s -> TimeoutAbort
        // After it was open once: Arugal's room is > 120 yd from the door, so the door is not found. No new wait, no abort.
        for (std::uint32_t t = 1230; t < 2200; t += 30)
        {
            SfkCourtyardDoorInput inGone{false, true, 33, true, false, false, 999.0f, t, false};
            CHECK(EvaluateSfkCourtyardDoor(inGone, st) == SfkDoorAction::None);
        }
        // Door out of range before it was ever open: unknown, so no wait starts.
        SfkCourtyardDoorState stUnknown;
        SfkCourtyardDoorInput inUnknown{false, true, 33, true, false, false, 999.0f, 1500, false};
        CHECK(EvaluateSfkCourtyardDoor(inUnknown, stUnknown) == SfkDoorAction::None && stUnknown.waitStartedAt == 0);

        SfkCourtyardDoorState stTo;
        SfkCourtyardDoorInput inStart{false, true, 33, true, false, true, 3.0f, 2000};
        CHECK(EvaluateSfkCourtyardDoor(inStart, stTo) == SfkDoorAction::TalkToPrisoner);
        stTo.gossipSent = true;
        SfkCourtyardDoorInput inStill{false, true, 33, true, false, true, 3.0f, 2179};
        CHECK(EvaluateSfkCourtyardDoor(inStill, stTo) == SfkDoorAction::WaitForDoor);
        SfkCourtyardDoorInput inExpired{false, true, 33, true, false, true, 3.0f, 2180};
        CHECK(EvaluateSfkCourtyardDoor(inExpired, stTo) == SfkDoorAction::TimeoutAbort);
    }

    // ---- #367 Scarlet Key (7146): Doan's Strongbox (103821) + Keyed Locked Door (lock 299) ----
    {
        // Doan's Strongbox: bot-only SM Library after Doan dies, bot WITHOUT key 7146
        DoansStrongboxInput ok{false, true, SM_MAP_ID, true, false, true, true, 12.0f};
        CHECK(ShouldLootDoansStrongbox(ok));

        // Limit 1: owner-grouped untouched
        DoansStrongboxInput ownerGrp = ok;
        ownerGrp.isOwnerGrouped = true;
        CHECK(!ShouldLootDoansStrongbox(ownerGrp));

        // Limit 2: unauthorized / non-coop untouched
        DoansStrongboxInput unauth = ok;
        unauth.isAuthorizedCoop = false;
        CHECK(!ShouldLootDoansStrongbox(unauth));

        // Limit 3: only a bot WITHOUT the key loots the strongbox
        DoansStrongboxInput hasKey = ok;
        hasKey.botHasScarletKey = true;
        CHECK(!ShouldLootDoansStrongbox(hasKey));

        // Limit 4: Doan not yet killed / wrong map / not spawned / not ready / out of range
        DoansStrongboxInput noKill = ok;
        noKill.doanKilled = false;
        CHECK(!ShouldLootDoansStrongbox(noKill));
        DoansStrongboxInput wrongMap = ok;
        wrongMap.mapId = 36;
        CHECK(!ShouldLootDoansStrongbox(wrongMap));
        DoansStrongboxInput notReady = ok;
        notReady.strongboxReady = false;
        CHECK(!ShouldLootDoansStrongbox(notReady));
        DoansStrongboxInput tooFar = ok;
        tooFar.distToStrongbox = DOANS_STRONGBOX_INTERACT_RANGE + 1.0f;
        CHECK(!ShouldLootDoansStrongbox(tooFar));

        // Locked door opener: opens ONLY in bot-only coop when THAT bot owns the exact LOCK_KEY_ITEM
        LockedDoorKeyInput dok{false, true, true, true, true, true, false, ITEM_THE_SCARLET_KEY, true};
        CHECK(CanOpenLockedDoorWithKey(dok));

        // Owner-grouped / unauthorized -> false
        LockedDoorKeyInput dOwner = dok;
        dOwner.isOwnerGrouped = true;
        CHECK(!CanOpenLockedDoorWithKey(dOwner));
        LockedDoorKeyInput dUnauth = dok;
        dUnauth.isAuthorizedCoop = false;
        CHECK(!CanOpenLockedDoorWithKey(dUnauth));

        // Bot does NOT own the exact key item -> false
        LockedDoorKeyInput dNoKey = dok;
        dNoKey.botHasExactKeyItem = false;
        CHECK(!CanOpenLockedDoorWithKey(dNoKey));

        // Lock has no key item (requiredKeyItemId == 0) -> false
        LockedDoorKeyInput dNoLockKey = dok;
        dNoLockKey.requiredKeyItemId = 0;
        CHECK(!CanOpenLockedDoorWithKey(dNoLockKey));

        // Blocking flags (NOT_SELECTABLE / IN_USE / INTERACT_COND), non-door, already open, or out of range -> false
        LockedDoorKeyInput dFlag = dok;
        dFlag.hasBlockingFlags = true;
        CHECK(!CanOpenLockedDoorWithKey(dFlag));
        LockedDoorKeyInput dNotDoor = dok;
        dNotDoor.isDoor = false;
        CHECK(!CanOpenLockedDoorWithKey(dNotDoor));
        LockedDoorKeyInput dOpen = dok;
        dOpen.isClosed = false;
        CHECK(!CanOpenLockedDoorWithKey(dOpen));
        LockedDoorKeyInput dFar = dok;
        dFar.withinRange = false;
        CHECK(!CanOpenLockedDoorWithKey(dFar));
    }

    std::cout << "ALL_ISSUE21_CPP_TESTS_PASSED\n";
    return 0;
}
"""


class Issue21CoopDungeonLifecycleTests(unittest.TestCase):
    def test_native_cpp17_coop_lifecycle_state_machine(self) -> None:
        gpp = shutil.which("g++")
        if not gpp:
            self.skipTest("g++ not installed")
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "test_coop_lifecycle.cpp"
            bin_path = Path(tmp) / "test_coop_lifecycle"
            src.write_text(CPP_HARNESS, encoding="utf-8")
            comp = subprocess.run(
                [gpp, "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{BOT_DIR}", str(src), "-o", str(bin_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(comp.returncode, 0, f"g++ compile failed:\n{comp.stderr}")
            run = subprocess.run([str(bin_path)], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, f"binary failed:\n{run.stderr}\n{run.stdout}")
            self.assertIn("ALL_ISSUE21_CPP_TESTS_PASSED", run.stdout)

    def test_cpp_wiring_no_owner_online_dependency_and_owner_led_preservation(self) -> None:
        lead_cpp = (STRAT_DIR / "CompanionLeadStrategy.cpp").read_text(encoding="utf-8")
        cls_cpp = (STRAT_DIR / "CompanionClassStrategy.cpp").read_text(encoding="utf-8")
        mgr_cpp = (BOT_DIR / "CompanionBotMgr.cpp").read_text(encoding="utf-8")
        brain_cpp = (BOT_DIR / "CompanionBrain.cpp").read_text(encoding="utf-8")
        playerbots_cpp = (SCRIPT_DIR / "Playerbots.cpp").read_text(encoding="utf-8")
        revive_cpp = (ACTIONS_DIR / "ReviveFromCorpseAction.cpp").read_text(encoding="utf-8")

        # 1. Map-local ObjectAccessor::GetPlayer (P0-5 & P1-1), P1-A owner-led offline skip, and read-only Peek (P2)
        self.assertIn("ObjectAccessor::GetPlayer(*bot, slot.guid)", lead_cpp)
        self.assertIn("ObjectAccessor::GetPlayer(*tank, slot.guid)", lead_cpp)
        self.assertIn("ObjectAccessor::FindConnectedPlayer(slot.guid) != nullptr", lead_cpp)
        self.assertIn("ObjectAccessor::GetPlayer(*bot, slot.guid)", cls_cpp)
        self.assertIn("ObjectAccessor::GetPlayer(*bot, slot.guid)", brain_cpp)
        self.assertIn("CompanionBrain::PeekCoopProgressionWaypoint(", lead_cpp)
        self.assertIn("CompanionBrain::NextCoopProgressionWaypoint(", lead_cpp)
        self.assertIn("CompanionBrain::IsCoopGroupReadyForPull(group)", lead_cpp)

        # 2. CompanionBotMgr: checked isBoundMember + boundGroupId match (P0-2 & P2-1), dynamic leader sync, +loot!
        self.assertIn("bool const isBoundMember =", mgr_cpp)
        self.assertIn("boundGroupId == 0 || boundGroupId == curGroupId", mgr_cpp)
        self.assertIn("CompanionBrain::EvaluateCoopLifecycleMember(", mgr_cpp)
        self.assertIn("-companion quest,+loot", mgr_cpp)
        self.assertIn("coopDungeon", mgr_cpp)

        # 3. CompanionBrain + Playerbots: fast atomic gate (gHasActiveLifecycleRuns), roll loot hook,
        #    ForceClaimTerminalOnDisband (P0-4), gPendingCompletedOpps pruning (P0-6), orphan sweep (P2)!
        self.assertIn("PLAYERHOOK_ON_CREATURE_KILLED_BY_PET", playerbots_cpp)
        self.assertIn("PLAYERHOOK_ON_LOOT_ITEM", playerbots_cpp)
        self.assertIn("PLAYERHOOK_ON_GROUP_ROLL_REWARD_ITEM", playerbots_cpp)
        self.assertIn("gHasActiveLifecycleRuns", brain_cpp)
        self.assertIn("ForceClaimTerminalOnDisband(", brain_cpp)
        self.assertIn("gPendingCompletedOpps.erase(", brain_cpp)
        self.assertIn("SweepOrphanedGroups(", brain_cpp)
        self.assertIn("LFG_STATE_FINISHED_DUNGEON", brain_cpp)

        # 4. ReviveFromCorpseAction: cooperative dungeon recovery guarded ONLY while still in group!
        self.assertIn("bot->GetGroup() != nullptr &&", revive_cpp)

        # 5. SFK courtyard door (#367): normal player gossip only (no GM/forced door), 3-min timeout abort
        self.assertIn("EvaluateSfkCourtyardDoor(", lead_cpp)
        self.assertIn("HandleGossipHelloOpcode(", lead_cpp)
        self.assertIn("HandleGossipSelectOptionOpcode(", lead_cpp)
        self.assertIn("sfk_courtyard_door_timeout", lead_cpp)
        self.assertIn("CompanionBrain::HasCoopKilledBoss(", lead_cpp)

        # 6. Scarlet Key (7146) progression (#367): bot-only coop gated, exact key lock check, Doan's Strongbox loot
        self.assertIn("CanOpenLockedDoorWithKey(", mgr_cpp)
        self.assertIn("ShouldLootDoansStrongbox(", mgr_cpp)
        self.assertIn("LOCK_KEY_ITEM", mgr_cpp)
        self.assertIn("SM_GO_DOANS_STRONGBOX", mgr_cpp)
        self.assertIn("ITEM_THE_SCARLET_KEY", mgr_cpp)


if __name__ == "__main__":
    unittest.main()
