"""Owner-led invariance property tests for every bot-only "coop" rule (night issue #336, C5).

WHY. Owner-led dungeon groups (a human leads, the owner's family plays this way) must NOT change behaviour
when bot-only coop lab-run features are added. Every coop feature puts its decision in a PURE header rule under
mod-playerbots-companions/src/Bot/*Logic.h that takes an owner flag (isGroupedWithOwner / groupedWithOwner),
an authorized-coop flag (inAuthorizedCoopGroup / coopEnabled) and often inDungeon. Until now "owner-led is
unchanged" was proven only by reading. This file makes it a CI-checked property:

 1. INVENTORY: every function (and struct-input function) in src/Bot/*Logic.h that has a parameter or input
    field whose name matches owner|coop|authoriz is listed in INVENTORY below, with its owner/coop argument
    and the NEUTRAL result (read from the function and its .cpp call site). test_inventory_is_complete re-scans
    the headers and FAILS when a new such function appears (or a listed one disappears): add the next coop
    rule HERE, with a property test in the matching C++ source.
 2. PROPERTY TESTS: one compiled C++17 translation unit per header sweeps the other inputs over a grid (bools
    both ways; distances / times / HP at, just below and just above every threshold constant; enums fully) and
    asserts the neutral result whenever owner-grouped, whenever NOT authorized, and whenever not in a dungeon
    (where the input exists). Stateful step functions are driven tick by tick and must never enter a
    hold / abort / passive state. Every function also has a positive "control" case proving the coop path is
    live, so a neutral result cannot be vacuous.

LIMITS. Only the PURE rules are covered. The .cpp call-site guards that decide which flag values reach a rule
(e.g. CompanionLeadStrategy.cpp passing ownerGrouped/authCoop) are NOT covered here.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOT = ROOT / "mod-playerbots-companions" / "src" / "Bot"

# ---------------------------------------------------------------------------------------------------------
# INVENTORY: "Header.h::Function" -> (kind, owner/coop argument, neutral result / reason, rule + call site)
#   kind "gate"     = covered by the compiled property test in the TU named in COVERED_BY.
#   kind "excluded" = matches the name pattern but is NOT an owner-led gate (reason given); still listed so the
#                     scan stays exhaustive.
# Line numbers refer to the header at the time of writing (see rule); the test matches by function name.
# ---------------------------------------------------------------------------------------------------------
P = "CompanionPullReadinessLogic.h"
G = "CompanionCoopGatherLogic.h"
C = "CompanionCoopCorpseLogic.h"
L = "CompanionCoopLifecycleLogic.h"
B = "CompanionLfgBridgeLogic.h"
A = "CompanionCoopAuthLogic.h"
D = "CompanionCoopDrainLogic.h"
M = "CompanionCoopAdmissionLogic.h"
H = "CompanionHunterAmmoLogic.h"
R = "CompanionCoopReturnLogic.h"   # #355 C walk-back hold (bot-only gate)

INVENTORY = {
    # ---- CompanionPullReadinessLogic.h (call sites: Ai/Base/Strategy/CompanionLeadStrategy.cpp, CompanionClassStrategy.cpp)
    f"{P}::ShouldDeferNearPullForElevation": ("gate", "isGroupedWithOwner", "false (no defer)", "P:54-57"),
    f"{P}::ShouldWalkDownToElevation": ("gate", "isGroupedWithOwner", "false (no walk-down)", "P:62-65"),
    f"{P}::ShouldRejectFarPullPath": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup",
                                      "== pathNoPath (legacy NOPATH reject only; coop incomplete-path reject off)", "P:73-82; LeadStrategy.cpp:158,927"),
    f"{P}::ShouldAbortPullInWater": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup", "false (no abort)", "P:87-93; LeadStrategy.cpp:146,919,1479"),
    f"{P}::ShouldBypassHoldForWater": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup", "false (holds never bypassed)", "P:97-100"),
    f"{P}::UpdateCoopWaterRecovery": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup / inDungeon",
                                      "shouldAbort=false, timers 0, state never armed/aborted at any tick", "P:150-202; LeadStrategy.cpp:3025,3210,3254"),
    f"{P}::EvaluateCoopEngage": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup",
                                 "{allowEngage=false, branch \"none\", reason \"not_coop\"} (no coop_hold_far branch)", "P:246-271; LeadStrategy.cpp:2622,2646 (call site hard-codes owner=false/auth=true after its own guard)"),
    f"{P}::EvaluateCoopUnreachableCombat": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup / inDungeon",
                                            "{retreatToSafeWaypoint=false, abortRun=false} (no retreat, no abort)", "P:299-309; LeadStrategy.cpp:3310,3983"),
    f"{P}::SelectRestoDruidHeal": ("excluded", "RestoDruidHealInput.ownerHealerCovers",
                                   "Resto Druid heal policy (not a bot-only coop gate): ownerHealerCovers intentionally restricts heals to emergencies <=45% when the owner is healing; tested in test_companion_resto_druid_heal.py", "ClassStrategy.cpp"),
    f"{P}::ShouldAttackedMemberMoveToTank": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup", "false (no reversed tether)", "P:293-306; LeadStrategy.cpp:2749"),
    f"{P}::ShouldCoopPetHoldPassive": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup / inDungeon", "false (pet stays as owner left it)", "P:322-329; ClassStrategy.cpp:659"),
    f"{P}::ShouldRestoreTrackedCoopPetDefensive": ("gate", "coopTracked (owner-led pets are never tracked)", "false (no pet stance change)", "P:335-338"),
    f"{P}::ShouldRestoreCoopPetOnLoginCrash": ("gate", "isGroupedWithOwner", "false (no login pet restore)", "P:343-347; ClassStrategy.cpp:1655"),
    f"{P}::ShouldCoopDruidShiftBearBeforeLead": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup / inDungeon", "false (no forced bear shift)", "P:353-362; LeadStrategy.cpp:3042"),
    f"{P}::EvaluateCoopHealerPullGate": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup / inDungeon",
                                         "{allowPull=true, recordTargetRelease=false, reason \"not_coop\"} (no hold)", "P:397-417"),
    f"{P}::StepCoopHealerPullGate": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup / inDungeon",
                                     "allowPull=true every tick, never holding, no release record, waitedMs 0", "P:458-530"),
    f"{P}::ShouldCoopMemberHoldPrePull": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup / inDungeon", "false (no pre-pull hold)", "P:549-556; LeadStrategy.cpp:1708"),
    f"{P}::IsGatherRangeWaived": ("excluded", "isOwner = roster member data", "n/a: pre-existing #38 rule; isOwner describes a party member, not a mode flag", "P:569-577"),
    f"{P}::EvaluateRosterReadiness": ("gate", "RosterReadinessPolicy.isCoopGroup",
                                      "isCoopGroup=false: never the coop-only `healer_unavailable` for a roster with no healer slot (ready stays true when otherwise ready); legacy owner_* checks stay active", "P:634-830 (coop-only branch ~:793-797)"),
    f"{P}::EvaluateHealerTether": ("excluded", "TetherInput.ownerOverrideActive", "n/a: owner-led pull-command override input of the pre-existing tether", "P:879"),
    f"{P}::EvaluateGatherDetourPull": ("excluded", "GatherDetourInput.ownerLed", "n/a: ownerLed=true is the legacy path of the pre-existing detour rule", "P:992"),
    f"{P}::SelectRestoDruidHeal": ("excluded", "RestoDruidHealInput.ownerHealerCovers", "n/a: #334 heal-threshold input that is true only when the human owner's healer covers the target (owner-led feature, intended); not a coop gate", "P:571-573"),
    f"{P}::IsMemberAheadTowardTarget": ("excluded", "isOwner = roster member data", "n/a: pre-existing rule; isOwner describes a party member", "P:1056"),
    f"{P}::EvaluateCoopShamanHealPriority": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup",
                                              "overrideActive=false, stock priorities 24/18 (owner-led unchanged)", "P:1400-1420; ClassStrategy.cpp"),
    f"{P}::ShouldCastCoopTremorTotem": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup",
                                        "false (no bot-only Tremor Totem override)", "P:1422-1435; ClassStrategy.cpp"),
    f"{P}::ShouldSuppressCoopShamanTotem": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup",
                                            "false (multiplier 1.0f; owner-led totems untouched)", "P:1458-1468; ClassStrategy.cpp"),
    f"{P}::ShouldUseEnhancedTankPull": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup",
                                        "warriorEnhancedConfig (owner-led Warrior TankPullEnhanced unchanged)", "P:1475-1486; LeadStrategy.cpp:884"),
    f"{P}::DecideCoopDruidTankStrategy": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup",
                                          "None when no saved overlay (owner-led Druid bear/cat untouched); RestorePrevious if overlay was left over", "P:1495-1515; ClassStrategy.cpp:SyncStrategies"),
    # ---- other coop headers
    f"{G}::AllowDungeonGather": ("gate", "isGroupedWithOwner / inAuthorizedCoopGroup",
                                 "owner-grouped => true (allow, no spread guard); not authorized => false (== pre-#306 `(owner||coop)`)", "G:27-42; GatherStrategy.cpp:128,150"),
    f"{C}::DecideCoopDungeonRelease": ("gate", "botOnlyCoopGroup (false when grouped with owner)",
                                       "legacy 30 s rez window: result independent of aliveRezCapableInInstance / aliveSameInstanceInCombat / postCombatSeconds", "C:76-100; ReleaseSpiritAction.cpp:321"),
    f"{C}::ShouldWalkToCoopRezTarget": ("gate", "CoopRezApproachInput.groupedWithOwner / inAuthorizedCoopGroup / inDungeon",
                                        "false (never walks for rez in owner-led, unauthorized, or non-dungeon groups)", "C:255-285; ClassStrategy.cpp:FindCoopRezApproachTarget"),
    f"{L}::EvaluateMember": ("gate", "MemberControlInput.groupedWithOwner (and hasHumanMember)",
                             "default decision: action Ignore, no pulls/leader/outcome, and NO run registered (HasActiveRuns stays false)", "L:615-620; CompanionBrain.cpp:2495"),
    f"{L}::EvaluateSfkCourtyardDoor": ("gate", "SfkCourtyardDoorInput.isOwnerGrouped / isAuthorizedCoop",
                                       "SfkDoorAction::None and state untouched when owner-grouped or not authorized coop", "L:1340-1415; CompanionLeadStrategy.cpp:3585"),
    f"{L}::ShouldLootDoansStrongbox": ("gate", "DoansStrongboxInput.isOwnerGrouped / isAuthorizedCoop",
                                       "false when owner-grouped or not authorized coop (owner groups never auto-loot Doan's Strongbox)", "L:1495-1515; CompanionBotMgr.cpp"),
    f"{L}::CanOpenLockedDoorWithKey": ("gate", "LockedDoorKeyInput.isOwnerGrouped / isAuthorizedCoop",
                                       "false when owner-grouped or not authorized coop (owner groups never auto-unlock keyed doors)", "L:1525-1540; CompanionBotMgr.cpp"),
    f"{B}::CanMatchBotOnlyProposal": ("gate", "coopEnabled", "allowed=false", "B:641-650"),
    f"{B}::EvaluateJoinEligibility": ("gate", "coopEnabled / JoinEligibilityInput.groupedWithOwner", "canJoin=false, no opportunity/queue id", "B:712-730; CompanionBrain.cpp:2118"),
    f"{B}::EvaluateLeaveQueue": ("gate", "coopEnabled / groupedWithOwner",
                                 "bot not tracked by the bridge (every owner-led queue): shouldLeave=false, empty reason. (Tracked bridge bots grouped with owner leave the BRIDGE queue by design; asserted separately.)", "B:920-958; CompanionBrain.cpp:2671"),
    f"{B}::ShouldLeaveQueue": ("gate", "coopEnabled / groupedWithOwner", "wrapper of EvaluateLeaveQueue: false, empty reason for untracked bots", "B:1025-1033; CompanionBrain.cpp:2201"),
    f"{B}::EvaluateProposal": ("gate", "coopEnabled / ProposalInput.groupedWithOwner / hasHumanMember",
                               "owner or human => action Ignore, no tracking state created; coopEnabled=false => never Accept", "B:1085-1112; CompanionBrain.cpp:2777"),
    f"{B}::CollectAssemblingCoopDungeons": ("gate", "coopEnabled",
                                            "empty set when coopEnabled=false (no random-bot queue interference)", "B:1455-1470; CompanionBrain.cpp"),
    f"{B}::ShouldBlockRandomBotLfgDungeon": ("gate", "groupedWithHuman / assemblingCoopDungeons",
                                             "false when groupedWithHuman or not a random bot or no assembling coop dungeons", "B:1472-1482; LfgActions.cpp"),
    f"{B}::ShouldEvictRandomBotFromLfgQueue": ("gate", "groupedWithHuman / assemblingCoopDungeons",
                                               "false when groupedWithHuman or not a random bot or not queued or no assembling coop dungeons", "B:1484-1498; CompanionBrain.cpp"),
    f"{A}::Authorize": ("gate", "coopEnabled / NativeGroupMember.isOwner",
                        "authorized=false (reason owner_group_precedence / coop_disabled), no opportunity, not assembling/bindable", "A:496-535"),
    f"{D}::IsHoldingForDrain": ("gate", "hasHumanMember (owner or human)", "false (never holds a human/owner group for drain)", "D:261-268; CompanionBrain.cpp:1667"),
    f"{D}::EvaluateMember": ("gate", "MemberBoundaryInput.hasHumanMember (owner or human; ownerRecalled is a bot-only recall input)",
                             "DrainDecision default: action NotOwned, nothing queued; IsHoldingForDrain (same arg) => false", "D:409-418, 261-268; CompanionBrain.cpp:1726"),
    f"{R}::ReturnHoldActive": ("gate", "coopBotOnly", "false (no hold; owner-led or not bot-only coop)", "R:33; PullReadinessLogic.h:939; LeadStrategy.cpp:392"),
    f"{M}::TryAdmitNewQueueOrProposal": ("gate", "AdmissionConfig.coopEnabled", "admitted=false, no token (for any new opportunity)", "M:452-490"),
    f"{M}::EvaluateHeadroom": ("excluded", "AdmissionConfig.coopEnabled (field never read)", "n/a: pure telemetry/hysteresis check, does not read coopEnabled", "M:398"),
    f"{H}::EvaluateAmmoNeed": ("excluded", "AmmoNeedInput.inDungeonOrCoop", "n/a: merged `IsDungeon() || coop` flag (CompanionDuty.cpp:1658); suppresses hunter ammo trips in ANY dungeon, owner-led included, pre-existing", "H:47"),
}

# Whole headers whose "owner" is a different concept (quest owner, XP-cap owner, node-claim owner guid, lease owner,
# transport-owner string, quest-cleanup owner). Not coop/owner-led gates.
EXEMPT_HEADERS = {
    "CompanionOwnerQuestLogic.h": "owner = the player a bot's quests are shared with (quest keep-guard)",
    "CompanionOwnerXpCapLogic.h": "owner = XP-cap reference player",
    "CompanionNodeClaimLogic.h": "owner = claiming companion guid",
    "CompanionDangerLogic.h": "owner = transport-owner label string",
    "CompanionQuestCleanupLogic.h": "owner = quest trip owner labels",
    "CompanionLeaseLogic.h": "owner = lease key prefix",
    "CompanionMemStatsLogic.h": "humans = online human COUNT printed in a diagnostic log line; no decision",
}

# Header -> compiled property-test source key.
COVERED_BY = {P: "pull", G: "gather", C: "corpse", L: "lifecycle", B: "lfg", A: "auth", D: "drain", M: "admission", R: "return"}

_PAT = re.compile(r"owner|coop|authoriz|human|botonly|bot_only", re.I)
_KW = {"if", "for", "while", "switch", "return", "catch", "sizeof"}


def _strip_comments(t: str) -> str:
    t = re.sub(r"/\*.*?\*/", lambda m: "\n" * m.group(0).count("\n"), t, flags=re.S)
    return re.sub(r"//[^\n]*", "", t)


def scan_header(path: Path) -> dict[str, list[str]]:
    """name -> sorted hits (parameter names or `Struct.field` of struct-input params matching owner/coop/authoriz).
    Only lower-case-initial identifiers count (type names such as CoopMode / AuthorizedRun are not flags)."""
    t = _strip_comments(path.read_text(encoding="utf-8"))
    structs: dict[str, str] = {}
    for m in re.finditer(r"\bstruct\s+(\w+)\s*\{", t):
        i, depth = m.end(), 1
        while depth and i < len(t):
            depth += (t[i] == "{") - (t[i] == "}")
            i += 1
        structs[m.group(1)] = t[m.end():i]
    out: dict[str, list[str]] = {}
    fn = re.compile(r"(?m)^[ \t]*(?:(?:inline|static|constexpr|virtual|explicit|\[\[\w+\]\])\s+)*[\w:<>\*&,\s]*?[\w>\*&]\s+(\w+)\s*"
                    r"\(((?:[^;{}()]|\{\})*?)\)\s*(?:const\s*)?\{")
    for m in fn.finditer(t):
        name, params = m.group(1), m.group(2)
        if name in _KW:
            continue
        hits = {x for x in re.findall(r"\w+", params) if _PAT.search(x) and x[0].islower()}
        for ty in re.findall(r"(\w+)\s+const\s*&", params):
            for fm in re.finditer(r"(?m)^\s*[\w:<>,\s\*]+?\s(\w+)\s*(?:=[^;]*)?;", structs.get(ty, "")):
                if _PAT.search(fm.group(1)) and fm.group(1)[0].islower():
                    hits.add(f"{ty}.{fm.group(1)}")
        if hits:
            out.setdefault(name, [])
            out[name] = sorted(set(out[name]) | hits)
    return out


def scan_all() -> dict[str, list[str]]:
    found: dict[str, list[str]] = {}
    for p in sorted(BOT.glob("*Logic.h")):
        if p.name in EXEMPT_HEADERS:
            continue
        for name, hits in scan_header(p).items():
            found[f"{p.name}::{name}"] = hits
    return found


PRELUDE = r'''
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <limits>
#include <string>
#include <unordered_set>
#include <vector>

static int g_fails = 0;
static long g_checks = 0;
static char g_ctx[200] = "";
#define CHECK(cond, name)                                                                   \
    do {                                                                                    \
        ++g_checks;                                                                         \
        if (!(cond)) {                                                                      \
            ++g_fails;                                                                      \
            if (g_fails <= 25) std::printf("FAIL %s | %s | ctx=%s\n", name, #cond, g_ctx);  \
        }                                                                                   \
    } while (0)
#define CTX(...) std::snprintf(g_ctx, sizeof g_ctx, __VA_ARGS__)
#define FINISH()                                                          \
    do {                                                                  \
        std::printf("%s checks=%ld fails=%d\n", g_fails ? "BAD" : "OK", g_checks, g_fails); \
        return g_fails ? 1 : 0;                                           \
    } while (0)

// Every (owner, authorizedCoop, inDungeon) combination EXCEPT the one real coop state (0,1,1).
struct Mode { bool owner; bool auth; bool dungeon; };
[[maybe_unused]] static std::vector<Mode> NeutralModes(bool hasDungeonInput)
{
    std::vector<Mode> v;
    for (int b = 0; b < 8; ++b) {
        Mode m{(b & 1) != 0, (b & 2) != 0, (b & 4) != 0};
        if (!hasDungeonInput && !m.dungeon) continue;   // dimension absent: keep dungeon=true only
        bool active = !m.owner && m.auth && m.dungeon;
        if (!active) v.push_back(m);
    }
    return v;
}
[[maybe_unused]] static const float kNaN = std::numeric_limits<float>::quiet_NaN();
'''

PULL_CPP = r'''
#include "CompanionPullReadinessLogic.h"
using namespace CompanionPullReadinessLogic;

static const float DZ[] = {-100.f, -8.01f, -8.f, -7.99f, -6.01f, -6.f, -5.99f, 0.f, 5.99f, 6.f, 6.01f, 7.99f, 8.f, 8.01f, 100.f, kNaN};
static const float DIST[] = {0.f, 11.9f, 12.f, 19.9f, 20.f, 20.1f, 24.9f, 25.f, 25.1f, 29.9f, 30.f, 30.1f,
                             44.9f, 45.f, 45.1f, 59.9f, 60.f, 60.1f, 100.f, 500.f};
static const std::uint32_t MS[] = {0u, 1u, 499u, 500u, 4999u, 5999u, 6000u, 14999u, 15000u, 29999u, 30000u,
                                   59999u, 60000u, 89999u, 90000u, 119999u, 120000u, 4000000000u};
static const float HP[] = {0.f, 39.9f, 40.f, 40.1f, 70.f, 100.f};
template <class T, size_t N> static constexpr size_t Len(T const (&)[N]) { return N; }

int main()
{
    // ---- 1/2: elevation guards (only the owner flag exists; owner-led => false) ----
    for (float dz : DZ) {
        CTX("dz=%f", dz);
        CHECK(!ShouldDeferNearPullForElevation(true, dz), "ShouldDeferNearPullForElevation owner");
        for (int b = 0; b < 4; ++b)
            CHECK(!ShouldWalkDownToElevation(true, b & 1, b & 2, dz), "ShouldWalkDownToElevation owner");
    }
    CHECK(ShouldDeferNearPullForElevation(false, 8.01f), "control: Defer active when not owner-led");
    CHECK(ShouldWalkDownToElevation(false, true, true, 8.01f), "control: WalkDown active when not owner-led");

    // ---- 3: ShouldRejectFarPullPath: neutral == pathNoPath (legacy NOPATH rejection) ----
    {
        float const maxes[] = {MAX_GATHER_LEVEL_DELTA_Z, 0.f, 6.f, 8.f, 1000.f};
        for (Mode const& m : NeutralModes(false)) for (int b = 0; b < 4; ++b) for (float dz : DZ) for (float mx : maxes) {
            bool noPath = b & 1, inc = b & 2;
            CTX("owner=%d auth=%d noPath=%d inc=%d dz=%f max=%f", m.owner, m.auth, noPath, inc, dz, mx);
            CHECK(ShouldRejectFarPullPath(m.owner, m.auth, noPath, inc, dz, mx) == noPath, "ShouldRejectFarPullPath");
        }
        CHECK(ShouldRejectFarPullPath(false, true, false, true, 9.f), "control: incomplete+cross-level rejected in coop");
    }
    // ---- 4/5: water abort / bypass ----
    {
        float const maxes[] = {COOP_WATER_PULL_MAX_DELTA_Z, 0.f, 8.f};
        for (Mode const& m : NeutralModes(false)) for (int w = 0; w < 2; ++w) for (float dz : DZ) for (float mx : maxes) {
            CTX("owner=%d auth=%d water=%d dz=%f", m.owner, m.auth, w, dz);
            CHECK(!ShouldAbortPullInWater(m.owner, m.auth, w, dz, mx), "ShouldAbortPullInWater");
            CHECK(!ShouldBypassHoldForWater(m.owner, m.auth, w), "ShouldBypassHoldForWater");
        }
        CHECK(ShouldAbortPullInWater(false, true, true, 7.f), "control: water abort active in coop");
        CHECK(ShouldBypassHoldForWater(false, true, true), "control: water bypass active in coop");
    }
    // ---- 6: UpdateCoopWaterRecovery: tick sequence, never aborts / arms ----
    for (Mode const& m : NeutralModes(true)) for (int scen = 0; scen < 4; ++scen) {
        CoopWaterRecoveryState st;
        for (std::uint32_t t = 1000; t <= 200000; t += 1000) {
            CoopWaterRecoveryInput in;
            in.isGroupedWithOwner = m.owner; in.inAuthorizedCoopGroup = m.auth; in.inDungeon = m.dungeon;
            in.botInWater = true; in.nowMs = t; in.instanceId = (scen == 3 && t > 100000) ? 2 : 1;
            in.inCombat = (scen == 1 && (t / 20000) % 2 == 1);
            in.inHold = (scen == 2 && (t / 30000) % 2 == 1);
            in.wpX = in.wpY = in.wpZ = 5.f; in.wpDist = 80.f;   // no progress at all
            CoopWaterRecoveryResult r = UpdateCoopWaterRecovery(st, in);
            CTX("owner=%d auth=%d dun=%d scen=%d t=%u", m.owner, m.auth, m.dungeon, scen, t);
            CHECK(!r.shouldAbort && r.inWaterMs == 0 && r.noWpProgressMs == 0, "UpdateCoopWaterRecovery result neutral");
            CHECK(!st.aborted && st.inWaterSinceMs == 0 && st.wpNoProgressSinceMs == 0 && st.lastSeenMs == 0,
                  "UpdateCoopWaterRecovery state never armed");
        }
    }
    {   // control: real coop tank stuck in water aborts
        CoopWaterRecoveryState st; bool aborted = false;
        for (std::uint32_t t = 1000; t <= 100000; t += 1000) {
            CoopWaterRecoveryInput in; in.inAuthorizedCoopGroup = true; in.inDungeon = true; in.botInWater = true;
            in.nowMs = t; in.instanceId = 1; in.wpDist = 80.f;
            aborted = aborted || UpdateCoopWaterRecovery(st, in).shouldAbort;
        }
        CHECK(aborted, "control: coop water recovery aborts");
    }
    // ---- 7: EvaluateCoopEngage: neutral = {allow=false, branch "none", reason "not_coop"} ----
    for (Mode const& m : NeutralModes(false)) for (int b = 0; b < 16; ++b) for (float ad : DIST) for (float hd : DIST)
    for (std::uint32_t held : MS) for (float hp : HP) {
        CoopEngageInput in; in.isGroupedWithOwner = m.owner; in.inAuthorizedCoopGroup = m.auth;
        in.attackerInLos = b & 1; in.hasHealer = b & 2; in.hasPackOnPath = b & 4; in.victimIsHealer = b & 8;
        in.attackerDist = ad; in.healerDist = hd; in.heldForMs = held; in.victimHealthPct = hp;
        CoopEngageDecision d = EvaluateCoopEngage(in);
        CTX("owner=%d auth=%d b=%d ad=%f hd=%f held=%u hp=%f", m.owner, m.auth, b, ad, hd, held, hp);
        CHECK(!d.allowEngage && std::strcmp(d.branch, "none") == 0 && std::strcmp(d.reason, "not_coop") == 0,
              "EvaluateCoopEngage neutral");
    }
    {   CoopEngageInput in; in.inAuthorizedCoopGroup = true; in.attackerDist = 10.f;
        CHECK(EvaluateCoopEngage(in).allowEngage, "control: coop_engage active"); }
    // ---- 7b: EvaluateCoopUnreachableCombat: neutral = {retreat=false, abort=false} ----
    for (Mode const& m : NeutralModes(true)) for (bool only : {false, true}) for (std::uint32_t el : MS) {
        auto d = EvaluateCoopUnreachableCombat(m.owner, m.auth, m.dungeon, only, el);
        CTX("owner=%d auth=%d dungeon=%d only=%d el=%u", m.owner, m.auth, m.dungeon, only, el);
        CHECK(!d.retreatToSafeWaypoint && !d.abortRun, "EvaluateCoopUnreachableCombat neutral");
    }
    {   auto r = EvaluateCoopUnreachableCombat(false, true, true, true, 1000u);
        auto a = EvaluateCoopUnreachableCombat(false, true, true, true, COOP_UNREACHABLE_COMBAT_ABORT_MS);
        CHECK(r.retreatToSafeWaypoint && !r.abortRun && !a.retreatToSafeWaypoint && a.abortRun,
              "control: unreachable combat retreat/abort active"); }
    // ---- 7c: EvaluateCoopShamanHealPriority & ShouldCastCoopTremorTotem (#336 N10) ----
    for (Mode const& m : NeutralModes(false)) for (int b = 0; b < 8; ++b) {
        auto d = EvaluateCoopShamanHealPriority(m.owner, m.auth, b & 1, b & 2, b & 4);
        CTX("owner=%d auth=%d b=%d", m.owner, m.auth, b);
        CHECK(!d.overrideActive && d.criticalHealPrio == SHAMAN_STOCK_CRITICAL_HEAL_PRIO &&
              d.lowHealPrio == SHAMAN_STOCK_LOW_HEAL_PRIO, "EvaluateCoopShamanHealPriority neutral");
    }
    {   auto d = EvaluateCoopShamanHealPriority(false, true, true, true, false);
        CHECK(d.overrideActive && d.criticalHealPrio > SHAMAN_STOCK_FLEE_PRIO &&
              d.criticalHealPrio > SHAMAN_STOCK_STONECLAW_PRIO, "control: coop shaman heal priority active"); }
    for (Mode const& m : NeutralModes(false)) for (int b = 0; b < 32; ++b) {
        bool ok = ShouldCastCoopTremorTotem(m.owner, m.auth, b & 1, b & 2, b & 4, b & 8, b & 16);
        CTX("owner=%d auth=%d b=%d", m.owner, m.auth, b);
        CHECK(!ok, "ShouldCastCoopTremorTotem neutral");
    }
    CHECK(ShouldCastCoopTremorTotem(false, true, true, true, false, true, true), "control: coop tremor totem active");
    for (Mode const& m : NeutralModes(false)) for (bool resto : {false, true}) for (bool heal : {false, true})
        for (float mp : {0.f, 5.f, 39.9f, 40.f, 100.f, -1.f}) {
        CTX("owner=%d auth=%d resto=%d heal=%d mp=%f", m.owner, m.auth, resto, heal, mp);
        CHECK(!ShouldSuppressCoopShamanTotem(m.owner, m.auth, resto, mp, heal), "ShouldSuppressCoopShamanTotem neutral");
    }
    CHECK(ShouldSuppressCoopShamanTotem(false, true, true, 15.f, false), "control: coop totem suppressed on low mana");
    CHECK(ShouldSuppressCoopShamanTotem(false, true, true, 90.f, true), "control: coop totem suppressed when party needs heal");
    for (Mode const& m : NeutralModes(false)) for (bool cfg : {false, true}) {
        CTX("owner=%d auth=%d cfg=%d", m.owner, m.auth, cfg);
        CHECK(ShouldUseEnhancedTankPull(true, cfg, m.owner, m.auth) == cfg, "ShouldUseEnhancedTankPull warrior neutral");
        CHECK(ShouldUseEnhancedTankPull(false, cfg, m.owner, m.auth) == true, "ShouldUseEnhancedTankPull non-warrior always true");
    }
    CHECK(ShouldUseEnhancedTankPull(true, false, false, true) == true, "control: bot-only coop warrior enhanced");
    CHECK(ShouldUseEnhancedTankPull(true, false, true, true) == false, "control: owner-led warrior stays unenhanced when cfg=false");
    for (Mode const& m : NeutralModes(false)) for (bool dr : {false, true}) for (bool tk : {false, true}) {
        CTX("owner=%d auth=%d dr=%d tk=%d", m.owner, m.auth, dr, tk);
        CHECK(DecideCoopDruidTankStrategy(dr, m.owner, m.auth, tk, false) == CoopDruidTankStrategyAction::None,
              "DecideCoopDruidTankStrategy neutral");
        CHECK(DecideCoopDruidTankStrategy(dr, m.owner, m.auth, tk, true) == CoopDruidTankStrategyAction::RestorePrevious,
              "DecideCoopDruidTankStrategy restores stale overlay");
    }
    CHECK(DecideCoopDruidTankStrategy(true, false, true, true, false) == CoopDruidTankStrategyAction::ApplyBearTank,
          "control: bot-only coop druid tank gets ApplyBearTank");
    CHECK(DecideCoopDruidTankStrategy(true, false, true, false, false) == CoopDruidTankStrategyAction::None,
          "control: bot-only coop druid non-tank stays None");
    // ---- 8: ShouldAttackedMemberMoveToTank ----
    for (Mode const& m : NeutralModes(false)) for (int b = 0; b < 256; ++b) for (float d : DIST) {
        CoopMemberMoveInput in; in.isGroupedWithOwner = m.owner; in.inAuthorizedCoopGroup = m.auth;
        in.isTank = b & 1; in.isHealer = b & 2; in.isRanged = b & 4; in.tankHoldingForThisMember = b & 8;
        in.tankHasThreatOnAttacker = b & 16; in.memberCcBlocked = b & 32; in.memberCasting = b & 64;
        in.tankAliveSameInstance = b & 128; in.tankInLos = (b % 3) == 0; in.distToTank = d;
        CTX("owner=%d auth=%d b=%d d=%f", m.owner, m.auth, b, d);
        CHECK(!ShouldAttackedMemberMoveToTank(in), "ShouldAttackedMemberMoveToTank");
    }
    {   CoopMemberMoveInput in; in.inAuthorizedCoopGroup = true; in.tankHoldingForThisMember = true;
        in.tankAliveSameInstance = true; in.distToTank = 30.f;
        CHECK(ShouldAttackedMemberMoveToTank(in), "control: member move active"); }
    // ---- 9: ShouldCoopPetHoldPassive ----
    for (Mode const& m : NeutralModes(true)) for (int b = 0; b < 16; ++b) {
        CoopPetHoldInput in; in.isGroupedWithOwner = m.owner; in.inAuthorizedCoopGroup = m.auth; in.inDungeon = m.dungeon;
        in.tankAliveSameInstance = b & 1; in.tankInCombat = b & 2; in.tankHasAggro = b & 4; in.groupInCombat = b & 8;
        CTX("owner=%d auth=%d dun=%d b=%d", m.owner, m.auth, m.dungeon, b);
        CHECK(!ShouldCoopPetHoldPassive(in), "ShouldCoopPetHoldPassive");
    }
    {   CoopPetHoldInput in; in.inAuthorizedCoopGroup = true; in.inDungeon = true; in.tankAliveSameInstance = true;
        CHECK(ShouldCoopPetHoldPassive(in), "control: pet hold active"); }
    // ---- 10: restore tracked (neutral: owner-led pets are never tracked => false) ----
    for (int w = 0; w < 2; ++w) CHECK(!ShouldRestoreTrackedCoopPetDefensive(false, w), "ShouldRestoreTrackedCoopPetDefensive untracked");
    CHECK(ShouldRestoreTrackedCoopPetDefensive(true, false), "control: tracked pet restored");
    // ---- 11: crash-recovery restore: owner-grouped => false ----
    for (int b = 0; b < 8; ++b)
        CHECK(!ShouldRestoreCoopPetOnLoginCrash(b & 1, b & 2, b & 4, true), "ShouldRestoreCoopPetOnLoginCrash owner");
    CHECK(ShouldRestoreCoopPetOnLoginCrash(true, true, true, false), "control: crash restore active");
    // ---- 12: druid bear shift ----
    for (Mode const& m : NeutralModes(true)) for (int b = 0; b < 128; ++b) {
        CTX("owner=%d auth=%d dun=%d b=%d", m.owner, m.auth, m.dungeon, b);
        CHECK(!ShouldCoopDruidShiftBearBeforeLead(m.owner, m.auth, m.dungeon, b & 1, b & 2, b & 4, b & 8, b & 16, b & 32, b & 64),
              "ShouldCoopDruidShiftBearBeforeLead");
    }
    CHECK(ShouldCoopDruidShiftBearBeforeLead(false, true, true, true, false, true, false, false, false, false),
          "control: bear shift active");
    // ---- 13: EvaluateCoopHealerPullGate: neutral = allow, no release record, "not_coop" ----
    {
        float const maxes[] = {COOP_PULL_HEALER_MAX_YARDS, 0.f, 100.f};
        for (Mode const& m : NeutralModes(true)) for (int b = 0; b < 8; ++b) for (float hd : DIST) for (std::uint32_t w : MS)
        for (float mx : maxes) {
            CoopHealerPullGateInput in; in.isGroupedWithOwner = m.owner; in.inAuthorizedCoopGroup = m.auth; in.inDungeon = m.dungeon;
            in.hasHealer = b & 1; in.healerAliveSameInstance = b & 2; in.healerInLos = b & 4; in.releasedSameTarget = (hd > 50.f);
            in.healerDist = hd; in.waitedMs = w; in.maxHealerYards = mx;
            CoopHealerPullGateDecision d = EvaluateCoopHealerPullGate(in);
            CTX("owner=%d auth=%d dun=%d b=%d hd=%f w=%u", m.owner, m.auth, m.dungeon, b, hd, w);
            CHECK(d.allowPull && !d.recordTargetRelease && std::strcmp(d.reason, "not_coop") == 0, "EvaluateCoopHealerPullGate");
        }
        CoopHealerPullGateInput in; in.inAuthorizedCoopGroup = true; in.inDungeon = true; in.hasHealer = true;
        in.healerAliveSameInstance = true; in.healerDist = 50.f;
        CHECK(!EvaluateCoopHealerPullGate(in).allowPull, "control: healer gate holds in coop");
    }
    // ---- 14: StepCoopHealerPullGate: tick sequences never hold / release / log-arm ----
    for (Mode const& m : NeutralModes(true)) for (int scen = 0; scen < 5; ++scen) {
        CoopHealerGateState st;
        for (std::uint32_t t = 500; t <= 130000; t += 500) {
            CoopHealerGateStepInput in; in.isGroupedWithOwner = m.owner; in.inAuthorizedCoopGroup = m.auth; in.inDungeon = m.dungeon;
            in.hasHealer = (scen != 1); in.healerAliveSameInstance = (scen != 2); in.healerDist = 80.f; in.healerInLos = false;
            in.instanceId = (scen == 4 && t > 60000) ? 9 : 1;
            in.targetGuid = (scen == 3) ? 100 + (t / 500) % 2 : 100;
            in.inCombat = (scen == 0 && (t / 10000) % 3 == 2);
            in.nowMs = t;
            CoopHealerGateStepResult r = StepCoopHealerPullGate(st, in);
            CTX("owner=%d auth=%d dun=%d scen=%d t=%u", m.owner, m.auth, m.dungeon, scen, t);
            CHECK(r.allowPull && !r.transitionToRelease && !r.recordedTargetRelease && r.waitedMs == 0, "StepCoopHealerPullGate result");
            CHECK(!st.wasHolding && st.holdStartMs == 0 && st.releasedTargetGuid == 0 && st.releasedAtMs == 0, "StepCoopHealerPullGate state");
        }
    }
    {   CoopHealerGateState st; CoopHealerGateStepInput in; in.inAuthorizedCoopGroup = true; in.inDungeon = true;
        in.hasHealer = true; in.healerAliveSameInstance = true; in.healerDist = 80.f; in.instanceId = 1; in.targetGuid = 5; in.nowMs = 1000;
        CHECK(!StepCoopHealerPullGate(st, in).allowPull && st.wasHolding, "control: step gate holds in coop"); }
    // ---- 15: ShouldCoopMemberHoldPrePull ----
    for (Mode const& m : NeutralModes(true)) for (int b = 0; b < 256; ++b) {
        CoopPrePullHoldInput in; in.isGroupedWithOwner = m.owner; in.inAuthorizedCoopGroup = m.auth; in.inDungeon = m.dungeon;
        in.isTank = b & 1; in.isHealer = b & 2; in.tankAliveSameInstance = b & 4; in.tankInCombat = b & 8;
        in.tankHasAggro = b & 16; in.memberAttacked = b & 32; in.groupInCombat = b & 64;
        CTX("owner=%d auth=%d dun=%d b=%d", m.owner, m.auth, m.dungeon, b);
        CHECK(!ShouldCoopMemberHoldPrePull(in), "ShouldCoopMemberHoldPrePull");
    }
    {   CoopPrePullHoldInput in; in.inAuthorizedCoopGroup = true; in.inDungeon = true; in.tankAliveSameInstance = true;
        CHECK(ShouldCoopMemberHoldPrePull(in), "control: pre-pull hold active"); }
    // ---- EvaluateRosterReadiness: isCoopGroup=false never yields the coop-only `healer_unavailable` ----
    {
        // member state bits: owner, connected, sameInstance, alive, transferring, afk, drinking ; never a healer
        auto mk = [](int b, std::uint32_t guid) {
            RosterMember m; m.lowGuid = guid; m.isOwner = b & 1; m.connected = b & 2; m.inSameInstance = b & 4; m.alive = b & 8;
            m.transferring = b & 16; m.isAfk = b & 32; m.isDrinking = b & 64; m.healthPct = (b & 128) ? 100.f : 30.f;
            m.manaPct = (b & 256) ? 100u : 10u; m.maxMana = (b & 512) ? 1000u : 0u; m.distance = 10.f; m.inLos = true; return m; };
        long readyOwnerLed = 0;
        for (int pol = 0; pol < 32; ++pol) for (int a = 0; a < 1024; a += 3) for (int c = -1; c < 1024; c += 7) for (int d = -1; d < 1024; d += 97) {
            std::vector<RosterMember> r{mk(a, 1)}; if (c >= 0) r.push_back(mk(c, 2)); if (d >= 0) r.push_back(mk(d, 3));
            RosterReadinessPolicy p; p.isCoopGroup = false; p.isChainPull = pol & 1; p.wipePausing = pol & 2; p.consumableBlock = pol & 4;
            p.pauseElapsed = pol & 8; p.requireInRange = pol & 16;
            RosterReadinessResult res = EvaluateRosterReadiness(r, p);
            CTX("pol=%d a=%d c=%d d=%d", pol, a, c, d);
            CHECK(res.reason != "healer_unavailable" && !res.hasAnyHealerSlot, "EvaluateRosterReadiness owner-led: no coop-only healer_unavailable");
            if (res.ready) ++readyOwnerLed;
        }
        CHECK(readyOwnerLed > 0, "EvaluateRosterReadiness owner-led sweep reached ready (non-vacuous)");
        std::vector<RosterMember> ok{mk(1 | 2 | 4 | 8 | 128 | 256, 1), mk(2 | 4 | 8 | 128 | 256, 2)};
        RosterReadinessPolicy owner; owner.isCoopGroup = false;
        CHECK(EvaluateRosterReadiness(ok, owner).ready, "control: owner-led roster without healer is ready");
        RosterReadinessPolicy coop; coop.isCoopGroup = true;
        CHECK(!EvaluateRosterReadiness(ok, coop).ready && EvaluateRosterReadiness(ok, coop).reason == "healer_unavailable",
              "control: same roster in a coop group needs a healer");
    }
    (void)Len(HP);
    FINISH();
}
'''

GATHER_CPP = r'''
#include "CompanionCoopGatherLogic.h"
using namespace CompanionCoopGatherLogic;
int main()
{
    float const dists[] = {-1.f, 0.f, 14.9f, 15.f, 15.1f, 100.f, kNaN};
    // Build member vectors of length 0..3 over every (alive,sameInstance,inCombat,dist) state.
    std::vector<std::vector<CoopDungeonGatherMember>> sets;
    sets.push_back({});
    std::vector<CoopDungeonGatherMember> states;
    for (int b = 0; b < 8; ++b) for (float d : dists) {
        CoopDungeonGatherMember m; m.alive = b & 1; m.inSameInstance = b & 2; m.inCombat = b & 4; m.distToGatherer = d;
        states.push_back(m);
    }
    for (auto const& a : states) { sets.push_back({a});
        for (auto const& b : states) sets.push_back({a, b}); }
    for (std::size_t i = 0; i < states.size(); i += 5)
        for (std::size_t j = 0; j < states.size(); j += 7) for (std::size_t k = 0; k < states.size(); k += 11)
            sets.push_back({states[i], states[j], states[k]});
    for (auto const& mem : sets) for (int comb = 0; comb < 2; ++comb) for (int auth = 0; auth < 2; ++auth) {
        CTX("n=%zu comb=%d auth=%d", mem.size(), comb, auth);
        // owner-grouped: neutral = allow (pre-#306 owner-led gather ignored the party-spread guard)
        CHECK(AllowDungeonGather(true, auth, comb, mem), "AllowDungeonGather owner-grouped => allow");
        // not owner-led and NOT an authorized coop group: neutral = deny (pre-#306: (owner || coop) was false)
        CHECK(!AllowDungeonGather(false, false, comb, mem), "AllowDungeonGather not-authorized => deny (legacy)");
    }
    {   std::vector<CoopDungeonGatherMember> ok(2); for (auto& m : ok) { m.alive = true; m.inSameInstance = true; m.distToGatherer = 5.f; }
        CHECK(AllowDungeonGather(false, true, false, ok), "control: coop gather allowed when spread ok");
        ok[1].distToGatherer = 20.f;
        CHECK(!AllowDungeonGather(false, true, false, ok), "control: coop gather denied when spread wide"); }
    FINISH();
}
'''

CORPSE_CPP = r'''
#include "CompanionCoopCorpseLogic.h"
using namespace CompanionCoopCorpse;
int main()
{
    std::uint32_t const alive[] = {0u, 1u, 4u};
    std::int64_t const dead[] = {0, 1, 29, 30, 31, 179, 180, 181, 1000};
    std::int64_t const post[] = {-1, 0, 1, 29, 30, 31, 500};
    for (int b = 0; b < 8; ++b) for (std::uint32_t a : alive) for (std::int64_t d : dead) for (int cr = 0; cr < 8; ++cr) for (std::int64_t p : post) {
        ReleaseInput in; in.isCompanion = b & 1; in.inLfgGroup = b & 2; in.inDungeonMap = b & 4; in.isGhost = (d == 1000);
        in.aliveSameInstanceMembers = a; in.deadSeconds = d;
        in.aliveSameInstanceInCombat = cr & 1; in.aliveRezCapableInInstance = cr & 2; in.postCombatSeconds = (cr & 4) ? p : -1;
        in.botOnlyCoopGroup = false;                       // owner-grouped => botOnlyCoopGroup is false (ReleaseSpiritAction.cpp)
        ReleaseInput base = in; base.aliveSameInstanceInCombat = false; base.aliveRezCapableInInstance = false; base.postCombatSeconds = -1;
        CTX("b=%d a=%u d=%lld cr=%d p=%lld", b, a, (long long)d, cr, (long long)p);
        // neutral: the coop-only inputs (rez-capable alive, combat, post-combat clock) change NOTHING
        CHECK(DecideCoopDungeonRelease(in) == DecideCoopDungeonRelease(base), "DecideCoopDungeonRelease owner-led independent of coop inputs");
        // and the legacy answer is the plain 30 s window
        if (in.isCompanion && in.inLfgGroup && in.inDungeonMap && !in.isGhost && a > 0)
            CHECK((DecideCoopDungeonRelease(in) == ReleaseDecision::WAIT_FOR_REZ) == (d < kWaitForHealerRezSec), "legacy 30s window");
    }
    {   ReleaseInput in; in.isCompanion = in.inLfgGroup = in.inDungeonMap = true; in.aliveSameInstanceMembers = 3; in.deadSeconds = 100;
        in.botOnlyCoopGroup = true; in.aliveRezCapableInInstance = true; in.aliveSameInstanceInCombat = true;
        CHECK(DecideCoopDungeonRelease(in) == ReleaseDecision::WAIT_FOR_REZ, "control: coop combat wait active");
        in.botOnlyCoopGroup = false;
        CHECK(DecideCoopDungeonRelease(in) == ReleaseDecision::ALLOW_RELEASE, "control: same input owner-led releases"); }
    {   // #355 ShouldWalkToCoopRezTarget owner-led invariance sweep
        float const dists[] = {0.0f, 11.9f, 25.0f, 25.1f, 35.0f, 120.0f, 120.1f};
        for (int g = 0; g < 8; ++g) {
            bool const owner = (g & 1) != 0, auth = (g & 2) != 0, dung = (g & 4) != 0;
            if (!owner && auth && dung) continue;
            for (int f = 0; f < 16; ++f) for (float dist : dists) {
                CoopRezApproachInput in;
                in.groupedWithOwner = owner; in.inAuthorizedCoopGroup = auth; in.inDungeon = dung;
                in.healerAlive = true; in.hasRezSpell = true; in.targetDeadCorpseSameInstance = true;
                in.healerInCombat = (f & 1) != 0; in.healerDrinking = (f & 2) != 0;
                in.groupInCombat = (f & 4) != 0; in.targetInLineOfSight = (f & 8) != 0;
                in.distToTargetYd = dist;
                CTX("owner=%d auth=%d dung=%d f=%d dist=%.1f", owner, auth, dung, f, dist);
                CHECK(!ShouldWalkToCoopRezTarget(in), "ShouldWalkToCoopRezTarget neutral when owner-led/non-coop/non-dungeon");
            }
        }
        CoopRezApproachInput ctrl;
        ctrl.groupedWithOwner = false; ctrl.inAuthorizedCoopGroup = true; ctrl.inDungeon = true;
        ctrl.healerAlive = true; ctrl.hasRezSpell = true; ctrl.targetDeadCorpseSameInstance = true;
        ctrl.distToTargetYd = 11.9f; ctrl.targetInLineOfSight = false;
        CHECK(ShouldWalkToCoopRezTarget(ctrl), "control: coop healer walks when dead member out of LOS");
        ctrl.groupedWithOwner = true;
        CHECK(!ShouldWalkToCoopRezTarget(ctrl), "control: owner-led healer never uses coop rez approach");
    }
    FINISH();
}
'''

LIFECYCLE_CPP = r'''
#include "CompanionCoopLifecycleLogic.h"
using namespace CompanionCoopLifecycle;
int main()
{
    LifecycleController lc;                 // ONE controller for the whole sweep: it must never gain state
    std::uint32_t const nows[] = {1u, 100u, 700u, 100000u};
    int const flags[][2] = {{1, 0}, {0, 1}, {1, 1}};   // {groupedWithOwner, hasHumanMember}
    for (auto const& fl : flags) for (int b = 0; b < 32; ++b) for (int sl = 0; sl < 3; ++sl) for (std::uint32_t now : nows)
    for (int lead = 0; lead < 4; ++lead) {
        MemberControlInput in; in.botGuid = 11; in.opportunityId = 7; in.groupId = 9; in.targetMapId = 36; in.lfgDungeonId = 6;
        in.groupedWithOwner = fl[0]; in.hasHumanMember = fl[1];
        in.isLfgGroup = b & 1; in.botInTargetDungeon = b & 2; in.botInCombat = b & 4; in.botDead = b & 8; in.groupInCombat = b & 16;
        in.totalMemberSlots = (sl == 1) ? 5 : 0; if (sl == 2) in.memberSlotGuids = {11, 12, 13, 14, 15};
        in.nativeLeaderGuid = (lead & 1) ? 11 : 0; in.electedTankLeadGuid = (lead & 2) ? 12 : 0;
        MemberControlDecision d = lc.EvaluateMember(in, now);
        CTX("owner=%d human=%d b=%d sl=%d now=%u lead=%d", fl[0], fl[1], b, sl, now, lead);
        CHECK(d.action == MemberAction::Ignore && !d.allowNewPulls && !d.wantStayRegroup && !d.leaderChanged &&
              !d.isEffectiveLeader && !d.wantFollowStrategy && d.effectiveLeaderGuid == 0 && d.opportunityId == 0 &&
              d.outcomeState.empty() && d.outcomeReason.empty(), "EvaluateMember neutral decision");
        CHECK(!lc.HasActiveRuns(), "EvaluateMember registered no run");
    }
    {   LifecycleController fresh; MemberControlInput in; in.botGuid = 11; in.opportunityId = 7; in.groupId = 9; in.targetMapId = 36;
        fresh.EvaluateMember(in, 100u);
        CHECK(fresh.HasActiveRuns(), "control: bot-only member registers a run"); }
    // ---- EvaluateSfkCourtyardDoor: owner-grouped or unauthorized => None and state untouched ----
    {
        SfkCourtyardDoorState st;
        int const sfkFlags[][2] = {{1, 1}, {1, 0}, {0, 0}};   // {isOwnerGrouped, isAuthorizedCoop}
        for (auto const& fl : sfkFlags) for (int r = 0; r < 2; ++r) for (int o = 0; o < 2; ++o) for (int p = 0; p < 2; ++p) {
            SfkCourtyardDoorInput sin{fl[0] != 0, fl[1] != 0, SFK_MAP_ID, r != 0, o != 0, p != 0, 3.0f, 5000u};
            CHECK(EvaluateSfkCourtyardDoor(sin, st) == SfkDoorAction::None, "SFK door owner/unauth must be None");
            CHECK(st.waitStartedAt == 0 && !st.gossipSent, "SFK door owner/unauth must not mutate state");
        }
        SfkCourtyardDoorState ctrlSt;
        SfkCourtyardDoorInput ctrl{false, true, SFK_MAP_ID, true, false, true, 3.0f, 5000u};
        CHECK(EvaluateSfkCourtyardDoor(ctrl, ctrlSt) == SfkDoorAction::TalkToPrisoner, "control: bot-only SFK talks to prisoner");
    }
    // ---- ShouldLootDoansStrongbox & CanOpenLockedDoorWithKey: owner-grouped or unauthorized => false ----
    {
        int const keyFlags[][2] = {{1, 1}, {1, 0}, {0, 0}};
        for (auto const& fl : keyFlags) {
            DoansStrongboxInput sbin{fl[0] != 0, fl[1] != 0, SM_MAP_ID, true, false, true, true, 10.0f};
            CHECK(!ShouldLootDoansStrongbox(sbin), "Doan's Strongbox owner/unauth must be false");
            LockedDoorKeyInput kin{fl[0] != 0, fl[1] != 0, true, true, true, true, false, ITEM_THE_SCARLET_KEY, true};
            CHECK(!CanOpenLockedDoorWithKey(kin), "Locked door key owner/unauth must be false");
        }
        DoansStrongboxInput sbCtrl{false, true, SM_MAP_ID, true, false, true, true, 10.0f};
        CHECK(ShouldLootDoansStrongbox(sbCtrl), "control: bot-only SM Library loots Doan's Strongbox");
        LockedDoorKeyInput kCtrl{false, true, true, true, true, true, false, ITEM_THE_SCARLET_KEY, true};
        CHECK(CanOpenLockedDoorWithKey(kCtrl), "control: bot-only coop opens keyed door with exact key");
    }
    FINISH();
}
'''

LFG_CPP = r'''
#include "CompanionLfgBridgeLogic.h"
using namespace CompanionLfgBridge;
using CompanionCoopAuth::AuthorizedRun; using CompanionCoopAuth::AuthorizedMember;
static AuthorizedRun MakeRun()
{
    AuthorizedRun r; r.opportunityId = 100; r.revision = 3; r.targetMapId = 36; r.lfgDungeonId = 6; r.difficulty = 0;
    r.runState = "assembling"; r.expiresAt = 1000000; r.requiredRoles.tank = 1; r.requiredRoles.healer = 1; r.requiredRoles.damage = 3;
    char const* roles[] = {"tank", "healer", "damage", "damage", "damage"};
    for (int i = 0; i < 5; ++i) { AuthorizedMember m; m.characterGuid = 11 + i; m.role = roles[i]; m.interestState = "accepted";
        m.interestRevision = 3; m.enrolledCoop = true; r.roster.push_back(m); }
    return r;
}
int main()
{
    std::vector<AuthorizedRun> runs{MakeRun()};
    std::vector<std::uint32_t> cand{11, 12, 13, 14, 15};
    // ---- CanMatchBotOnlyProposal: coopEnabled=false => never allowed ----
    CHECK(!CanMatchBotOnlyProposal(false, runs, cand, 500).allowed, "CanMatchBotOnlyProposal coop off");
    CHECK(CanMatchBotOnlyProposal(true, runs, cand, 500).allowed, "control: CanMatchBotOnlyProposal coop on");
    // ---- EvaluateJoinEligibility ----
    {
        LfgBridgeController c;
        for (int cp = 0; cp < 2; ++cp) for (int own = 0; own < 2; ++own) for (int b = 0; b < 1024; ++b) for (int st = 0; st < 2; ++st) {
            if (cp && !own) continue;                       // the only non-neutral combination is checked as control below
            JoinEligibilityInput in; in.botGuid = 11; in.botLevel = 20; in.botClass = CLASS_ID_WARRIOR;
            in.groupedWithOwner = own; in.inGroup = b & 1; in.inCombat = b & 2; in.isDead = b & 4; in.inBattlegroundOrQueue = b & 8;
            in.inInstance = b & 16; in.hasLfgDeserter = b & 32; in.hasLfgCooldown = b & 64; in.ownerRecalled = b & 128;
            in.shiftEnded = b & 256; in.allowCrossFactionRdf = b & 512; in.nativeLfgState = st ? NATIVE_LFG_STATE_QUEUED : NATIVE_LFG_STATE_NONE;
            JoinDecision d = c.EvaluateJoinEligibility(cp != 0 ? true : false, runs, in, 500);
            CTX("coop=%d owner=%d b=%d st=%d", cp, own, b, st);
            CHECK(!d.canJoin && d.opportunityId == 0 && d.nativeQueueId.empty(), "EvaluateJoinEligibility owner-grouped => cannot join");
        }
        for (int b = 0; b < 1024; ++b) {                    // coopEnabled=false with every other flag
            JoinEligibilityInput in; in.botGuid = 11; in.botLevel = 20; in.botClass = CLASS_ID_WARRIOR;
            in.inGroup = b & 1; in.inCombat = b & 2; in.isDead = b & 4; in.inBattlegroundOrQueue = b & 8; in.inInstance = b & 16;
            in.hasLfgDeserter = b & 32; in.hasLfgCooldown = b & 64; in.ownerRecalled = b & 128; in.shiftEnded = b & 256; in.allowCrossFactionRdf = b & 512;
            CTX("coop-off b=%d", b);
            CHECK(!c.EvaluateJoinEligibility(false, runs, in, 500).canJoin, "EvaluateJoinEligibility coop off => cannot join");
        }
        JoinEligibilityInput in; in.botGuid = 11; in.botLevel = 20; in.botClass = CLASS_ID_WARRIOR;
        CHECK(c.EvaluateJoinEligibility(true, runs, in, 500).canJoin, "control: bot-only bot with valid run can join");
    }
    // ---- EvaluateLeaveQueue / ShouldLeaveQueue: a bot the bridge never tracked is never touched ----
    {
        LfgBridgeController c;
        std::uint8_t const states[] = {0, 1, 2, 3, 5, 6};
        for (std::uint8_t s : states) for (int b = 0; b < 32; ++b) {
            LeaveQueueDecision d = c.EvaluateLeaveQueue(b & 1, runs, 11, s, b & 2, b & 4, b & 8, b & 16, 500);
            CTX("state=%u b=%d", s, b);
            CHECK(!d.shouldLeave && !d.isStaleRequeue && d.reason.empty(), "EvaluateLeaveQueue untracked (owner-led queue) untouched");
            std::string why;
            CHECK(!c.ShouldLeaveQueue(b & 1, runs, 11, s, b & 2, b & 4, b & 8, b & 16, 500, &why) && why.empty(), "ShouldLeaveQueue untracked untouched");
        }
        // Documented design (not neutral by itself, scoped to bridge-tracked bots): a bot THIS bridge queued that
        // later ends up grouped with the owner leaves the bridge queue.
        c.MarkJoinPacketSent(11, 100, 6, 100);
        LeaveQueueDecision d = c.EvaluateLeaveQueue(true, runs, 11, NATIVE_LFG_STATE_QUEUED, true, false, false, false, 500);
        CHECK(d.shouldLeave && d.reason == "grouped_with_owner", "tracked bot grouped with owner leaves bridge queue (design)");
        LeaveQueueDecision u = c.EvaluateLeaveQueue(true, runs, 12, NATIVE_LFG_STATE_QUEUED, true, false, false, false, 500);
        CHECK(!u.shouldLeave, "untracked sibling is not touched");
    }
    // ---- EvaluateProposal ----
    {
        LfgBridgeController c;
        std::uint32_t pid = 1;
        int const flags[][2] = {{1, 0}, {0, 1}, {1, 1}};
        for (auto const& fl : flags) for (int cp = 0; cp < 2; ++cp) for (int ps = 0; ps < 3; ++ps) for (int b = 0; b < 512; ++b) {
            ProposalInput in; in.botGuid = 11; in.proposalId = pid++; in.rawDungeonEntry = 6; in.proposalState = (std::uint8_t)ps;
            in.groupedWithOwner = fl[0]; in.hasHumanMember = fl[1];
            in.inCombat = b & 1; in.inUnsafeBoundary = b & 2; in.isDead = b & 4; in.hasLfgDeserter = b & 8; in.hasLfgCooldown = b & 16;
            in.ownerRecalled = b & 32; in.shiftEnded = b & 64; in.admissionAllowed = b & 128; if (b & 256) in.admissionReason = "x";
            ProposalDecision d = c.EvaluateProposal(cp != 0, runs, in, 500);
            CTX("owner=%d human=%d coop=%d ps=%d b=%d", fl[0], fl[1], cp, ps, b);
            CHECK(d.action == ProposalAction::Ignore && d.opportunityId == 0 && d.nativeProposalId.empty(), "EvaluateProposal owner/human => Ignore");
        }
        std::uint32_t tp = 0, td = 0;
        CHECK(!c.HasTrackedProposal(11, tp, td), "EvaluateProposal owner/human created no tracking state");
        // coopEnabled=false (and not owner-led): never Accept
        for (int b = 0; b < 512; ++b) {
            ProposalInput in; in.botGuid = 12; in.proposalId = pid++; in.rawDungeonEntry = 6;
            in.inCombat = b & 1; in.inUnsafeBoundary = b & 2; in.isDead = b & 4; in.hasLfgDeserter = b & 8; in.hasLfgCooldown = b & 16;
            in.ownerRecalled = b & 32; in.shiftEnded = b & 64; in.admissionAllowed = b & 128;
            CHECK(c.EvaluateProposal(false, runs, in, 500).action != ProposalAction::Accept, "EvaluateProposal coop off never accepts");
        }
        ProposalInput in; in.botGuid = 13; in.proposalId = pid++; in.rawDungeonEntry = 6;
        CHECK(c.EvaluateProposal(true, runs, in, 500).action == ProposalAction::Accept, "control: bot-only proposal is accepted");
    }
    {   // #350: random-bot LFG queue protection for assembling bot-only coop runs
        std::vector<AuthorizedRun> runs{MakeRun()};
        CHECK(CollectAssemblingCoopDungeons(false, runs).empty(), "CollectAssemblingCoopDungeons empty when coop off");
        std::set<std::uint32_t> const asmSet = CollectAssemblingCoopDungeons(true, runs);
        CHECK(asmSet.count(6) == 1, "control: assembling dungeon 6 collected");
        for (int isRnd = 0; isRnd < 2; ++isRnd) for (int human = 0; human < 2; ++human) {
            if (isRnd && !human) continue;
            CHECK(!ShouldBlockRandomBotLfgDungeon(isRnd != 0, human != 0, 6, asmSet), "human/non-random never blocked");
            CHECK(!ShouldEvictRandomBotFromLfgQueue(isRnd != 0, human != 0, true, {6}, asmSet), "human/non-random never evicted");
        }
        CHECK(ShouldBlockRandomBotLfgDungeon(true, false, 6, asmSet), "control: solo random bot blocked from assembling dungeon 6");
        CHECK(!ShouldBlockRandomBotLfgDungeon(true, false, 12, asmSet), "control: solo random bot allowed on other dungeon 12");
        CHECK(ShouldEvictRandomBotFromLfgQueue(true, false, true, {6}, asmSet), "control: solo queued random bot evicted from assembling dungeon 6");
        CHECK(!ShouldEvictRandomBotFromLfgQueue(true, false, false, {6}, asmSet), "control: already-invited/in-dungeon random bot not evicted");
    }
    FINISH();
}
'''

AUTH_CPP = r'''
#include "CompanionCoopAuthLogic.h"
using namespace CompanionCoopAuth;
static AuthorizedRun MakeRun()
{
    AuthorizedRun r; r.opportunityId = 100; r.revision = 3; r.targetMapId = 36; r.lfgDungeonId = 6; r.difficulty = 0;
    r.runState = "assembling"; r.expiresAt = 1000000; r.requiredRoles.tank = 1; r.requiredRoles.healer = 1; r.requiredRoles.damage = 3;
    char const* roles[] = {"tank", "healer", "damage", "damage", "damage"};
    for (int i = 0; i < 5; ++i) { AuthorizedMember m; m.characterGuid = 11 + i; m.role = roles[i]; m.interestState = "accepted";
        m.interestRevision = 3; m.enrolledCoop = true; r.roster.push_back(m); }
    return r;
}
int main()
{
    for (int populated = 0; populated < 2; ++populated) {
        Registry reg; if (populated) reg.ReloadRuns({MakeRun()});
        for (int coop = 0; coop < 2; ++coop) for (int ownerPos = -1; ownerPos < 6; ++ownerPos) for (int b = 0; b < 128; ++b)
        for (int offline = 0; offline < 2; ++offline) {
            NativeGroupSnapshot snap; snap.groupId = 5; snap.groupToken = 1;
            snap.isRaid = b & 1; snap.isBg = b & 2; snap.isBf = b & 4; snap.isLfg = b & 8;
            for (int i = 0; i < 5; ++i) { NativeGroupMember m; m.guid = 11 + i; m.online = true; m.isCompanion = true; snap.members.push_back(m); }
            if (ownerPos >= 0) { if (ownerPos == 5) { NativeGroupMember o; o.guid = 99; o.isOwner = true; o.online = !offline; snap.members.resize(4); snap.members.push_back(o); }
                                 else { snap.members[ownerPos].isOwner = true; snap.members[ownerPos].isCompanion = false; snap.members[ownerPos].online = !offline; } }
            AuthDecision d = reg.Authorize(coop, 11, 36, 1, 0, (b & 16), (b & 32), (b & 64), snap, 500);
            CTX("populated=%d coop=%d ownerPos=%d b=%d off=%d reason=%s", populated, coop, ownerPos, b, offline, d.reason.c_str());
            if (ownerPos >= 0)
                CHECK(!d.authorized && !d.assemblyInProgress && !d.readyToBind && !d.isLfgRebind && !d.leaderFailover && d.opportunityId == 0,
                      "Authorize: any owner member in the native group => not authorized");
            if (!coop)
                CHECK(!d.authorized && !d.assemblyInProgress && !d.readyToBind && d.opportunityId == 0, "Authorize: coopEnabled=false => not authorized");
        }
    }
    {   Registry reg; reg.ReloadRuns({MakeRun()});
        NativeGroupSnapshot snap; snap.groupId = 5; snap.groupToken = 1; snap.isLfg = true; snap.leaderGuid = 11;
        for (int i = 0; i < 5; ++i) { NativeGroupMember m; m.guid = 11 + i; m.online = true; m.isCompanion = true; snap.members.push_back(m); }
        AuthDecision d = reg.Authorize(true, 11, 36, 1, 0, true, false, false, snap, 500);
        CTX("reason=%s", d.reason.c_str());
        CHECK(d.authorized || d.assemblyInProgress || d.readyToBind, "control: all-bot roster of an authorized run is accepted");
        snap.members[0].isOwner = true;
        AuthDecision e = reg.Authorize(true, 11, 36, 1, 0, true, false, false, snap, 500);
        CHECK(!e.authorized && e.reason == "owner_group_precedence", "control: same snapshot with an owner member is refused"); }
    FINISH();
}
'''

DRAIN_CPP = r'''
#include "CompanionCoopDrainLogic.h"
using namespace CompanionCoopDrain;
int main()
{
    DrainCoordinator d;
    d.RegisterCommittedGroup(50, 1, 9, 77, 36, true, {11, 12, 13, 14, 15}, 1000, 2000);
    d.RequestOwnerRecall(11, 1000);
    d.MarkExitInitiated(50, 12, DrainReason::ToggleOff, 1000);
    d.TriggerGlobalDrain(CoopMode::Off, 1000);
    CoopMode const modes[] = {CoopMode::Off, CoopMode::Draining, CoopMode::Enabled};
    std::uint32_t const nows[] = {1000u, 1500u, 1700u, 3000u, 100000u};
    std::uint32_t const bots[] = {11u, 12u, 13u};
    for (CoopMode mode : modes) for (std::uint32_t now : nows) for (std::uint32_t bot : bots) for (int b = 0; b < 1024; ++b) {
        MemberBoundaryInput in; in.botGuid = bot; in.groupId = 9; in.groupToken = 77; in.hasHumanMember = true;
        in.botInCombat = b & 1; in.groupInCombat = b & 2; in.botDead = b & 4; in.inDungeonInstance = b & 8; in.isLfgGroup = b & 16;
        in.lfgDungeonFinished = b & 32; in.hasLfgDeserter = b & 64; in.hasLfgCooldown = b & 128; in.shiftEnded = b & 256; in.ownerRecalled = b & 512;
        DrainDecision r = d.EvaluateMember(mode, in, now);
        CTX("mode=%d now=%u bot=%u b=%d", (int)mode, now, bot, b);
        CHECK(r.action == DrainAction::NotOwned && r.reason == DrainReason::None && r.opportunityId == 0 && !r.forcedByGraceDeadline &&
              !r.retryExit && !r.exitStuckExceeded && !r.expectLfgDeserterPenalty && !r.fabricateFailureMemory && r.outcomeTag.empty(),
              "DrainCoordinator::EvaluateMember human/owner group => NotOwned");
        CHECK(!d.IsHoldingForDrain(bot, 9, 77, true, mode, now), "IsHoldingForDrain human/owner group => false");
    }
    {   MemberBoundaryInput in; in.botGuid = 13; in.groupId = 9; in.groupToken = 77;
        CHECK(d.EvaluateMember(CoopMode::Off, in, 1000).action != DrainAction::NotOwned, "control: bot-only group is drained");
        CHECK(d.IsHoldingForDrain(13, 9, 77, false, CoopMode::Off, 1000), "control: bot-only group holds for drain"); }
    FINISH();
}
'''

ADMISSION_CPP = r'''
#include "CompanionCoopAdmissionLogic.h"
using namespace CompanionCoopAdmission;
int main()
{
    std::uint32_t const maps[] = {0u, 36u, 99u}; std::uint32_t const lfgs[] = {0u, 6u, 99u};
    std::uint64_t const opps[] = {0u, 5u, 6u};
    for (std::uint32_t now : {1000u, 1030u, 5000u}) for (std::uint32_t map : maps) for (std::uint32_t lfg : lfgs) for (std::uint64_t opp : opps)
    for (int b = 0; b < 32; ++b) {
        AdmissionController ac;
        AdmissionConfig cfg; cfg.coopEnabled = false; cfg.enabledDungeonMaps = {36}; cfg.enabledLfgDungeons = {6};
        TelemetrySnapshot snap; snap.valid = true; snap.sampledAt = 1000; snap.hasMemAvail = true; snap.memAvailMib = 4000;
        snap.hasTickP99 = true; snap.tickP99Ms = 10; snap.hasSwapIo = snap.hasCpuPsi = true; snap.hasInstances = snap.hasPopulation = true;
        snap.onlinePopulation = (b & 16) ? 40 : 3;
        AdmissionDecision d = ac.TryAdmitNewQueueOrProposal(cfg, snap, opp, map, {}, (b & 8) ? std::unordered_set<std::uint64_t>{9} : std::unordered_set<std::uint64_t>{},
                                                            b & 1, (b & 2) ? 1u : 0u, now, lfg);
        CTX("now=%u map=%u lfg=%u opp=%llu b=%d", now, map, lfg, (unsigned long long)opp, b);
        CHECK(!d.admitted && d.tokenId == 0 && ac.ActiveTokenCount() == 0, "TryAdmitNewQueueOrProposal coop off => never admits");
    }
    {   AdmissionController ac; AdmissionConfig cfg; cfg.coopEnabled = true; cfg.enabledDungeonMaps = {36}; cfg.enabledLfgDungeons = {6};
        TelemetrySnapshot snap; snap.valid = true; snap.sampledAt = 1000; snap.hasMemAvail = true; snap.memAvailMib = 4000;
        snap.hasTickP99 = true; snap.tickP99Ms = 10; snap.hasSwapIo = snap.hasCpuPsi = true; snap.hasInstances = snap.hasPopulation = true; snap.onlinePopulation = 3;
        CHECK(ac.TryAdmitNewQueueOrProposal(cfg, snap, 5, 36, {}, {}, true, 0, 1000, 6).admitted, "control: coop on admits"); }
    FINISH();
}
'''


RETURN_CPP = r'''
#include "CompanionCoopReturnLogic.h"
using namespace CompanionCoopReturn;
int main()
{
    float const dists[] = {0.0f, 24.9f, 25.0f, 25.1f, 450.0f, -1.0f};
    for (int b = 0; b < 8; ++b) for (float d : dists) {
        bool const returning = (b & 1) != 0, coop = (b & 2) != 0;
        CTX("coop=%d returning=%d dist=%.1f", (int)coop, (int)returning, d);
        CHECK(ReturnHoldActive(coop, returning, d) == (coop && returning && d > kArrivedYards),
              "hold iff bot-only coop, returning and above 25 yd");
        CHECK(!ReturnHoldActive(false, true, d), "coopBotOnly=false => no hold at any distance");
    }
    for (float d : {25.0f, 25.1f, 450.0f}) CHECK(ReturnHoldActive(true, true, d) == (d > 25.0f), "hold above 25 yd only");
    CHECK(ReturnArrived(25.0f) && !ReturnArrived(25.1f), "arrived at the 25 yd rejoin end");
    CHECK(!ReturnTimedOut(1000u, 1480u) && ReturnTimedOut(1000u, 1481u), "timeout after 480 s");
    CHECK(kReturnTimeoutSec < 600u, "timeout stays below the 600 s coop stall timer");
    FINISH();
}
'''


SOURCES = {
    "pull": (P, PULL_CPP),
    "gather": (G, GATHER_CPP),
    "corpse": (C, CORPSE_CPP),
    "lifecycle": (L, LIFECYCLE_CPP),
    "lfg": (B, LFG_CPP),
    "auth": (A, AUTH_CPP),
    "drain": (D, DRAIN_CPP),
    "admission": (M, ADMISSION_CPP),
    "return": (R, RETURN_CPP),
}


class TestInventory(unittest.TestCase):
    def test_inventory_is_complete(self) -> None:
        found = scan_all()
        new = sorted(set(found) - set(INVENTORY))
        stale = sorted(set(INVENTORY) - set(found))
        msg = []
        if new:
            msg.append(
                "NEW owner/coop-aware function(s) not in tests/test_owner_led_invariance.py INVENTORY:\n  "
                + "\n  ".join(f"{k}  (args: {', '.join(found[k])})" for k in new)
                + "\nEvery coop rule MUST be added to INVENTORY (owner/coop arg + NEUTRAL result when owner-led or "
                "not authorized) AND get a property test in the matching C++ source here, so owner-led groups "
                "provably keep their behaviour. If the name only matches by coincidence, list it with kind "
                "'excluded' and a reason."
            )
        if stale:
            msg.append("INVENTORY lists function(s) no longer found in src/Bot/*Logic.h (renamed/removed?):\n  " + "\n  ".join(stale))
        self.assertFalse(msg, "\n\n".join(msg))

    def test_every_gate_has_a_compiled_property_source(self) -> None:
        for key, (kind, arg, neutral, ref) in INVENTORY.items():
            self.assertIn(kind, ("gate", "excluded"), key)
            self.assertTrue(arg and neutral and ref, key)
            header = key.split("::")[0]
            if kind == "gate":
                self.assertIn(header, COVERED_BY, f"{key}: no compiled TU for {header}")
        for header in COVERED_BY:
            self.assertTrue((BOT / header).exists(), header)
        # a gate function's name must literally appear in its TU (guards against listing without testing)
        for key, (kind, *_rest) in INVENTORY.items():
            if kind != "gate":
                continue
            header, fn = key.split("::")
            src = SOURCES[COVERED_BY[header]][1]
            self.assertIn(fn, src, f"{key} is listed as a gate but its property source never calls {fn}")


class TestOwnerLedInvariance(unittest.TestCase):
    exes: dict[str, Path] = {}
    errors: dict[str, str] = {}
    tmp: tempfile.TemporaryDirectory

    @classmethod
    def setUpClass(cls) -> None:
        if not shutil.which("g++"):
            if os.environ.get("HEARTHCORE_REQUIRE_GPP") == "1":
                raise AssertionError("HEARTHCORE_REQUIRE_GPP=1 but g++ is missing: the owner-led invariance safety net would not run")
            raise unittest.SkipTest("g++ not available (set HEARTHCORE_REQUIRE_GPP=1 to make this a failure)")
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name)
        for key, (header, body) in SOURCES.items():
            src = base / f"{key}.cpp"
            src.write_text(PRELUDE + body, encoding="utf-8")
            exe = base / key
            proc = subprocess.run(
                ["g++", "-std=c++17", "-O1", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(exe)],
                capture_output=True, text=True,
            )
            if proc.returncode == 0:
                cls.exes[key] = exe
            else:
                cls.errors[key] = proc.stdout + proc.stderr

    @classmethod
    def tearDownClass(cls) -> None:
        if hasattr(cls, "tmp"):
            cls.tmp.cleanup()

    def _run(self, key: str) -> str:
        self.assertIn(key, self.exes, f"compile of {key} failed:\n{self.errors.get(key, '')}")
        proc = subprocess.run([str(self.exes[key])], capture_output=True, text=True, timeout=600)
        self.assertEqual(proc.returncode, 0, f"owner-led invariance violated in {SOURCES[key][0]}:\n{proc.stdout}{proc.stderr}")
        self.assertTrue(proc.stdout.startswith("OK"), proc.stdout)
        return proc.stdout

    def test_pull_readiness_rules(self) -> None:
        self._run("pull")

    def test_coop_gather_rule(self) -> None:
        self._run("gather")

    def test_coop_corpse_rule(self) -> None:
        self._run("corpse")

    def test_lifecycle_member_control(self) -> None:
        self._run("lifecycle")

    def test_lfg_bridge_rules(self) -> None:
        self._run("lfg")

    def test_auth_authorize(self) -> None:
        self._run("auth")

    def test_drain_member_rules(self) -> None:
        self._run("drain")

    def test_admission_gate(self) -> None:
        self._run("admission")

    def test_return_hold_gate(self) -> None:
        self._run("return")


if __name__ == "__main__":
    unittest.main()
