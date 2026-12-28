-- 20261228204042_audit_target_ranges: A member's audit list with a target reads index ranges of the rows the member may read, and no other (ADR-1191)
-- transaction: none
-- requires: 20261228173254_audit_readable_ranges
--
-- The audit list of an organization with the filter `target` read the newest rows of the target, whoever may read them,
-- and the total of a merge request's history counted among its newest rows. For a member who is no admin, the end of
-- such a page, its cursor and a missing total told of rows the member may not read. A member's list now goes down ranges
-- that hold readable rows alone (`agent_hub.audit.walk`), and the total is counted from the same ranges.
--
-- - `audit_org_target_wg`: the rows of a target by workgroup. A row without a workgroup is only its actor's to read, so
--   it is not in the index.
-- - `audit_own_target`: the rows of a target by the person who acted, for a member's own actions outside of the
--   workgroups the member reads. The rows of main agents, subagents and devices, which are most of the audit, are no
--   person's and not in it. It holds own actions in every workgroup: which ones a member reads changes with a grant.
--
-- An admin reads every row of the target and keeps `audit_org_target_newest`, `audit_org_target_action_newest` and
-- `audit_merge_history`. The first of these yields the order of `audit_own_target` as well, but holds `seq > 0`, which
-- the ranges do not state, so no plan takes it for them.
--
-- `CREATE INDEX CONCURRENTLY` blocks no writer and cannot run in a transaction block: `agent-hub migrate` runs this file
-- after the transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted run
-- leaves the version unrecorded; the next run drops what it left and builds again. An index holds no data of its own:
-- dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_org_target_wg;
CREATE INDEX CONCURRENTLY audit_org_target_wg ON hub.audit (org_id, target_id, wg_id, (- seq))
  INCLUDE (seq, action, at)
  WHERE org_id IS NOT NULL AND target_id IS NOT NULL AND wg_id IS NOT NULL;

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_own_target;
CREATE INDEX CONCURRENTLY audit_own_target ON hub.audit (org_id, actor_id, target_id, (- seq))
  INCLUDE (seq, action, at, wg_id)
  WHERE org_id IS NOT NULL AND actor_id IS NOT NULL AND target_id IS NOT NULL
    AND actor_kind NOT IN ('device', 'main_agent', 'subagent');
