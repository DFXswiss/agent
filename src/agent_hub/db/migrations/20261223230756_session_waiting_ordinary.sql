-- 20261223230756_session_waiting_ordinary: the reads of the waiting sessions leave the first children out by an index without them (ADR-1191, #2046)
-- requires: 20261215151500_session_retry_of
-- transaction: none
--
-- While the hub switch `child_anywhere` is off, a first child that waits without a device since its registration is
-- one left from a time the switch was on (rule E-92), which only the background job ends. The read of the waiting
-- sessions of a workgroup - inside `PUT /v1/tasks/{task}/placement` and in the job and the signal thread - and the read
-- of the workgroups with waiting sessions leave such children out (`agent_hub.scheduler.reschedule.FIRSTS_OUT`: `...
-- WHERE s.device_id IS NULL AND s.state = 'requested' ... AND (s.parent_session_id IS NULL OR s.retry_of IS NOT NULL)`).
-- This partial index holds exactly the sessions those reads let through, by workgroup and in their order, so they
-- examine no left-over first child, however many wait. A session leaves it once it gets a device, ends or is no longer
-- `requested`.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block: it
-- scans the table twice (the build, then the validation of the rows written meanwhile) and waits before each phase,
-- and before it ends, for the transactions that could still use an older view of the table, so a long transaction
-- delays it. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a
-- time, and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid
-- or complete `session_waiting_ordinary`. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_waiting_ordinary;
CREATE INDEX CONCURRENTLY session_waiting_ordinary ON hub.session (wg_id, created_at, id)
  WHERE device_id IS NULL AND state = 'requested' AND (parent_session_id IS NULL OR retry_of IS NOT NULL);
