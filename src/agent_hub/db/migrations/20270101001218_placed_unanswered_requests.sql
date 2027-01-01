-- 20270101001218_placed_unanswered_requests: index of the failed starts without an answer of a session, which the scheduler probes for every placed VM that was given up (rule E-78 point 6)
-- transaction: none
-- requires: 20261231202800_placed_start_failures
--
-- `agent_hub.scheduler.health` counts a placed VM that started on a device and that its source gave up only when a
-- `workvm.request` or `test.run` of its session failed `workvm_unavailable` around that start (`health.PLACED_SQL`).
-- Every normal end of a placed test VM is such a placement too, so the statement probes the session's operations once
-- per placement of the window. Through `operation_session` that probe read every operation the session made in the
-- two hours before the start, whatever its type and outcome: measured with 3,000 placements and five earlier failed
-- starts per session, `GET /v1/orgs/{org}/devices` took up to 106.9 ms at the hub. This partial index holds only the
-- failed starts without an answer, with the time each ended, so the probe reads nothing of a session that had none
-- and decides the others inside the index. Its predicate is written as the same constants as the statement, so the
-- planner uses it in every plan mode.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of hub.operation and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).
--
-- The previous hub code runs on this schema unchanged: it never names the index.

DROP INDEX CONCURRENTLY IF EXISTS hub.operation_placed_unanswered;
CREATE INDEX CONCURRENTLY operation_placed_unanswered ON hub.operation (session_id, created_at, finished_at)
  WHERE type IN ('workvm.request', 'test.run') AND state = 'failed' AND error_code = 'workvm_unavailable';
