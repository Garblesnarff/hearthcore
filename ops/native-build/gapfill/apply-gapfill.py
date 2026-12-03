#!/usr/bin/env python3
"""Apply the COMPILE-ONLY gap-fill to a module checkout (stdlib only).

WHY: the repository mirror (mod-playerbots-companions/) omits files that the mirrored code needs
(PlayerbotAIConfig.h companion members, three Companion*Strategy.h headers, PlayerbotHolder::LogoutCompanionBots).
They exist only on the Acer `companions` branch. This script adds RECONSTRUCTED declarations, derived from usage,
so the mirrored translation units can be compile-checked. Reconstructed members default to 0/false. A binary
built with the gap-fill is NOT the installed server and must not be used for gameplay or performance claims.
Idempotent. Everything added carries the marker HEARTHCORE-GAPFILL.
"""
from __future__ import annotations
import argparse, re, shutil, sys
from pathlib import Path

MARK = "HEARTHCORE-GAPFILL"
BOOL = re.compile(r"(Enabled|Emotes|Inventory|WorkOrders|Proposals|Aligned|Strict|Persistence|KillOrder|Policy|Diag|SpiritHealer|DutyAndCraft|FollowTank|Log\w*|AutoOrganize|Default)$")
FLOAT = re.compile(r"(Range|Yards|Pct)$")
STRING = {"companionOwner"}
FLOAT_NAMES_FORCE_UINT = {"companionChainMinHealerManaPct", "companionChainMinMemberHealthPct",
                          "companionLeadMinHealerManaPct", "companionLeadMinMemberHealthPct"}

# Names collected from `grep sPlayerbotAIConfig.companion*` over the mirrored sources (see REPRODUCE.md).
MEMBERS = """companionBankAutoOrganize companionBankMinBoeQuality companionBankStrictPolicy companionBots companionChainEnabled
companionChainMaxEngaged companionChainMinHealerManaPct companionChainMinMemberHealthPct companionCombatStuckEnabled
companionCombatStuckSeconds companionCraftGuideAligned companionDangerEscapeEnabled companionDangerLevelGap
companionDangerSpiritHealer companionGatherFarmBatchSize companionGatherFarmEnabled companionGuildLifeEmotes
companionGuildLifeEnabled companionGuildLifeProposals companionGuildLifeWorkOrders companionLeadDefault
companionLeadGroupRange companionLeadHealerTetherEnabled companionLeadHealerTetherRange
companionLeadHealerTetherWaitSeconds companionLeadKillOrder companionLeadLogTargetChanges
companionLeadMeleeFollowTank companionLeadMinHealerManaPct companionLeadMinMemberHealthPct
companionLeadOutOfReachSeconds companionLeadPauseSeconds companionLeadPullRange companionLeadSearchRange
companionLeadSkullRange companionLeadTankEngageSeconds companionLeadTargetPersistence companionLeaseCommitSeconds
companionLeaseCooldownMinutes companionLeaseEnabled companionLeaseMaxMinutes companionLeaseMaxPauseSeconds
companionLeaseNearYards companionLeasePauseDiag companionLeaseRetryBudget companionLeaseStallSeconds
companionLevelLead companionMilestoneSeconds companionOwner companionPartyChatSeconds companionScheduleEnabled
companionTripAvoidDutyAndCraft companionZoneAvoidEnabled
guildRosterProtectInventory""".split()


def member_decl(name: str) -> str:
    if name in STRING:
        return f"    std::string {name};"
    if name in FLOAT_NAMES_FORCE_UINT:
        return f"    uint32 {name} = 0;"
    if name in ("companionBots",):
        return f"    std::string {name};"
    if BOOL.search(name):
        return f"    bool {name} = false;"
    if FLOAT.search(name):
        return f"    float {name} = 0.0f;"
    return f"    uint32 {name} = 0;"


def patch_config_header(path: Path) -> bool:
    text = path.read_text()
    if MARK in text:
        return False
    block = ["    // --- " + MARK + ": reconstructed from usage; defaults 0/false; NOT the installed values ---"]
    block += [member_decl(m) for m in sorted(MEMBERS)]
    block.append("    // --- end " + MARK + " ---")
    anchor = "\nprivate:\n    PlayerbotAIConfig() = default;"
    if anchor not in text:
        raise SystemExit("ERROR: PlayerbotAIConfig.h anchor not found (upstream changed?)")
    path.write_text(text.replace(anchor, "\n" + "\n".join(block) + "\n" + anchor, 1))
    return True


def patch_holder(path: Path) -> bool:
    text = path.read_text()
    if MARK in text:
        return False
    anchor = "    void LogoutAllBots();"
    if anchor not in text:
        raise SystemExit("ERROR: PlayerbotMgr.h anchor not found (upstream changed?)")
    stub = (anchor + f"\n    // {MARK}: stub; the real implementation is on the Acer companions branch\n"
            "    uint32 LogoutCompanionBots(bool /*inInstance*/) { return 0; }")
    path.write_text(text.replace(anchor, stub, 1))
    return True


def patch_trainer(path: Path) -> bool:
    text = path.read_text()
    if MARK in text:
        return False
    anchor = "    void Learn(SpellInfo const* spellInfo, uint32 cost, std::ostringstream& out);"
    if anchor not in text:
        raise SystemExit("ERROR: TrainerAction.h anchor not found (upstream changed?)")
    stub = (anchor + f"\n    // {MARK}: stub; the real TrainerAction::LearnAt is on the Acer companions branch\n"
            "public:\n    void LearnAt(Creature* /*trainer*/) {}\nprivate:")
    path.write_text(text.replace(anchor, stub, 1))
    return True


def patch_release_spirit(path: Path) -> bool:
    """master (#202) mirrors fork-rewritten ReleaseSpiritAction.cpp but NOT its header: the .cpp defines
    AutoReleaseSpiritAction::HandleBattlefieldSpiritHealer(), which upstream's header never declares."""
    text = path.read_text()
    if MARK in text:
        return False
    anchor = "    bool HandleBattlegroundSpiritHealer();"
    if anchor not in text:
        raise SystemExit("ERROR: ReleaseSpiritAction.h anchor not found (upstream changed?)")
    stub = (anchor + f"\n    // {MARK}: declaration only; the fork's real header is not in the mirror\n"
            "    bool HandleBattlefieldSpiritHealer();")
    path.write_text(text.replace(anchor, stub, 1))
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--module", required=True, type=Path)
    args = ap.parse_args(argv)
    mod, here = args.module, Path(__file__).resolve().parent
    changed = []
    for src in sorted((here / "files").rglob("*")):
        if src.is_file():
            dst = mod / src.relative_to(here / "files")
            if not dst.exists() or dst.read_bytes() != src.read_bytes():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, dst)
                changed.append(str(dst.relative_to(mod)))
    if patch_config_header(mod / "src/PlayerbotAIConfig.h"):
        changed.append("src/PlayerbotAIConfig.h")
    if patch_holder(mod / "src/Bot/PlayerbotMgr.h"):
        changed.append("src/Bot/PlayerbotMgr.h")
    if patch_trainer(mod / "src/Ai/Base/Actions/TrainerAction.h"):
        changed.append("src/Ai/Base/Actions/TrainerAction.h")
    if patch_release_spirit(mod / "src/Ai/Base/Actions/ReleaseSpiritAction.h"):
        changed.append("src/Ai/Base/Actions/ReleaseSpiritAction.h")
    print(f"gap-fill: {len(changed)} files changed" if changed else "gap-fill: already applied")
    return 0


if __name__ == "__main__":
    sys.exit(main())
