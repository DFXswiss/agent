-- 20261214231556_core_pull_claimed: A core pull request remembers that one of its links names its task, so task=none reads only the others (ADR-1137 section 7).
-- requires: 20261214110324_core_pulls
--
-- `core_pull.claimed` is true when a `hub.core_pull_task` row of the pull request makes the rule of ADR-1137 section
-- 6 name a task: a row of role `created` or of source `title` whose task the hub knows (rules `created`,
-- `created_closed` and `title` by a row), or a row of a working role whose task is not closed (rule `working`; the
-- roles of `agent_hub.contexts.watch.WORKING_ROLES`). A pull request that is not claimed has a responsible task only by
-- the match of its stored title. `task=none` of the read routes (`agent_hub.pulls.read`) therefore reads only the open
-- pull requests that are not claimed (the index `core_pull_unclaimed`) and checks their titles, instead of finding the
-- task of every open pull request.
--
-- The database keeps the column itself (`hub.core_pull_claimed()`), whatever writes the rows: a new pull request takes
-- the value of the links written before it (a link may come before the reader writes the pull request), a new link
-- that names a task sets it, and a task that is closed or opened again sets it anew for the pull requests it has a
-- working row of. The links are append-only, the hub deletes no task, and a link is written only for a task of the
-- hub, so nothing else changes it. The column is derived, so a change of it alone keeps no version (`hub.keep_row()`'s
-- bump columns, `agent_hub.storage.history`); every existing pull request gets its value here.
--
-- Concurrent writers: a trigger sees only the committed rows of other transactions, so the three writers (the pull
-- request, a link, the close or reopen of a task) wait for each other, and each computes the claim only after it holds
-- its locks: the transaction-level advisory lock of the repository (`core_pull_claimed:<repo_id>`) in all three, so a
-- pull request written while a link of it is not yet committed (or the other way round) is computed by the later of the
-- two; and the transaction-level advisory lock of the task (`core_pull_task_state:<task_id>`), which a working row takes
-- shared and only the close or reopen of the task takes exclusive, so a working row and a change of its task's state
-- wait for each other. The task's lock is no lock of its row: the hub's writers of `hub.task` update it in either order
-- with the audit lock (the tasks area takes the audit lock first, a session's transition locks the row first and audits
-- afterwards), so a row lock of a working row could close a cycle with any of them; the advisory lock conflicts with
-- nothing but a change of the state between open and closed. The repository's lock is per repository, not per pull
-- request, so a transaction that writes many pull requests or links (a reconcile) takes one advisory lock per
-- repository, never one per row; a backup restore (`agent_hub.backup.restore`, alone on the database under its
-- `ACCESS EXCLUSIVE` locks and the setting `agent_hub.restoring`) takes no task lock, so it never takes one per task.
--
-- Lock order, one for every writer of `hub.task` and of the claims (no two of them deadlock):
--   1. the global audit lock (`agent_hub.audit.chain.AUDIT_LOCK`, the key 742180101; reentrant);
--   2. the task: its row (the writers of `hub.task`), then its advisory lock (`core_pull_task_state:<task_id>`);
--   3. the repositories' advisory locks (`core_pull_claimed:<repo_id>`, a close or reopen in the order of their keys);
--   4. the rows of `hub.core_pull`.
-- The device's involvement row with a working role (`agent_hub.contexts.involvement.register`) takes the audit lock
-- before it writes the link, so its task lock and repository lock come after it. A close or reopen takes the audit
-- lock in this trigger before the task's and the repositories' locks: a writer of the state that holds it already
-- (every writer of the tasks area by its events) keeps it, one that locked the task's row first (2) would take it at
-- its attention refresh anyway (`agent_hub.attention.store`) and takes it here before 2's advisory lock. A writer of a
-- pull request or of a title link (`agent_hub.pulls.store.write_pull`, `agent_hub.pulls.handoff.write_pull`) takes only
-- 3 and 4 and no lock after them, so it never waits for 1 or 2 while holding one of them. Every other update of a task
-- (its activity, fields, status) takes none of these locks of the trigger and never waits for a working row.
--
-- The previous hub code writes the same rows; the column has a default and the triggers set it, so it runs unchanged.

ALTER TABLE hub.core_pull ADD COLUMN claimed boolean NOT NULL DEFAULT false;

-- whether a link of the pull request names a task (the header): the one definition every trigger uses
CREATE FUNCTION hub.core_pull_claimed_now(repo uuid, num integer, org uuid) RETURNS boolean
  LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT EXISTS (
    SELECT 1 FROM hub.core_pull_task x JOIN hub.task t ON t.id = x.task_id
    WHERE x.repo_id = repo AND x.number = num AND x.org_id = org
      AND (x.source = 'title' OR x.role = 'created'
        OR (x.role IN ('adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked') AND t.state <> 'closed')))
$$;
REVOKE ALL ON FUNCTION hub.core_pull_claimed_now(uuid, integer, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_pull_claimed_now(uuid, integer, uuid) TO {writer};

-- The locks (the header): every branch takes them before it reads, and each statement of this function reads with a
-- new snapshot (READ COMMITTED, a volatile function), so it reads what the transaction it waited for committed.
CREATE FUNCTION hub.core_pull_claimed() RETURNS trigger LANGUAGE plpgsql AS $$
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
REVOKE ALL ON FUNCTION hub.core_pull_claimed() FROM PUBLIC;
CREATE TRIGGER core_pull_claimed BEFORE INSERT ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_claimed();
CREATE TRIGGER core_pull_task_claims AFTER INSERT ON hub.core_pull_task
  FOR EACH ROW
  WHEN (NEW.source = 'title' OR NEW.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked'))
  EXECUTE FUNCTION hub.core_pull_claimed();
CREATE TRIGGER task_core_pull_claims AFTER UPDATE OF state ON hub.task
  FOR EACH ROW WHEN ((OLD.state = 'closed') IS DISTINCT FROM (NEW.state = 'closed'))
  EXECUTE FUNCTION hub.core_pull_claimed();

-- the history trigger of `20261214110324_core_pulls` with `claimed` among its bump columns
DROP TRIGGER core_pull_history ON hub.core_pull;
CREATE TRIGGER core_pull_history AFTER UPDATE OR DELETE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '', 'read_at,written_by,delivery_seq,claimed');

UPDATE hub.core_pull p SET claimed = true WHERE hub.core_pull_claimed_now(p.repo_id, p.number, p.org_id);

CREATE INDEX core_pull_unclaimed ON hub.core_pull (repo_id, number) WHERE state = 'open' AND NOT claimed;
