-- 20261228173254_audit_readable_ranges: The audit list reads index ranges of the rows its reader may read, and no other (ADR-1191)
-- transaction: none
-- requires: 20261226113001_audit_wg_action
-- requires: 20261228123116_audit_org_reads
--
-- `GET /v1/orgs/{{org}}/audit` reads bounded steps of index ranges (`agent_hub.audit.walk`, V49.PR3723 of
-- docs/platform/hub-call-inventory). Where a range also held rows its reader may not read, where a page ended told that
-- they exist: rows of another organization that name the same workgroup, task, session, actor or person, and for a
-- member the rows of a task outside of the workgroups the member reads. Each range now holds rows of one organization,
-- and for a member of one workgroup or the member's own actions.
--
-- - `audit_wg`, `audit_wg_action`, `audit_actor` and `audit_on_behalf_of` begin with the organization and replace the
--   index of the same name, so the insert of an audit row writes no further entry for them. No read of the hub names a
--   workgroup, an actor or a person of the audit without the organization through them any more. `at` and `action` beside
--   the key filter an entry before its row is read from the table.
-- - `audit_org_task` and `audit_org_session`: the rows of a task or a session by workgroup. `audit_task` and
--   `audit_session` stay for the reads that name no organization or need every row of a task in one order.
-- - `audit_own_task` and `audit_own_session`: the rows of a task or a session by the person who acted, for a member's own
--   actions outside of the workgroups the member reads. The rows of main agents, subagents and devices, which are most of
--   the audit, are no person's and not in them.
-- - These four end in `(- seq)` instead of `seq DESC`: `audit_wg`, `audit_task` and `audit_session` yield the order by
--   `seq` as well, with the rows of everybody else to pass, and the first page of a task reads its rows between two
--   places by a bitmap scan, whose index no order decides.
--
-- The hub is stopped while it migrates (runbooks/platform-release.md steps 4 and 5), so no request reads between the
-- drop of an old index and the end of the new one. `CREATE INDEX CONCURRENTLY` cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted run leaves the version unrecorded; the next run drops what it left and builds
-- again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_wg;
CREATE INDEX CONCURRENTLY audit_wg ON hub.audit (org_id, wg_id, seq DESC) INCLUDE (at)
  WHERE org_id IS NOT NULL AND wg_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_wg_action;
CREATE INDEX CONCURRENTLY audit_wg_action ON hub.audit (org_id, wg_id, action, seq DESC) INCLUDE (at)
  WHERE org_id IS NOT NULL AND wg_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_actor;
CREATE INDEX CONCURRENTLY audit_actor ON hub.audit (org_id, actor_id, seq DESC) INCLUDE (action, at, wg_id)
  WHERE org_id IS NOT NULL AND actor_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_on_behalf_of;
CREATE INDEX CONCURRENTLY audit_on_behalf_of ON hub.audit (org_id, on_behalf_of, seq DESC) INCLUDE (action, at)
  WHERE org_id IS NOT NULL AND on_behalf_of IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_task;
CREATE INDEX CONCURRENTLY audit_org_task ON hub.audit (org_id, task_id, wg_id, (- seq)) INCLUDE (seq, action, at)
  WHERE org_id IS NOT NULL AND task_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_session;
CREATE INDEX CONCURRENTLY audit_org_session ON hub.audit (org_id, session_id, wg_id, (- seq)) INCLUDE (seq, action, at)
  WHERE org_id IS NOT NULL AND session_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_own_task;
CREATE INDEX CONCURRENTLY audit_own_task ON hub.audit (org_id, actor_id, task_id, (- seq))
  INCLUDE (seq, action, at, wg_id)
  WHERE org_id IS NOT NULL AND actor_id IS NOT NULL AND task_id IS NOT NULL
    AND actor_kind NOT IN ('device', 'main_agent', 'subagent');

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_own_session;
CREATE INDEX CONCURRENTLY audit_own_session ON hub.audit (org_id, actor_id, session_id, (- seq))
  INCLUDE (seq, action, at, wg_id)
  WHERE org_id IS NOT NULL AND actor_id IS NOT NULL AND session_id IS NOT NULL
    AND actor_kind NOT IN ('device', 'main_agent', 'subagent');
