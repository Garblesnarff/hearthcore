"""#360 Phase 2a: cast-start log for the bot-only coop healer (logging only), wiring checks (revised on review of #363).

The log runs from the core spell-cast hook (PlayerScript::OnPlayerSpellCast -> CompanionClass::OnCoopHealerCastStart),
which the core calls in Spell::cast() before TakePower(), so manaAtStart is the mana before the cost, and every cast is
seen (instant casts too). These checks pin the hook wiring, the gate, the approved and review fields, and the absence of
the old polling path. No behaviour is tested here: this is logging only.
"""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "mod-playerbots-companions" / "src"
CLASS_CPP = SRC / "Ai" / "Base" / "Strategy" / "CompanionClassStrategy.cpp"
CLASS_H = SRC / "Ai" / "Base" / "Strategy" / "CompanionClassStrategy.h"
PLAYERBOTS_CPP = SRC / "Script" / "Playerbots.cpp"


def _function_body(src: str, signature: str) -> str:
    start = src.index(signature)
    return src[start:src.index("\n}\n", start)]


class TestCoopHealerCastLog360(unittest.TestCase):
    def test_hook_calls_the_log_after_telemetry(self) -> None:
        src = PLAYERBOTS_CPP.read_text(encoding="utf-8")
        hook = _function_body(src, "void OnPlayerSpellCast(Player* player, Spell* spell, bool /*skipCheck*/) override")
        self.assertIn("CompanionClass::OnCoopHealerCastStart(player, spell);", hook)

    def test_log_is_gated_to_bot_only_coop_healers(self) -> None:
        body = _function_body(CLASS_CPP.read_text(encoding="utf-8"), "void OnCoopHealerCastStart(Player* healer, Spell* spell)")
        self.assertIn("PlayerbotAI::IsHeal(healer)", body)
        self.assertIn("sCompanionBotMgr.IsCompanion(healer)", body)
        self.assertIn("IsGroupedWithOwner(healer) || !sCompanionBotMgr.IsInAuthorizedCoopGroup(healer)", body)

    def test_log_line_has_approved_and_review_fields(self) -> None:
        body = _function_body(CLASS_CPP.read_text(encoding="utf-8"), "void OnCoopHealerCastStart(Player* healer, Spell* spell)")
        for field in ("coop_cast spell=", " id=", "manaAtStart=", "cost=", "target=", "targetHp=", "inCombat="):
            self.assertIn(field, body)
        self.assertIn("healer->GetPower(POWER_MANA)", body)
        self.assertIn("spell->m_targets.GetUnitTarget()", body)

    def test_polling_path_and_pure_header_are_gone(self) -> None:
        src = CLASS_CPP.read_text(encoding="utf-8")
        self.assertNotIn("LogCoopHealerCastStart", src)
        self.assertNotIn("CompanionCoopCastLogic", src)
        self.assertFalse((SRC / "Bot" / "CompanionCoopCastLogic.h").exists())

    def test_declared_in_the_class_header(self) -> None:
        h = CLASS_H.read_text(encoding="utf-8")
        self.assertIn("void OnCoopHealerCastStart(Player* healer, Spell* spell);", h)
        self.assertIn("class Spell;", h)


if __name__ == "__main__":
    unittest.main()
