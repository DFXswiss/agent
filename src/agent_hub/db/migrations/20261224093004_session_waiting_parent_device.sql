-- 20261224093004_session_waiting_parent_device: waiting first children by their parent's device (ADR-1191, #2046)
-- requires: 20261224093003_session_parent_device
-- transaction: none
--
-- The registration of a `subagent.request` counts the first children of the sessions of the parent's device that wait
-- without a device, up to the hub setting `AGENT_HUB_SUBAGENT_MAX_DEVICE_WAITING`
-- (`agent_hub.operations.placement.WAITING_OF_DEVICE_SQL`: `... WHERE s.parent_device_id = %s AND s.device_id IS NULL
-- AND s.state = 'requested' AND s.parent_session_id IS NOT NULL AND s.retry_of IS NULL LIMIT n`). This partial index
-- holds exactly those children, keyed by `parent_device_id` (`20261224093003_session_parent_device`), with the
-- predicate of `session_waiting_first`, so the count reads that device's own entries and stops at the setting, at most
-- 1000 (`agent_hub.config.MAX_SUBAGENT_DEVICE_WAITING`), and no placed, ended or other device's child; a child leaves
-- it once it gets a device or ends.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block: it
-- scans the table twice (the build, then the validation of the rows written meanwhile) and waits before each phase,
-- and before it ends, for the transactions that could still use an older view of the table, so a long transaction
-- delays it. `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a
-- time, and a rerun after an interruption runs every statement again, so the drop at the start removes only an invalid
-- or complete `session_waiting_parent_device`. An index holds no data of its own: dropping one removes no row (KONZEPT
-- E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_waiting_parent_device;
CREATE INDEX CONCURRENTLY session_waiting_parent_device ON hub.session (parent_device_id)
  WHERE device_id IS NULL AND state = 'requested' AND parent_session_id IS NOT NULL AND retry_of IS NULL;
