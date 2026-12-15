-- 20261215151500_session_retry_of: the next attempt of a subagent a device refused for lack of capacity
-- requires: 0001_hub
--
-- `hub.session.retry_of`: for the hub's next attempt of a child session that a device ended `failed` with
-- `capacity_exhausted` before it ever worked (`agent_hub.sessions.child_retry`, the owner's order of 2026-12-15), the
-- first child of the chain - the session ID the parent holds; NULL for every other session. Written once with the row,
-- never changed; the hub deletes no session (E-66). Like `failover_of` and `recovery_of` it has no foreign key. The index
-- serves the count of a chain's attempts (the refusal limit).
--
-- Additive: the previous hub code starts on this schema and never reads the column.
ALTER TABLE hub.session ADD COLUMN retry_of uuid NULL;
CREATE INDEX session_retry_of ON hub.session (retry_of) WHERE retry_of IS NOT NULL;
