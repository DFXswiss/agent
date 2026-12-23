-- 20261223205700_topic_move: a change of a topic's workflow or an archive records the move of its tasks, a job carries it out (V-PR2190-b)
-- requires: 20261223193552_topic_per_org
--
-- A status that goes hands its tasks over (ADR-906 section 1): the archive of a status, and another workflow for a
-- topic, move every task that holds a status that went to its final status (`agent_hub.workflows.store.final_status`).
-- Until now the request moved up to 2,000 tasks itself, each with its audit row and frame: about 1.3 s for a topic of
-- 100,000 tasks (ADR-1191, rule E-87; inventory V-PR2190-b). By the owner's standing rule (every request stays within
-- 100 ms; longer work leaves the request path and its state is answered through the Agent API) the request records
-- the move and the hub's job `workflows.moves` carries it out in small steps (`agent_hub.workflows.moves`).
--
-- `hub.topic_move` holds the move of a topic's tasks, one row per topic, written in the transaction of the change (so a
-- crash between the request and the job loses nothing): `statuses` are the statuses whose tasks of the topic are still
-- to move, `running` until the job has emptied the list (`done`), or `failed` with its `reason` after its step failed
-- five times in a row (`attempts_exhausted`). `requested_by` is the person of the last change or retry, `requested_at`
-- its time, `next_at` when the job takes the move next, `finished_at` when it ended, `moved` the tasks the job moved
-- since the move was taken up last. `generation` counts the moves of the topic (1, then one more with each change and
-- each retry): the exact identity the job's failures are checked against. `cursor_status` and `cursor` are the status
-- the job works on and the highest task ID it moved of it: its next step and the read of the tasks still to move start
-- above it, never on the index entries of the tasks moved before, which stay until the table is vacuumed. `skipped`
-- are the tasks of `cursor_status` below the cursor a step passed over because another transaction held their rows
-- (`SKIP LOCKED`, at most 100): the job takes them by their keys later, and the reads count them.
-- A new change adds its statuses to the row
-- (one running move per topic); every overwritten value is kept in `hub.row_history` (`topic_move_history`), and
-- nothing is deleted (rule E-66). IDs, codes, numbers and times only.
--
-- The rollout (ADR-906 section 12, invariant 6): the previous hub code moves its share in the request and leaves the
-- rest to its own job, which reads every task; it knows no `hub.topic_move`. So:
--
-- - every move its earlier requests left is recorded here at the migration: a topic whose tasks hold a status that is
--   no live status of the topic's workflow gets a running move of those statuses;
-- - every change it makes while it still runs beside the new code is recorded by the database itself: the trigger
--   `topic_workflow_move` records the move of a topic given another workflow (the statuses of the old workflow its
--   tasks hold), and `workflow_status_move` the move of every topic that uses a workflow and holds a task in a status
--   archived now. The new code records its moves in the request (`agent_hub.workflows.moves.record`) and says so for
--   its transaction (the setting `agent_hub.moves_recorded`), so the triggers record nothing for it, and nothing during
--   a restore (`agent_hub.restoring`). Both write the row the new code writes (one running move per topic, its statuses
--   joined, the next generation), with the time and the person the changed row names. A status the previous code
--   makes live again (a topic given its workflow back, an archive taken back) leaves the move with its cursor
--   (`topic_workflow_live_again`, `workflow_status_live_again`), as in the new code's request. While both codes run, both jobs
--   move the tasks; each takes a task's row lock and moves only a task that still holds a status that went, so no task
--   is moved twice. When the previous code is gone, the new job finishes every move without a manual step.

CREATE TABLE hub.topic_move (
  topic_id     uuid        NOT NULL,
  org_id       uuid        NOT NULL,
  statuses     uuid[]      NOT NULL DEFAULT '{}' CHECK (cardinality(statuses) <= 20000),
  requested_by uuid        NOT NULL,
  requested_at timestamptz NOT NULL,
  state        text        NOT NULL CHECK (state IN ('running', 'done', 'failed')),
  attempts     integer     NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
  next_at      timestamptz NOT NULL,
  finished_at  timestamptz NULL,
  reason       text        NULL CHECK (reason IN ('attempts_exhausted')),
  moved        bigint      NOT NULL DEFAULT 0 CHECK (moved >= 0),
  generation   bigint      NOT NULL DEFAULT 1 CHECK (generation >= 1),
  cursor_status uuid       NULL,
  cursor       uuid        NULL,
  skipped      uuid[]      NOT NULL DEFAULT '{}' CHECK (cardinality(skipped) <= 100),
  CONSTRAINT topic_move_cursor CHECK ((cursor_status IS NULL) = (cursor IS NULL)),
  CONSTRAINT topic_move_skipped CHECK (cursor IS NOT NULL OR cardinality(skipped) = 0),
  CONSTRAINT topic_move_end CHECK ((state = 'running') = (finished_at IS NULL)),
  CONSTRAINT topic_move_reason CHECK ((state = 'failed') = (reason IS NOT NULL)),
  CONSTRAINT topic_move_done CHECK (state <> 'done' OR cardinality(statuses) = 0),
  -- a topic ref is unique only within its organization (ADR-906 section 1, migration 20261223193552_topic_per_org)
  PRIMARY KEY (org_id, topic_id),
  FOREIGN KEY (org_id, topic_id) REFERENCES hub.topic_workflow (org_id, topic_id)
);

CREATE INDEX topic_move_due ON hub.topic_move (next_at, topic_id) WHERE state = 'running';

REVOKE ALL ON hub.topic_move FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.topic_move TO {writer};

CREATE TRIGGER topic_move_history AFTER UPDATE OR DELETE ON hub.topic_move
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'topic_id', '', '', '');

-- the move a change of the previous hub code leaves (the header): the topic's statuses joined, the next generation
CREATE FUNCTION hub.topic_move_record() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.moves_recorded', true) IS NOT DISTINCT FROM 'on'
     OR current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;
  END IF;
  IF TG_TABLE_NAME = 'topic_workflow' THEN
    INSERT INTO hub.topic_move (topic_id, org_id, statuses, requested_by, requested_at, state, attempts, next_at)
    SELECT NEW.topic_id, NEW.org_id, g.statuses, NEW.updated_by, NEW.updated_at, 'running', 0, NEW.updated_at
      FROM (SELECT ARRAY(
              SELECT s.id FROM hub.workflow_status s WHERE s.workflow_id = OLD.workflow_id
                 AND EXISTS (SELECT 1 FROM hub.task t WHERE t.topic_id = NEW.topic_id AND t.status_id = s.id
                               AND t.org_id = NEW.org_id)
               ORDER BY s.id) AS statuses) g
     WHERE cardinality(g.statuses) > 0
    ON CONFLICT (org_id, topic_id) DO UPDATE SET
      statuses = ARRAY(SELECT DISTINCT s FROM unnest(hub.topic_move.statuses || EXCLUDED.statuses) s ORDER BY s),
      requested_by = EXCLUDED.requested_by, requested_at = EXCLUDED.requested_at, state = 'running', attempts = 0,
      next_at = EXCLUDED.next_at, finished_at = NULL, reason = NULL,
      moved = CASE WHEN hub.topic_move.state = 'running' THEN hub.topic_move.moved ELSE 0 END,
      generation = hub.topic_move.generation + 1;
  ELSE
    INSERT INTO hub.topic_move (topic_id, org_id, statuses, requested_by, requested_at, state, attempts, next_at)
    SELECT w.topic_id, w.org_id, ARRAY[NEW.id], coalesce(NEW.archived_by, w.updated_by), NEW.archived_at, 'running', 0,
           NEW.archived_at
      FROM hub.topic_workflow w
     WHERE w.workflow_id = NEW.workflow_id AND w.org_id = NEW.org_id
       AND EXISTS (SELECT 1 FROM hub.task t WHERE t.topic_id = w.topic_id AND t.status_id = NEW.id
                     AND t.org_id = w.org_id)
    ON CONFLICT (org_id, topic_id) DO UPDATE SET
      statuses = ARRAY(SELECT DISTINCT s FROM unnest(hub.topic_move.statuses || EXCLUDED.statuses) s ORDER BY s),
      requested_by = EXCLUDED.requested_by, requested_at = EXCLUDED.requested_at, state = 'running', attempts = 0,
      next_at = EXCLUDED.next_at, finished_at = NULL, reason = NULL,
      moved = CASE WHEN hub.topic_move.state = 'running' THEN hub.topic_move.moved ELSE 0 END,
      generation = hub.topic_move.generation + 1;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.topic_move_record() FROM PUBLIC;
CREATE TRIGGER topic_workflow_move AFTER UPDATE OF workflow_id ON hub.topic_workflow
  FOR EACH ROW WHEN (OLD.workflow_id IS NOT NULL AND OLD.workflow_id IS DISTINCT FROM NEW.workflow_id)
  EXECUTE FUNCTION hub.topic_move_record();
CREATE TRIGGER workflow_status_move AFTER UPDATE OF archived_at ON hub.workflow_status
  FOR EACH ROW WHEN (OLD.archived_at IS NULL AND NEW.archived_at IS NOT NULL)
  EXECUTE FUNCTION hub.topic_move_record();

-- a status the previous hub code makes live again for a topic - the topic given a workflow (back), an archive taken
-- back - leaves the topic's move with a cursor on it and its skipped tasks, as the new code does in its request
-- (`agent_hub.workflows.moves.forget_live`): a live status holds no task to move, and a task the previous code gives it
-- now - also below the cursor - is found from the status's start when the topic leaves it again. The trigger of the
-- topic fires before `topic_workflow_move` (triggers of one event fire in the order of their names), so the statuses
-- the change leaves are recorded after
CREATE FUNCTION hub.topic_move_live_again() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  live uuid[];
BEGIN
  IF current_setting('agent_hub.moves_recorded', true) IS NOT DISTINCT FROM 'on'
     OR current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;
  END IF;
  IF TG_TABLE_NAME = 'topic_workflow' THEN
    live := ARRAY(SELECT s.id FROM hub.workflow_status s WHERE s.workflow_id = NEW.workflow_id AND s.archived_at IS NULL);
    UPDATE hub.topic_move m
       SET statuses = ARRAY(SELECT u.s FROM unnest(m.statuses) WITH ORDINALITY AS u(s, n) WHERE u.s <> ALL(live)
                             ORDER BY u.n),
           cursor_status = CASE WHEN m.cursor_status = ANY(live) THEN NULL ELSE m.cursor_status END,
           cursor = CASE WHEN m.cursor_status = ANY(live) THEN NULL ELSE m.cursor END,
           skipped = CASE WHEN m.cursor_status = ANY(live) THEN '{}' ELSE m.skipped END
     WHERE m.org_id = NEW.org_id AND m.topic_id = NEW.topic_id AND (m.statuses && live OR m.cursor_status = ANY(live));
  ELSE
    live := ARRAY[NEW.id];
    UPDATE hub.topic_move m
       SET statuses = ARRAY(SELECT u.s FROM unnest(m.statuses) WITH ORDINALITY AS u(s, n) WHERE u.s <> ALL(live)
                             ORDER BY u.n),
           cursor_status = CASE WHEN m.cursor_status = ANY(live) THEN NULL ELSE m.cursor_status END,
           cursor = CASE WHEN m.cursor_status = ANY(live) THEN NULL ELSE m.cursor END,
           skipped = CASE WHEN m.cursor_status = ANY(live) THEN '{}' ELSE m.skipped END
      FROM hub.topic_workflow w
     WHERE w.org_id = m.org_id AND w.topic_id = m.topic_id AND w.workflow_id = NEW.workflow_id
       AND w.org_id = NEW.org_id AND (m.statuses && live OR m.cursor_status = ANY(live));
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.topic_move_live_again() FROM PUBLIC;
CREATE TRIGGER topic_workflow_live_again AFTER UPDATE OF workflow_id ON hub.topic_workflow
  FOR EACH ROW WHEN (NEW.workflow_id IS NOT NULL AND OLD.workflow_id IS DISTINCT FROM NEW.workflow_id)
  EXECUTE FUNCTION hub.topic_move_live_again();
CREATE TRIGGER workflow_status_live_again AFTER UPDATE OF archived_at ON hub.workflow_status
  FOR EACH ROW WHEN (OLD.archived_at IS NOT NULL AND NEW.archived_at IS NULL)
  EXECUTE FUNCTION hub.topic_move_live_again();

-- A task that comes into a topic with its own status, or comes to hold one (an insert, another topic, another status),
-- holds the row of that status's workflow `FOR SHARE` until its commit - as a status change of a task holds it
-- (`agent_hub.workflows.status`), and for every writer: the follow job of a parent's sub-tasks, a change of the task's
-- fields, an import, the previous hub code. Every change of where a topic's tasks go holds that row `FOR UPDATE` (the
-- topic's workflow, both workflows of a change of it, an archive), and records the move of the statuses the topic's
-- tasks hold by what it can see: without the row, a task that came in uncommitted kept a status no move named, and the
-- job never found it. So the change waits for the task's commit and sees it, or the task's write waits for the
-- change's commit and finds its status no live one any more (NULL: the default status of its category). A write that
-- keeps a task's topic and status takes no lock: the probes see the task as it was. Not during a restore
-- (`agent_hub.restoring`), which runs alone. Otherwise the function is the one of 20261223193552_topic_per_org.
CREATE OR REPLACE FUNCTION hub.task_workflow_status() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  kept text;
  moved boolean;
  entering boolean;
BEGIN
  -- the category as the row will hold it, whichever of this trigger and `task_status` (0044) runs first
  kept := CASE WHEN NEW.state = 'closed' THEN 'completed'
                   WHEN NEW.status = 'completed' THEN 'inProgress'
                   ELSE NEW.status END;
  IF TG_OP = 'INSERT' THEN
    moved := true;
    entering := true;
  ELSE
    moved := kept IS DISTINCT FROM OLD.status OR NEW.status_id IS DISTINCT FROM OLD.status_id
      OR NEW.topic_id IS DISTINCT FROM OLD.topic_id;
    entering := NEW.status_id IS DISTINCT FROM OLD.status_id OR NEW.topic_id IS DISTINCT FROM OLD.topic_id;
  END IF;
  -- the workflow of the task's topic in the task's own organization (a topic ref is unique only within it)
  IF moved AND NEW.status_id IS NOT NULL THEN
    IF NOT EXISTS (
      SELECT 1 FROM hub.workflow_status s JOIN hub.topic_workflow w ON w.workflow_id = s.workflow_id
      WHERE s.id = NEW.status_id AND w.org_id = NEW.org_id AND w.topic_id = NEW.topic_id AND s.category = kept
        AND NOT s.category_default AND s.archived_at IS NULL
    ) THEN
      NEW.status_id := NULL;
    ELSIF entering AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
      PERFORM 1 FROM hub.workflow wf JOIN hub.workflow_status s ON s.workflow_id = wf.id
        WHERE s.id = NEW.status_id FOR SHARE OF wf;
      -- read again after the lock: a change that held the row has committed meanwhile
      IF NOT EXISTS (
        SELECT 1 FROM hub.workflow_status s JOIN hub.topic_workflow w ON w.workflow_id = s.workflow_id
        WHERE s.id = NEW.status_id AND w.org_id = NEW.org_id AND w.topic_id = NEW.topic_id AND s.category = kept
          AND NOT s.category_default AND s.archived_at IS NULL
      ) THEN
        NEW.status_id := NULL;
      END IF;
    END IF;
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

INSERT INTO hub.topic_move (topic_id, org_id, statuses, requested_by, requested_at, state, attempts, next_at)
SELECT w.topic_id, w.org_id, g.statuses, w.updated_by, now(), 'running', 0, now()
  FROM hub.topic_workflow w
  CROSS JOIN LATERAL (
    SELECT ARRAY(
      SELECT DISTINCT t.status_id FROM hub.task t JOIN hub.workflow_status s ON s.id = t.status_id
       WHERE t.topic_id = w.topic_id AND t.org_id = w.org_id
         AND (s.workflow_id IS DISTINCT FROM w.workflow_id OR s.archived_at IS NOT NULL)
       ORDER BY t.status_id
    ) AS statuses
  ) g
 WHERE cardinality(g.statuses) > 0;
