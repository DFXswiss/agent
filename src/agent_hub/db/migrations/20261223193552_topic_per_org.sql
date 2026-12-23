-- 20261223193552_topic_per_org: a topic's workflow, types and keys are keyed by its organization and topic, since a topic ref is unique only within its organization
-- requires: 20261214072649_boards
--
-- A topic ref is the `ref` of a sealed org-scope `topic.profile` event; the browser creates it, and a member of another
-- organization may write a topic with the same ref in their own organization (ADR-906 section 1, "A topic's
-- identity"). The hub never refuses a ref another organization uses: that would tell one organization that another
-- uses it. So everything the hub holds about a topic is keyed by its organization and its ref:
-- - `hub.topic_workflow` by `(org_id, topic_id)` (it was keyed by `topic_id` alone: a second organization's `PUT` of
--   its topic's workflow overwrote the row of the first, and its reads answered from it);
-- - `hub.topic_type` once per `(org_id, topic_id, type)` (the index `topic_type_one` named no organization);
-- - `hub.topic_key_counter` by `(org_id, topic_id)` and `hub.task_key` by `(org_id, topic_id, number)`, and the trigger
--   `task_key_assign` numbers a task from the counter of its own organization's topic only;
-- - the trigger `task_workflow_status` keeps a task's `status_id` only for a status of the workflow its own
--   organization's topic uses, and `hub.board_status_key` reads the topic's row of the status's organization.
-- The new unique index `topic_type_one` serves the reads of a topic's types, the new index `board_org_topic` the reads
-- of a topic's boards, both by organization and topic; the indexes by topic alone stay for the previous hub code.
--
-- Rows an earlier request wrote across organizations are repaired, never deleted (rule E-66); every overwritten value
-- is kept in `hub.row_history` by the tables' history triggers:
-- - a topic whose row names a workflow of another organization goes back to the built-in default workflow with an
--   empty mapping (the row of the first organization that a second one overwrote; the first organization gives its
--   topic its workflow again);
-- - a task that holds a status of another organization's workflow holds the default status of its category;
-- - a live row of a board's map that names a status of another organization's workflow ends;
-- - an open key of a task numbered from another organization's counter ends (its topic has no counter in the task's
--   organization); it keeps resolving as an ended key in the task's organization only.
-- No row can break the new keys: each of them holds the old one, which was unique already.
--
-- The previous hub code during a rollout and after a rollback writes a topic's workflow with `ON CONFLICT (topic_id)`,
-- which this schema no longer has a constraint for: its `PUT /v1/orgs/{org}/topics/{topic}/workflow` fails until the
-- new code runs (work management is behind its feature switch); every other write of the previous code fits.

UPDATE hub.topic_workflow w SET workflow_id = NULL, mapping = '{{}}'
  FROM hub.workflow f WHERE f.id = w.workflow_id AND f.org_id <> w.org_id;
UPDATE hub.task t SET status_id = NULL
  FROM hub.workflow_status s WHERE s.id = t.status_id AND s.org_id <> t.org_id;
UPDATE hub.board_column_status c SET ended_at = date_trunc('milliseconds', now())
  FROM hub.workflow_status s WHERE s.id = c.status_id AND s.org_id <> c.org_id AND c.ended_at IS NULL;
UPDATE hub.task_key k SET ended_at = date_trunc('milliseconds', now())
  WHERE k.ended_at IS NULL AND NOT EXISTS (
    SELECT 1 FROM hub.topic_key_counter c WHERE c.org_id = k.org_id AND c.topic_id = k.topic_id
  );

ALTER TABLE hub.topic_workflow DROP CONSTRAINT topic_workflow_pkey, ADD PRIMARY KEY (org_id, topic_id);
ALTER TABLE hub.topic_key_counter DROP CONSTRAINT topic_key_counter_pkey, ADD PRIMARY KEY (org_id, topic_id);
ALTER TABLE hub.task_key DROP CONSTRAINT task_key_pkey, ADD PRIMARY KEY (org_id, topic_id, number);
DROP INDEX hub.topic_type_one;
CREATE UNIQUE INDEX topic_type_one ON hub.topic_type
  (org_id, topic_id, issue_type, COALESCE(type_id, '00000000-0000-0000-0000-000000000000'::uuid));
CREATE INDEX board_org_topic ON hub.board (org_id, topic_id, position, id);

CREATE OR REPLACE FUNCTION hub.task_workflow_status() RETURNS trigger LANGUAGE plpgsql AS $$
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
  -- the workflow of the task's topic in the task's own organization (a topic ref is unique only within it)
  IF moved AND NEW.status_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM hub.workflow_status s JOIN hub.topic_workflow w ON w.workflow_id = s.workflow_id
    WHERE s.id = NEW.status_id AND w.org_id = NEW.org_id AND w.topic_id = NEW.topic_id AND s.category = kept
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

CREATE OR REPLACE FUNCTION hub.task_key_assign() RETURNS trigger LANGUAGE plpgsql AS $$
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
    -- the counter of the task's topic in the task's own organization (a topic ref is unique only within it)
    UPDATE hub.topic_key_counter SET last = last + 1
      WHERE org_id = NEW.org_id AND topic_id = NEW.topic_id AND last < 999999999
      RETURNING last INTO given;
    IF given IS NULL AND EXISTS (
      SELECT 1 FROM hub.topic_key_counter WHERE org_id = NEW.org_id AND topic_id = NEW.topic_id
    ) THEN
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

CREATE OR REPLACE FUNCTION hub.board_status_key(topic uuid, status uuid, category text) RETURNS text
  LANGUAGE sql STABLE AS $$
  SELECT COALESCE((
    SELECT CASE WHEN f.category_default THEN f.category ELSE f.id::text END
      FROM hub.workflow_status f
     WHERE f.id = (
       SELECT CASE WHEN s.workflow_id IS NOT DISTINCT FROM w.workflow_id
                   THEN CASE WHEN s.archived_at IS NULL THEN s.id ELSE s.move_to END
                   ELSE (w.mapping ->> s.id::text)::uuid END
         FROM hub.workflow_status s LEFT JOIN hub.topic_workflow w ON w.org_id = s.org_id AND w.topic_id = topic
        WHERE s.id = status)
  ), category)
$$;
