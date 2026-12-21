-- 20261221113000_audit_wait_head_read: the audit rows of the head read installation's route wait for their place in the audit chain like those of the overview's save
-- requires: 20261221090500_audit_wait_writes
-- requires: 20261221090532_github_app_head_read_installation
--
-- ADR-1778 section 9, ADR-1191: `PUT /v1/github-identities/{id}/head-read-installation` takes the route-specific way of
-- 20261221090500_audit_wait_writes (`agent_hub.audit.readwait`): while another transaction holds the global audit lock,
-- its own row `github.head_read_installation` (`readwait.record`, in the route's transaction with the change it
-- records) and the write log's first row of a key of it (`request.write` of an unchanged authorization,
-- `request.refused` of a refused one, `readwait.deferrable_write`, admitted only with exactly the method `PUT` and that
-- route template in its detail) are stored in `hub.audit_read_wait` instead of waiting for the lock, and a pass of the
-- read log's sweeper appends them later. Exactly these two routes take this way; no other route and no other row.
-- The write log clause is required to be TRUE (`IS TRUE`): a CHECK accepts UNKNOWN, so a write log row whose detail
-- lacks `method` or `route`, or names it as JSON null, would otherwise pass it; such a row is refused here.
-- Additive: the check of the action admits these rows beside those of 20261221090500_audit_wait_writes, added NOT VALID
-- like it (it only widens); a previous hub neither writes nor reads such a row, so after a rollback such a row waits for
-- a release that knows it.

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN ('audit.repeat', 'org.pull_overview', 'github.head_read_installation')
    OR (
      action IN ('request.write', 'request.refused')
      AND detail->>'method' = 'PUT'
      AND detail->>'route' IN ('/v1/orgs/{org}/pull-overview', '/v1/github-identities/{id}/head-read-installation')
    ) IS TRUE
  ) NOT VALID;
