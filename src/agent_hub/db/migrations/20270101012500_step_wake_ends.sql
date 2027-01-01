-- 20270101012500_step_wake_ends: when a step ended, and up to where the hub looked for ends nobody told (ADR-4685)
--
-- requires: 20261231071000_step_wake
--
-- - `hub.session_ping.step_ended_at`: when the step of the ping ended, by the hub's clock. The ping may be written later:
--   a new main session takes it over, or the safety net for subagents finds the end. The task shows its wait for the
--   wake from the end of the step on; `created_at` stays the time of the ping. NULL for a ping of a whiteboard entry and
--   for one written before this migration, whose `created_at` is read instead.
-- - `hub.step_wake_cursor`: one row, up to which transition the job `notifications.wake_steps` looked at the subagents
--   (class `cursor`). Without a row, as after this migration or a restore, the job looks back an hour. Before, only the
--   process kept that place, so ends older than an hour were lost when the hub was away for longer.
--
-- Additive: the previous hub code neither reads nor writes either.

ALTER TABLE hub.session_ping ADD COLUMN step_ended_at timestamptz;

CREATE TABLE hub.step_wake_cursor (
  id        smallint    PRIMARY KEY CHECK (id = 1),
  looked_at timestamptz NOT NULL
);
REVOKE ALL ON hub.step_wake_cursor FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.step_wake_cursor TO {writer};
