-- 20261224133001_session_remote_child: the children that run on another device than their parent, by the parent's device and their end, for the remote children of the device state (ADR-1191)
-- requires: 20261224133000_session_parent_device_kept
-- transaction: none
--
-- `remote_children` of `GET /v1/device/state` (`agent_hub.operations.remote.LISTING_SQL`) reads the device's children
-- that run elsewhere and have not ended (`ended_at` NULL) or ended within the hour as two ranges of this index, each
-- parent then probed by its primary key: its cost follows the device's own remote children of the hour, never the
-- sessions the device ran before nor the other devices' children (V1 of docs/platform/hub-call-inventory/V1.md). Main
-- sessions (`parent_device_id` NULL) and children on their parent's device are not in it.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.session_remote_child;
CREATE INDEX CONCURRENTLY session_remote_child ON hub.session (parent_device_id, ended_at)
  WHERE parent_device_id IS NOT NULL AND parent_device_id IS DISTINCT FROM device_id;
