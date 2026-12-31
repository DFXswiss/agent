-- 20261231071000_step_wake: the delivery of the ping that tells a task the end of a step it waits for (ADR-4685)
--
-- The hub writes a `session_ping` for the end of an operation and, beside the event path, of a subagent's turn. These
-- columns hold how far its delivery is; they are NULL for a ping of a whiteboard entry, which no job follows:
--
-- - `attempts`: how often the hub asked the device to wake the session for it (at most three, the CHECK leaves room);
-- - `next_at`: when the job `notifications.wake_steps` looks at it again. `infinity`: its session ended or the
--   hub gave it up, so it waits for the task's next main session, which takes it over. NULL: nothing is due any more -
--   the ping was delivered, the session worked since, or the next main session took it over;
-- - `gave_up_at`, `gave_up_reason`: when and why the hub stopped asking.
--
-- Additive: the previous hub code neither reads nor writes the columns, and its pings keep them NULL.

ALTER TABLE hub.session_ping
  ADD COLUMN attempts integer CHECK (attempts BETWEEN 0 AND 10),
  ADD COLUMN next_at timestamptz,
  ADD COLUMN gave_up_at timestamptz,
  ADD COLUMN gave_up_reason text CHECK (gave_up_reason IN ('undelivered', 'device_offline')),
  ADD CONSTRAINT session_ping_gave_up CHECK ((gave_up_at IS NULL) = (gave_up_reason IS NULL));
