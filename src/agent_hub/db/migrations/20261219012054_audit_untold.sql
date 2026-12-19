-- 20261219012054_audit_untold: the index of the untold audits of a link, for the untold pass's check of the links it scanned
-- transaction: none
--
-- The pass of `contexts.pr_watch_untold` leaves out the links whose untold reason is audited already
-- (`agent_hub.contexts.watch._audited`, #1725, ADR-1191 section 4): one read of the newest `pr.conflict` audit with the
-- event `untold` per task, link, epoch and reason. No index fitted it: `audit_task_action` holds other actions only,
-- `audit_task` reads every audit row of the scanned tasks (164.8 to 176.6 ms with 741,202 rows on one task), and
-- `audit_org_target` was taken with the organization alone once the organization held millions of rows (880 to
-- 1,563 ms with 3,000,000 rows of other tasks of the same organization). `audit_untold` holds exactly the rows the read
-- wants, by task and link, so its time grows with the untold audits of the scanned links alone.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_untold;
CREATE INDEX CONCURRENTLY audit_untold ON hub.audit (task_id, target_id)
  WHERE action = 'pr.conflict' AND detail ->> 'event' = 'untold';
