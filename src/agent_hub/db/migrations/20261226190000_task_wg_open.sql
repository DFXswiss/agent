-- 20261226190000_task_wg_open: the open tasks of a workgroup, newest activity first (ADR-1191, #2892)
-- transaction: none
--
-- The start tree of an organization (`agent_hub.sessions.starts`, the route `session-starts`) lists the open tasks
-- of the workgroups the caller reads by `last_activity_at DESC, id DESC`. No index holds the open tasks in that order:
-- `task_open_owner` names the owner before the time and `task_wg_status` the status, so the read examined every open
-- task and sorted them for a page of ten. This partial index holds the open tasks of each workgroup in the order of the
-- list, so a page and the counts, which end at a bound, read only as many as they need, and none of a workgroup the
-- caller does not read. Every write of `last_activity_at` of an open task writes the index, as it writes
-- `task_open_owner` today.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.task` and cannot run in a transaction block: see
-- `20261226121500_task_org_closed` for its two scans, its waits and a rerun after an interruption. The drop at the
-- start removes only an invalid or complete `task_wg_open`; an index holds no data of its own (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_wg_open;
CREATE INDEX CONCURRENTLY task_wg_open ON hub.task (wg_id, last_activity_at DESC, id DESC) WHERE state <> 'closed';
