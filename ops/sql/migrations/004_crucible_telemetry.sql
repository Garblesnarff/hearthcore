-- Migration 004: Project Crucible native gameplay telemetry (bounded, default OFF in the worldserver).
-- Idempotent: CREATE TABLE IF NOT EXISTS only. Rows exist only while a GM starts a scenario attempt with
-- `.companion telemetry begin <scenario_id> <attempt>` and AiPlayerbot.Companion.Telemetry.Enable = 1.
-- Purge a finished attempt with:
--   DELETE FROM companion_telemetry_events   WHERE scenario_id = '<id>' AND attempt_id = <n>;
--   DELETE FROM companion_telemetry_counters WHERE scenario_id = '<id>' AND attempt_id = <n>;
-- x, y, z: optional world position of the event (NULL when not recorded), e.g. for boss_killed (RESEARCH_PLAN.md section 6 item 1).

CREATE TABLE IF NOT EXISTS `companion_telemetry_events` (
  `id` bigint unsigned NOT NULL AUTO_INCREMENT,
  `scenario_id` varchar(64) NOT NULL,
  `attempt_id` int unsigned NOT NULL DEFAULT '0',
  `seq` bigint unsigned NOT NULL,
  `ts_ms` bigint unsigned NOT NULL,
  `event_type` varchar(32) NOT NULL,
  `guid` int unsigned NOT NULL DEFAULT '0',
  `group_id` int unsigned NOT NULL DEFAULT '0',
  `instance_id` int unsigned NOT NULL DEFAULT '0',
  `map_id` int unsigned NOT NULL DEFAULT '0',
  `val_a` bigint NOT NULL DEFAULT '0',
  `val_b` bigint NOT NULL DEFAULT '0',
  `detail` varchar(96) NOT NULL DEFAULT '',
  `x` float DEFAULT NULL,
  `y` float DEFAULT NULL,
  `z` float DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `idx_telemetry_run` (`scenario_id`,`attempt_id`,`seq`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS `companion_telemetry_counters` (
  `scenario_id` varchar(64) NOT NULL,
  `attempt_id` int unsigned NOT NULL DEFAULT '0',
  `guid` int unsigned NOT NULL DEFAULT '0',
  `counter_key` varchar(48) NOT NULL,
  `value` bigint NOT NULL DEFAULT '0',
  PRIMARY KEY (`scenario_id`,`attempt_id`,`guid`,`counter_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
