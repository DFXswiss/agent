-- 20261229013000_task_list_orders: a workgroup's tasks by activity and by urgency (ADR-1191, #4177)
-- transaction: none
--
-- The list of a workgroup's tasks (`agent_hub.tasks.read.list_tasks`) by the latest activity, by urgency and by the
-- hub fields of a query read and sorted every task of the workgroup for one page: up to 195 ms at 100,000 tasks.
-- `task_wg_activity` holds them in the order of `order=activity`, and with the columns kept beside it every field an
-- order of a query names (`agent_hub.tasks.query_fields`), so such an order finds its page without the table.
-- `task_wg_urgency` holds them in the order of `order=urgency`, with the expression of `read.RANK_SQL`. Every write of
-- `last_activity_at` writes both, as it writes `task_wg_status` and `task_org_activity` today: 5,000 of them took the
-- same time with and without these two.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.task` and cannot run in a transaction block: see
-- `20261226121500_task_wg_closed` for its two scans, its waits and a rerun after an interruption. The drops remove
-- only an invalid or complete index of these names; an index holds no data of its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_wg_activity;
CREATE INDEX CONCURRENTLY task_wg_activity ON hub.task (wg_id, last_activity_at DESC, id DESC)
  INCLUDE (number, urgency, created_at, closed_at);
DROP INDEX CONCURRENTLY IF EXISTS hub.task_wg_urgency;
CREATE INDEX CONCURRENTLY task_wg_urgency ON hub.task (
  wg_id,
  (CASE urgency WHEN 'urgent' THEN 3 WHEN 'high' THEN 2 WHEN 'normal' THEN 1 ELSE 0 END) DESC,
  last_activity_at DESC,
  id DESC
);
