-- 20270101225714_audit_scope_ranges: One index of the audit per task and one per session instead of two each
-- transaction: none
-- requires: 20261226174500_audit_scope_indexes
-- requires: 20261228173254_audit_readable_ranges
--
-- Every audit row of a task wrote an entry into `audit_task` (`task_id`, `seq` DESC) and one into `audit_org_task`
-- (`org_id`, `task_id`, `wg_id`, `(- seq)`), every row of a session one into `audit_session` and one into
-- `audit_org_session`. The reads of the first of each pair name the organization and the workgroup as well
-- (`agent_hub.audit.counts.scoped` and `page`), so the second one serves them once it carries the columns they count.
--
-- - `audit_org_task_ranges` takes the place of `audit_org_task` and `audit_task`, with the result and the session
--   beside the columns of the first.
-- - `audit_org_session_ranges` takes the place of `audit_org_session` and `audit_session`, with the result and the
--   task.
-- - `audit_task_unplaced` keeps what both lack: the few rows that name a task and no organization, as the refused request
--   of a member that names nothing but the task. `agent_hub.redrepair.orders` asks for them by the task alone.
--
-- The first two have names of their own: a file outside a transaction renames no index, and each old one is dropped only after
-- the new one stands, so an interrupted build leaves every read its index.
--
-- `CREATE INDEX CONCURRENTLY` blocks no writer and cannot run in a transaction block: `agent-hub migrate` runs this
-- file after the transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`).
-- An interrupted run
-- leaves the version unrecorded; the next run drops what it left and builds again. An index holds no data of its own:
-- dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_task_ranges;
CREATE INDEX CONCURRENTLY audit_org_task_ranges ON hub.audit (org_id, task_id, wg_id, (- seq))
  INCLUDE (seq, action, at, result, session_id)
  WHERE org_id IS NOT NULL AND task_id IS NOT NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_task_unplaced;
CREATE INDEX CONCURRENTLY audit_task_unplaced ON hub.audit (task_id) WHERE org_id IS NULL AND task_id IS NOT NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_task;
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_task;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_session_ranges;
CREATE INDEX CONCURRENTLY audit_org_session_ranges ON hub.audit (org_id, session_id, wg_id, (- seq))
  INCLUDE (seq, action, at, result, task_id)
  WHERE org_id IS NOT NULL AND session_id IS NOT NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_session;
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_session;
