-- 20261223162335_task_counts_by: the counts per person and per topic of the task counters, kept by the job tasks.counts
-- requires: 20261223094944_task_counts_kept
--
-- Part 2 of the kept task counts (ADR-108 section 1b, #2239): the counters with `assignee`, `topic` or `mine=1` and the
-- open tasks per person of `people=1` read counts the job keeps per dimension and value, instead of every task.
--
-- - `hub.task_count_by`: per workgroup, dimension and value the tasks per key of `hub.task_count` (state, status,
--   urgency, category, reason). The dimensions: `assignee` (the task's person, `''` for none), `topic` (its topic, `''`
--   for none), `owner` (who opened it), `pair` (`<owner>/<assignee>`, only for a task with a person) and `subject`
--   (`coalesce(assignee_id, owner_id)`, the responsible person as `agent_hub.tasks.people` reads it). IDs as stored: an
--   agent is read as its user by the request, since it gets its user when it is confirmed, which marks no task.
-- - `hub.task_count_by_closed`: per workgroup, dimension, value and quarter hour of UTC the closed tasks per state,
--   status and urgency, for `done_today`; every dimension but `subject`.
-- - `hub.task_count_key` keeps `owner_id`, `assignee_id` and `topic_id` beside the key the job last counted a task
--   under, and `task_zcount_mark` also marks a change of one of them (the old and the new row compared, as before).
--
-- Both tables are derived like those of `20261223094944_task_counts_kept` (`agent_hub.storage.history` class 3c): no
-- export carries them, the job is their only writer, a count that falls to zero stays a row with zero.
--
-- Rollout. Additive: three nullable columns (no rewrite), two new tables, the mark function replaced. Every workgroup
-- starts again under its next generation (`building`): its requests take the present read until the job has counted
-- it with the new dimensions, so no request reads a count without them. The previous hub code neither reads nor writes
-- the new columns and tables, and its writes are marked. IDs, codes and numbers only.

ALTER TABLE hub.task_count_key ADD COLUMN owner_id uuid NULL, ADD COLUMN assignee_id uuid NULL,
  ADD COLUMN topic_id uuid NULL;

CREATE OR REPLACE FUNCTION hub.task_count_mark() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;  -- a restore writes the row as it was exported
  END IF;
  IF TG_OP = 'INSERT' OR NEW.state IS DISTINCT FROM OLD.state OR NEW.status IS DISTINCT FROM OLD.status
      OR NEW.urgency IS DISTINCT FROM OLD.urgency OR NEW.owner_id IS DISTINCT FROM OLD.owner_id
      OR NEW.assignee_id IS DISTINCT FROM OLD.assignee_id OR NEW.topic_id IS DISTINCT FROM OLD.topic_id THEN
    NEW.count_xid := pg_current_xact_id()::text::bigint;
  END IF;
  RETURN NEW;
END
$$;

CREATE TABLE hub.task_count_by (
  wg_id uuid NOT NULL,
  dim text NOT NULL CHECK (dim IN ('assignee', 'topic', 'owner', 'pair', 'subject')),
  value text NOT NULL,
  state text NOT NULL,
  status text NOT NULL,
  urgency text NOT NULL,
  category text NOT NULL,
  reason text NOT NULL,
  tasks bigint NOT NULL CHECK (tasks >= 0),
  PRIMARY KEY (wg_id, dim, value, state, status, urgency, category, reason)
);

CREATE TABLE hub.task_count_by_closed (
  wg_id uuid NOT NULL,
  dim text NOT NULL CHECK (dim IN ('assignee', 'topic', 'owner', 'pair')),
  value text NOT NULL,
  slot timestamptz NOT NULL,
  state text NOT NULL,
  status text NOT NULL,
  urgency text NOT NULL,
  tasks bigint NOT NULL CHECK (tasks >= 0),
  PRIMARY KEY (wg_id, dim, value, slot, state, status, urgency)
);

UPDATE hub.task_count_wg SET state = 'building', generation = generation + 1, cursor_at = NULL, cursor_id = NULL,
  since_xmin = NULL, built = 0;

GRANT SELECT, INSERT, UPDATE ON hub.task_count_by, hub.task_count_by_closed TO {writer};
