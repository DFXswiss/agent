-- 20261227150400_task_list_statistics: what depends on what in the list of an organization's tasks (ADR-1191, #3288)
--
-- A reason belongs to its category, and a workgroup to its organization. The planner takes them as independent: for
-- `work_state=merge` at 100,000 tasks (`agent_hub.tasks.read.list_org_tasks`) it expected 1,059 instead of 14,272 tasks
-- and read every task of the organization, instead of ending the walk at the bound of the total. Extended statistics
-- name both dependencies. They cost no write; the next `ANALYZE` of each table, which autovacuum runs, fills them, and
-- until then the planner estimates as before.
--
-- `CREATE STATISTICS` reads no row and blocks no reader and no writer of its table. Statistics hold no data of their own
-- (KONZEPT E-66). Additive: the previous hub code runs on this schema.

CREATE STATISTICS hub.task_attention_category_reason (mcv, dependencies) ON category, reason FROM hub.task_attention;
CREATE STATISTICS hub.task_org_wg (mcv, dependencies) ON org_id, wg_id FROM hub.task;
