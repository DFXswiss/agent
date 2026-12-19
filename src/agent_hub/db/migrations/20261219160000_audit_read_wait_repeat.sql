-- 20261219160000_audit_read_wait_repeat: The read log's audit.repeat rows wait for their place in the audit chain like its first rows (ADR-063 section 3 amendment of 2026-12-19, ADR-1191)
-- requires: 20261218173012_audit_read_wait
--
-- A repeat row the read log's sweeper cannot append at once, because another transaction holds the global audit lock,
-- is stored in `hub.audit_read_wait` instead of waiting for the lock or staying in the process's memory
-- (`agent_hub.audit.readwait.store_repeat`); a pass of the sweeper appends it later like a waiting first row. Its
-- detail names its first row's place: `first_seq`, or `first_wait`, the `id` of a first row that waits in this table.
-- Additive: the check of the action admits `audit.repeat` beside `read.*`; the previous hub code does not read such a
-- row (its passes read only `read.*`), so after a rollback it waits for a release that knows it.
-- The new check is added NOT VALID, the convention of a check that only widens (0010_agent_access, 0013_admit,
-- 0021_task_attention, 0023_no_approval): every existing row passed the narrower check and new rows are checked at once,
-- so no scan of the table holds its lock.

ALTER TABLE hub.audit_read_wait DROP CONSTRAINT audit_read_wait_action_check;
ALTER TABLE hub.audit_read_wait ADD CONSTRAINT audit_read_wait_action_check
  CHECK (action LIKE 'read.%' OR action = 'audit.repeat') NOT VALID;
