-- 20261222131500_task_spent_seconds: The time spent on a task is kept on its row by a trigger of hub.work_log, so the query field time_spent reads a column (ADR-1191)
-- requires: 20261214072516_work_logs
-- requires: 20261216070634_task_history_when
--
-- `hub.task.spent_seconds` is the sum of the `seconds` of the task's live work logs (`voided_at IS NULL`), 0 without
-- any: the value the rows carry as `time.spent` and the query field `time_spent` compares
-- (`agent_hub.worklogs.query_fields`, `agent_hub.sessions.rows`). Until now both summed `hub.work_log` per task when
-- they were read: a tree over `time_spent` then ran one lookup in `work_log_live` per task of the workgroups, and on a
-- workgroup of 40,000 tasks the counters' statement took 105-117 ms (ADR-1191: every statement within 100 ms). Read
-- from the row it is one more column of the task scan.
--
-- The statement triggers `work_log_spent` (after an insert) and `work_log_spent_void` (after an update) keep it, for
-- every writer: a live log that is inserted adds its seconds, a void subtracts them. Those are the only changes
-- `work_log_kept` lets through (a log is never deleted and never changed otherwise), so the column equals the sum after
-- every statement. Each reads the rows of its statement from transition tables and updates each task whose sum
-- changes, once, in the order of the task IDs, with the sum of its rows; a task whose sum stays is not touched and
-- takes no lock: an insert of 2,000 logs of one task is one update of its row, not 2,000 (ADR-1191: per row
-- the insert of `test_estimates.py` took 134-138 ms). The update of the task row adds no lock: the work-log routes
-- hold the task's row lock already (`agent_hub.workitems.store.LOCK_ORDER` step 3), a statement of logs of several
-- tasks locks their rows in the order of their IDs, and `spent_seconds = spent_seconds + n` is atomic under concurrent
-- writers. It changes no column a history trigger of `hub.task` watches
-- (their `WHEN` conditions, `20261216070634_task_history_when`), so it keeps no history row; `task_status` and
-- `task_workflow_status` leave such an update as it is. During a backup restore (`agent_hub.restoring`, as in
-- `20261215213012_core_pull_facts`) the triggers do nothing: the task rows come with the column as it was exported,
-- the logs after them (`agent_hub.backup.tables.RULES`), so adding them again would count each log twice.
--
-- Bounds: a task holds at most 2000 live logs of at most 604800 seconds (`20261214072516_work_logs`), so the column
-- stays at most 1209600000 < 2^31 and an `integer` holds it. The new column with a constant default rewrites no row.
--
-- Backfill: the triggers are created before the backfill, in the same transaction, so a log a writer inserts while the
-- migration runs either waits for the triggers' lock and is counted by them, or committed before and is summed by the
-- backfill. The backfill updates only tasks that have live logs, in sixteen statements, one per last hex digit of the
-- task ID, so that each statement stays within 100 ms (ADR-1191): measured on PostgreSQL 16 with one core over 40,001
-- tasks and 33,333 logs on 12,857 of them, one statement over all took 240-290 ms, each sixteenth 19-28 ms.
--
-- The previous hub code runs on this schema unchanged: it does not name the column, and its log writes go through the
-- trigger like every other writer's.

ALTER TABLE hub.task ADD COLUMN spent_seconds integer NOT NULL DEFAULT 0;

-- one function for both statement triggers: the inserted rows (`new_logs`) add their live seconds, the rows of an
-- update subtract their live seconds before it (`old_logs`) and add those after it (`new_logs`) - `work_log_kept` lets
-- only the void of a live log through -, summed per task, so a statement updates each task whose sum changes once, in
-- the order of their IDs (a statement of logs of several tasks locks them in one order), and no other task
CREATE FUNCTION hub.work_log_spent() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  changed record;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;
  END IF;
  IF TG_OP = 'INSERT' THEN
    FOR changed IN
      SELECT l.task_id, sum(l.seconds) AS delta FROM new_logs l WHERE l.voided_at IS NULL
      GROUP BY l.task_id HAVING sum(l.seconds) <> 0 ORDER BY l.task_id
    LOOP
      UPDATE hub.task SET spent_seconds = spent_seconds + changed.delta WHERE id = changed.task_id;
    END LOOP;
  ELSE
    -- a task whose sum stays (an update that changes nothing) is not touched, so it takes no lock of the task
    FOR changed IN
      SELECT c.task_id, sum(c.seconds) AS delta FROM (
        SELECT l.task_id, l.seconds FROM new_logs l WHERE l.voided_at IS NULL
        UNION ALL SELECT l.task_id, -l.seconds FROM old_logs l WHERE l.voided_at IS NULL) c
      GROUP BY c.task_id HAVING sum(c.seconds) <> 0 ORDER BY c.task_id
    LOOP
      UPDATE hub.task SET spent_seconds = spent_seconds + changed.delta WHERE id = changed.task_id;
    END LOOP;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.work_log_spent() FROM PUBLIC;
-- statement triggers with transition tables: PostgreSQL allows a transition table only on a trigger of one event and
-- without a column list, so the insert and the update (the void) are a trigger each
CREATE TRIGGER work_log_spent AFTER INSERT ON hub.work_log REFERENCING NEW TABLE AS new_logs
  FOR EACH STATEMENT EXECUTE FUNCTION hub.work_log_spent();
ALTER TABLE hub.work_log ENABLE ALWAYS TRIGGER work_log_spent;
CREATE TRIGGER work_log_spent_void AFTER UPDATE ON hub.work_log REFERENCING OLD TABLE AS old_logs NEW TABLE AS new_logs
  FOR EACH STATEMENT EXECUTE FUNCTION hub.work_log_spent();
ALTER TABLE hub.work_log ENABLE ALWAYS TRIGGER work_log_spent_void;

-- the backfill in sixteen parts by the last hex digit of the task ID (module header)
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '0' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '1' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '2' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '3' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '4' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '5' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '6' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '7' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '8' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = '9' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = 'a' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = 'b' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = 'c' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = 'd' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = 'e' GROUP BY l.task_id) s WHERE t.id = s.task_id;
UPDATE hub.task t SET spent_seconds = s.spent FROM (SELECT l.task_id, sum(l.seconds) AS spent FROM hub.work_log l
  WHERE l.voided_at IS NULL AND right(l.task_id::text, 1) = 'f' GROUP BY l.task_id) s WHERE t.id = s.task_id;
