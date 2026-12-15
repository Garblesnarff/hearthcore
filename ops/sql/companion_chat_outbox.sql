-- Decoupled outbox for opt-in, parent-auditable companion in-game messaging (Persona + Lantern).
-- Produced out-of-loop by hearthcore/chatter.py (gated on HEARTHCORE_CHAT_ENABLED=1 and Smart Budget Pacer surplus).
-- Consumed on the world thread by CompanionBrain::ProcessChatOutbox() (gated on AiPlayerbot.Companion.ChatOutbox.Enabled=1).
-- Rollback: DROP TABLE IF EXISTS `companion_chat_outbox`; (both producer and consumer fail closed when absent).
CREATE TABLE IF NOT EXISTS `companion_chat_outbox` (
  `id` BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  `sender_guid` INT UNSIGNED NOT NULL,
  `channel` ENUM('guild', 'whisper', 'mail') NOT NULL,
  `target_guid` INT UNSIGNED NOT NULL DEFAULT 0,
  `subject` VARCHAR(64) NOT NULL DEFAULT '',
  `body` VARCHAR(255) NOT NULL,
  `use_case` VARCHAR(32) NOT NULL DEFAULT '',
  `event_source_id` BIGINT UNSIGNED NOT NULL DEFAULT 0,
  `status` ENUM('queued', 'sent', 'skipped', 'expired', 'rejected') NOT NULL DEFAULT 'queued',
  `created_at` INT UNSIGNED NOT NULL,
  `expires_at` INT UNSIGNED NOT NULL,
  `sent_at` INT UNSIGNED NOT NULL DEFAULT 0,
  `fail_reason` VARCHAR(64) NOT NULL DEFAULT '',
  PRIMARY KEY (`id`),
  KEY `idx_chat_outbox_status_exp` (`status`, `expires_at`),
  KEY `idx_chat_outbox_sender` (`sender_guid`, `created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
