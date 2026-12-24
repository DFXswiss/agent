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
-- (`SKIP LOCKED`, at most 100): the job takes them by their keys later, and the reads count them. `swept` is the
-- cursor before the job's last step: the job's read ahead of its next step reads the index entries of the tasks
-- between the two, which that step moved away, so the index marks them dead and no later probe of the topic's statuses
-- reads their rows again. A new change adds its statuses to the row
-- (one running move per topic); every overwritten value is kept in `hub.row_history` (`topic_move_history`), and
-- nothing is deleted (rule E-66). IDs, codes, numbers and times only.
--
-- A task may still hold a status that is no live status of its topic's workflow and that no move names: a change of
-- the previous hub code (below), a task it wrote that committed after this file's backfill. The job finds every such
-- status: it goes round every topic of every organization for good, a few topics per pass, and records their move
-- (`agent_hub.workflows.moves.reconcile`). `hub.topic_move_scan` holds its place, one row: the organization and the
-- topic it looked at last (none: it starts at the first topic again) and the time of that pass, the start of the round
-- it is in (`round_at`) and the start of the last round that went over every topic (`settled_at`), both by the
-- database's clock: a round starts no later than the oldest transaction of the hub that is still open, so a change
-- whose transaction began before it had committed when the round began. `noted_at` of a move is the start of the
-- transaction that last added statuses to it, by the same clock; a move is reconciled when `settled_at` is later - the
-- round has looked at the topic since, and recorded every status no move named then (the move's read, `reconciled`).
-- `failures` counts the passes in a row that failed at the topic after the place; after three the next pass passes
-- over that topic and goes on, so one topic never stops the round, and `passed_over` marks the round, which then does
-- not settle - the next round looks at the topic again.
-- The row is the job's own state, replaced by its passes only (class `cursor`) and not exported: a restored hub starts
-- the round again.
--
-- The rollout (ADR-906 section 12, invariant 6): the previous hub code moves its share in the request and leaves the
-- rest to its own job, which reads every task; it knows no `hub.topic_move`. Every move its earlier requests left is
-- recorded here at the migration (a topic whose tasks hold a status that is no live status of the topic's workflow
-- gets a running move of those statuses), and every change it makes while it still runs beside the new code is found
-- by the reconciliation. While both codes run, both jobs move the tasks; each takes a task's row lock and moves only a
-- task that still holds a status that went, so no task is moved twice. When the previous code is gone, the new job
-- finishes every move without a manual step.
--
-- A move is keyed by the organization and the topic (`20261223193552_topic_per_org`: a topic ref is unique only within
-- its organization), and its foreign key names the topic's row of `hub.topic_workflow` by both, through that table's
-- unique index `topic_workflow_org_topic`. In the first stage of that change a topic ref has a row of
-- `hub.topic_workflow` in one organization only (another organization's change of it is refused `409 in_use`), so
-- until its second stage only the organization that holds the ref's row has moves of it; the keys already hold for
-- the second.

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
  swept        uuid        NULL,
  noted_at     timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT topic_move_cursor CHECK ((cursor_status IS NULL) = (cursor IS NULL)),
  CONSTRAINT topic_move_swept CHECK (cursor IS NOT NULL OR swept IS NULL),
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

CREATE TABLE hub.topic_move_scan (
  id       smallint    PRIMARY KEY CONSTRAINT topic_move_scan_one CHECK (id = 1),
  org_id   uuid        NULL,
  topic_id uuid        NULL,
  at       timestamptz NOT NULL,
  round_at   timestamptz NULL,
  settled_at timestamptz NULL,
  failures   smallint    NOT NULL DEFAULT 0,
  passed_over boolean    NOT NULL DEFAULT false,
  CONSTRAINT topic_move_scan_place CHECK ((org_id IS NULL) = (topic_id IS NULL))
);

REVOKE ALL ON hub.topic_move_scan FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.topic_move_scan TO {writer};

-- An archive the previous hub code writes records no move: a task that holds the archived status waits for a move no
-- row names until the job's round records it (`agent_hub.workflows.moves.reconcile`), and taking the archive back
-- reads only the moves (`agent_hub.workflows.store._waiting`). So the database notes such an archive: whenever a
-- status's `archived_at` changes, `archive_noted_at` is the start of the writing transaction (`now()`) when the status
-- is archived by a writer that does not record its moves, and null otherwise - this code's `put_workflow` says that it
-- records them (`agent_hub.moves_recorded` on in its transaction). Taking back such an archive waits until a round of
-- the reconciliation that began later went over every topic (`hub.topic_move_scan.settled_at`). Not during a restore
-- (`agent_hub.restoring`), which writes the exported row as it is.
ALTER TABLE hub.workflow_status ADD COLUMN archive_noted_at timestamptz NULL;

CREATE FUNCTION hub.workflow_status_archive_noted() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;
  END IF;
  IF TG_OP = 'INSERT' OR NEW.archived_at IS DISTINCT FROM OLD.archived_at THEN
    NEW.archive_noted_at := CASE
      WHEN NEW.archived_at IS NOT NULL
        AND current_setting('agent_hub.moves_recorded', true) IS DISTINCT FROM 'on' THEN now()
    END;
  ELSE
    NEW.archive_noted_at := OLD.archive_noted_at;
  END IF;
  RETURN NEW;
END
$$;

CREATE TRIGGER workflow_status_archive_noted BEFORE INSERT OR UPDATE ON hub.workflow_status
  FOR EACH ROW EXECUTE FUNCTION hub.workflow_status_archive_noted();

-- A task that comes into a topic with its own status, or comes to hold one (an insert, another topic, another status),
-- holds the row of that status's workflow `FOR SHARE` until its commit - as a status change of a task holds it
-- (`agent_hub.workflows.status`), and for every writer: the follow job of a parent's sub-tasks, a change of the task's
-- fields, an import, the previous hub code. Every change of where a topic's tasks go holds that row `FOR UPDATE` (the
-- topic's workflow, both workflows of a change of it, an archive), and records the move of the statuses the topic's
-- tasks hold by what it can see: without the row, a task that came in uncommitted kept a status no move named until
-- the job's round came to its topic (`reconcile`). So the change waits for the task's commit and sees it, or the task's write waits for the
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
