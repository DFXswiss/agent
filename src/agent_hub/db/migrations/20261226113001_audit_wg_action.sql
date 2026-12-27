-- 20261226113001_audit_wg_action: The audit rows of a workgroup by action, newest first, by one index (ADR-1191)
-- transaction: none
--
-- `GET /v1/device/workgroups/{{wg}}/audit` with `action` lists the rows of an action or of its dotted group newest
-- first (`agent_hub.audit.counts.page`, V54 of docs/platform/hub-call-inventory). The index `audit_wg` gives the
-- order but not the filter, so a rare action read every row of the workgroup in the period. `audit_wg_action` serves
-- each action that occurs in the period by itself. It carries `at` and `org_id`, so the newest rows of a group of many
-- actions are chosen from it alone and only the rows of the page are read from the table.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.audit while it reads it and cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_wg_action;
CREATE INDEX CONCURRENTLY audit_wg_action ON hub.audit (wg_id, action, seq DESC) INCLUDE (at, org_id)
  WHERE wg_id IS NOT NULL;
