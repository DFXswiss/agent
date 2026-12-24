-- 20261224160514_agent_revoked_device: the withdrawn session orchestrators of a device by their revocation, for the orchestrators of the device state (ADR-940 section 7)
-- requires: 0032_orchestrator_session
-- transaction: none
--
-- `orchestrators` of `GET /v1/device/state` (`agent_hub.agents.orchestrator.pending`) also names the pairings of ended
-- sessions that were revoked within the takeover bound, so the device deletes the state it keeps of them at once
-- instead of at the end of the bound. The read is one range of this index: its cost follows the device's own
-- revocations of those days, never the other agents of the hub.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table while it reads it, and cannot run in a
-- transaction block: `agent-hub migrate` runs this file after the transaction of the other pending files, one
-- statement at a time (`agent_hub.db.migrate`). A build that was interrupted leaves an invalid index and the version
-- unrecorded; the next run drops the index and builds it again. An index holds no data of its own: dropping one
-- removes no row (KONZEPT E-66).

DROP INDEX CONCURRENTLY IF EXISTS hub.agent_revoked_device;
CREATE INDEX CONCURRENTLY agent_revoked_device ON hub.agent (device_id, revoked_at)
  WHERE state = 'revoked' AND session_id IS NOT NULL;
