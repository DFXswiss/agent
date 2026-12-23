-- 20261223230755_session_waiting_main: a request reads the waiting main sessions of its workgroup from an index of them alone (ADR-1191, #2046)
-- transaction: none
--
-- `PUT /v1/tasks/{task}/placement` re-runs the scheduler for its workgroup inside the request; while the hub switch
-- `child_anywhere` is on it reads only the waiting main sessions (`agent_hub.scheduler.reschedule.MAINS`: `... WHERE
-- s.device_id IS NULL AND s.state = 'requested' ... AND s.parent_session_id IS NULL AND s.wg_id = ANY(...) ORDER BY
-- s.created_at, s.id`). This partial index holds exactly those sessions in the workgroup's order, so the read examines
-- no waiting child - neither an attempt nor a first child that waits without a device, however many wait. A session
-- leaves it once it gets a device, ends or is no longer `requested`.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block: it
-- scans the table twice (the build, then the validation of the rows written meanwhile) and waits before each phase,
-- and before it ends, for the transactions that could still use an older view of the table, so a long transaction
-- delays it. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a
-- time, and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid
-- or complete `session_waiting_main`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_waiting_main;
CREATE INDEX CONCURRENTLY session_waiting_main ON hub.session (wg_id, created_at, id)
  WHERE device_id IS NULL AND state = 'requested' AND parent_session_id IS NULL;
