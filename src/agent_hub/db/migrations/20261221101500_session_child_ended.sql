-- 20261221101500_session_child_ended: the end of every child session, for the remote children of the device state (ADR-1191)
-- transaction: none
--
-- `remote_children` of `GET /v1/device/state` (`agent_hub.operations.remote.LISTING_SQL`) lists the children of a
-- device's sessions on other devices that have not ended or ended within the last hour. It joined every session the
-- device ever ran (`p.device_id`), and a device keeps every ended session row (KONZEPT E-66): at 300,000 of them two
-- parallel sequential scans of `hub.session` and a hash join, 35.7 ms alone and about 76 ms beside a test run on the
-- same machine (V1 of docs/platform/hub-call-inventory.md). This index holds the end of every child (`ended_at`, NULL
-- while it runs), so the read takes the children without an end and those of the window as two ranges and probes
-- each one's parent by its primary key; its cost follows the children running or ended within the hour, never the
-- device's history.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_child_ended;
CREATE INDEX CONCURRENTLY session_child_ended ON hub.session (ended_at) WHERE parent_session_id IS NOT NULL;
