-- 20270101180100_session_ping_open: the pings a device still has to be sent, by session (ADR-4685 section 4, ADR-1191)
-- transaction: none
-- requires: 20270101180000_device_ping_turn
--
-- A device's page of pings (`agent_hub.notifications.pings.undelivered_read`) reads a bounded number of them, however
-- many wait. Both indexes hold only the pings that are neither delivered nor kept by the hub alone (attempt 0).
--
-- - `session_ping_open_kind`: the newest pings of a session and a kind, for the front of the page. The kind is the
--   expression `pings.KIND_SQL`: 0 a wake, 1 a whiteboard ping, 2 a wake the hub gave up.
-- - `session_ping_open`: the pings of a session by time and ID, for the part that goes through all of them. The older
--   index `session_ping_undelivered` has no ID, so it gives pings of one session and time no order. The time stands here
--   as an expression (`pings.TIME_SQL`) that the older one does not have, so only this one can serve that read.
--
-- `CREATE INDEX CONCURRENTLY` does not block the writers of the table and cannot run in a transaction block.
-- `agent-hub migrate` runs this file after the transaction of the other pending files, one statement at a time, and a
-- rerun after an interruption runs every statement again, so the drop in front of an index removes only an invalid or
-- complete index of this file, never a row (KONZEPT E-66). Additive: the previous hub code neither reads nor needs them.

DROP INDEX CONCURRENTLY IF EXISTS hub.session_ping_open_kind;
CREATE INDEX CONCURRENTLY session_ping_open_kind ON hub.session_ping (session_id, (CASE
    WHEN gave_up_at IS NOT NULL THEN 2 WHEN kind = 'whiteboard.entry' AND step_ended_at IS NULL THEN 1 ELSE 0 END),
    created_at, id)
  WHERE delivered_at IS NULL AND attempts IS DISTINCT FROM 0;
DROP INDEX CONCURRENTLY IF EXISTS hub.session_ping_open;
CREATE INDEX CONCURRENTLY session_ping_open ON hub.session_ping (session_id, (created_at AT TIME ZONE 'UTC'), id)
  WHERE delivered_at IS NULL AND attempts IS DISTINCT FROM 0;
