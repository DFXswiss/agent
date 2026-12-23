-- 20261223001407_subscription_course_indexes: The indexes the job that prepares the course reads the samples along, built concurrently outside a transaction (ADR-1191 section 4)
-- requires: 20261222130258_subscription_course
-- transaction: none
--
-- The job `subscriptions.prepare_courses` (`agent_hub.subscriptions.prepared`) reads the samples stored since its last
-- pass page by page along `stored_at` and the primary key (`DIRTY_RECORDS`, `DIRTY_FILES`): the indexes of `stored_at`.
-- `20261222130258_subscription_course` adds the columns in its transaction (a constant default, no rewrite); an index
-- built there would hold the lock of its `ALTER TABLE` (ACCESS EXCLUSIVE) on `subscription_sample` and `operator_sample`
-- for the whole build - 4,504 ms at 2.88 million samples on one core -, and every writer of a sample would wait for it.
--
-- `subscription_sample_owner_bucket` (`credential_id`, `owner_id`, `bucket`): the newest sample of a record stored under
-- its owner before a piece of the job (`agent_hub.subscriptions.history.PIECE_BEFORE`) is one row of it, and so is its
-- newest sample of each step of a piece (`history.PIECE_SAMPLES`, one probe per step). Along the
-- primary key the read walked back past every sample a former owner stored (a record transferred by
-- `agent_hub.subscriptions.orgowned`, which moves the record, not its samples): 195.6 ms for 50 such records at 2.88
-- million samples with every page cached, 9.2 s without.
--
-- `operator_sample_read` (`label`, `device_id`, `bucket` of the samples a device read, `fetched_at` set): a token
-- file's newest read sample of a step is one row of it (`history.LABEL_SAMPLES`, one probe per step); without it the
-- read filtered on the entry of every sample of a piece, reading each from the table (94 to 184 ms cold on a table
-- stored in the order of time). Its order is not the primary key's (`device_id`, `label`, `bucket`), so only this index
-- answers the probe: in the primary key's order the planner took the primary key with a filter on the entry, which
-- walks back past every unread sample of the device.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`), as `20261217172331_quota_push_indexes`. A build that was interrupted
-- leaves an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds
-- no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.subscription_sample_stored;
CREATE INDEX CONCURRENTLY subscription_sample_stored ON hub.subscription_sample (stored_at, credential_id, bucket);
DROP INDEX CONCURRENTLY IF EXISTS hub.operator_sample_stored;
CREATE INDEX CONCURRENTLY operator_sample_stored ON hub.operator_sample (stored_at, device_id, label, bucket);
DROP INDEX CONCURRENTLY IF EXISTS hub.subscription_sample_owner_bucket;
CREATE INDEX CONCURRENTLY subscription_sample_owner_bucket ON hub.subscription_sample (credential_id, owner_id, bucket);
DROP INDEX CONCURRENTLY IF EXISTS hub.operator_sample_read;
CREATE INDEX CONCURRENTLY operator_sample_read ON hub.operator_sample (label, device_id, bucket)
  WHERE (entry->>'fetched_at') IS NOT NULL;
