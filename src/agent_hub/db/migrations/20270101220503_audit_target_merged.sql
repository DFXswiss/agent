-- 20270101220503_audit_target_merged: One index of the audit per target instead of two
-- transaction: none
-- requires: 20261218203702_audit_target_action
-- requires: 20261228204042_audit_target_ranges
--
-- Every audit row with a target wrote an entry into `audit_org_target_newest` (`org_id`, `target_id`, `(- seq)`), and
-- one with a workgroup another into `audit_org_target_wg` (`org_id`, `target_id`, `wg_id`, `(- seq)`).
--
-- `audit_org_target_ranges` takes the place of both: the rows of a target by workgroup, also those without one. An
-- admin's audit list with `target` goes down these ranges like a member's (`agent_hub.audit.walk`), one per workgroup
-- the target's rows name and one of the rows without, as the lists of a task and a session do.
-- `audit_org_target_action_newest` stays: it serves the list of one action of a target.
--
-- `CREATE INDEX CONCURRENTLY` blocks no writer and cannot run in a transaction block: `agent-hub migrate` runs this
-- file after the transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`).
-- The old indexes
-- are dropped only after the new one stands. An interrupted run leaves the version unrecorded; the next run drops what
-- it left and builds again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target_ranges;
CREATE INDEX CONCURRENTLY audit_org_target_ranges ON hub.audit (org_id, target_id, wg_id, (- seq))
  INCLUDE (seq, action, at)
  WHERE org_id IS NOT NULL AND target_id IS NOT NULL;
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target_wg;
DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target_newest;
