-- 20261231202800_placed_start_failures: index of the placed VM starts a source gave up, which the scheduler counts per target device (rule E-78 point 6)
-- transaction: none
-- requires: 20261227192456_work_placement_stopped
--
-- `agent_hub.scheduler.health` counts, per candidate device and within the last 30 minutes, also the sessions whose
-- work VM or test VM the hub placed on the device, where it started, and whose source then gave it up inside a
-- `workvm.request` or `test.run` that failed `workvm_unavailable`: the VM ran and never answered its session (the
-- outage of 2026-12-31, when about two of three such starts ended that way and no device showed a failure). The count
-- runs on every placement (`agent_hub.scheduler.load.candidates`) and every minute in the hub's textfile job; the hub
-- keeps every placement (KONZEPT E-66), so it reads through this partial index only the placements of a device that
-- were given up in the window. Its predicate is written as the same constants as the statement
-- (`health.FAILURES_SQL`), so the planner uses it in every plan mode.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.work_placement and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
--
-- The previous hub code runs on this schema unchanged: it never names the index.

DROP INDEX CONCURRENTLY IF EXISTS hub.work_placement_given_up;
CREATE INDEX CONCURRENTLY work_placement_given_up ON hub.work_placement (target, ended_at)
  WHERE state = 'cancelled' AND reason = 'stopped' AND started_at IS NOT NULL;
