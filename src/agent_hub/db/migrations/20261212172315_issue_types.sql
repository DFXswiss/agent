-- 20261212172315_issue_types: issue types, the hierarchy of tasks in three levels and the keys of a topic (ADR-906 section 2)
-- requires: 20261211180655_workflows
--
-- Every column holds an ID, a code of a closed list, a number or a time (02-data-model.md section 2.4.7); the name of
-- an own type and the key prefix of a topic are sealed events of the organization (`type.profile`, `topic.key`).
--
-- `task.issue_type` is the type of a task: one of the built-in codes `epic`, `story`, `task`, `bug`, `subtask`, or
-- `custom` with `task.type_id` naming an own type of the organization (`hub.issue_type`: its level, its icon code and
-- its colour name). Every existing task is a `task`, which the column's default gives without a rewrite of its row.
-- `task.parent_id` is the task one level above (an epic holds standard tasks, a standard task holds sub-tasks);
-- `task.color` is the colour of an epic's badge. `hub.topic_type` lists the types a topic offers (no row: the five
-- built-in types), each hidden by a mark and never removed.
--
-- `hub.topic_key_counter` exists for a topic from the moment its keys are started and counts its numbers;
-- `hub.task_key` holds every key number a task ever had in a topic. A number is never reused: a task that leaves a
-- topic ends its key (`ended_at`), which keeps resolving to it. A key number is 1 to 999999999
-- (`agent_hub.workitems.store.KEY_NUMBER_MAX`, the same value in the contracts, the routes and the agent tool): the
-- CHECKs of both tables carry it, and the trigger `task_key_assign` refuses to number a task beyond it (the constraint
-- name `task_key_exhausted`, answered `409 conflict` with `detail.reason` `keys_exhausted`).
--
-- Three triggers keep the rows valid for every writer - this release, the previous hub code during a rollout and after
-- a rollback, and whatever the feature switch says (ADR-906 section 12, invariants 6 and 10):
-- - `task_tree` (BEFORE) guards the hierarchy - a parent of the same workgroup exactly one level above, a sub-task
--   always under a parent, no level change that its children or its parent would not fit - and repairs what follows
--   from it: a sub-task has the topic of its parent, a colour stays only on an epic; a change of a parent, a level or
--   a topic first takes the workgroup's advisory lock of its trees (a tree lives in one workgroup), so concurrent
--   changes are judged one after the other against what the earlier one committed (step 1 of the one lock order,
--   `agent_hub.workitems.store.LOCK_ORDER`; the routes of this release hold it already);
-- - `task_subtask_topic` (AFTER UPDATE OF topic_id) gives the sub-tasks of a moved task its topic;
-- - `task_key_assign` (AFTER INSERT OR UPDATE OF topic_id) ends the open key of a task that leaves its topic and gives
--   it the next number of a topic with keys, under the organization's lock of its keys, which every start of keys
--   takes first, so no task of a started topic is left without a key (step 2 of `LOCK_ORDER`; the fields route and
--   the create of a task with a topic hold it already, before their audit row).
-- History triggers keep every overwritten value of the new tables and columns (below).
-- The previous hub code writes none of the new columns; its inserts take the defaults and its topic moves are
-- repaired by these triggers. Nothing is deleted (rule E-66): an own type is archived, a type a topic offers is
-- hidden, a key is ended, and every overwritten value is kept in `hub.row_history`.

CREATE TABLE hub.issue_type (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  level       text        NOT NULL CHECK (level IN ('epic', 'standard', 'subtask')),
  icon        text        NOT NULL CHECK (icon IN ('epic', 'story', 'task', 'bug', 'subtask', 'feature',
                            'improvement', 'spike', 'research', 'incident', 'risk', 'question', 'chore', 'test',
                            'documentation', 'design')),
  color       text        NULL CHECK (color IN ('gray', 'red', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink')),
  created_by  uuid        NOT NULL,
  created_at  timestamptz NOT NULL,
  archived_at timestamptz NULL
);
CREATE INDEX issue_type_org ON hub.issue_type (org_id, id DESC);

CREATE TABLE hub.topic_type (
  id         uuid        PRIMARY KEY,
  topic_id   uuid        NOT NULL,
  org_id     uuid        NOT NULL,
  issue_type text        NOT NULL CHECK (issue_type IN ('epic', 'story', 'task', 'bug', 'subtask', 'custom')),
  type_id    uuid        NULL REFERENCES hub.issue_type (id),
  position   integer     NOT NULL CHECK (position >= 0),
  hidden_at  timestamptz NULL,
  CONSTRAINT topic_type_custom CHECK ((issue_type = 'custom') = (type_id IS NOT NULL))
);
CREATE UNIQUE INDEX topic_type_one ON hub.topic_type
  (topic_id, issue_type, COALESCE(type_id, '00000000-0000-0000-0000-000000000000'::uuid));
CREATE INDEX topic_type_topic ON hub.topic_type (topic_id, position, id);

CREATE TABLE hub.topic_key_counter (
  topic_id   uuid        PRIMARY KEY,
  org_id     uuid        NOT NULL,
  last       bigint      NOT NULL DEFAULT 0 CHECK (last BETWEEN 0 AND 999999999),
  adopted    integer     NOT NULL DEFAULT 0 CHECK (adopted >= 0),
  started_by uuid        NOT NULL,
  started_at timestamptz NOT NULL
);
CREATE INDEX topic_key_counter_org ON hub.topic_key_counter (org_id, topic_id DESC);

CREATE TABLE hub.task_key (
  topic_id    uuid        NOT NULL,
  number      bigint      NOT NULL CHECK (number BETWEEN 1 AND 999999999),
  task_id     uuid        NOT NULL REFERENCES hub.task (id),
  org_id      uuid        NOT NULL,
  assigned_at timestamptz NOT NULL,
  ended_at    timestamptz NULL,
  PRIMARY KEY (topic_id, number)
);
CREATE UNIQUE INDEX task_key_open ON hub.task_key (task_id) WHERE ended_at IS NULL;
CREATE INDEX task_key_task ON hub.task_key (task_id, assigned_at);

ALTER TABLE hub.task ADD COLUMN issue_type text NOT NULL DEFAULT 'task'
  CHECK (issue_type IN ('epic', 'story', 'task', 'bug', 'subtask', 'custom'));
ALTER TABLE hub.task ADD COLUMN type_id uuid NULL REFERENCES hub.issue_type (id);
ALTER TABLE hub.task ADD COLUMN parent_id uuid NULL REFERENCES hub.task (id);
ALTER TABLE hub.task ADD COLUMN color text NULL
  CHECK (color IN ('gray', 'red', 'orange', 'yellow', 'green', 'blue', 'purple', 'pink'));
ALTER TABLE hub.task ADD CONSTRAINT task_type_custom CHECK ((issue_type = 'custom') = (type_id IS NOT NULL));
CREATE INDEX task_parent ON hub.task (parent_id, created_at DESC, id DESC) WHERE parent_id IS NOT NULL;
CREATE INDEX task_type_id ON hub.task (type_id) WHERE type_id IS NOT NULL;

CREATE FUNCTION hub.task_level(issue_type text, type_id uuid) RETURNS text LANGUAGE sql STABLE AS $$
  SELECT CASE issue_type
    WHEN 'epic' THEN 'epic'
    WHEN 'subtask' THEN 'subtask'
    WHEN 'custom' THEN (SELECT o.level FROM hub.issue_type o WHERE o.id = type_id)
    ELSE 'standard' END
$$;
REVOKE ALL ON FUNCTION hub.task_level(text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.task_level(text, uuid) TO {writer};

CREATE FUNCTION hub.task_tree() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  own text;
  above record;
  judged boolean;
BEGIN
  IF TG_OP = 'INSERT' THEN
    judged := NEW.parent_id IS NOT NULL;
  ELSE
    judged := NEW.parent_id IS DISTINCT FROM OLD.parent_id OR NEW.issue_type IS DISTINCT FROM OLD.issue_type
      OR NEW.type_id IS DISTINCT FROM OLD.type_id OR NEW.topic_id IS DISTINCT FROM OLD.topic_id;
  END IF;
  IF judged THEN
    -- the workgroup's lock of its trees (`agent_hub.workitems.store.TREE_LOCK`): every change of a parent, a level
    -- or a topic of a workgroup runs wholly before or after every other one, and each statement below reads the rows
    -- as the change before it left them (READ COMMITTED), so no two changes can together build a cycle, a fourth
    -- level, a story under a story, a parent with children of the wrong level or a sub-task on another topic
    PERFORM pg_advisory_xact_lock(906003, hashtext(NEW.wg_id::text));
  END IF;
  own := hub.task_level(NEW.issue_type, NEW.type_id);
  IF own IS DISTINCT FROM 'epic' THEN
    NEW.color := NULL;
  END IF;
  IF NEW.parent_id IS NOT NULL THEN
    SELECT p.wg_id, p.topic_id, hub.task_level(p.issue_type, p.type_id) AS level INTO above
      FROM hub.task p WHERE p.id = NEW.parent_id;
    IF NOT FOUND THEN
      -- a parent inserted later by the same statement (the restore of a backup inserts every task of an organization
      -- in one statement, in the order of their IDs): its foreign key is checked at the end of the statement, and the
      -- rows of a backup were valid when they were exported
      RETURN NEW;
    END IF;
    IF above.wg_id IS DISTINCT FROM NEW.wg_id THEN
      RAISE EXCEPTION 'a parent lives in the workgroup of its children'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'task_tree_workgroup';
    END IF;
    IF NOT ((above.level = 'epic' AND own = 'standard') OR (above.level = 'standard' AND own = 'subtask')) THEN
      RAISE EXCEPTION 'a parent is exactly one level above its child'
        USING ERRCODE = 'check_violation', CONSTRAINT = 'task_tree_level';
    END IF;
    IF own = 'subtask' THEN
      NEW.topic_id := above.topic_id;
    END IF;
  ELSIF own = 'subtask' THEN
    RAISE EXCEPTION 'a sub-task has a parent' USING ERRCODE = 'check_violation', CONSTRAINT = 'task_tree_level';
  END IF;
  IF TG_OP = 'UPDATE' AND own IS DISTINCT FROM hub.task_level(OLD.issue_type, OLD.type_id) AND EXISTS (
    SELECT 1 FROM hub.task c WHERE c.parent_id = NEW.id
  ) THEN
    RAISE EXCEPTION 'a task with children keeps its level'
      USING ERRCODE = 'check_violation', CONSTRAINT = 'task_tree_level';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_tree() FROM PUBLIC;
CREATE TRIGGER task_tree BEFORE INSERT OR UPDATE OF parent_id, issue_type, type_id, topic_id, wg_id, color
  ON hub.task FOR EACH ROW EXECUTE FUNCTION hub.task_tree();

CREATE FUNCTION hub.task_subtask_topic() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.topic_id IS DISTINCT FROM OLD.topic_id THEN
    UPDATE hub.task SET topic_id = NEW.topic_id
      WHERE parent_id = NEW.id AND issue_type IN ('subtask', 'custom')
        AND hub.task_level(issue_type, type_id) = 'subtask' AND topic_id IS DISTINCT FROM NEW.topic_id;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.task_subtask_topic() FROM PUBLIC;
CREATE TRIGGER task_subtask_topic AFTER UPDATE OF topic_id ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.task_subtask_topic();

CREATE FUNCTION hub.task_key_assign() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  given bigint;
BEGIN
  IF (TG_OP = 'UPDATE' AND NEW.topic_id IS NOT DISTINCT FROM OLD.topic_id)
      OR (TG_OP = 'INSERT' AND NEW.topic_id IS NULL) THEN
    RETURN NULL;
  END IF;
  -- the organization's lock of its keys, which every start of keys takes first (`agent_hub.workitems.store.KEY_LOCK`):
  -- a start and an insert or a move run one wholly before the other, so no task of a started topic stays unnumbered
  PERFORM pg_advisory_xact_lock(906002, hashtext(NEW.org_id::text));
  UPDATE hub.task_key SET ended_at = date_trunc('milliseconds', now())
    WHERE task_id = NEW.id AND ended_at IS NULL AND topic_id IS DISTINCT FROM NEW.topic_id;
  IF NEW.topic_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM hub.task_key WHERE task_id = NEW.id AND ended_at IS NULL
  ) THEN
    UPDATE hub.topic_key_counter SET last = last + 1 WHERE topic_id = NEW.topic_id AND last < 999999999
      RETURNING last INTO given;
    IF given IS NULL AND EXISTS (SELECT 1 FROM hub.topic_key_counter WHERE topic_id = NEW.topic_id) THEN
      -- the topic's numbers reached the highest key number (`agent_hub.workitems.store.KEY_NUMBER_MAX`): no task enters
      -- it unnumbered and none gets a number beyond it; the route answers `409 conflict`, `keys_exhausted`
      RAISE EXCEPTION 'the keys of topic % are exhausted', NEW.topic_id
        USING ERRCODE = 'check_violation', CONSTRAINT = 'task_key_exhausted';
    END IF;
    IF given IS NOT NULL THEN
      INSERT INTO hub.task_key (topic_id, number, task_id, org_id, assigned_at)
        VALUES (NEW.topic_id, given, NEW.id, NEW.org_id, date_trunc('milliseconds', now()));
    END IF;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.task_key_assign() FROM PUBLIC;
CREATE TRIGGER task_key_assign AFTER INSERT OR UPDATE OF topic_id ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.task_key_assign();

CREATE TRIGGER issue_type_history AFTER UPDATE OR DELETE ON hub.issue_type
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER topic_type_history AFTER UPDATE OR DELETE ON hub.topic_type
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER task_key_history AFTER UPDATE OR DELETE ON hub.task_key
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'topic_id,number', '', '', '');
CREATE TRIGGER task_history_tree AFTER UPDATE ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'issue_type,type_id,parent_id,color,topic_id', '');

REVOKE ALL ON hub.issue_type, hub.topic_type, hub.topic_key_counter, hub.task_key FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.issue_type, hub.topic_type, hub.topic_key_counter, hub.task_key TO {writer};
