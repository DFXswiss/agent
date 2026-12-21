-- 20261221090500_audit_wait_writes: The audit rows of a save of the pull overview wait for their place in the audit chain like the read log's rows (ADR-1516 section 1, ADR-1191 V51)
-- requires: 20261219160000_audit_read_wait_repeat
--
-- While another transaction holds the global audit lock, the audit rows of `PUT /v1/orgs/{org}/pull-overview` are
-- stored in `hub.audit_read_wait` instead of waiting for the lock, committed before the answer leaves, and a pass of
-- the read log's sweeper appends them later like the read log's rows (`agent_hub.audit.readwait`):
-- - the route's own row `org.pull_overview`, in the save's transaction with the change it records (`readwait.record`);
-- - the write log's first row of a key of that route (`request.write` of an unchanged save, `request.refused` of a
--   refused one, `readwait.deferrable_write`), admitted only with exactly the method `PUT` and the route template
--   `/v1/orgs/{org}/pull-overview` in its detail, as the request pipeline writes them.
-- No other route and no other write log row takes this way.
-- Additive: the check of the action admits these rows beside `read.*` and `audit.repeat`; the previous hub code
-- neither writes nor reads such a row (its passes read only the actions it knows), so after a rollback such a row waits
-- for a release that knows it.
-- The new check is added NOT VALID, the convention of a check that only widens (20261219160000_audit_read_wait_repeat):
-- every existing row passed the narrower check and new rows are checked at once, so no scan of the table holds its lock.
--
-- `audit_read_wait_open_action` holds the waiting rows only, by action and organization: a save asks whether an
-- earlier row of its organization still waits (`readwait._EARLIER`), so that the rows of one organization reach the
-- chain in the order of their saves, and reads no other waiting row however many wait.

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (
    action LIKE 'read.%'
    OR action IN ('audit.repeat', 'org.pull_overview')
    OR (
      action IN ('request.write', 'request.refused')
      AND detail->>'method' = 'PUT'
      AND detail->>'route' = '/v1/orgs/{org}/pull-overview'
    )
  ) NOT VALID;

CREATE INDEX audit_read_wait_open_action ON hub.audit_read_wait (action, org_id) WHERE chained_seq IS NULL;
