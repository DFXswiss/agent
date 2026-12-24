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
-- The writer of the kept counts (Review 2 of #2239, finding 1). The previous release's job keeps the counts of part 1
-- only: on this schema it would set a workgroup `ready` without its counts per person and topic, and after a rollback
-- its fold moves the watermark past changes of a person or topic it never counts per dimension. This release's job
-- names itself in every transaction that writes its state (`set_config('agent_hub.task_counts', 'by', true)`,
-- `agent_hub.tasks.kept`); `task_count_writer` sets `hub.task_count_job.by_stale` when any other code inserts the job's
-- or a workgroup's row or moves the fold (`watermark`, `round_xmin`, `round_cursor`) or a backfill (`state`,
-- `generation`, `cursor_at`, `cursor_id`, `since_xmin`, `built`) - the previous release during a rollout, after a
-- rollback, or a hand. While it is set, no request reads the counts per person and topic (the present read answers),
-- and the next step of this release's job starts every workgroup again under its next generation and clears it. The
-- counts of part 1 stay read: the previous release's job takes this one's state over exactly at every commit point
-- (Review 2 of #2239 at 609154f, finding 1) - a zeroing it does itself, a counting it goes on from the cursor, and a
-- catch-up, which it does not know, keeps the cursor at 1970-01-01 UTC and the zero UUID (`COUNTED`, older than every
-- task), so it counts nothing again, folds the marks since `since_xmin` and sets the workgroup ready. And per
-- generation (Review 1 of #2239):
-- `hub.task_count_wg.by_generation` is the generation this release's job set `ready`; the counts per person and topic
-- are read only where it equals `generation`, so a generation another release's job set `ready` is never read per
-- person and topic, also when the mark of that write were lost, and this release's job counts it again.
--
-- The catch-up of a backfill (Review 2 of #2239, finding 2): `hub.task_count_wg.catch_xmin` and `catch_cursor` are the
-- round of the fold of the tasks marked during a backfill, which now goes in steps of at most `FOLD_BATCH` tasks after
-- the backfill's last step; a workgroup becomes `ready` only with a step that folded every mark it saw.
-- `catch_rounds` counts the rounds of it that ended without `ready` (Review 2 of #2239 at 609154f, finding 2): the
-- backfill takes the building workgroup with the fewest first, so one whose writes outpace its catch-up holds no other
-- up, and the state route shows it. `catch_xmax` is the upper mark a round fixes at its first step (Review 2 of #2239 at
-- b4948d6, finding 2): every step of the round takes only the marks below it, so a round is a finite set and ends also
-- while new tasks with ever higher IDs keep coming.
-- `hub.task_count_job.fold_run` counts the fold steps since the backfill's last turn (Review 2 of #2239 at 7204770,
-- finding 1): the step after a round of the fold ended, and the step after `FOLD_TURN` fold steps in a row, is a
-- backfill step, across the passes of the job and its restarts, so the fold never holds a building workgroup up.
-- `hub.task_count_job.round_xmax` is the upper mark of a round of the fold, fixed by its first step as `catch_xmax`
-- is for a catch-up: every step of the round takes only the marks below it, so the round ends also while new tasks
-- with ever higher IDs keep coming, and the watermark moves; the previous release does not know it, so a round its
-- job started or ended gets a new one where the stored one lies below the round's `round_xmin`.
--
-- The zeroing of a new generation (Review 1 of #2239, C1): `hub.task_count_wg.zero_cursor` is the place of the steps
-- that set the kept rows of a workgroup to zero, at most `ZERO_PAGE` rows each, before its backfill counts - one
-- step that set the 43,463 + 68,570 rows per dimension of 100,000 tasks to zero at once took about 440 ms.
--
-- Rollout. Additive: three nullable columns of `hub.task_count_key`, five of `hub.task_count_wg`, one column with a
-- constant default of `hub.task_count_wg`, two of `hub.task_count_job` and one nullable column of it (no rewrite; the checks of `catch_rounds`
-- and `fold_run` read one row per workgroup and the job's one row), two new tables, the mark function replaced, one
-- trigger function on two tables.
-- Every workgroup starts again under its next generation (`building`, before the trigger exists): its requests take
-- the present read until this release's job has counted it with the new dimensions. The previous hub code neither reads
-- nor writes the new columns and tables, its writes of tasks are marked, and its writes of the job's state set
-- `by_stale`. IDs, codes and numbers only.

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
  since_xmin = NULL, built = 0, started_at = now();

ALTER TABLE hub.task_count_wg ADD COLUMN catch_xmin bigint NULL, ADD COLUMN catch_cursor uuid NULL,
  ADD COLUMN zero_cursor text[] NULL, ADD COLUMN by_generation bigint NULL,
  ADD COLUMN catch_rounds integer NOT NULL DEFAULT 0 CHECK (catch_rounds >= 0), ADD COLUMN catch_xmax bigint NULL;
ALTER TABLE hub.task_count_job ADD COLUMN by_stale boolean NOT NULL DEFAULT false,
  ADD COLUMN fold_run integer NOT NULL DEFAULT 0 CHECK (fold_run >= 0), ADD COLUMN round_xmax bigint NULL;

CREATE FUNCTION hub.task_count_writer() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.task_counts', true) IS DISTINCT FROM 'by' THEN
    IF TG_TABLE_NAME = 'task_count_job' THEN
      NEW.by_stale := true;
    ELSE
      UPDATE hub.task_count_job SET by_stale = true WHERE id = 1 AND NOT by_stale;
    END IF;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_count_writer() FROM PUBLIC;
CREATE TRIGGER task_count_job_writer BEFORE INSERT OR UPDATE OF watermark, round_xmin, round_cursor
  ON hub.task_count_job FOR EACH ROW EXECUTE FUNCTION hub.task_count_writer();
CREATE TRIGGER task_count_wg_writer
  BEFORE INSERT OR UPDATE OF state, generation, cursor_at, cursor_id, since_xmin, built
  ON hub.task_count_wg FOR EACH ROW EXECUTE FUNCTION hub.task_count_writer();

GRANT SELECT, INSERT, UPDATE ON hub.task_count_by, hub.task_count_by_closed TO {writer};
