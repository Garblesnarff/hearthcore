"""Unit tests for opt-in companion_chat_outbox producer, scrubber, cooldowns, and C++ consumer."""
from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hearthcore.budget import BudgetLedger
from hearthcore.chatter import (
    build_outbox_insert_sql,
    check_cooldowns,
    maybe_enqueue_companion_chat,
    record_chat_audit,
    sanitize_chat_body,
    select_chat_model,
)

ROOT = Path(__file__).resolve().parent.parent
MIRROR = ROOT / "mod-playerbots-companions"


class TestCompanionChatOutbox(unittest.TestCase):
    def test_sanitize_chat_body_scrubs_and_blocks_unsafe(self) -> None:
        clean, rej = sanitize_chat_body('  "Just hit 150 Leatherworking! Ready to craft bags."  ', "guild")
        self.assertEqual(rej, "")
        self.assertEqual(clean, "Just hit 150 Leatherworking! Ready to craft bags.")

        # Blocks OOC/AI leaks and profanity
        bad, rej2 = sanitize_chat_body("As an AI language model, I just leveled up!", "guild")
        self.assertIsNone(bad)
        self.assertEqual(rej2, "blocked_content")

        # Enforces length cap cleanly
        long_txt = " ".join(["adventure"] * 30)
        trimmed, rej3 = sanitize_chat_body(long_txt, "guild")
        self.assertEqual(rej3, "")
        self.assertIsNotNone(trimmed)
        self.assertLessEqual(len(trimmed), 160)

    def test_select_chat_model_gates_on_surplus(self) -> None:
        self.assertIsNone(select_chat_model({"enabled": False, "tier": "max_quality"}))
        self.assertIsNone(select_chat_model({"enabled": True, "tier": "conserve"}))
        self.assertIsNone(select_chat_model({"enabled": True, "tier": "economy"}))
        self.assertEqual(select_chat_model({"enabled": True, "tier": "boost_qm"}), ("claude-haiku-5-5", "low"))
        self.assertEqual(select_chat_model({"enabled": True, "tier": "full_sonnet"}), ("claude-sonnet-5-5", "low"))
        self.assertEqual(select_chat_model({"enabled": True, "tier": "max_quality"}), ("claude-sonnet-5-5", "low"))

    def test_cooldowns_and_dedup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "brain.db"
            now = 1_800_000_000
            self.assertIsNone(check_cooldowns(db, sender_guid=1558, channel="guild", target_guid=0, event_source_id=42, now_ts=now))
            record_chat_audit(
                db, now_ts=now, sender_guid=1558, sender_name="Kelda", channel="guild",
                target_guid=0, target_name="", use_case="guild_milestone", event_source_id=42,
                model="claude-haiku-5-5", status="queued", body="Reached 150 Skinning!",
            )
            self.assertEqual(
                check_cooldowns(db, sender_guid=1558, channel="guild", target_guid=0, event_source_id=42, now_ts=now + 60),
                "duplicate_event",
            )
            self.assertEqual(
                check_cooldowns(db, sender_guid=1558, channel="guild", target_guid=0, event_source_id=43, now_ts=now + 60),
                "bot_cooldown",
            )
            self.assertEqual(
                check_cooldowns(db, sender_guid=1640, channel="guild", target_guid=0, event_source_id=43, now_ts=now + 60),
                "guild_global_cooldown",
            )

    def test_end_to_end_enqueue_with_mocked_claude(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db = Path(tmp) / "brain.db"
            ledger = BudgetLedger(db)
            now = 1_800_000_000
            conn = sqlite3.connect(db)
            conn.execute(
                "CREATE TABLE event_journal (id INTEGER PRIMARY KEY, character_id TEXT, event_type TEXT, summary TEXT, is_milestone INTEGER, created_at INTEGER)"
            )
            conn.execute(
                "INSERT INTO event_journal (id, character_id, event_type, summary, is_milestone, created_at) VALUES (99, 'ashwick', 'skill_milestone', 'Enchanting reached 75', 1, ?)",
                (now - 120,),
            )
            conn.commit()
            conn.close()

            sql_captured: list[str] = []

            def fake_post(_payload):
                return {
                    "model": "claude-haiku-5-5",
                    "content": [{"type": "text", "text": "Enchanting hit 75! Happy to enchant gear for the guild."}],
                    "usage": {"input_tokens": 300, "output_tokens": 18},
                }

            env = {
                "HEARTHCORE_CHAT_ENABLED": "1",
                "HEARTHCORE_SMART_PACING": "1",
                "HEARTHCORE_MONTHLY_BUDGET_USD": "25.00",
                "HEARTHCORE_CREDIT_RESET": "2026-12-30",
            }
            with patch.dict(os.environ, env, clear=False):
                res = maybe_enqueue_companion_chat(
                    db_path=db,
                    budget=ledger,
                    world_ctx={
                        "humans_online": [{"name": "Wonky", "guid": 1}],
                        "companions": {"ashwick": {"guid": 1640, "name": "Ashwick", "online": True}},
                    },
                    profiles_by_slug={"ashwick": {"id": "ashwick", "name": "Ashwick", "archetype": "Enchanter"}},
                    now_ts=now,
                    sql_exec=sql_captured.append,
                    http_post_fn=fake_post,
                )
            self.assertEqual(res["queued"], 1)
            self.assertEqual(len(sql_captured), 1)
            self.assertIn("INSERT INTO companion_chat_outbox", sql_captured[0])
            self.assertIn("Enchanting hit 75!", sql_captured[0])

    def test_cpp_consumer_and_sql_schema_present(self) -> None:
        sql = (ROOT / "ops/sql/companion_chat_outbox.sql").read_text(encoding="utf-8")
        self.assertIn("CREATE TABLE IF NOT EXISTS `companion_chat_outbox`", sql)
        cpp = (MIRROR / "src/Bot/CompanionBrain.cpp").read_text(encoding="utf-8")
        self.assertIn("void CompanionBrain::ProcessChatOutbox()", cpp)
        self.assertIn("AiPlayerbot.Companion.ChatOutbox.Enabled", cpp)
        self.assertIn("botAI->SayToGuild(body)", cpp)
        self.assertIn("botAI->Whisper(body, target->GetName())", cpp)
        self.assertIn("draft.SendMailTo(", cpp)


if __name__ == "__main__":
    unittest.main()
