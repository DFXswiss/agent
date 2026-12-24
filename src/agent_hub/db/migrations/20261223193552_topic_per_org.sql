-- 20261223193552_topic_per_org: a topic's workflow, types and keys are keyed by its organization and topic, since a topic ref is unique only within its organization (first stage)
-- requires: 20261214072649_boards
--
-- A topic ref is the `ref` of a sealed org-scope `topic.profile` event; the browser creates it, and a member of another
-- organization may write a topic with the same ref in their own organization (ADR-906 section 1, "A topic's
-- identity"). So everything the hub holds about a topic is keyed and read by its organization and its ref:
-- - `hub.topic_workflow` gets the unique index `topic_workflow_org_topic (org_id, topic_id)`, which every read and the
--   upsert of the new code use; its key by `topic_id` alone stays for this stage (below);
-- - `hub.topic_type` once per `(org_id, topic_id, type)` (the index `topic_type_one` named no organization);
-- - `hub.topic_key_counter` by `(org_id, topic_id)` and `hub.task_key` by `(org_id, topic_id, number)`, and the trigger
--   `task_key_assign` numbers a task from the counter of its own organization's topic only;
-- - the trigger `task_workflow_status` keeps a task's `status_id` only for a status of the workflow its own
--   organization's topic uses, and `hub.board_status_key` reads the topic's row of the status's organization;
-- - the index `board_org_topic` serves the reads of a topic's boards by organization and topic.
--
-- Two stages (ADR-906 section 12, invariant 6: the previous hub release writes into this schema during a rollout and
-- after a rollback, and its writes stay valid). The previous release upserts a topic's row of `hub.topic_workflow`
-- `ON CONFLICT (topic_id)`, which needs a unique key by `topic_id` alone; so this stage keeps the primary key
-- `topic_workflow_pkey (topic_id)`, and a ref keeps one row of that table: the new code answers a change of the
-- workflow of a topic whose ref another organization's row holds `409 conflict` with `detail.reason` `in_use`, the one
-- refusal of this stage. A later migration, in a release after the first release that ships this one, makes
-- `(org_id, topic_id)` the key and drops the key by `topic_id`; then the refusal goes. Every other statement of the
-- previous release fits the new keys as they are (none of them names a conflict target).
--
-- The previous release's writes are never refused; what such a write would leave invalid is repaired by the guards
-- of this schema, for every writer:
-- - `topic_workflow_own`: a topic's row names a workflow of its own organization only - a new row naming another
--   one's holds the default workflow with an empty mapping, and the previous release's upsert through another
--   organization's topic with the same ref leaves the row it lands on as it was;
-- - `board_column_status_own`: a board's map row naming a status of another organization ends at once;
-- - the triggers `task_workflow_status` and `task_key_assign` above.
--
-- Rows an earlier request wrote across organizations are repaired, never deleted (rule E-66), by `hub.topic_org_repair()`;
-- every overwritten value is kept in `hub.row_history` by the tables' history triggers:
-- - a topic whose row names a workflow of another organization goes back to the built-in default workflow with an
--   empty mapping (the row of the first organization that a second one overwrote; the first organization gives its
--   topic its workflow again);
-- - a task that holds a status of another organization's workflow holds the default status of its category;
-- - a live row of a board's map that names a status of another organization's workflow ends;
-- - an open key of a task numbered from another organization's counter ends (its topic has no counter in the task's
--   organization); it keeps resolving as an ended key in the task's organization only, and a later start of the
--   topic's keys there numbers after it (`agent_hub.workitems.store.start_keys`).
-- This migration runs the repair once. A transaction of the previous release that ran the replaced trigger functions
-- or wrote such a row before this migration commits may commit after the repair's snapshot; the job
-- `workflows.topic_repair` (`agent_hub.workflows.topic_repair`) notes the transactions that hold a lock on the tables
-- such a writer touches, waits without a lock until each of them has ended, runs the repair once more and records it
-- in `hub.topic_org_handover`. Every statement that starts after this migration commits runs the new functions and
-- guards. The keys and indexes are built last, so their locks are held only until the commit.
-- No row can break the new keys: each of them holds the old one, which was unique already.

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

CREATE FUNCTION hub.topic_workflow_own() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- a topic's row names a workflow of its own organization only (a topic ref is unique only within it)
  IF NEW.workflow_id IS NOT NULL AND NOT EXISTS (
    SELECT 1 FROM hub.workflow f WHERE f.id = NEW.workflow_id AND f.org_id = NEW.org_id
  ) THEN
    IF TG_OP = 'UPDATE' THEN
      -- the previous hub code's upsert by the ref alone, through another organization's topic with the same ref,
      -- landed on this row: the row stays as it was
      RETURN OLD;
    END IF;
    NEW.workflow_id := NULL;
    NEW.mapping := '{{}}';
  END IF;
  RETURN NEW;
END
$$;

CREATE FUNCTION hub.board_column_status_own() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- a board's map shows statuses of its own organization only: a row naming another one's ends at once
  IF NEW.status_id IS NOT NULL AND NEW.ended_at IS NULL AND NOT EXISTS (
    SELECT 1 FROM hub.workflow_status s WHERE s.id = NEW.status_id AND s.org_id = NEW.org_id
  ) THEN
    NEW.ended_at := NEW.added_at;
  END IF;
  RETURN NEW;
END
$$;

CREATE FUNCTION hub.topic_org_repair() RETURNS bigint LANGUAGE plpgsql AS $$
DECLARE
  changed bigint;
  total bigint := 0;
BEGIN
  UPDATE hub.topic_workflow w SET workflow_id = NULL, mapping = '{{}}'
    FROM hub.workflow f WHERE f.id = w.workflow_id AND f.org_id <> w.org_id;
  GET DIAGNOSTICS changed = ROW_COUNT;
  total := total + changed;
  UPDATE hub.task t SET status_id = NULL
    FROM hub.workflow_status s WHERE s.id = t.status_id AND s.org_id <> t.org_id;
  GET DIAGNOSTICS changed = ROW_COUNT;
  total := total + changed;
  UPDATE hub.board_column_status c SET ended_at = date_trunc('milliseconds', now())
    FROM hub.workflow_status s WHERE s.id = c.status_id AND s.org_id <> c.org_id AND c.ended_at IS NULL;
  GET DIAGNOSTICS changed = ROW_COUNT;
  total := total + changed;
  UPDATE hub.task_key k SET ended_at = date_trunc('milliseconds', now())
    WHERE k.ended_at IS NULL AND NOT EXISTS (
      SELECT 1 FROM hub.topic_key_counter c WHERE c.org_id = k.org_id AND c.topic_id = k.topic_id
    );
  GET DIAGNOSTICS changed = ROW_COUNT;
  RETURN total + changed;
END
$$;

CREATE TABLE hub.topic_org_handover (
  id smallint PRIMARY KEY CHECK (id = 1),
  waiting text[] NULL,
  noted_at timestamptz NULL,
  repaired_at timestamptz NULL,
  repaired bigint NOT NULL DEFAULT 0 CHECK (repaired >= 0),
  CONSTRAINT topic_org_handover_noted CHECK ((waiting IS NULL) = (noted_at IS NULL)),
  CONSTRAINT topic_org_handover_order CHECK (repaired_at IS NULL OR noted_at IS NOT NULL)
);
INSERT INTO hub.topic_org_handover (id) VALUES (1);
GRANT SELECT, UPDATE ON hub.topic_org_handover TO {writer};

SELECT hub.topic_org_repair();

ALTER TABLE hub.topic_key_counter DROP CONSTRAINT topic_key_counter_pkey, ADD PRIMARY KEY (org_id, topic_id);
ALTER TABLE hub.task_key DROP CONSTRAINT task_key_pkey, ADD PRIMARY KEY (org_id, topic_id, number);
CREATE UNIQUE INDEX topic_workflow_org_topic ON hub.topic_workflow (org_id, topic_id);
DROP INDEX hub.topic_type_one;
CREATE UNIQUE INDEX topic_type_one ON hub.topic_type
  (org_id, topic_id, issue_type, COALESCE(type_id, '00000000-0000-0000-0000-000000000000'::uuid));
CREATE INDEX board_org_topic ON hub.board (org_id, topic_id, position, id);
CREATE TRIGGER topic_workflow_own BEFORE INSERT OR UPDATE ON hub.topic_workflow
  FOR EACH ROW EXECUTE FUNCTION hub.topic_workflow_own();
CREATE TRIGGER board_column_status_own BEFORE INSERT ON hub.board_column_status
  FOR EACH ROW EXECUTE FUNCTION hub.board_column_status_own();
