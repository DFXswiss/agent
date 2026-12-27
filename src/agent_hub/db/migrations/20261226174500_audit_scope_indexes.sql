-- 20261226174500_audit_scope_indexes: A task's or session's audit rows counted and filtered from their index (ADR-1191)
-- transaction: none
-- requires: 20261226113000_audit_counts
--
-- `GET /v1/device/workgroups/{{wg}}/audit` with `task` or `session` counts the rows of that scope (`group_by=action`)
-- or lists those of an action (`agent_hub.audit.counts.scoped` and `page`, V54 of docs/platform/hub-call-inventory).
-- `audit_task` and `audit_session` gave the order only, so each row was read from the table to learn its action: 10,000
-- rows of a task among 500,000 lay on 10,000 table pages, which took 111 to 476 ms when they were not in memory. Both
-- indexes now carry the columns those reads need. They replace the indexes of the same name instead of standing beside
-- them, so the insert of an audit row writes as many index entries as before, and every read that named them stays.
--
-- The hub is stopped while it migrates (runbooks/platform-release.md steps 4 and 5), so no request reads the scope
-- between the drop of the old index and the end of the new one, and each index is built once under its own name.
-- `CREATE INDEX CONCURRENTLY` cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted run
-- leaves the version unrecorded; the next run drops what it left and builds again. An index holds no data of its own:
-- dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_task;
CREATE INDEX CONCURRENTLY audit_task ON hub.audit (task_id, seq DESC)
  INCLUDE (action, result, at, wg_id, org_id, session_id) WHERE task_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_session;
CREATE INDEX CONCURRENTLY audit_session ON hub.audit (session_id, seq DESC)
  INCLUDE (action, result, at, wg_id, org_id, task_id) WHERE session_id IS NOT NULL;
