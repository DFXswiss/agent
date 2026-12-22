-- 20261222125420_task_follow: A parent's move to another topic answers at once; its sub-tasks follow in a job (V39)
-- requires: 20261212172315_issue_types
--
-- A move of a task to another topic takes its sub-tasks with it (ADR-906 section 2). Until now the trigger
-- `task_subtask_topic` moved them in the request's own update of the parent, each with its triggers (tree, key, history),
-- and `PUT /v1/tasks/{task}/fields` wrote their audit rows: a story with 500 sub-tasks (the most a parent holds,
-- `agent_hub.workitems.task_fields.CHILDREN_MAX`) took several hundred milliseconds (ADR-1191, rule E-87; inventory
-- V39). By the owner's decision of 2026-12-22 the request answers first and the sub-tasks follow in a job of the hub
-- (`agent_hub.workitems.follow`, the job `workitems.follow`), whose state the Agent API shows.
--
-- `hub.task_follow` holds the follow of a parent, one row per parent, written in the request's transaction (so a crash
-- between the request and the job loses nothing): `running` until the job has given every sub-task the parent's topic
-- (`done`), or `failed` with its `reason` after the job could not (`keys_exhausted`: the new topic has no key number
-- left for them; `attempts_exhausted`: the job's step failed five times in a row). `topic_id` is the topic the
-- parent was moved to, `requested_by` the person who moved it (the actor of the sub-tasks' audit rows),
-- `requested_at` the time of the move, `next_at` when the job takes it next, `finished_at` when it ended. `frames` says
-- that the sub-tasks' frames are still to be sent: a move of the parent under another epic changes the epic every
-- sub-task derives when its row is read, and the job sends their frames after the request (500 frames read and sent
-- in the request took it over 100 ms, inventory V39). `generation` counts the follows of the parent (1, then one
-- more with each new follow): the exact identity the job's end and failures of a follow are checked against. A new move of
-- the parent overwrites the row with a new `running` follow (the job moves the sub-tasks to the parent's topic as it is
-- then); every overwritten value is kept in `hub.row_history` (`task_follow_history`), and nothing is deleted (rule
-- E-66). IDs, codes, numbers and times only.
--
-- `task_subtask_topic` moves the sub-tasks as before, unless the transaction names the moved task in the setting
-- `hub.subtask_follow`: the fields route sets it to the task's ID before its update and records the follow in the same
-- transaction (`agent_hub.workitems.task_fields`). Every other writer - the previous hub code during a rollout or after
-- a rollback, a session of the owner - sets nothing, so its move takes the sub-tasks with it in its update as before; a
-- setting that names another task skips nothing.

CREATE TABLE hub.task_follow (
  task_id      uuid        PRIMARY KEY REFERENCES hub.task (id),
  org_id       uuid        NOT NULL,
  wg_id        uuid        NOT NULL,
  topic_id     uuid        NULL,
  requested_by uuid        NOT NULL,
  requested_at timestamptz NOT NULL,
  state        text        NOT NULL CHECK (state IN ('running', 'done', 'failed')),
  attempts     integer     NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 5),
  next_at      timestamptz NOT NULL,
  finished_at  timestamptz NULL,
  reason       text        NULL CHECK (reason IN ('keys_exhausted', 'attempts_exhausted')),
  frames       boolean     NOT NULL DEFAULT false,
  generation   bigint      NOT NULL DEFAULT 1 CHECK (generation >= 1),
  CONSTRAINT task_follow_end CHECK ((state = 'running') = (finished_at IS NULL)),
  CONSTRAINT task_follow_reason CHECK ((state = 'failed') = (reason IS NOT NULL))
);

CREATE INDEX task_follow_due ON hub.task_follow (next_at, task_id) WHERE state = 'running';

REVOKE ALL ON hub.task_follow FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.task_follow TO {writer};

CREATE TRIGGER task_follow_history AFTER UPDATE OR DELETE ON hub.task_follow
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'task_id', '', '', '');

CREATE OR REPLACE FUNCTION hub.task_subtask_topic() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.topic_id IS DISTINCT FROM OLD.topic_id
      AND current_setting('hub.subtask_follow', true) IS DISTINCT FROM NEW.id::text THEN
    UPDATE hub.task SET topic_id = NEW.topic_id
      WHERE parent_id = NEW.id AND issue_type IN ('subtask', 'custom')
        AND hub.task_level(issue_type, type_id) = 'subtask' AND topic_id IS DISTINCT FROM NEW.topic_id;
  END IF;
  RETURN NULL;
END
$$;
