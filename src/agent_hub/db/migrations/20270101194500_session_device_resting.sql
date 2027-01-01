-- 20270101194500_session_device_resting: the resting sessions whose end is not stored, by device (ADR-4759)
-- transaction: none
-- requires: 20261231161500_session_meaning
--
-- A session on a retired device has ended for the hub, and its stored meaning is `end`
-- (`agent_hub.sessions.work.changed_meanings`). The retirement writes the row of the device alone, so a resting session
-- of that device is in neither index by which the hub finds a task to derive: its own columns say that it rests
-- (`session_unsettled`), and no operation of it runs. Its stored meaning stayed `rest`. This partial index holds the
-- resting sessions whose meaning does not say `end` (`agent_hub.sessions.work.RESTING_UNENDED_SQL`), by device: the
-- subscriber of a retirement and the comparison of the operations' job read the sessions of the retired devices by it
-- (`agent_hub.sessions.work.retired_resting_sql`), never the sessions a device ever had. A session leaves it when it
-- works, ends or its meaning `end` is stored, so it holds the live resting sessions alone.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of `hub.session` and cannot run in a transaction block:
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time
-- (`agent_hub.db.migrate`). An interrupted build leaves an invalid index and the version unrecorded; the next run drops
-- the index and builds it again (KONZEPT E-66: dropping an index removes no row).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_device_resting;
CREATE INDEX CONCURRENTLY session_device_resting ON hub.session (device_id, task_id)
  WHERE state IN ('idle', 'suspended') AND meaning ->> 'kind' IS DISTINCT FROM 'end';
