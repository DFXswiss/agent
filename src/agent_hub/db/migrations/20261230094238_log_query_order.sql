-- 20261230094238_log_query_order: the index of the log queries holds the whole order of their list
-- requires: 0106_production_logs
-- transaction: none
--
-- `GET /v1/workgroups/{wg}/logs` and its search order the log queries of a workgroup by `started_at`, `operation_id`
-- and `attempt`, and a search reads at most 250 of them for a page (`agent_hub.events.views.SCAN`,
-- `agent_hub.loki.release`). `log_query_wg` lacks the attempt, so PostgreSQL read on and sorted every query whose first
-- keys tie with the last one of the window, up to 499 rows in a test. This one holds the attempt as well: a page is one
-- range of it, forwards or backwards, and reads its rows and no other.
--
-- `log_query_wg` stays: the previous hub code reads the list from it. A later migration drops it, once no hub in use
-- does.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.log_query_order;
CREATE INDEX CONCURRENTLY log_query_order ON hub.log_query (wg_id, started_at DESC, operation_id DESC, attempt DESC);
