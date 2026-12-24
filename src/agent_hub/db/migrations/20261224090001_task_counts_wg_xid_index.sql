-- 20261224090001_task_counts_wg_xid_index: the marks of the kept task counts per workgroup, built concurrently
-- requires: 20261223094946_task_counts_kept_index
-- transaction: none
--
-- A counter request corrects the kept counts by the tasks marked since the watermark (`agent_hub.tasks.kept`,
-- ADR-108 section 1b). It read them from `task_count_xid` and `task_attention_count_xid`: every mark of the database,
-- de-duplicated, and only then kept the requested workgroups and applied its bound - a backlog of another tenant's
-- writes was read by every request (Review 2 of #2239 at 3168418, finding 1). These indexes serve the marks of the
-- requested workgroups alone, each table's read bounded by `READ_PENDING_MAX + 1` before the two are de-duplicated; the
-- job's fold keeps reading every mark by the indexes of `20261223094946_task_counts_kept_index`, and its catch-up of
-- one workgroup reads these.
--
-- As in `20261223094946_task_counts_kept_index`: `CREATE INDEX CONCURRENTLY` does not block the writers of a table,
-- runs outside a transaction block (`agent_hub.db.migrate`), and an interrupted build is dropped and built again by the
-- next run. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_count_wg_xid;
CREATE INDEX CONCURRENTLY task_count_wg_xid ON hub.task (wg_id, count_xid) WHERE count_xid IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.task_attention_count_wg_xid;
CREATE INDEX CONCURRENTLY task_attention_count_wg_xid ON hub.task_attention (wg_id, count_xid) WHERE count_xid IS NOT NULL;
