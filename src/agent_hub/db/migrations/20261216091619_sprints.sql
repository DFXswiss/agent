-- 20261216091619_sprints: sprints, a task's sprint and story points, the unit a board counts in (ADR-906 section 4, WM-07)
-- requires: 20261214072649_boards
-- requires: 20261214072516_work_logs
--
-- Every column holds an ID, a code of a closed list, a number, a day or a time (02-data-model.md section 2.4.11); the
-- name and the goal of a sprint are the sealed event `sprint.profile` of the organization (`ref` the sprint's ID),
-- never a column here (ADR-046).
--
-- `hub.sprint` is a sprint of a stored board of mode `scrum`: its number on the board (1, 2, ... in the order of
-- creation, at most 2000, `agent_hub.workplan.store.STORED_SPRINTS`), its state - `planned`, `active` or `closed` -, its
-- days (`start_date`, `end_date`: UTC days, invariant 15; a planned sprint may have none, an active or closed one has
-- both), who started and completed it and when, and its archive mark (only a planned sprint is archived; a closed
-- sprint stays for the reports). A board has at most one active sprint (`sprint_active`). Nothing is deleted (E-66):
-- the history trigger `sprint_history` keeps every overwritten row.
--
-- `task.sprint_id` is the sprint a task is in, NULL for none (the backlog); `task.points` its story points, a whole
-- number from 0 to 999 (`agent_hub.workplan.store.POINTS_MAX`, the one bound of the route, the contract `story_points`
-- and the agent tool; a test compares them), NULL without an estimate. Existing tasks take NULL in both, which needs no
-- rewrite of their rows.
--
-- `board.estimate_unit` is the unit every figure of the board, its backlog and its sprints counts in: `points`, `time`
-- (the remaining estimate of a task, else its original one, in seconds) or `tasks` (the number of tasks). Existing
-- boards take `tasks`, a constant default that needs no rewrite of their rows.
--
-- Cost: the two ADD COLUMN of hub.task take its ACCESS EXCLUSIVE lock for the rest of the transaction of the pending
-- migrations (no read or write of a task until its commit). Neither rewrites a row (NULL, no default); the CHECK of
-- `points` reads every row once (24.6 to 31.5 ms at 200,000 tasks) and the foreign key of `sprint_id` checks nothing
-- on a column of NULLs (0.9 to 3.7 ms), measured three times each by #1393 on a work VM with PostgreSQL 16; the
-- rest of this file touches no row of hub.task. Its two indexes are built without that lock, concurrently, after the
-- transaction (`20261216170512_sprint_task_indexes`). A deploy holds the tasks for these milliseconds plus what the
-- other pending migrations of the same transaction take.
--
-- The trigger `task_tree_sprint` keeps a task's sprint valid for every writer - this release, the previous hub code
-- during a rollout and after a rollback (invariant 6) - and whatever the feature switch says (invariant 10); it runs
-- after `task_tree` (triggers of one event fire in the order of their names), so it reads the topic `task_tree` gave a
-- sub-task:
--
-- 1. an epic is in no sprint;
-- 2. a sub-task is in the sprint its parent is in while that sprint is planned or active and not archived, else in
--    none (ADR-906 section 4: a parent and its sub-tasks are one unit) - except a sub-task in a closed sprint: a
--    completed one keeps it, a reopened one leaves it for the backlog and joins its parent's sprint only with a later
--    write of its sprint, its parent or its type, which takes the organization's lock of its sprints and checks the
--    capacity;
-- 3. a task whose topic is not the topic of its sprint's board leaves the sprint (a move to another topic, also by the
--    previous code, which knows no sprint);
-- 4. no task enters a closed or an archived sprint (`task_sprint_closed`, the guard of last resort: the routes refuse it
--    before).
--
-- It fires only on a write that names one of its columns, so a write of the person or any other field takes nothing
-- new.
--
-- The trigger `task_reopen_sprint` keeps the other half of ADR-906 section 4 for every writer: completing a sprint
-- leaves no open task in it, so a closed sprint holds only completed tasks, and a task reopened there - its category
-- leaves `completed`, by its status, its workflow status, a prompt that reopens it or any other write - leaves the
-- sprint: an open task stands in the backlog, a sub-task too (rule 2), so a reopen, which takes no lock of the sprints,
-- never fills a sprint. It runs after the row is written, because the category is the work of the triggers `task_status` and
-- `task_workflow_status`, which run before it whatever the write names; its condition is read from the row, so a
-- write that reopens nothing calls no function. The earlier sprint stays in the task's history (`task_history_sprint`).
--
-- The capacity of a sprint (`agent_hub.workplan.store.CAPACITY`) is the routes' check under the
-- organization's lock of its sprints, never the trigger's: the previous code never puts a task into a sprint, and a
-- trigger that refused what it writes would break invariant 6.

ALTER TABLE hub.board ADD COLUMN estimate_unit text NOT NULL DEFAULT 'tasks'
  CONSTRAINT board_estimate_unit CHECK (estimate_unit IN ('points', 'time', 'tasks'));

CREATE TABLE hub.sprint (
  id           uuid        PRIMARY KEY,
  org_id       uuid        NOT NULL,
  board_id     uuid        NOT NULL REFERENCES hub.board (id),
  number       integer     NOT NULL CONSTRAINT sprint_number_range CHECK (number BETWEEN 1 AND 2000),
  state        text        NOT NULL DEFAULT 'planned'
    CONSTRAINT sprint_state_code CHECK (state IN ('planned', 'active', 'closed')),
  start_date   date        NULL,
  end_date     date        NULL,
  started_at   timestamptz NULL,
  started_by   uuid        NULL,
  completed_at timestamptz NULL,
  completed_by uuid        NULL,
  created_by   uuid        NOT NULL,
  created_at   timestamptz NOT NULL,
  archived_at  timestamptz NULL,
  archived_by  uuid        NULL,
  CONSTRAINT sprint_days CHECK (
    (start_date IS NULL) = (end_date IS NULL)
    AND (start_date IS NULL OR (start_date <= end_date AND end_date - start_date < 366
      AND start_date >= DATE '1900-01-01' AND end_date < DATE '3000-01-01'))
  ),
  CONSTRAINT sprint_state_times CHECK (
    (state = 'planned' AND started_at IS NULL AND started_by IS NULL AND completed_at IS NULL AND completed_by IS NULL)
    OR (state = 'active' AND started_at IS NOT NULL AND started_by IS NOT NULL AND start_date IS NOT NULL
      AND completed_at IS NULL AND completed_by IS NULL)
    OR (state = 'closed' AND started_at IS NOT NULL AND started_by IS NOT NULL AND start_date IS NOT NULL
      AND completed_at IS NOT NULL AND completed_by IS NOT NULL)
  ),
  CONSTRAINT sprint_archived CHECK (
    (archived_at IS NULL) = (archived_by IS NULL) AND (archived_at IS NULL OR state = 'planned')
  )
);
CREATE UNIQUE INDEX sprint_number ON hub.sprint (board_id, number);
CREATE UNIQUE INDEX sprint_active ON hub.sprint (board_id) WHERE state = 'active';

ALTER TABLE hub.task ADD COLUMN sprint_id uuid NULL REFERENCES hub.sprint (id);
ALTER TABLE hub.task ADD COLUMN points integer NULL CONSTRAINT task_points CHECK (points BETWEEN 0 AND 999);
-- the indexes of the tasks of a sprint and of a topic's backlog: `20261216170512_sprint_task_indexes`, concurrently

CREATE FUNCTION hub.task_tree_sprint() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  own text;
  held record;
  followed uuid;
BEGIN
  own := hub.task_level(NEW.issue_type, NEW.type_id);
  IF own = 'epic' THEN
    NEW.sprint_id := NULL;
    RETURN NEW;
  END IF;
  IF own = 'subtask' AND NEW.parent_id IS NOT NULL THEN
    IF EXISTS (SELECT 1 FROM hub.sprint s WHERE s.id = OLD.sprint_id AND s.state = 'closed') THEN
      -- a completed sub-task keeps its closed sprint; a reopened one leaves it for the backlog (rule 2)
      NEW.sprint_id := CASE WHEN NEW.status = 'completed' THEN OLD.sprint_id END;
    ELSE
      SELECT s.id INTO followed FROM hub.task p JOIN hub.sprint s ON s.id = p.sprint_id
        WHERE p.id = NEW.parent_id AND s.state IN ('planned', 'active') AND s.archived_at IS NULL;
      NEW.sprint_id := followed;
    END IF;
  END IF;
  IF NEW.sprint_id IS NOT NULL THEN
    SELECT s.state, s.archived_at, b.topic_id INTO held
      FROM hub.sprint s JOIN hub.board b ON b.id = s.board_id WHERE s.id = NEW.sprint_id;
    IF held.topic_id IS DISTINCT FROM NEW.topic_id THEN
      NEW.sprint_id := NULL;
    ELSIF NEW.sprint_id IS DISTINCT FROM OLD.sprint_id AND (held.state = 'closed' OR held.archived_at IS NOT NULL) THEN
      RAISE EXCEPTION 'no task enters a closed or archived sprint'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'task_sprint_closed';
    END IF;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_tree_sprint() FROM PUBLIC;
CREATE TRIGGER task_tree_sprint BEFORE UPDATE OF sprint_id, parent_id, issue_type, type_id, topic_id
  ON hub.task FOR EACH ROW EXECUTE FUNCTION hub.task_tree_sprint();
ALTER TABLE hub.task ENABLE ALWAYS TRIGGER task_tree_sprint;

CREATE FUNCTION hub.task_reopen_sprint() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM hub.sprint s WHERE s.id = NEW.sprint_id AND s.state = 'closed') THEN
    UPDATE hub.task SET sprint_id = NULL WHERE id = NEW.id;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.task_reopen_sprint() FROM PUBLIC;
CREATE TRIGGER task_reopen_sprint AFTER UPDATE ON hub.task FOR EACH ROW
  WHEN (OLD.status = 'completed' AND NEW.status <> 'completed' AND NEW.sprint_id IS NOT NULL)
  EXECUTE FUNCTION hub.task_reopen_sprint();
ALTER TABLE hub.task ENABLE ALWAYS TRIGGER task_reopen_sprint;

CREATE TRIGGER sprint_history AFTER UPDATE OR DELETE ON hub.sprint
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER task_history_sprint AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN (OLD.sprint_id IS DISTINCT FROM NEW.sprint_id OR OLD.points IS DISTINCT FROM NEW.points)
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'sprint_id,points', '');

REVOKE ALL ON hub.sprint FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.sprint TO {writer};
