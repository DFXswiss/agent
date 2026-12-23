-- 20261223082311_topic_move: a change of a topic's workflow or an archive records the move of its tasks, a job carries it out (V-PR2182)
-- requires: 20261211180655_workflows
--
-- A status that goes hands its tasks over (ADR-906 section 1): the archive of a status, and another workflow for a
-- topic, move every task that holds a status that went to its final status (`agent_hub.workflows.store.final_status`).
-- Until now the request moved up to 2,000 tasks itself, each with its audit row and frame: about 1.3 s for a topic of
-- 100,000 tasks (ADR-1191, rule E-87; inventory V-PR2182). By the owner's standing rule (every request stays within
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
-- above it, never on the index entries of the tasks moved before, which stay until the table is vacuumed. A new change adds its statuses to the row
-- (one running move per topic); every overwritten value is kept in `hub.row_history` (`topic_move_history`), and
-- nothing is deleted (rule E-66). IDs, codes, numbers and times only.
--
-- The previous hub code moves its share in the request and leaves the rest to its own job, which reads the tasks; the
-- moves it leaves while both run are moved by it. Every move its earlier requests left is recorded here: a topic whose
-- tasks hold a status that is no live status of the topic's workflow gets a running move of those statuses.

CREATE TABLE hub.topic_move (
  topic_id     uuid        PRIMARY KEY REFERENCES hub.topic_workflow (topic_id),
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
  CONSTRAINT topic_move_cursor CHECK ((cursor_status IS NULL) = (cursor IS NULL)),
  CONSTRAINT topic_move_end CHECK ((state = 'running') = (finished_at IS NULL)),
  CONSTRAINT topic_move_reason CHECK ((state = 'failed') = (reason IS NOT NULL)),
  CONSTRAINT topic_move_done CHECK (state <> 'done' OR cardinality(statuses) = 0)
);

CREATE INDEX topic_move_due ON hub.topic_move (next_at, topic_id) WHERE state = 'running';

REVOKE ALL ON hub.topic_move FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.topic_move TO {writer};

CREATE TRIGGER topic_move_history AFTER UPDATE OR DELETE ON hub.topic_move
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'topic_id', '', '', '');

INSERT INTO hub.topic_move (topic_id, org_id, statuses, requested_by, requested_at, state, attempts, next_at)
SELECT w.topic_id, w.org_id, g.statuses, w.updated_by, now(), 'running', 0, now()
  FROM hub.topic_workflow w
  CROSS JOIN LATERAL (
    SELECT ARRAY(
      SELECT DISTINCT t.status_id FROM hub.task t JOIN hub.workflow_status s ON s.id = t.status_id
       WHERE t.topic_id = w.topic_id AND (s.workflow_id IS DISTINCT FROM w.workflow_id OR s.archived_at IS NOT NULL)
       ORDER BY t.status_id
    ) AS statuses
  ) g
 WHERE cardinality(g.statuses) > 0;
