-- 20261223134000_pull_records: the records of a pull request, their findings and the to-dos of a task, in the clear (docs/platform/pull-request-records.md, "Data model")
-- requires: 20261210092540_row_history
-- requires: 20261214110324_core_pulls
-- requires: 20261215213012_core_pull_facts
-- requires: 20261221172108_core_review_model
-- requires: 20261221221500_core_pull_order_review2
--
-- The concept keeps everything the platform knows about a pull request in the Agent database. This migration lays the
-- shared ground; nothing writes or reads the new tables and columns yet (the switches `pull_records`, `task_todos`,
-- `finding_classes` and `records_decide` of `src/agent_hub/features.json` are off), and the storage of
-- `agent_hub.records.store` is the only code that names them. Clear columns only: IDs, times, codes of closed lists,
-- counts, a head SHA and model numbers. Every text - the summary, each finding with its file and line, a to-do - is a
-- sealed event of the workgroup whose reference is the row's ID, as a milestone's checklist item is kept
-- (20261212151830_milestones); no column here names an event, and the hub never opens one.
--
-- - `pull_record`: one record of the platform about one pull request at one head; `kind` from a closed list. A review
--   record carries its run, its complete passes, the model number of each lane in lane order and its counts per class;
--   every other kind carries none of them. A kind the hub gives (`closing`, `notice`) has no session. Unique on
--   repository, number, head and run where the kind is `review` (one review record per run and head, the uniqueness
--   that replaces the claim of the one review comment of a head, ADR-1145); index on repository, number, head, kind and
--   time for the newest record of each kind at a head, and on repository, number and time for the records of a pull
--   request, newest first. Append-only (`hub.refuse_change()`): a newer record of a kind at a head stands beside the
--   older one, which stays.
-- - `pull_finding`: one finding of a review record, at most 50 (`position` 1 to 50); its class, the harm exactly of a
--   merge blocker, and the to-do it opened or opened again (only for a `task_todo`). Append-only.
-- - `task_todo_item`: one to-do of a task, its position in the task's list, its origin and, for `review`, the record, the
--   position of its finding and the pull request of origin; its state: `done` names the pull request and head that did
--   it and who marked it, `dropped` the person. Never deleted; every change of its state is kept in `hub.row_history`
--   (trigger `task_todo_item_history`, E-66). Unique on task and position; index on the record of origin and on the pull
--   request of origin (the to-dos a pull request left, newest first).
-- - `core_review.record_id`: a review row may come from a record instead of a comment; exactly one of `comment_id` and
--   `record_id` is set. Every existing row has its comment, so the CHECK holds for them; `UNIQUE (repo_id, comment_id)`
--   stays and ignores a row without a comment.
-- - `core_pull.open_blockers`, `todos_left`, `contained_open_todos`: the count of merge blockers of the review records at
--   the current head, the count of to-dos the pull request's records opened, and for a release pull request the count
--   of open to-dos of the tasks it contains. `task.open_todos`: the count of open to-dos of the task, at most 200. Each
--   is changed in the transaction that changes what it counts, so no read counts; 0 for every existing row.
--
-- References: `repo_id` and `done_repo_id` reference `hub.core_repo` (the records keep state only of a listed core
-- repository of one organization, as `merge_obligation`); `task_todo_item.task_id` references `hub.task`; organization,
-- workgroup, session and person IDs are plain IDs. No grant holds DELETE and no foreign key cascades.

CREATE TABLE hub.pull_record (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  wg_id       uuid        NOT NULL,
  repo_id     uuid        NOT NULL REFERENCES hub.core_repo (id),
  number      integer     NOT NULL CHECK (number > 0),
  kind        text        NOT NULL
              CHECK (kind IN ('review', 'local_ci', 'visual_review', 'release', 'closing', 'notice')),
  head_sha    text        NOT NULL CHECK (head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  session_id  uuid        NULL,
  task_id     uuid        NULL,
  at          timestamptz NOT NULL,
  run         smallint    NULL CHECK (run IN (1, 2)),
  passes      smallint    NULL CHECK (passes BETWEEN 1 AND 5),
  models      text[]      NULL CHECK (
                cardinality(models) BETWEEN 1 AND 8 AND array_ndims(models) = 1 AND array_position(models, NULL) IS NULL
                AND array_to_string(models, ' ')
                  ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{{0,127}}( [A-Za-z0-9][A-Za-z0-9._:/@+-]{{0,127}})*$'
                AND cardinality(string_to_array(array_to_string(models, ' '), ' ')) = cardinality(models)
              ),
  blockers    smallint    NULL CHECK (blockers >= 0),
  todos       smallint    NULL CHECK (todos >= 0),
  hints       smallint    NULL CHECK (hints >= 0),
  CONSTRAINT pull_record_review_facts CHECK (
    (kind = 'review') = (run IS NOT NULL) AND (kind = 'review') = (passes IS NOT NULL)
    AND (kind = 'review') = (models IS NOT NULL) AND (kind = 'review') = (blockers IS NOT NULL)
    AND (kind = 'review') = (todos IS NOT NULL) AND (kind = 'review') = (hints IS NOT NULL)
  ),
  CONSTRAINT pull_record_findings CHECK (blockers + todos + hints <= 50),
  CONSTRAINT pull_record_giver CHECK ((kind IN ('closing', 'notice')) = (session_id IS NULL)),
  CONSTRAINT pull_record_task CHECK (session_id IS NULL OR task_id IS NOT NULL)
);

CREATE UNIQUE INDEX pull_record_review ON hub.pull_record (repo_id, number, head_sha, run) WHERE kind = 'review';
CREATE INDEX pull_record_head ON hub.pull_record (repo_id, number, head_sha, kind, at, id);
CREATE INDEX pull_record_by_pull ON hub.pull_record (repo_id, number, at, id);

CREATE TABLE hub.task_todo_item (
  id               uuid        PRIMARY KEY,
  org_id           uuid        NOT NULL,
  wg_id            uuid        NOT NULL,
  task_id          uuid        NOT NULL REFERENCES hub.task (id),
  position         integer     NOT NULL CHECK (position >= 1),
  origin           text        NOT NULL CHECK (origin IN ('order', 'review', 'person', 'session')),
  record_id        uuid        NULL REFERENCES hub.pull_record (id),
  record_position  smallint    NULL CHECK (record_position BETWEEN 1 AND 50),
  repo_id          uuid        NULL REFERENCES hub.core_repo (id),
  number           integer     NULL CHECK (number > 0),
  session_id       uuid        NULL,
  created_by       uuid        NULL,
  created_at       timestamptz NOT NULL,
  state            text        NOT NULL CHECK (state IN ('open', 'done', 'dropped')),
  state_at         timestamptz NOT NULL,
  done_repo_id     uuid        NULL REFERENCES hub.core_repo (id),
  done_number      integer     NULL CHECK (done_number > 0),
  done_head_sha    text        NULL CHECK (done_head_sha ~ '^([0-9a-f]{{40}}|[0-9a-f]{{64}})$'),
  done_session_id  uuid        NULL,
  done_by          uuid        NULL,
  dropped_by       uuid        NULL,
  CONSTRAINT task_todo_item_review CHECK (
    (origin = 'review') = (record_id IS NOT NULL) AND num_nonnulls(record_id, record_position, repo_id, number) IN (0, 4)
  ),
  CONSTRAINT task_todo_item_person CHECK (origin <> 'person' OR created_by IS NOT NULL),
  CONSTRAINT task_todo_item_session CHECK (origin <> 'session' OR session_id IS NOT NULL),
  CONSTRAINT task_todo_item_done CHECK (
    (state = 'done') = (done_repo_id IS NOT NULL) AND num_nonnulls(done_repo_id, done_number, done_head_sha) IN (0, 3)
    AND (state = 'done') = (num_nonnulls(done_session_id, done_by) > 0)
  ),
  CONSTRAINT task_todo_item_dropped CHECK ((state = 'dropped') = (dropped_by IS NOT NULL))
);

CREATE UNIQUE INDEX task_todo_item_position ON hub.task_todo_item (task_id, position);
CREATE INDEX task_todo_item_record ON hub.task_todo_item (record_id, record_position) WHERE record_id IS NOT NULL;
CREATE INDEX task_todo_item_pull ON hub.task_todo_item (repo_id, number, id) WHERE repo_id IS NOT NULL;

CREATE TABLE hub.pull_finding (
  record_id  uuid     NOT NULL REFERENCES hub.pull_record (id),
  position   smallint NOT NULL CHECK (position BETWEEN 1 AND 50),
  org_id     uuid     NOT NULL,
  class      text     NOT NULL CHECK (class IN ('merge_blocker', 'task_todo', 'hint')),
  harm       text     NULL
             CHECK (harm IN ('build', 'regression', 'security', 'data', 'money', 'rule', 'false_rule')),
  todo_id    uuid     NULL REFERENCES hub.task_todo_item (id),
  PRIMARY KEY (record_id, position),
  CONSTRAINT pull_finding_harm CHECK ((class = 'merge_blocker') = (harm IS NOT NULL)),
  CONSTRAINT pull_finding_todo CHECK (todo_id IS NULL OR class = 'task_todo')
);

ALTER TABLE hub.core_review ALTER COLUMN comment_id DROP NOT NULL;
ALTER TABLE hub.core_review
  ADD COLUMN record_id uuid NULL REFERENCES hub.pull_record (id),
  ADD CONSTRAINT core_review_source CHECK (num_nonnulls(comment_id, record_id) = 1);
CREATE UNIQUE INDEX core_review_record ON hub.core_review (record_id) WHERE record_id IS NOT NULL;

ALTER TABLE hub.core_pull
  ADD COLUMN open_blockers integer NOT NULL DEFAULT 0 CONSTRAINT core_pull_open_blockers CHECK (open_blockers >= 0),
  ADD COLUMN todos_left integer NOT NULL DEFAULT 0 CONSTRAINT core_pull_todos_left CHECK (todos_left >= 0),
  ADD COLUMN contained_open_todos integer NOT NULL DEFAULT 0
    CONSTRAINT core_pull_contained_open_todos CHECK (contained_open_todos >= 0);

ALTER TABLE hub.task
  ADD COLUMN open_todos integer NOT NULL DEFAULT 0 CONSTRAINT task_open_todos CHECK (open_todos BETWEEN 0 AND 200);

REVOKE ALL ON hub.pull_record, hub.pull_finding, hub.task_todo_item FROM PUBLIC;
GRANT SELECT, INSERT ON hub.pull_record, hub.pull_finding TO {writer};
GRANT SELECT, INSERT, UPDATE ON hub.task_todo_item TO {writer};

CREATE TRIGGER pull_record_no_change BEFORE UPDATE OR DELETE ON hub.pull_record
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER pull_record_no_truncate BEFORE TRUNCATE ON hub.pull_record
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.pull_record ENABLE ALWAYS TRIGGER pull_record_no_change;
ALTER TABLE hub.pull_record ENABLE ALWAYS TRIGGER pull_record_no_truncate;
CREATE TRIGGER pull_finding_no_change BEFORE UPDATE OR DELETE ON hub.pull_finding
  FOR EACH ROW EXECUTE FUNCTION hub.refuse_change();
CREATE TRIGGER pull_finding_no_truncate BEFORE TRUNCATE ON hub.pull_finding
  FOR EACH STATEMENT EXECUTE FUNCTION hub.refuse_change();
ALTER TABLE hub.pull_finding ENABLE ALWAYS TRIGGER pull_finding_no_change;
ALTER TABLE hub.pull_finding ENABLE ALWAYS TRIGGER pull_finding_no_truncate;

CREATE TRIGGER task_todo_item_history AFTER UPDATE OR DELETE ON hub.task_todo_item
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'task_id', 'id', '', 'state,state_at,done_repo_id,done_number,done_head_sha,done_session_id,done_by,dropped_by', '');
