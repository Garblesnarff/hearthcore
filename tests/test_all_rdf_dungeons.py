import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hearthcore.dungeons import (
    DUNGEON_BY_ID,
    DUNGEON_BY_MAP,
    DUNGEON_CATALOG,
    VEHICLE_OR_ESCORT_MAPS,
    check_character_eligibility,
    enabled_dungeon_ids,
    estimate_travel_and_prep_minutes,
)

BOT = Path(__file__).resolve().parents[1] / "mod-playerbots-companions" / "src" / "Bot"

HARNESS = r"""
#include <cstdio>
#include "CompanionCoopAdmissionLogic.h"
#include "CompanionCoopLifecycleLogic.h"
#define CHECK(e) if (!(e)) { std::printf("FAIL line %d: %s\n", __LINE__, #e); return 1; }
using namespace CompanionLfgBridge;
int main()
{
    CHECK(ResolveSupportedLfgDungeon(189, 0) == nullptr);           // four wings: never guess
    SupportedLfgDungeon const* smLib = ResolveSupportedLfgDungeon(189, 0, 165);
    CHECK(smLib != nullptr && smLib->lfgDungeonId == 165);
    CHECK(ResolveSupportedLfgDungeon(189, 0, 6) == nullptr);        // id from another map
    CHECK(ResolveSupportedLfgDungeon(409, 2) == nullptr);           // raid
    CHECK(ResolveSupportedLfgDungeon(409, 0) == nullptr);           // raid with difficulty 0

    // Map filter & LFG-ID filter checks (normal/heroic rejected at map level so they can't over-admit!)
    CHECK(ParseSupportedDungeonMapFilter("").empty());
    CHECK(ParseSupportedDungeonMapFilter("normal").empty());
    CHECK(ParseSupportedDungeonMapFilter("heroic").empty());
    CHECK(ParseSupportedDungeonMapFilter("all").count(409) == 0);
    CHECK(ParseSupportedDungeonMapFilter("409,34").size() == 1);
    CHECK(ParseSupportedLfgDungeonFilter("").empty());
    CHECK(ParseSupportedLfgDungeonFilter("all").size() == 92);
    CHECK(ParseSupportedLfgDungeonFilter("normal").size() == 60);
    CHECK(ParseSupportedLfgDungeonFilter("heroic").size() == 32);
    CHECK(ParseSupportedLfgDungeonFilter("safe").size() == 80);
    CHECK(ParseSupportedLfgDungeonFilter("classic").size() == 28);
    CHECK(ParseSupportedLfgDungeonFilter("tbc").size() == 32);
    CHECK(ParseSupportedLfgDungeonFilter("wotlk").size() == 32);
    CHECK(ParseSupportedLfgDungeonFilter("48,molten_core_r").empty());  // raid rejected
    CHECK(ParseSupportedLfgDungeonFilter("202,utgarde_keep_h").size() == 2);

    // P1-1: Native admission distinguishes Normal vs Heroic on same map (574) via enabledLfgDungeons,
    // even when enabledDungeonMaps is empty!
    CompanionCoopAdmission::AdmissionController adm;
    CompanionCoopAdmission::AdmissionConfig cfg;
    cfg.coopEnabled = true;
    cfg.enabledLfgDungeons = ParseSupportedLfgDungeonFilter("normal");  // UK Normal (202) allowed, UK Heroic (242) NOT
    CompanionCoopAdmission::TelemetrySnapshot snap;
    snap.valid = true;
    snap.sampledAt = 1000;
    snap.hasMemAvail = true; snap.memAvailMib = 2048.0;
    snap.hasTickP99 = true; snap.tickP99Ms = 10.0;
    snap.hasSwapIo = true; snap.swapIoPagesPerSec = 0.0;
    snap.hasCpuPsi = true; snap.cpuPsiSomeAvg10 = 1.0;
    snap.hasInstances = true; snap.activeInstances = 0;
    snap.hasPopulation = true; snap.onlinePopulation = 10;
    std::unordered_set<std::uint64_t> emptySet;
    auto dHeroic = adm.TryAdmitNewQueueOrProposal(cfg, snap, 100, 574, emptySet, emptySet, true, 0, 1005, 242);
    CHECK(!dHeroic.admitted);
    CHECK(dHeroic.reason == "unsupported_or_disabled_dungeon");
    auto dNormal = adm.TryAdmitNewQueueOrProposal(cfg, snap, 101, 574, emptySet, emptySet, true, 0, 1005, 202);
    CHECK(dNormal.admitted);
    // Map-only "normal" rejects cleanly (empty allowlist -> fail closed)
    CompanionCoopAdmission::AdmissionConfig mapOnlyNormalCfg;
    mapOnlyNormalCfg.coopEnabled = true;
    mapOnlyNormalCfg.enabledDungeonMaps = ParseSupportedDungeonMapFilter("normal");
    auto dMapOnly = adm.TryAdmitNewQueueOrProposal(mapOnlyNormalCfg, snap, 102, 574, emptySet, emptySet, true, 0, 1005, 242);
    CHECK(!dMapOnly.admitted);

    // P1-3: EvaluateProposal fails closed when multi-wing run has lfgDungeonId == 0
    LfgBridgeController bridge;
    CompanionCoopAuth::AuthorizedRun smRun;
    smRun.opportunityId = 77;
    smRun.revision = 1;
    smRun.targetMapId = 189;
    smRun.difficulty = 0;
    smRun.lfgDungeonId = 0;  // Ambiguous legacy row on multi-wing map!
    smRun.runState = "assembling";
    smRun.expiresAt = 2000;
    smRun.requiredRoles = {1, 1, 3};
    smRun.roster = {
        {1, "tank", "accepted", 1, true},
        {2, "healer", "accepted", 1, true},
        {3, "damage", "accepted", 1, true},
        {4, "damage", "accepted", 1, true},
        {5, "damage", "accepted", 1, true},
    };
    ProposalInput pin;
    pin.botGuid = 1;
    pin.proposalId = 900;
    pin.rawDungeonEntry = 165;  // SM Library
    pin.proposalState = PROPOSAL_STATE_INITIATING;
    auto pdec = bridge.EvaluateProposal(true, {smRun}, pin, 1000);
    CHECK(pdec.action == ProposalAction::Decline);
    CHECK(pdec.reason == "no_authorized_opportunity_for_proposal");

    // Once lfgDungeonId is explicitly set to 165, matching proposal 165 accepts while wing 164 declines!
    smRun.lfgDungeonId = 165;
    auto pdecOk = bridge.EvaluateProposal(true, {smRun}, pin, 1000);
    CHECK(pdecOk.action == ProposalAction::Accept);
    pin.proposalId = 901;
    pin.rawDungeonEntry = 164;  // SM Cathedral != Library
    auto pdecWrongWing = bridge.EvaluateProposal(true, {smRun}, pin, 1000);
    CHECK(pdecWrongWing.action == ProposalAction::Decline);

    CompanionCoopLifecycle::LifecycleController c;
    // Single-wing dungeon with no scripted route
    c.RegisterOrRefreshRun(1, 10, 33, 100, true, 8, 0);
    CHECK(!c.RecordCreatureKill(10, 33, 1, false, 101));
    CHECK(c.RecordCreatureKill(10, 33, 4275, true, 102));
    // Multi-wing: only the queued wing's boss completes the run
    c.RegisterOrRefreshRun(2, 20, 189, 100, true, 165, 0);
    CHECK(!c.RecordCreatureKill(20, 189, 4543, true, 101));
    CHECK(c.RecordCreatureKill(20, 189, 6487, true, 102));
    // Multi-wing with unknown wing: no boss kill completes it
    c.RegisterOrRefreshRun(3, 30, 189, 100, true);
    CHECK(!c.RecordCreatureKill(30, 189, 6487, true, 101));
    return 0;
}
"""


class AllRdfDungeonsTests(unittest.TestCase):
    def test_python_and_cpp_tables_agree_on_all_fields(self):
        text = (BOT / "CompanionLfgBridgeLogic.h").read_text()
        rows = re.findall(r'\{(\d+), (\d+), (\d+), (\d+), (\d+), (\d+), (\d+), \d+, "(\w+)"\}', text)
        faction = {"both": 0, "alliance": 1, "horde": 2}
        cpp = {
            r[7]: (int(r[0]), int(r[1]), int(r[2]), int(r[3]), int(r[4]), int(r[5]), int(r[6]))
            for r in rows
        }
        py = {
            d.dungeon_id: (
                d.lfg_dungeon_id, d.map_id, d.difficulty, d.min_level, d.max_level, faction[d.faction], d.raid_stage_min
            )
            for d in DUNGEON_CATALOG
            if d.supported
        }
        self.assertEqual(len(py), 92)
        self.assertEqual(py, cpp)

    def test_keywords_never_enable_raids_and_default_is_off(self):
        for raw, count in (
            ("", 0),
            ("all", 92),
            ("*", 92),
            ("safe", 80),
            ("standard", 80),
            ("normal", 60),
            ("heroic", 32),
            ("classic", 28),
            ("tbc", 32),
            ("wotlk", 32),
            ("molten_core_r", 0),
        ):
            with mock.patch.dict(os.environ, {"HEARTHCORE_COOP_DUNGEONS": raw}):
                self.assertEqual(len(enabled_dungeon_ids()), count, raw)

    def test_dungeon_by_map_excludes_raids_and_multi_wing_maps(self):
        self.assertNotIn(409, DUNGEON_BY_MAP)  # Molten Core raid excluded
        for multi_wing_map in (189, 349, 230, 429, 329):
            self.assertNotIn(multi_wing_map, DUNGEON_BY_MAP)
        self.assertEqual(DUNGEON_BY_MAP[34].dungeon_id, "stockade_n")
        self.assertEqual(DUNGEON_BY_MAP[574].dungeon_id, "utgarde_keep_n")
        for m in VEHICLE_OR_ESCORT_MAPS:
            for d in DUNGEON_CATALOG:
                if d.map_id == m:
                    self.assertEqual(d.bot_viability, "vehicle_or_escort")

    def test_unknown_entrance_is_never_treated_as_a_short_trip(self):
        spec = DUNGEON_BY_ID["wailing_caverns_n"]
        for cmap in (1, None):
            out = estimate_travel_and_prep_minutes(spec, current_map_id=cmap)
            self.assertIn("entrance_unknown", out["prep_needs"])
            self.assertNotIn("cross_continent_travel", out["prep_needs"])
            self.assertGreaterEqual(out["travel_minutes"], 25)
        inside = estimate_travel_and_prep_minutes(spec, current_map_id=spec.map_id)
        self.assertEqual(inside["travel_minutes"], 0)

    def test_faction_exclusivity_and_difficulty_specific_lockouts(self):
        rfc = DUNGEON_BY_ID["ragefire_chasm_n"]
        ok_ally, r_ally = check_character_eligibility(
            level=16, faction="alliance", viable_roles=["damage"], dungeon=rfc,
            available_minutes=120, locked_maps=set(), allow_pilot_shadow=True,
        )
        self.assertFalse(ok_ally)
        self.assertIn("faction_mismatch", r_ally)
        ok_horde, r_horde = check_character_eligibility(
            level=16, faction="horde", viable_roles=["damage"], dungeon=rfc,
            available_minutes=120, locked_maps=set(), allow_pilot_shadow=True,
        )
        self.assertTrue(ok_horde, r_horde)

        # Heroic lockout (574, 1) must NOT lock Normal (574, 0), and DOES lock Heroic (574, 1)
        uk_n = DUNGEON_BY_ID["utgarde_keep_n"]
        uk_h = DUNGEON_BY_ID["utgarde_keep_h"]
        ok_n, r_n = check_character_eligibility(
            level=80, faction="alliance", viable_roles=["damage"], dungeon=uk_n,
            available_minutes=120, locked_maps={(574, 1)}, raid_stage=2, allow_pilot_shadow=True,
        )
        self.assertTrue(ok_n, r_n)
        ok_h, r_h = check_character_eligibility(
            level=80, faction="alliance", viable_roles=["damage"], dungeon=uk_h,
            available_minutes=120, locked_maps={(574, 1)}, raid_stage=2, allow_pilot_shadow=True,
        )
        self.assertFalse(ok_h)
        self.assertIn("instance_locked", r_h)

    @unittest.skipUnless(shutil.which("g++"), "g++ not available")
    def test_native_cpp17_wing_resolution_admission_and_completion(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, exe = Path(tmp) / "t.cpp", Path(tmp) / "t"
            src.write_text(HARNESS)
            comp = subprocess.run(
                ["g++", "-std=c++17", "-DNDEBUG", "-Wall", "-Wextra", "-Werror", f"-I{BOT}", str(src), "-o", str(exe)],
                capture_output=True, text=True)
            self.assertEqual(comp.returncode, 0, comp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, run.stdout)


if __name__ == "__main__":
    unittest.main()
