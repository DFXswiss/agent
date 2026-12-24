-- 20261223094946_task_counts_kept_index: the indexes of the marks of the kept task counts, built concurrently
-- requires: 20261223094944_task_counts_kept
-- transaction: none
--
-- The marks of `20261223094944_task_counts_kept` (`count_xid` of `hub.task` and `hub.task_attention`, ADR-108 section
-- 1b): the job `tasks.counts` and every counter request read the tasks marked at or above the watermark
-- (`agent_hub.tasks.kept`), a range of these indexes - a few rows within a second of their writes. Both start empty
-- (every row is unmarked until its next counted change) and hold one entry per task changed since.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of a table while it reads it, and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version unrecorded; the next
-- run drops each index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_count_xid;
CREATE INDEX CONCURRENTLY task_count_xid ON hub.task (count_xid) WHERE count_xid IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.task_attention_count_xid;
CREATE INDEX CONCURRENTLY task_attention_count_xid ON hub.task_attention (count_xid) WHERE count_xid IS NOT NULL;
