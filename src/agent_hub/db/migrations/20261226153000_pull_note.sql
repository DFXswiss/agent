-- 20261226153000_pull_note: the notes of tasks about a pull request, kept on the pull request instead of a comment on GitHub (ADR-2925)
-- requires: 20261223213000_pull_record_pull
--
-- `hub.pull_note`: one row per note a session wrote with `pull.note` (`agent_hub.records.notes`) about a pull request the
-- hub keeps - its own or another task's. `id` is the operation's ID, whose order is the order of the requests: the text
-- is the sealed event `operation.params` of that operation, which the hub never reads, so the row holds only what may
-- stand in the clear.
--
-- - `repo_id` or `pull_id`: the pull request, one of a listed and coordinated core repository (`hub.core_pull` by
--   `repo_id` and `number`) or a row of `hub.pull_record_pull`; exactly one is set.
-- - `class`: the class the author gives the note; `head_sha`: the head it refers to, the one the hub kept when none was
--   named; `session_id`, `task_id`: who wrote it.
-- - `told_task_id`: the task responsible for the pull request when the note was written, which gets it as a notice; NULL
--   when there was none and when it is the author's own task. `delivered_at`, `delivered_by` (the device) and
--   `delivered_session`: the prompt that carried it, set once.
--
-- The hub deletes no row (rule E-66); the delivery is the only change of a row, and `hub.row_history` keeps the row
-- before it. Additive: the previous hub code neither reads nor writes the table.

CREATE TABLE hub.pull_note (
  id                 uuid        PRIMARY KEY,
  org_id             uuid        NOT NULL,
  wg_id              uuid        NOT NULL,
  repo_id            uuid        REFERENCES hub.core_repo (id),
  pull_id            uuid        REFERENCES hub.pull_record_pull (id),
  number             integer     NOT NULL CHECK (number > 0),
  class              text        NOT NULL CHECK (class IN ('merge_blocker', 'task_todo', 'hint', 'measurement')),
  head_sha           text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  session_id         uuid        NOT NULL,
  task_id            uuid        NOT NULL,
  at                 timestamptz NOT NULL,
  told_task_id       uuid,
  delivered_at       timestamptz,
  delivered_by       uuid,
  delivered_session  uuid,
  CONSTRAINT pull_note_place CHECK (num_nonnulls(repo_id, pull_id) = 1),
  CONSTRAINT pull_note_delivered CHECK (
    num_nonnulls(delivered_at, delivered_by, delivered_session) IN (0, 3)
    AND (delivered_at IS NULL OR told_task_id IS NOT NULL)
  )
);
-- the notes of a pull request, newest first (`agent_hub.records.notes.page`)
CREATE INDEX pull_note_by_pull ON hub.pull_note (repo_id, number, id) WHERE repo_id IS NOT NULL;
CREATE INDEX pull_note_outside_by_pull ON hub.pull_note (pull_id, id) WHERE pull_id IS NOT NULL;
-- the notes a task was not told yet (`agent_hub.notices.note`)
CREATE INDEX pull_note_untold ON hub.pull_note (told_task_id, id) WHERE told_task_id IS NOT NULL AND delivered_at IS NULL;

CREATE TRIGGER pull_note_history AFTER UPDATE OR DELETE ON hub.pull_note
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');

REVOKE ALL ON hub.pull_note FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pull_note TO {writer};
