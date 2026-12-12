-- 20261211180655_workflows: workflows with statuses, transitions and conditions, the resolutions of an organization, the workflow of a topic and the status of a task (ADR-906 section 1)
-- requires: 20261210092540_row_history
--
-- The three status codes of a task (`task.status`, migration 0044_captured_tasks) stay and become the category of
-- its status. A status is a row of a workflow; names are sealed events of the organization (`workflow.profile`,
-- `resolution.profile`), so every table holds IDs, codes, numbers and times only (02-data-model.md section 2.4).
--
-- `workflow` is a workflow of an organization, `workflow_status` one of its statuses (a category, a position, and
-- `category_default`: exactly one default status per category, set when the workflow is created and never archived),
-- `workflow_transition` a transition between two of its statuses (`from_status_id` NULL: from every status) with its
-- condition codes. `resolution` is a resolution of the organization. `topic_workflow` names the workflow a topic
-- uses; a topic without a row, or with `workflow_id` NULL, uses the built-in default workflow, which has no rows.
--
-- `task.status_id` NULL is the default status of the task's category in the workflow of its topic - its one stored
-- form, also under the built-in default workflow - so every existing task is in a valid status without a change of
-- its data. `task.resolution_id` NULL on a completed task is the built-in resolution; on any other task it is none.
-- `task.status_at` is the time of the last status change; existing rows take the time of their newest audited
-- status change, else the time they were closed, else the time they were created.
--
-- The trigger `task_workflow_status` keeps a task's row valid for every writer - this release, the previous hub code
-- during a rollout and after a rollback, and whatever the feature switch says (ADR-906 section 12, invariants 6 and
-- 10): it only repairs the row as it would be stored. A `status_id` that is not a live, non-default status of the
-- task's category in the workflow of its topic becomes NULL, the resolution is cleared when the task is not
-- completed, and `status_at` is set on insert and on every status change the statement did not time itself.
--
-- A status that goes hands its tasks over, at most 2000 tasks per transaction: an archived status keeps who archived
-- it and the status that takes over (`archived_by`, `move_to`; NULL: the default status of its category), a topic
-- the mapping of its last change of workflow (`mapping`: status of the old workflow -> status of the new one or
-- null), so the job `workflows.moves` finishes what the request left, also after a restart.
--
-- Nothing is deleted (rule E-66): workflows, statuses, transitions and resolutions are archived (`archived_at`), and
-- every overwritten value is kept in `hub.row_history`. Every change is additive: the previous hub code starts on
-- this schema, ignores the new tables and columns, and its writes of `task.status` leave a valid row.

CREATE TABLE hub.workflow (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  version     integer     NOT NULL DEFAULT 1 CHECK (version >= 1),
  created_by  uuid        NOT NULL,
  created_at  timestamptz NOT NULL,
  archived_at timestamptz NULL,
  archived_by uuid        NULL,
  CONSTRAINT workflow_archived CHECK ((archived_at IS NULL) = (archived_by IS NULL))
);
CREATE INDEX workflow_org ON hub.workflow (org_id, id DESC);

CREATE TABLE hub.workflow_status (
  id               uuid        PRIMARY KEY,
  workflow_id      uuid        NOT NULL REFERENCES hub.workflow (id),
  org_id           uuid        NOT NULL,
  category         text        NOT NULL CHECK (category IN ('todo', 'inProgress', 'completed')),
  position         integer     NOT NULL CHECK (position >= 0),
  category_default boolean     NOT NULL DEFAULT false,
  archived_at      timestamptz NULL,
  archived_by      uuid        NULL,
  move_to          uuid        NULL REFERENCES hub.workflow_status (id),
  CONSTRAINT workflow_status_default_live CHECK (NOT (category_default AND archived_at IS NOT NULL))
);
CREATE UNIQUE INDEX workflow_status_default ON hub.workflow_status (workflow_id, category) WHERE category_default;
CREATE INDEX workflow_status_workflow ON hub.workflow_status (workflow_id, position, id);

CREATE TABLE hub.workflow_transition (
  id             uuid        PRIMARY KEY,
  workflow_id    uuid        NOT NULL REFERENCES hub.workflow (id),
  org_id         uuid        NOT NULL,
  from_status_id uuid        NULL REFERENCES hub.workflow_status (id),
  to_status_id   uuid        NOT NULL REFERENCES hub.workflow_status (id),
  conditions     jsonb       NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(conditions) = 'array'),
  position       integer     NOT NULL CHECK (position >= 0),
  archived_at    timestamptz NULL
);
CREATE UNIQUE INDEX workflow_transition_pair ON hub.workflow_transition
  (workflow_id, COALESCE(from_status_id, '00000000-0000-0000-0000-000000000000'::uuid), to_status_id)
  WHERE archived_at IS NULL;
CREATE INDEX workflow_transition_workflow ON hub.workflow_transition (workflow_id, position, id);

CREATE TABLE hub.resolution (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  position    integer     NOT NULL CHECK (position >= 0),
  created_by  uuid        NOT NULL,
  created_at  timestamptz NOT NULL,
  archived_at timestamptz NULL
);
CREATE INDEX resolution_org ON hub.resolution (org_id, position, id);

CREATE TABLE hub.topic_workflow (
  topic_id    uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  workflow_id uuid        NULL REFERENCES hub.workflow (id),
  mapping     jsonb       NOT NULL DEFAULT '{{}}' CHECK (jsonb_typeof(mapping) = 'object'),
  updated_by  uuid        NOT NULL,
  updated_at  timestamptz NOT NULL
);
CREATE INDEX topic_workflow_use ON hub.topic_workflow (org_id, workflow_id, topic_id DESC);

ALTER TABLE hub.task ADD COLUMN status_id uuid NULL REFERENCES hub.workflow_status (id);
ALTER TABLE hub.task ADD COLUMN resolution_id uuid NULL REFERENCES hub.resolution (id);
ALTER TABLE hub.task ADD COLUMN status_at timestamptz NULL;
UPDATE hub.task t SET status_at = COALESCE(
  (SELECT max(a.at) FROM hub.audit a WHERE a.task_id = t.id
    AND (a.action = 'task.close' OR (a.action = 'task.fields' AND a.detail ? 'status'))),
  t.closed_at,
  t.created_at
);
ALTER TABLE hub.task ALTER COLUMN status_at SET NOT NULL;
CREATE INDEX task_status_id ON hub.task (status_id) WHERE status_id IS NOT NULL;

CREATE FUNCTION hub.task_workflow_status() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  kept text;
  moved boolean;
BEGIN
  -- the category as the row will hold it, whichever of this trigger and `task_status` (0044) runs first
  kept := CASE WHEN NEW.state = 'closed' THEN 'completed'
                   WHEN NEW.status = 'completed' THEN 'inProgress'
                   ELSE NEW.status END;
  IF TG_OP = 'INSERT' THEN
    moved := true;
  ELSE
    moved := kept IS DISTINCT FROM OLD.status OR NEW.status_id IS DISTINCT FROM OLD.status_id
      OR NEW.topic_id IS DISTINCT FROM OLD.topic_id;
  END IF;
  IF moved AND NEW.status_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM hub.workflow_status s JOIN hub.topic_workflow w ON w.workflow_id = s.workflow_id
    WHERE s.id = NEW.status_id AND w.topic_id = NEW.topic_id AND s.category = kept
      AND NOT s.category_default AND s.archived_at IS NULL
  ) THEN
    NEW.status_id := NULL;
  END IF;
  IF kept <> 'completed' THEN
    NEW.resolution_id := NULL;
  END IF;
  IF TG_OP = 'INSERT' THEN
    NEW.status_at := COALESCE(NEW.status_at, NEW.created_at);
  ELSIF (kept IS DISTINCT FROM OLD.status OR NEW.status_id IS DISTINCT FROM OLD.status_id)
      AND NEW.status_at IS NOT DISTINCT FROM OLD.status_at THEN
    -- a writer that does not time the change itself (the previous hub code, a close, a reopening, the first
    -- prompt): the time of the state change of the same statement, else the time of the transaction
    NEW.status_at := CASE WHEN NEW.state IS DISTINCT FROM OLD.state THEN NEW.state_at
                          ELSE date_trunc('milliseconds', now()) END;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_workflow_status() FROM PUBLIC;
CREATE TRIGGER task_workflow_status BEFORE INSERT OR UPDATE ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.task_workflow_status();

CREATE TRIGGER workflow_history AFTER UPDATE OR DELETE ON hub.workflow
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER workflow_status_history AFTER UPDATE OR DELETE ON hub.workflow_status
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER workflow_transition_history AFTER UPDATE OR DELETE ON hub.workflow_transition
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER resolution_history AFTER UPDATE OR DELETE ON hub.resolution
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '');
CREATE TRIGGER topic_workflow_history AFTER UPDATE OR DELETE ON hub.topic_workflow
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'topic_id', '', '', '');
CREATE TRIGGER task_history_workflow AFTER UPDATE ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'status_id,resolution_id', '');

REVOKE ALL ON hub.workflow, hub.workflow_status, hub.workflow_transition, hub.resolution, hub.topic_workflow
  FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.workflow, hub.workflow_status, hub.workflow_transition, hub.resolution,
  hub.topic_workflow TO {writer};
