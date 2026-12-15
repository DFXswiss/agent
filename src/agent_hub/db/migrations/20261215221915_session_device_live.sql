-- 20261215221915_session_device_live: a partial index of the live main sessions per device, for the hub's notices (ADR-1316 P4, ADR-1191)
-- transaction: none
--
-- The hub's notices (`GET /v1/device/notices`, `agent_hub.monitorops.notices.listed`) first find the owners whose
-- hosted orchestrator has a main session live on the requesting device (`_ON_DEVICE`). A device keeps every ended
-- session row (KONZEPT E-66), so without this index that read walked every session the device ever ran
-- (`session_device`: device_id) - hundreds of thousands of rows in production - for the few that are live. This index
-- holds only the live main sessions, so the read is an index probe. Its states are those of
-- `agent_hub.monitorops.notices.LIVE`, written into the read as the same literal list so the planner can use it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_device_live;
CREATE INDEX CONCURRENTLY session_device_live ON hub.session (device_id, task_id)
  WHERE depth = 0 AND state IN ('sandbox_ready', 'agent_starting', 'prompt_delivering', 'working', 'idle', 'suspended',
  'resuming');
