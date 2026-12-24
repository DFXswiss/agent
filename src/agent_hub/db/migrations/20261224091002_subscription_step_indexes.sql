-- 20261224091002_subscription_step_indexes: the indexes the step writes probe the samples along, so each lookup reads at most two rows, built concurrently outside a transaction (ADR-1191)
-- transaction: none
--
-- Every kept sample writes its steps (`agent_hub.subscriptions.steps`, migration 20261224091001_subscription_step) and
-- first looks up the samples around it. Two of those lookups filter on what the primary key does not lead with, so
-- along it they walked back past every sample that does not match when none does (Review 2 of #2448):
--
-- - `subscription_sample_owner_bucket` (`credential_id`, `owner_id`, `bucket`): a record's newest and next sample of
--   one owner (`steps.RECORD_BEFORE`, `steps.RECORD_AFTER`) are one probe of it. Along the primary key
--   (`credential_id`, `bucket`) the first sample of a record's new owner read every sample of the former owner: 24.6 ms
--   cold over 8,640 samples.
-- - `operator_sample_read` (`label`, `device_id`, `bucket` of the samples a device read, `fetched_at` set): a token
--   file's newest and next read sample (`steps.FILE_BEFORE_READ`, `steps.FILE_AFTER_READ`) are one probe of it. Along
--   the primary key with a filter on the entry, every sample of a file a device never reads was read from the table:
--   545.4 ms cold at 25,920 samples of the file when the device's rows lay between two other devices'.
--
-- The same two indexes as `20261223001407_subscription_course_indexes` of #2028, which is held: the same names and
-- definitions, each dropped first, so whichever of the two migrations runs later builds the same index again.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`), as `20261217172331_quota_push_indexes`. A build that was interrupted
-- leaves an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds
-- no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.subscription_sample_owner_bucket;
CREATE INDEX CONCURRENTLY subscription_sample_owner_bucket ON hub.subscription_sample (credential_id, owner_id, bucket);
DROP INDEX CONCURRENTLY IF EXISTS hub.operator_sample_read;
CREATE INDEX CONCURRENTLY operator_sample_read ON hub.operator_sample (label, device_id, bucket)
  WHERE (entry->>'fetched_at') IS NOT NULL;
