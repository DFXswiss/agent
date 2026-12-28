-- 20261227014220_task_org_activity: an organization's tasks by the latest activity (ADR-1191, #2831)
-- transaction: none
--
-- The list of an organization's tasks (`agent_hub.tasks.read.list_org_tasks`, the route `orgs-tasks`) reads the
-- tasks of every workgroup the caller reads by `last_activity_at DESC, id DESC`, and counts them up to a bound. No
-- index holds the tasks of an organization in that order: `task_wg_open` and `task_wg_status` name the workgroup
-- before the time, so the read examined every task of the organization and sorted them for a page of ten. This index
-- holds them in the order of the list, so the page and the count end at their bounds; `wg_id`, which the read
-- filters on, is kept in the index. Every write of `last_activity_at` writes the index, as it writes
-- `task_wg_status` today.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.task` and cannot run in a transaction block: see
-- `20261226121500_task_wg_closed` for its two scans, its waits and a rerun after an interruption. The drop at the
-- start removes only an invalid or complete `task_org_activity`; an index holds no data of its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_org_activity;
CREATE INDEX CONCURRENTLY task_org_activity ON hub.task (org_id, last_activity_at DESC, id DESC) INCLUDE (wg_id);
