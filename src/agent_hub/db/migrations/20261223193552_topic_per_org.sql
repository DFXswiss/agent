-- 20261223193552_topic_per_org: a topic's workflow, types and keys are keyed by its organization and topic, since a topic ref is unique only within its organization
-- requires: 20261214072649_boards
--
-- A topic ref is the `ref` of a sealed org-scope `topic.profile` event; the browser creates it, and a member of another
-- organization may write a topic with the same ref in their own organization (ADR-906 section 1, "A topic's
-- identity"). So everything the hub holds about a topic is keyed and read by its organization and its ref, in one cut:
-- - `hub.topic_workflow` gets the primary key `(org_id, topic_id)` instead of `(topic_id)`;
-- - `hub.topic_type` once per `(org_id, topic_id, type)` (the unique index `topic_type_one` named no organization);
-- - `hub.topic_key_counter` by `(org_id, topic_id)` and `hub.task_key` by `(org_id, topic_id, number)`, and the trigger
--   `task_key_assign` numbers a task from the counter of its own organization's topic only;
-- - the trigger `task_workflow_status` keeps a task's `status_id` only for a status of the workflow its own
--   organization's topic uses, and `hub.board_status_key` reads the topic's row of the status's organization;
-- - the index `board_org_topic` serves the reads of a topic's boards by organization and topic.
--
-- No row is changed, moved or deleted (rule E-66). Before a key changes, the migration counts the rows that more than
-- one organization shares under the old keys and, if it finds one, fails with the tables and their counts (SQLSTATE
-- `HM001`, which `agent-hub migrate` prints as `failed migrate: <message>`), so a person decides about such rows
-- instead of the migration losing them or giving them to one organization; its transaction then changes nothing.
-- A row is shared when:
-- - its ref holds rows of more than one organization in `hub.topic_workflow`, `hub.topic_type`,
--   `hub.topic_key_counter` or `hub.task_key` (the old keys made them one topic: a write through one organization's
--   topic reached the other's rows, and a task of one was numbered from the other's counter);
-- - a row of `hub.topic_workflow` names a workflow, or in its mapping a status, of another organization;
-- - a row of `hub.topic_type` names an own type of another organization;
-- - a task holds a status of another organization's workflow, or a live row of `hub.board_column_status` names one
--   (the old trigger and the old reads took the shared row's workflow for every organization's topic with the ref).
-- Without such rows every row keeps its organization, and the new keys hold: each of them holds the old one, which was
-- unique already.
--
-- The previous hub release upserts a topic's row `ON CONFLICT (topic_id)` and reads a topic's rows by the ref alone;
-- this cut does not keep those writes valid during the rollout and after a rollback (the exception to invariant 6 that
-- ADR-906 section 1 records for these four tables and this one transition). The routes that run them are behind the
-- feature switch `work_management` (src/agent_hub/features.json): where it is off when this release arrives, nobody
-- reaches them during the rollout or after a rollback.

DO $$
DECLARE
  refs uuid[];
  counted bigint;
  shared text := '';
BEGIN
  -- the refs whose rows of the four tables belong to more than one organization
  SELECT array_agg(topic_id) INTO refs FROM (
    SELECT topic_id FROM (
      SELECT topic_id, org_id FROM hub.topic_workflow
      UNION SELECT topic_id, org_id FROM hub.topic_type
      UNION SELECT topic_id, org_id FROM hub.topic_key_counter
      UNION SELECT topic_id, org_id FROM hub.task_key
    ) used GROUP BY topic_id HAVING count(*) > 1
  ) found;
  SELECT count(*) INTO counted FROM hub.topic_workflow w
   WHERE w.topic_id = ANY(refs)
      OR EXISTS (SELECT 1 FROM hub.workflow f WHERE f.id = w.workflow_id AND f.org_id <> w.org_id)
      OR EXISTS (
        SELECT 1 FROM jsonb_each_text(w.mapping) e JOIN hub.workflow_status s ON s.id::text IN (e.key, e.value)
         WHERE s.org_id <> w.org_id);
  IF counted > 0 THEN
    shared := shared || ', hub.topic_workflow ' || counted;
  END IF;
  SELECT count(*) INTO counted FROM hub.topic_type t
   WHERE t.topic_id = ANY(refs)
      OR EXISTS (SELECT 1 FROM hub.issue_type o WHERE o.id = t.type_id AND o.org_id <> t.org_id);
  IF counted > 0 THEN
    shared := shared || ', hub.topic_type ' || counted;
  END IF;
  SELECT count(*) INTO counted FROM hub.topic_key_counter c WHERE c.topic_id = ANY(refs);
  IF counted > 0 THEN
    shared := shared || ', hub.topic_key_counter ' || counted;
  END IF;
  SELECT count(*) INTO counted FROM hub.task_key k WHERE k.topic_id = ANY(refs);
  IF counted > 0 THEN
    shared := shared || ', hub.task_key ' || counted;
  END IF;
  SELECT count(*) INTO counted FROM hub.task t JOIN hub.workflow_status s ON s.id = t.status_id
   WHERE s.org_id <> t.org_id;
  IF counted > 0 THEN
    shared := shared || ', hub.task ' || counted;
  END IF;
  SELECT count(*) INTO counted FROM hub.board_column_status c JOIN hub.workflow_status s ON s.id = c.status_id
   WHERE c.ended_at IS NULL AND s.org_id <> c.org_id;
  IF counted > 0 THEN
    shared := shared || ', hub.board_column_status ' || counted;
  END IF;
  IF shared <> '' THEN
    -- the refusal of a migration (`agent_hub.db.migrate.REFUSED`): `agent-hub migrate` prints this message, which
    -- names only tables and counts
    RAISE EXCEPTION '20261223193552_topic_per_org: rows shared by more than one organization: %; no row was changed',
      substr(shared, 3) USING ERRCODE = 'HM001';
  END IF;
END
$$;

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

ALTER TABLE hub.topic_workflow DROP CONSTRAINT topic_workflow_pkey, ADD PRIMARY KEY (org_id, topic_id);
ALTER TABLE hub.topic_key_counter DROP CONSTRAINT topic_key_counter_pkey, ADD PRIMARY KEY (org_id, topic_id);
ALTER TABLE hub.task_key DROP CONSTRAINT task_key_pkey, ADD PRIMARY KEY (org_id, topic_id, number);
DROP INDEX hub.topic_type_one;
CREATE UNIQUE INDEX topic_type_one ON hub.topic_type
  (org_id, topic_id, issue_type, COALESCE(type_id, '00000000-0000-0000-0000-000000000000'::uuid));
CREATE INDEX board_org_topic ON hub.board (org_id, topic_id, position, id);
