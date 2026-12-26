-- 20261226192000_monitor_hit_reads: The hits of a monitor by digest and the untold ones alone (ADR-1191)
-- transaction: none
-- requires: 20261211141501_monitor
--
-- Every report of a run (`PUT /v1/device/tasks/{{task}}/monitor/runs/{{run}}`, `agent_hub.monitor.store.report`) reads
-- the newest row of each reported digest (a mute is carried into a new opening) and the hits the session was
-- not told of.
-- `monitor_hit_task` gives a task's hits in the order of their opening only, so both reads walked every hit the task
-- ever had: a check that runs each minute with 50 changing hits keeps 72,000 more a day (rule E-66, none is removed).
-- `monitor_hit_newest` answers a digest with one probe; `monitor_hit_untold` holds only the untold hits, its predicate
-- is `store.UNTOLD`.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted run leaves the version unrecorded; the next run drops what it left and
-- builds again. An index holds no data of its own: dropping one removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.monitor_hit_newest;
CREATE INDEX CONCURRENTLY monitor_hit_newest ON hub.monitor_hit (task_id, digest, opened_at DESC, id DESC)
  INCLUDE (muted_until);

DROP INDEX CONCURRENTLY IF EXISTS hub.monitor_hit_untold;
CREATE INDEX CONCURRENTLY monitor_hit_untold ON hub.monitor_hit (task_id)
  WHERE (state = 'open' AND (told_at IS NULL OR told_at < changed_at))
    OR (state = 'cleared' AND told_at IS NOT NULL AND told_at < cleared_at);
