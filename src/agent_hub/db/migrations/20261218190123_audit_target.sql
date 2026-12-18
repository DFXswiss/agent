-- 20261218190123_audit_target: the index of the audit rows of an organization by their target, for the target filter of the audit list
-- transaction: none
--
-- `GET /v1/orgs/{org}/audit` takes the filter `target` (ADR-1660 amendment of 2026-12-18): only the rows whose
-- `target_id` is the given one, newest first (`agent_hub.audit.query.list_audit`). Without an index the read walks the
-- organization's rows by `seq` (`audit_org`) until enough rows match, which on `hub.audit` (about 11.8 million rows,
-- ADR-1191) is no bound. `audit_org_target` holds the rows of an organization by target and `seq`, so the read takes the
-- target's own rows newest first and stops after the page.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target;
CREATE INDEX CONCURRENTLY audit_org_target ON hub.audit (org_id, target_id, seq DESC)
  WHERE org_id IS NOT NULL AND target_id IS NOT NULL;
