-- 20261221090500_audit_wait_writes: The write log's first rows and the audit rows of a save of the pull overview wait for their place in the audit chain like the read log's rows (ADR-063 section 3 amendment of 2026-12-21, ADR-1191 V51)
-- requires: 20261219160000_audit_read_wait_repeat
--
-- While another transaction holds the global audit lock, the first row of a write-log key (`request.write`,
-- `request.refused`, `agent_hub.http.writelog`) and the audit row of `PUT /v1/orgs/{org}/pull-overview`
-- (`org.pull_overview`, `agent_hub.audit.readwait.record`) are stored in `hub.audit_read_wait` in the request's own
-- transaction instead of waiting for the lock; a pass of the read log's sweeper appends them later like the read log's
-- rows. Additive: the check of the action admits these three actions beside `read.*` and `audit.repeat`; the previous
-- hub code neither writes nor reads such a row (its passes read only the actions it knows), so after a rollback such a
-- row waits for a release that knows it.
-- The new check is added NOT VALID, the convention of a check that only widens (20261219160000_audit_read_wait_repeat):
-- every existing row passed the narrower check and new rows are checked at once, so no scan of the table holds its lock.
--
-- `audit_read_wait_open_action` holds the waiting rows only, by action and organization: a save of the pull overview
-- asks whether an earlier row of its organization still waits (`readwait._EARLIER`), so that the rows of one
-- organization reach the chain in the order of their saves, and reads no other waiting row however many wait.

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (action LIKE 'read.%' OR action IN ('audit.repeat', 'request.write', 'request.refused', 'org.pull_overview'))
  NOT VALID;

CREATE INDEX audit_read_wait_open_action ON hub.audit_read_wait (action, org_id) WHERE chained_seq IS NULL;
