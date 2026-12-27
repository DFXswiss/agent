-- 20261227150300_task_attention_org_reason: an organization's attention records by their reason (ADR-1191, #3288)
-- requires: 20261227014220_task_org_activity
-- transaction: none
--
-- The list of an organization's tasks (`agent_hub.tasks.read.list_org_tasks`) filters by the category and the reason of
-- the attention record. No index of an organization's records holds the reason, so such a list read the record of every
-- task of the category from the table: at 100,000 tasks 2,223 pages for `work_state=merge`, and its first call with
-- those pages on the disk took more than 100 ms. This index holds all those filters read, `wg_id` included, so the
-- records are read from it alone (176 pages). Every write that changes the category or the reason of a record writes
-- it; a write that changes neither does not.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.task_attention` and cannot run in a transaction block:
-- see `20261226121500_task_wg_closed` for its two scans, its waits and a rerun after an interruption. The drop at the
-- start removes only an invalid or complete `task_attention_org_reason`; an index holds no data of its own (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.task_attention_org_reason;
CREATE INDEX CONCURRENTLY task_attention_org_reason ON hub.task_attention (org_id, category, reason, task_id)
  INCLUDE (wg_id);
