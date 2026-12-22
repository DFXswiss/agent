-- 20261222201831_audit_wait_open_target: the index of the waiting audit rows by action and target, for the order of the steps of one launcher order (ADR-2020, ML-03)
-- requires: 20261222201830_launcher_orders
-- transaction: none
--
-- A row `device.launcher_order` is stored to wait, never appended at once, while an earlier row of the same order still
-- waits (`agent_hub.audit.readwait.record_targeted`, `_EARLIER_TARGETS`), so the steps of one order reach the chain in
-- the order of their commits. `audit_read_wait_open_target` holds the waiting rows only, by action and target, so that
-- question reads no other waiting row however many wait (ADR-1191).
--
-- `hub.audit_read_wait` is never pruned (E-66), so the build reads every row of it. `CREATE INDEX CONCURRENTLY` does not
-- block the writers of the table and cannot run in a transaction block: `agent-hub migrate` runs this file after the
-- transaction of the other pending files, one statement at a time (`agent_hub.db.migrate`). An interrupted build leaves
-- an invalid index and the version unrecorded; the next run drops the index and builds it again. An index holds no data
-- of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.audit_read_wait_open_target;
CREATE INDEX CONCURRENTLY audit_read_wait_open_target ON hub.audit_read_wait (action, target_id)
  WHERE chained_seq IS NULL;
