-- 20261221143853_session_device_open: the device's sessions that have not ended, by device and age, for the reads of the device state (ADR-1191)
-- transaction: none
--
-- `GET /v1/device/state` reads the device's sessions that have not ended (`state NOT IN ('stopped', 'failed')`) in
-- several of its sections, ordered by their age: the session list (`agent_hub.sessions.device_state.LIVE_SQL`), the
-- profiles (`agent_hub.profiles.device_state`) and the failovers (`agent_hub.failover.device_state`). No index holds
-- exactly these rows by device: `session_device_live` keeps only main sessions of some states, `session_device` every
-- session the device ever ran, and `session_live` every live session of the hub, so each read probed every live session
-- of the hub and filtered it by device (0.7 to 1.0 ms each at 6,000 live sessions, V1 of
-- docs/platform/hub-call-inventory.md). With this index each read follows the device's own live sessions, in the order
-- it returns them.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_device_open;
CREATE INDEX CONCURRENTLY session_device_open ON hub.session (device_id, created_at, id)
  WHERE state NOT IN ('stopped', 'failed');
