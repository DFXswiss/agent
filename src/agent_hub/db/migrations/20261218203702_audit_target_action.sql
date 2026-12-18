-- 20261218203702_audit_target_action: the index of the audit rows of an organization by target and action, for the target filter combined with an action
-- transaction: none
--
-- `GET /v1/orgs/{org}/audit` with `target` reads at most a window of the target's newest rows per request
-- (`agent_hub.audit.query._target_window`, Review 2 of #1687). Combined with an `action` that names one action without
-- dotted children, the window takes only that action's rows of the target, newest first, through
-- `audit_org_target_action`: a target like an organization, whose reads alone write a row each (about a million at
-- production's volume), would otherwise leave such a page empty for many windows in a row.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target_action;
CREATE INDEX CONCURRENTLY audit_org_target_action ON hub.audit (org_id, target_id, action, seq DESC)
  WHERE org_id IS NOT NULL AND target_id IS NOT NULL;
