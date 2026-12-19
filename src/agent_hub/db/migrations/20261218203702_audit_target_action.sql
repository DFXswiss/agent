-- 20261218203702_audit_target_action: the indexes of the audit rows of an organization by target (and action) newest first, the only ones that serve the order of the target window
-- requires: 20261218190123_audit_target
-- transaction: none
--
-- `GET /v1/orgs/{org}/audit` with `target` reads at most a window of the target's newest rows per request
-- (`agent_hub.audit.query.target_window_statement`, Review 2 of #1687). The window orders by `(- seq)`:
--
-- - `audit_org_target_newest` (`org_id`, `target_id`, `(- seq)`) serves it for every target;
-- - `audit_org_target_action_newest` (`org_id`, `target_id`, `action`, `(- seq)`) serves it when the filter names one
--   action without dotted children, so a target like an organization, whose reads alone write about a million rows at
--   production's volume, still fills a page of that action.
--
-- No other index of `hub.audit` returns rows in the order `(- seq)`, so no plan - custom or generic, whatever the
-- statistics - can read the window by walking `audit_pkey` backwards over other organizations' rows (Review 2 of #1709
-- measured 97 to 257 ms for that walk with the window ordered by `seq DESC` over `audit_org_target`). That index of
-- migration `20261218190123_audit_target` serves no read any more and is dropped, so the audit keeps no index it
-- writes for nothing.
--
-- Each index serves only its own window: `audit_org_target_newest` holds the rows `seq > 0` (every row), a predicate
-- only the window of a target alone states, and `audit_org_target_action_newest` the rows `action IS NOT NULL` (every
-- row), which only the window of one action proves (`action = $n`). So a generic plan never reads a dense target's
-- rows through the first index to find one rare action, nor every action of a target through the second (Review 2 of
-- #1709: a generic plan of the action's window took the first index at production's volume).
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target_newest;
CREATE INDEX CONCURRENTLY audit_org_target_newest ON hub.audit (org_id, target_id, (- seq))
  WHERE org_id IS NOT NULL AND target_id IS NOT NULL AND seq > 0;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target_action_newest;
CREATE INDEX CONCURRENTLY audit_org_target_action_newest ON hub.audit (org_id, target_id, action, (- seq))
  WHERE org_id IS NOT NULL AND target_id IS NOT NULL AND action IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target;
