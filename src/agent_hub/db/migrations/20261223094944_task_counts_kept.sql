-- 20261223094944_task_counts_kept: the counts of the task counters kept by the job tasks.counts from the marks of the tasks' writes
-- requires: 20261223040233_pr_outcome_compare
--
-- `GET /v1/orgs/{org}/tasks/counts` and `GET /v1/me/tasks/counts` (`agent_hub.tasks.read.count_tasks`) read every task
-- of the counted workgroups with its attention record on each request: at 100,000 tasks single requests passed
-- 100 ms (inventory V67, ADR-1191). ADR-108 section 1b (#2196): the hub keeps the counts, and a request reads them.
--
-- The marks. A writer stamps only its own row with its transaction (`count_xid`, `pg_current_xact_id()`), before the
-- row is written: `task_zcount_mark` on `hub.task` for an insert and an update that changes `state`, `status` or
-- `urgency`, `task_attention_count_mark` on `hub.task_attention` for an insert and an update that changes `category`,
-- `reason` or `since`. Both compare the old and the new row, never the columns an UPDATE names: a trigger of the task
-- may change its status (`task_status`, `task_workflow_status`), and BEFORE triggers run in the order of their names,
-- so the task's mark is named to run after every other one. No other row is read or locked: the lock order of every
-- writer stays as it is - the previous hub code during a rollout, the job `workitems.follow`, the automation rules, a
-- restore and every other writer are marked by the database. Every writer of an attention record takes the audit lock
-- before the record, a writer of a task the task row before the audit lock (`agent_hub.attention.store`,
-- `agent_hub.sessions.taskstate`): a counter both halves of a task's key wrote in the writing transaction would need a
-- lock of both and so a new cycle with the audit lock, and one counter row per workgroup written by every writer is a
-- hot row (#2093 Review 1: an in-place counter made unrelated writers wait up to 302.7 ms and two of them deadlock).
-- Only migrations delete an attention record (rule E-66): `task_attention_count_unmark` marks its task. A restore
-- (`agent_hub.restoring`) writes the rows as exported, marks included: a mark of the source database may lie above every
-- transaction of the restored one, so the readers take a mark only below the snapshot's `xmax` (`agent_hub.tasks.kept`),
-- and the backfill of every restored workgroup counts its tasks anyway.
--
-- The kept counts, written only by the job `tasks.counts` (`agent_hub.tasks.kept`) under its advisory lock:
--
-- - `hub.task_count`: per workgroup the tasks per key (state, status, urgency, category, reason; `''` for a task without
--   an attention record);
-- - `hub.task_count_closed`: per workgroup the closed tasks (`done/closed`) per key and quarter hour of UTC in which
--   their record entered `done/closed` (`since`), for `done_today`;
-- - `hub.task_count_key`: per task the key and quarter hour the job last counted it under, and the generation of its
--   workgroup's counts it belongs to;
-- - `hub.task_count_wg`: per workgroup the state of its counts (`building` while the job counts it, `ready` after),
--   their generation, the cursor of the backfill (the order of the index `task_wg`) and the times of its checks;
-- - `hub.task_count_job`: the one row of the job: the watermark (every task marked by a transaction below it is folded)
--   and the round that runs; the job enters it at its first pass, with the watermark at that snapshot - before it no
--   workgroup is `ready`, and a backfill takes every task marked since it began. `cluster` is the system identifier of
--   the database cluster the watermark belongs to (`pg_control_system()`): transaction numbers mean something only in
--   their cluster, so kept counts copied into another one (a data-only copy of every table, a `pg_upgrade`) are not
--   read there, and the job starts them again (`agent_hub.tasks.kept`).
--
-- All five are derived (`agent_hub.storage.history` class 3c): no export carries them, and the job counts a restored
-- hub's workgroups again. A count that falls to zero stays a row with zero; nothing is deleted. The writer reads and
-- writes them (the job runs as the writer), and deletes nothing.
--
-- Rollout. Additive only: two nullable columns (no rewrite), five new tables, three triggers, every existing workgroup
-- entered `building`. The hub is stopped while it migrates
-- (runbooks/platform-release.md steps 4 and 5). The previous hub code runs on this schema unchanged: it neither reads
-- nor writes the new columns and tables, its writes are marked by the triggers, and it answers the counters with its
-- own read. The new code answers from the kept counts only for a workgroup that is `ready`. The indexes of the marks
-- are `20261223094946_task_counts_kept_index`, built concurrently. IDs, codes and numbers only.

ALTER TABLE hub.task ADD COLUMN count_xid bigint NULL;
ALTER TABLE hub.task_attention ADD COLUMN count_xid bigint NULL;

CREATE FUNCTION hub.task_count_mark() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;  -- a restore writes the row as it was exported
  END IF;
  IF TG_OP = 'INSERT' OR NEW.state IS DISTINCT FROM OLD.state OR NEW.status IS DISTINCT FROM OLD.status
      OR NEW.urgency IS DISTINCT FROM OLD.urgency THEN
    NEW.count_xid := pg_current_xact_id()::text::bigint;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_count_mark() FROM PUBLIC;
-- named to run after every other BEFORE trigger of the task (they run in the order of their names): `task_status` and
-- `task_workflow_status` may change the status the row is written with
CREATE TRIGGER task_zcount_mark BEFORE INSERT OR UPDATE ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.task_count_mark();

CREATE FUNCTION hub.task_attention_count_mark() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NEW;  -- a restore writes the row as it was exported
  END IF;
  IF TG_OP = 'INSERT' OR NEW.category IS DISTINCT FROM OLD.category OR NEW.reason IS DISTINCT FROM OLD.reason
      OR NEW.since IS DISTINCT FROM OLD.since THEN
    NEW.count_xid := pg_current_xact_id()::text::bigint;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.task_attention_count_mark() FROM PUBLIC;
CREATE TRIGGER task_attention_count_mark BEFORE INSERT OR UPDATE ON hub.task_attention
  FOR EACH ROW EXECUTE FUNCTION hub.task_attention_count_mark();

CREATE FUNCTION hub.task_attention_count_unmark() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  UPDATE hub.task SET count_xid = pg_current_xact_id()::text::bigint WHERE id = OLD.task_id;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.task_attention_count_unmark() FROM PUBLIC;
CREATE TRIGGER task_attention_count_unmark AFTER DELETE ON hub.task_attention
  FOR EACH ROW EXECUTE FUNCTION hub.task_attention_count_unmark();

CREATE TABLE hub.task_count (
  wg_id uuid NOT NULL,
  state text NOT NULL,
  status text NOT NULL,
  urgency text NOT NULL,
  category text NOT NULL,
  reason text NOT NULL,
  tasks bigint NOT NULL CHECK (tasks >= 0),
  PRIMARY KEY (wg_id, state, status, urgency, category, reason)
);

CREATE TABLE hub.task_count_closed (
  wg_id uuid NOT NULL,
  slot timestamptz NOT NULL,
  state text NOT NULL,
  status text NOT NULL,
  urgency text NOT NULL,
  tasks bigint NOT NULL CHECK (tasks >= 0),
  PRIMARY KEY (wg_id, slot, state, status, urgency)
);

CREATE TABLE hub.task_count_key (
  task_id uuid PRIMARY KEY,
  wg_id uuid NOT NULL,
  generation bigint NOT NULL,
  state text NOT NULL,
  status text NOT NULL,
  urgency text NOT NULL,
  category text NOT NULL,
  reason text NOT NULL,
  slot timestamptz NULL
);

CREATE TABLE hub.task_count_wg (
  wg_id uuid PRIMARY KEY,
  state text NOT NULL CHECK (state IN ('building', 'ready')),
  generation bigint NOT NULL CHECK (generation >= 1),
  cursor_at timestamptz NULL,
  cursor_id uuid NULL,
  since_xmin bigint NULL,
  built bigint NOT NULL DEFAULT 0 CHECK (built >= 0),
  started_at timestamptz NULL,
  ready_at timestamptz NULL,
  checked_at timestamptz NULL,
  drifts integer NOT NULL DEFAULT 0 CHECK (drifts >= 0),
  drift_at timestamptz NULL,
  CONSTRAINT task_count_wg_cursor CHECK ((cursor_at IS NULL) = (cursor_id IS NULL))
);

CREATE TABLE hub.task_count_job (
  id smallint PRIMARY KEY CHECK (id = 1),
  watermark bigint NOT NULL,
  round_xmin bigint NULL,
  round_cursor uuid NULL,
  rounds bigint NOT NULL DEFAULT 0 CHECK (rounds >= 0),
  step_at timestamptz NULL,
  attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  failed_at timestamptz NULL,
  error text NULL CHECK (error IS NULL OR error ~ '^[A-Za-z][A-Za-z0-9_]{0,63}$'),
  cluster bigint NULL
);

INSERT INTO hub.task_count_wg (wg_id, state, generation) SELECT id, 'building', 1 FROM hub.wg;

GRANT SELECT, INSERT, UPDATE ON hub.task_count, hub.task_count_closed, hub.task_count_key, hub.task_count_wg,
  hub.task_count_job TO {writer};
