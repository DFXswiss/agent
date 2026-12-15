-- 20261214072516_work_logs: work logs of a task and its two time estimates (ADR-906 section 9, WM-16b)
-- requires: 20261212172315_issue_types
--
-- Every column holds an ID, a number of seconds or a time (02-data-model.md section 2.4.8); the note of a work log is
-- the sealed workgroup event `task.worklog` (`ref` the log's ID), never a column here (ADR-046).
--
-- `task.estimate_seconds` and `task.remaining_seconds` are the original and the remaining time estimate of a task,
-- NULL without one, each 0 to 999999999 seconds (`agent_hub.worklogs.store.ESTIMATE_MAX`, the one bound of the
-- route, the contract `estimate_seconds` and the agent tool; a test compares them). Existing tasks take NULL, which
-- needs no rewrite of their rows.
--
-- `hub.work_log`: work a person logged on a task - who (`user_id`), from when (`started_at`), how long (`seconds`,
-- 60 to 604800: one minute to one week, `LOG_MIN` / `LOG_MAX`), written by whom and when (`created_by`,
-- `created_at`). A log is never changed and never deleted (E-66): a correction voids it (`voided_at`, `voided_by`, set
-- once together) and an edit adds the new log that names the voided one (`replaces_id`, at most one per log,
-- `work_log_replaces`). The trigger `work_log_kept` refuses every other change, for every writer. The time spent on a
-- task is the sum of its live logs (`work_log_live`), computed when it is read. The row holds no workgroup: a log
-- belongs to its task, whose workgroup never changes (ADR-906 section 12, invariant 3), and every read and sum goes
-- through the task. The task, the organization and the users are plain IDs without a foreign key, as in
-- `hub.task_watcher` (20261211180947_work_watchers); `replaces_id` names a log of the same table and task.
--
-- Sums cannot overflow: a task holds at most 2000 live logs (`LIVE_MAX`, checked by the route under the task's row
-- lock), so its time spent is at most 2000 * 604800 = 1209600000 seconds, and the sums over the at most 500 children
-- of a parent (`agent_hub.workitems.task_fields.CHILDREN_MAX`) stay below 500 * 1209600000 < 2^53; PostgreSQL sums
-- an integer column as bigint.
--
-- History: `task_history_time` keeps every overwritten estimate in `hub.row_history`, whichever writer overwrites it
-- (the fields route, a work log that lowers the remaining estimate, a void or a later package). The previous hub code
-- names none of the new columns or the new table: its inserts take NULL and it never writes them (invariant 6).

ALTER TABLE hub.task ADD COLUMN estimate_seconds integer NULL
  CONSTRAINT task_estimate_seconds CHECK (estimate_seconds BETWEEN 0 AND 999999999);
ALTER TABLE hub.task ADD COLUMN remaining_seconds integer NULL
  CONSTRAINT task_remaining_seconds CHECK (remaining_seconds BETWEEN 0 AND 999999999);

CREATE TABLE hub.work_log (
  id          uuid        PRIMARY KEY,
  org_id      uuid        NOT NULL,
  task_id     uuid        NOT NULL,
  user_id     uuid        NOT NULL,
  started_at  timestamptz NOT NULL,
  seconds     integer     NOT NULL CONSTRAINT work_log_seconds CHECK (seconds BETWEEN 60 AND 604800),
  created_at  timestamptz NOT NULL,
  created_by  uuid        NOT NULL,
  voided_at   timestamptz NULL,
  voided_by   uuid        NULL,
  replaces_id uuid        NULL REFERENCES hub.work_log (id),
  CONSTRAINT work_log_voided CHECK ((voided_at IS NULL) = (voided_by IS NULL)),
  CONSTRAINT work_log_void_after CHECK (voided_at IS NULL OR voided_at >= created_at),
  CONSTRAINT work_log_not_itself CHECK (replaces_id IS DISTINCT FROM id)
);

CREATE INDEX work_log_list ON hub.work_log (task_id, created_at DESC, id DESC);
CREATE INDEX work_log_live ON hub.work_log (task_id) INCLUDE (seconds) WHERE voided_at IS NULL;
CREATE UNIQUE INDEX work_log_replaces ON hub.work_log (replaces_id) WHERE replaces_id IS NOT NULL;

CREATE FUNCTION hub.work_log_kept() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'DELETE' THEN
    RAISE EXCEPTION 'work log % is never deleted', OLD.id USING ERRCODE = 'P0001';
  END IF;
  IF OLD.voided_at IS NOT NULL
     OR NEW.id IS DISTINCT FROM OLD.id OR NEW.org_id IS DISTINCT FROM OLD.org_id
     OR NEW.task_id IS DISTINCT FROM OLD.task_id OR NEW.user_id IS DISTINCT FROM OLD.user_id
     OR NEW.started_at IS DISTINCT FROM OLD.started_at OR NEW.seconds IS DISTINCT FROM OLD.seconds
     OR NEW.created_at IS DISTINCT FROM OLD.created_at OR NEW.created_by IS DISTINCT FROM OLD.created_by
     OR NEW.replaces_id IS DISTINCT FROM OLD.replaces_id THEN
    RAISE EXCEPTION 'work log % is never changed: it is only voided, once', OLD.id USING ERRCODE = 'P0001';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.work_log_kept() FROM PUBLIC;
CREATE TRIGGER work_log_kept BEFORE UPDATE OR DELETE ON hub.work_log
  FOR EACH ROW EXECUTE FUNCTION hub.work_log_kept();
ALTER TABLE hub.work_log ENABLE ALWAYS TRIGGER work_log_kept;

CREATE TRIGGER task_history_time AFTER UPDATE ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'estimate_seconds,remaining_seconds', '');

REVOKE ALL ON hub.work_log FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE ON hub.work_log TO {writer};
