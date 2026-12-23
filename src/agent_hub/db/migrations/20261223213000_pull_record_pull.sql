-- 20261223213000_pull_record_pull: the pull requests outside the core repositories and their records, in the clear (docs/platform/pull-request-records.md, "Order of the work", last step)
-- requires: 20261223134000_pull_records
-- requires: 20261223190000_pull_record_agreement
--
-- The last step of the concept keeps repository and number in clear for every pull request a task creates, pushes to or
-- rebases through the platform, also outside the core repositories, behind the switch `pull_records_all_repositories` of
-- `src/agent_hub/features.json` (off: nothing writes or reads the new table and columns). `hub.core_pull` and its
-- neighbours serve the listed coordinated core repositories only, so such a pull request gets a row of its own.
--
-- - `pull_record_pull`: one row per pull request outside the core repositories of one organization, written only from
--   the involvement rows of `github.create_pull_request`, `github.push` and `github.rebase` (its new head) a device
--   registers
--   (`agent_hub.records.outside.note`), never from a review: the repository as `owner/name` in lower case (as the hub
--   keeps the names of `hub.core_repo`), the number, the head and the task as the device names them, the time of the
--   operation that named them (`head_at`: an older registration that arrives later changes nothing), the count of
--   merge blockers of the review records at the head (`open_blockers`) and of the to-dos the pull request's records
--   opened (`todos_left`), and its times. Unique on organization, repository and number: two organizations that work
--   on the same repository keep a row each, as every record is visible to the members of its own organization only.
--   Overwritten by the next registration (head, task) and by a stored review record (counts); never deleted, every
--   change kept in `hub.row_history` (trigger `pull_record_pull_history`, E-66), a change of `updated_at` alone keeps
--   no version.
-- - `pull_record.pull_id`: a record of such a pull request names its row instead of a core repository; exactly one of
--   `repo_id` and `pull_id` is set (`pull_record_place`). Every existing row has its repository, so the CHECK holds for
--   them. Unique on row, head and run where the kind is `review` (`pull_record_outside_review`, the one review record
--   of a run and head), and the two indexes of the record routes on the row (`pull_record_outside_head`,
--   `pull_record_outside_by_pull`), as the three indexes of 20261223134000_pull_records on the repository.
-- - `task_todo_item.pull_id`: a to-do a review record of such a pull request opened names that row as its pull
--   request of origin instead of a core repository; a review's to-do names exactly one of the two
--   (`task_todo_item_review` replaced), and `task_todo_item_outside` reads the to-dos such a pull request left.
-- - `task_todo_item.done_pull_id`: a to-do a task did in such a pull request names its row instead of a core
--   repository; a done to-do names exactly one of `done_repo_id` and `done_pull_id` with number and head
--   (`task_todo_item_done` replaced), an open or dropped one neither. The history trigger `task_todo_item_history` is
--   recreated with the new column among the columns whose change keeps a version.
--
-- No grant holds DELETE and no foreign key cascades; no index or constraint of an existing table takes the name
-- `pull_record_pull`.

CREATE TABLE hub.pull_record_pull (
  id             uuid        PRIMARY KEY,
  org_id         uuid        NOT NULL,
  wg_id          uuid        NOT NULL,
  repo           text        NOT NULL CHECK (repo ~ '^[a-z0-9][a-z0-9-]{{0,38}}/[a-z0-9._-]{{1,100}}$'),
  number         integer     NOT NULL CHECK (number > 0),
  head_sha       text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  task_id        uuid        NOT NULL REFERENCES hub.task (id),
  head_at        timestamptz NOT NULL,
  open_blockers  integer     NOT NULL DEFAULT 0 CONSTRAINT pull_record_pull_open_blockers CHECK (open_blockers >= 0),
  todos_left     integer     NOT NULL DEFAULT 0 CONSTRAINT pull_record_pull_todos_left CHECK (todos_left >= 0),
  created_at     timestamptz NOT NULL,
  updated_at     timestamptz NOT NULL,
  CONSTRAINT pull_record_pull_key UNIQUE (org_id, repo, number)
);

ALTER TABLE hub.pull_record ALTER COLUMN repo_id DROP NOT NULL;
ALTER TABLE hub.pull_record
  ADD COLUMN pull_id uuid NULL REFERENCES hub.pull_record_pull (id),
  ADD CONSTRAINT pull_record_place CHECK (num_nonnulls(repo_id, pull_id) = 1);
CREATE UNIQUE INDEX pull_record_outside_review ON hub.pull_record (pull_id, head_sha, run) WHERE kind = 'review';
CREATE INDEX pull_record_outside_head ON hub.pull_record (pull_id, head_sha, kind, at, id) WHERE pull_id IS NOT NULL;
CREATE INDEX pull_record_outside_by_pull ON hub.pull_record (pull_id, at, id) WHERE pull_id IS NOT NULL;

ALTER TABLE hub.task_todo_item
  ADD COLUMN pull_id uuid NULL REFERENCES hub.pull_record_pull (id),
  DROP CONSTRAINT task_todo_item_review,
  ADD CONSTRAINT task_todo_item_review CHECK (
    (origin = 'review') = (record_id IS NOT NULL) AND num_nonnulls(record_id, record_position, number) IN (0, 3)
    AND num_nonnulls(repo_id, pull_id) = CASE WHEN record_id IS NULL THEN 0 ELSE 1 END
  );
CREATE INDEX task_todo_item_outside ON hub.task_todo_item (pull_id, id) WHERE pull_id IS NOT NULL;

ALTER TABLE hub.task_todo_item
  ADD COLUMN done_pull_id uuid NULL REFERENCES hub.pull_record_pull (id),
  DROP CONSTRAINT task_todo_item_done,
  ADD CONSTRAINT task_todo_item_done CHECK (
    (state = 'done') = (num_nonnulls(done_repo_id, done_pull_id) = 1) AND num_nonnulls(done_repo_id, done_pull_id) <= 1
    AND num_nonnulls(done_number, done_head_sha) = 2 * num_nonnulls(done_repo_id, done_pull_id)
    AND (state = 'done') = (num_nonnulls(done_session_id, done_by) > 0)
  );

DROP TRIGGER task_todo_item_history ON hub.task_todo_item;
CREATE TRIGGER task_todo_item_history AFTER UPDATE OR DELETE ON hub.task_todo_item
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'id', '', 'state,state_at,done_repo_id,done_pull_id,done_number,done_head_sha,done_session_id,done_by,dropped_by', '');

REVOKE ALL ON hub.pull_record_pull FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.pull_record_pull TO {writer};

CREATE TRIGGER pull_record_pull_history AFTER UPDATE OR DELETE ON hub.pull_record_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'updated_at');
