-- Migration 004: Project Crucible native gameplay telemetry (bounded, default OFF in the worldserver).
-- Idempotent: CREATE TABLE IF NOT EXISTS, then guarded ADD COLUMN for x, y, z (information_schema + PREPARE), so a
-- table created by an earlier version of this migration (without x, y, z) is upgraded. Safe to run again. Rows exist only while a GM starts a scenario attempt with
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

-- Upgrade path for a table created before x, y, z existed (the native INSERT names all three columns).
SET @hc_db := DATABASE();

SET @hc_sql := (
  SELECT IF(
    EXISTS(
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = @hc_db AND table_name = 'companion_telemetry_events' AND column_name = 'x'
    ),
    'SELECT 1',
    'ALTER TABLE `companion_telemetry_events` ADD COLUMN `x` float DEFAULT NULL'
  )
);
PREPARE hc_stmt FROM @hc_sql;
EXECUTE hc_stmt;
DEALLOCATE PREPARE hc_stmt;

SET @hc_sql := (
  SELECT IF(
    EXISTS(
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = @hc_db AND table_name = 'companion_telemetry_events' AND column_name = 'y'
    ),
    'SELECT 1',
    'ALTER TABLE `companion_telemetry_events` ADD COLUMN `y` float DEFAULT NULL'
  )
);
PREPARE hc_stmt FROM @hc_sql;
EXECUTE hc_stmt;
DEALLOCATE PREPARE hc_stmt;

SET @hc_sql := (
  SELECT IF(
    EXISTS(
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = @hc_db AND table_name = 'companion_telemetry_events' AND column_name = 'z'
    ),
    'SELECT 1',
    'ALTER TABLE `companion_telemetry_events` ADD COLUMN `z` float DEFAULT NULL'
  )
);
PREPARE hc_stmt FROM @hc_sql;
EXECUTE hc_stmt;
DEALLOCATE PREPARE hc_stmt;

CREATE TABLE IF NOT EXISTS `companion_telemetry_counters` (
  `scenario_id` varchar(64) NOT NULL,
  `attempt_id` int unsigned NOT NULL DEFAULT '0',
  `guid` int unsigned NOT NULL DEFAULT '0',
  `counter_key` varchar(48) NOT NULL,
  `value` bigint NOT NULL DEFAULT '0',
  PRIMARY KEY (`scenario_id`,`attempt_id`,`guid`,`counter_key`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
