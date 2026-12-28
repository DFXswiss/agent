-- 20261228123116_audit_org_reads: The rows of an organization by action and by day for its bounded audit list (ADR-1191)
-- transaction: none
--
-- `GET /v1/orgs/{{org}}/audit` reads bounded steps of the index that gets furthest (`agent_hub.audit.walk`, V49.PR3723 of
-- docs/platform/hub-call-inventory). No index held the rows of an organization by action or by time in the order of the
-- list, so a rare action or a time far back read every newer row of the audit.
--
-- - `audit_org_action`: the rows of an organization by action, newest first, and which actions it has rows of. It
--   carries `at`, so a time window is applied before a row is read from the table.
-- - `audit_org_day`: the rows of an organization by the UTC day of their `at`, within it by `(- seq)`, the newest first.
--   A row that waited for its place (`agent_hub.audit.readwait`) keeps its old `at` and gets a newer `seq`, so a time
--   window is no range of `seq`: its newest row is found with one probe per day. Only this index yields that order. It
--   carries `at` and `seq`, so the probes read no row of the table.
-- - `audit_actor`: carries the organization, the action, `at` and the workgroup as well, so a member's own actions are
--   filtered before a row is read from the table. It replaces the index of the same name instead of standing beside it,
--   so the insert of an audit row writes no further entry for it, and every read that named it stays.
--
-- The hub is stopped while it migrates (runbooks/platform-release.md steps 4 and 5), so no request reads by the actor
-- between the drop of the old index and the end of the new one. `CREATE INDEX CONCURRENTLY` cannot run in a transaction
-- block: `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted run leaves the version unrecorded; the next run drops what it left and builds
-- again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_action;
CREATE INDEX CONCURRENTLY audit_org_action ON hub.audit (org_id, action, seq DESC) INCLUDE (at)
  WHERE org_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_day;
CREATE INDEX CONCURRENTLY audit_org_day ON hub.audit (org_id, ((at AT TIME ZONE 'UTC')::date), (- seq))
  INCLUDE (at, seq) WHERE org_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_actor;
CREATE INDEX CONCURRENTLY audit_actor ON hub.audit (actor_id, seq DESC) INCLUDE (action, at, org_id, wg_id)
  WHERE actor_id IS NOT NULL;
