-- 20261219004512_task_close_triggers: the close of a task runs its date history and its claim trigger only for work they have (ADR-1191, V9)
-- requires: 20261216091853_work_dates
-- requires: 20261214231556_core_pull_claimed
-- requires: 20261216070634_task_history_when
--
-- A page of `POST /v1/device/pr-outcomes` that completes 50 tasks closes them in one update of `hub.task` (violation V9
-- of `docs/platform/hub-call-inventory.md`, ADR-1191). Of the 3.7 ms of that update at the volume of
-- `tests/platform/hub/contexts/test_merge_obligations_timing.py` (4 cores), its row triggers took 2.9 ms:
-- `task_core_pull_claims` 1.5 ms and `task_history_dates` 1.2 ms for the 50 rows. Every other close, reopen and update
-- of a task runs the same triggers.
--
-- `task_history_dates` (`20261216091853_work_dates`) called `hub.keep_row()` for every update of a task, which keeps
-- nothing unless the start or the due date changed: the function returned after it turned the old and the new row into
-- JSON and compared them. It now has the condition `WHEN (OLD.start_date IS DISTINCT FROM NEW.start_date OR
-- OLD.due_date IS DISTINCT FROM NEW.due_date)`, as `20261216070634_task_history_when` gave the other history triggers of
-- the task: PostgreSQL calls the function only for an update that changed one of the two dates. The rows of
-- `hub.row_history` stay the same: two dates differ in SQL exactly when they differ in the JSON the function compares
-- (`YYYY-MM-DD`), and an update the condition passes runs the function as before. Name, arguments and event stay.
--
-- `hub.core_pull_claimed()` sets the claims anew for a task that is closed or opened again: after its locks it read the
-- task's working links (`hub.core_pull_task`) twice, for the locks of their repositories and for the update of the
-- claims, also for the many tasks that have no working link of a core pull request. Its branch of a task now returns
-- after the task's lock when the task has no such link: the loop of the repositories' locks and the update would find
-- no row. The read is the same set the two statements read, under the same locks, so the claims and the locks taken
-- are what they were; the other branches are unchanged. The function's grants stay (`CREATE OR REPLACE`).
--
-- The previous hub code writes the same rows, so it runs on this schema unchanged.

DROP TRIGGER task_history_dates ON hub.task;
CREATE TRIGGER task_history_dates AFTER UPDATE ON hub.task
  FOR EACH ROW WHEN (OLD.start_date IS DISTINCT FROM NEW.start_date OR OLD.due_date IS DISTINCT FROM NEW.due_date)
  EXECUTE FUNCTION hub.keep_row('task', 'id', 'id', '', 'start_date,due_date', '');

-- The locks (the header of `20261214231556_core_pull_claimed`): every branch takes them before it reads, and each
-- statement of this function reads with a new snapshot (READ COMMITTED, a volatile function), so it reads what the
-- transaction it waited for committed.
CREATE OR REPLACE FUNCTION hub.core_pull_claimed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  repo_key bigint;
BEGIN
  IF TG_TABLE_NAME = 'core_pull' THEN
    PERFORM pg_advisory_xact_lock(hashtextextended('core_pull_claimed:' || NEW.repo_id, 0));
    NEW.claimed := hub.core_pull_claimed_now(NEW.repo_id, NEW.number, NEW.org_id);
    RETURN NEW;
  END IF;
  IF TG_TABLE_NAME = 'core_pull_task' THEN
    -- a working row counts only while its task is not closed: the task's lock shared, so a close or reopen of the
    -- task waits for this transaction, and this one for a close or reopen not yet committed (none during a restore)
    IF NEW.role IN ('adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked')
        AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
      PERFORM pg_advisory_xact_lock_shared(hashtextextended('core_pull_task_state:' || NEW.task_id, 0));
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('core_pull_claimed:' || NEW.repo_id, 0));
    IF hub.core_pull_claimed_now(NEW.repo_id, NEW.number, NEW.org_id) THEN
      UPDATE hub.core_pull SET claimed = true
        WHERE repo_id = NEW.repo_id AND number = NEW.number AND org_id = NEW.org_id AND NOT claimed;
    END IF;
    RETURN NULL;
  END IF;
  -- a task closed or opened again (its row locked by the update): the audit lock (`AUDIT_LOCK`, the header's order),
  -- the task's lock exclusive (a working row not yet committed has committed then and is read below), the locks of
  -- the repositories of its working rows in the order of their keys (the index `core_pull_task_task`), then the claims
  PERFORM pg_advisory_xact_lock(742180101);
  PERFORM pg_advisory_xact_lock(hashtextextended('core_pull_task_state:' || NEW.id, 0));
  -- a task without a working row has no repository to lock and no claim to set
  IF NOT EXISTS (SELECT 1 FROM hub.core_pull_task x
      WHERE x.task_id = NEW.id AND x.role IN ('adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked')) THEN
    RETURN NULL;
  END IF;
  FOR repo_key IN
    SELECT k FROM (SELECT DISTINCT hashtextextended('core_pull_claimed:' || x.repo_id, 0) AS k
      FROM hub.core_pull_task x
      WHERE x.task_id = NEW.id AND x.role IN ('adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked')) keys
    ORDER BY k
  LOOP
    PERFORM pg_advisory_xact_lock(repo_key);
  END LOOP;
  UPDATE hub.core_pull p SET claimed = NOT p.claimed
    FROM (SELECT DISTINCT x.repo_id, x.number FROM hub.core_pull_task x
          WHERE x.task_id = NEW.id AND x.role IN ('adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked')) w
    WHERE p.repo_id = w.repo_id AND p.number = w.number
      AND p.claimed <> hub.core_pull_claimed_now(p.repo_id, p.number, p.org_id);
  RETURN NULL;
END
$$;
