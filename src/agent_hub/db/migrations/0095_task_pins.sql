-- 0095_task_pins: the tasks a person pinned to the top of the view "Who started whom" (ADR-715; 02-data-model.md
-- section 2.4, 03-api.md section 4.6).
--
-- A pin is plaintext metadata - a user, a task, the task's organization and the time - stored centrally (rule E-50), so
-- the same order holds in every browser of the person and in the agent tool. One pin per person and task (the primary
-- key); a repeated pin keeps its time (`ON CONFLICT ... DO UPDATE` of the same value, hence the UPDATE grant).
-- `task_pin_user` serves the pins of a person in an organization, newest first. A deleted task deletes its pins. Like
-- `hub.task_link`, the user and the organization are plain IDs without a foreign key: an export restores the rows in
-- any order and a user's account may be deleted.

CREATE TABLE hub.task_pin (
  user_id    uuid        NOT NULL,
  task_id    uuid        NOT NULL REFERENCES hub.task (id) ON DELETE CASCADE,
  org_id     uuid        NOT NULL,
  pinned_at  timestamptz NOT NULL,
  PRIMARY KEY (user_id, task_id)
);

CREATE INDEX task_pin_user ON hub.task_pin (user_id, org_id, pinned_at DESC);
CREATE INDEX task_pin_task ON hub.task_pin (task_id);

REVOKE ALL ON hub.task_pin FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.task_pin TO {writer};
