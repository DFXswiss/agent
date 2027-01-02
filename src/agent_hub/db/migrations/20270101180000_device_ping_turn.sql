-- 20270101180000_device_ping_turn: where a device is in the pings its full page leaves out (ADR-4685 section 4)
--
-- requires: 20270101012500_step_wake_ends
--
-- - `hub.device_ping_turn`: one row per device whose page of pings once left some out (class `cursor`). Its last part
--   goes through all waiting pings in the order of their session, time and ID, and the row keeps where it is:
--   `round_at` (only pings written until then belong to the round), `turn_ends_at` (from then on a read moves on), the
--   pings `from_ping` (the turn shows those after it; NULL: from the first) and `to_ping` (the last one of the turn;
--   NULL: the round ends with it). Without a row, as after this migration or a restore, a round begins.
-- - `hub.session_ping.step_ended_at` of a waiting ping that an open step of its session was closed (kind
--   `whiteboard.entry`, `ref` = the task of the step): the close is the end of the step, and by this column the page
--   counts the ping as a wake. The hub writes it with the ping from now on. Without it, as for one the previous hub
--   code writes during the deployment, the ping is listed among the whiteboard pings.
--
-- The previous hub code neither reads nor writes the table, and it reads `step_ended_at` only of pings with `next_at`,
-- which these do not have.

CREATE TABLE hub.device_ping_turn (
  device_id    uuid        PRIMARY KEY,
  round_at     timestamptz NOT NULL,
  turn_ends_at timestamptz NOT NULL,
  from_ping    uuid        NULL,
  to_ping      uuid        NULL
);
REVOKE ALL ON hub.device_ping_turn FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.device_ping_turn TO {writer};

UPDATE hub.session_ping p SET step_ended_at = p.created_at
WHERE p.delivered_at IS NULL AND p.step_ended_at IS NULL AND p.kind = 'whiteboard.entry' AND p.level = 'task'
  AND EXISTS (SELECT 1 FROM hub.task t
    WHERE t.id = CASE WHEN p.kind = 'whiteboard.entry' AND p.level = 'task' THEN p.ref::uuid END);
