-- 0096_task_pins: the tasks a person pinned to the top of the view "Who started whom" (ADR-715; 02-data-model.md
-- section 2.4, 03-api.md section 4.6).
--
-- A pin is plaintext metadata - a user, a task, the task's organization and the time - stored centrally (rule E-50), so
-- the same order holds in every browser of the person and in the agent tool. The hub does not delete (E-66): removing
-- a pin sets `unpinned_at` and the row stays; pinning again adds a new row (its own UUIDv7 `id`). At most one open pin
-- per person and task (`task_pin_open`); a repeated pin keeps its time (`ON CONFLICT ... DO UPDATE` of the same value).
-- The grants hold no DELETE. `task_pin_user` serves the open pins of a person in an organization, newest first. The
-- user, the task and the organization are plain IDs without a foreign key, so no deletion elsewhere ever deletes a pin
-- or is blocked by one; a pin of a task that no longer exists is never listed (the read joins `hub.task`), and an
-- export restores the rows in any order.

CREATE TABLE hub.task_pin (
  id           uuid        PRIMARY KEY,
  user_id      uuid        NOT NULL,
  task_id      uuid        NOT NULL,
  org_id       uuid        NOT NULL,
  pinned_at    timestamptz NOT NULL,
  unpinned_at  timestamptz,
  CHECK (unpinned_at IS NULL OR unpinned_at >= pinned_at)
);

CREATE UNIQUE INDEX task_pin_open ON hub.task_pin (user_id, task_id) WHERE unpinned_at IS NULL;
CREATE INDEX task_pin_user ON hub.task_pin (user_id, org_id, pinned_at DESC) WHERE unpinned_at IS NULL;
CREATE INDEX task_pin_task ON hub.task_pin (task_id);

REVOKE ALL ON hub.task_pin FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.task_pin TO {writer};
