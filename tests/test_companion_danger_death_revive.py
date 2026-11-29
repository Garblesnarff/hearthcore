"""Regression test for companion danger-death & death-count revive loop bug (Bramblepaw incident).

Root cause:
`RandomPlayerbotMgr::Revive(bot)` calls `RandomPlayerbotMgr::Refresh(bot)`, which immediately returns
early for companions / protected guild members (`IsProtectedGuildMember(bot) == true`) so random-bot
refresh never wipes their gear/bags/talents. Calling `sRandomPlayerbotMgr.Revive(bot)` on a companion
in `ReviveFromCorpseAction.cpp` therefore left the companion dead as a ghost (`hp = 0`) with its corpse
still in the danger zone, causing an infinite 1.5s teleport-to-homebind loop.
"""

from __future__ import annotations

from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
REVIVE_CPP = REPO_ROOT / "mod-playerbots-companions" / "src" / "Ai" / "Base" / "Actions" / "ReviveFromCorpseAction.cpp"


class TestCompanionDangerDeathRevive(unittest.TestCase):
    def test_protected_companions_resurrect_directly_without_random_bot_revive_noop(self) -> None:
        src = REVIVE_CPP.read_text(encoding="utf-8")

        # Shared helper resurrects via direct Player APIs (ResurrectPlayer + SpawnCorpseBones)
        self.assertIn("void ReviveProtectedBotCleanly(Player* bot, AiObjectContext* context)", src)
        helper_body = src.split("void ReviveProtectedBotCleanly(", 1)[1].split("\n    }\n", 1)[0]
        self.assertIn("!bot->IsInWorld() || bot->IsBeingTeleported()", helper_body)
        self.assertIn("bot->ResurrectPlayer(0.5f);", helper_body)
        self.assertIn("if (bot->FindMap() && bot->GetCorpse())", helper_body)
        self.assertIn("bot->SpawnCorpseBones();", helper_body)
        self.assertIn("bot->CombatStop(true);", helper_body)
        self.assertIn("bot->SetSelection(ObjectGuid::Empty);", helper_body)
        self.assertNotIn("bot->SetTarget(", helper_body)
        self.assertNotIn("sRandomPlayerbotMgr.Revive(", helper_body)

        # TryCompanionDangerDeathEscape must NOT call sRandomPlayerbotMgr.Revive(bot) or touch corpse after revive
        escape_body = src.split("bool TryCompanionDangerDeathEscape(", 1)[1].split("\n    }\n}\n", 1)[0]
        self.assertIn("ReviveProtectedBotCleanly(bot, context);", escape_body)
        self.assertIn("MapMgr::IsValidMapCoord(", escape_body)
        self.assertNotIn("sRandomPlayerbotMgr.Revive(", escape_body)
        post_revive_escape = escape_body.split("ReviveProtectedBotCleanly(bot, context);", 1)[1]
        self.assertIn("corpse = nullptr;", post_revive_escape)
        self.assertNotIn("corpse->", post_revive_escape)
        self.assertNotIn("return false;", post_revive_escape)

        # dCount >= 5 escape must branch on IsProtectedGuildMember(bot), never teleporting grouped/instanced bots home
        dcount_block = src.split("if (dCount >= 5)", 1)[1].split("WorldPosition botPos(bot);", 1)[0]
        self.assertIn("if (sCompanionBotMgr.IsProtectedGuildMember(bot))", dcount_block)
        self.assertIn("ReviveProtectedBotCleanly(bot, context);", dcount_block)
        self.assertIn("!bot->GetGroup() && !(botMap && botMap->Instanceable()) && validHomebind", dcount_block)
        post_revive_dcount = dcount_block.split("ReviveProtectedBotCleanly(bot, context);", 1)[1]
        self.assertIn("corpse = nullptr;", post_revive_dcount)
        self.assertNotIn("corpse->", post_revive_dcount)
        # Ordinary random bots still take the else branch
        self.assertIn("sRandomPlayerbotMgr.Revive(bot);", dcount_block)


if __name__ == "__main__":
    unittest.main()
