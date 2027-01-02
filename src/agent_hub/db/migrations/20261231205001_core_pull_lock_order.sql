-- 20261231205001_core_pull_lock_order: The triggers lock several core pull requests in the order of their numbers (ADR-3826, fourth amendment)
-- requires: 20261226132046_core_head_light
-- requires: 20261222190503_core_pull_responsible_task
--
-- A statement that updates several rows of `hub.core_pull` locks them in the order its plan finds them. Two of them, or
-- one of them and a writer that takes the rows in the order of their numbers, could each hold a row the other one waits
-- for (`agent_hub.pulls.locks`, point 5). The two trigger functions that update several rows take them in the order of
-- their repository and number now, before they update the first.
--
-- `hub.core_pull_changed_by()` is replaced with the function of `20261226132046_core_head_light`, unchanged except that
-- a check locks every pull request of its head in that order, also one whose `changed_at` stays: so whatever the writer
-- of the check does with them afterwards asks for no further row.
--
-- `hub.core_pull_claimed()` is replaced with the function of `20261222190503_core_pull_responsible_task`, unchanged
-- except for the updates of the branches 3 (a task closed or opened again), 4 (a new task) and 5 (a changed
-- `coordinated`): each finds the rows to change with their new values, locks those alone in that order, and then writes
-- them. The locks before the rows, their order and the rule of the values stay.
--
-- The triggers and the rights of both functions stay (`CREATE OR REPLACE`). No row is written.

CREATE OR REPLACE FUNCTION hub.core_pull_changed_by() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  due boolean;
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;  -- a restore writes `changed_at` as it was kept
  END IF;
  IF TG_TABLE_NAME = 'core_check' THEN
    IF NEW.kind = 'status' AND NEW.name IN ('agent/hub', 'agent/light-checks') THEN
      RETURN NULL;  -- the hub's own words are no change of the head they explain
    END IF;
    IF TG_OP = 'UPDATE' AND (NEW.status, NEW.conclusion) IS NOT DISTINCT FROM (OLD.status, OLD.conclusion) THEN
      RETURN NULL;
    END IF;
    -- every pull request of the head, locked in the order of the numbers (the header); the update runs only when one is
    -- due, so of the many checks of one read only the first pays for it, and a head without a pull request none
    SELECT bool_or(q.changed_at IS NULL OR q.changed_at < NEW.read_at) INTO due
      FROM (SELECT p.changed_at FROM hub.core_pull p WHERE p.repo_id = NEW.repo_id AND p.head_sha = NEW.head_sha
        ORDER BY p.number FOR NO KEY UPDATE) q;
    IF due THEN
      UPDATE hub.core_pull SET changed_at = NEW.read_at
        WHERE repo_id = NEW.repo_id AND head_sha = NEW.head_sha AND (changed_at IS NULL OR changed_at < NEW.read_at);
    END IF;
    RETURN NULL;
  END IF;
  IF TG_OP = 'UPDATE' AND (NEW.run, NEW.head_sha, NEW.result, NEW.defects)
      IS NOT DISTINCT FROM (OLD.run, OLD.head_sha, OLD.result, OLD.defects) THEN
    RETURN NULL;
  END IF;
  UPDATE hub.core_pull SET changed_at = NEW.read_at
    WHERE repo_id = NEW.repo_id AND number = NEW.number AND (changed_at IS NULL OR changed_at < NEW.read_at);
  RETURN NULL;
END
$$;

-- The locks (the header of `20261222190503_core_pull_responsible_task`): every branch takes them before it reads, and
-- each statement of this function reads with a new snapshot (READ COMMITTED, a volatile function), so it reads what the
-- transaction it waited for committed.
CREATE OR REPLACE FUNCTION hub.core_pull_claimed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  repo_key bigint;
BEGIN
  IF TG_TABLE_NAME = 'core_pull' THEN
    -- 1: a new pull request (its claim and its task) or a changed title (its task); a title with a task prefix first
    -- takes the lock of the organization and prefix shared (its bucket, `hub.core_pull_title_lock`), so a task of that
    -- prefix created meanwhile waits for this transaction and this one for it (branch 4; the hub's writers took it
    -- already, `tasks.lock_claims`); none during a restore (the header)
    IF NEW.title ~ '^[0-9a-f]{8} - ' AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
      PERFORM pg_advisory_xact_lock_shared(hub.core_pull_title_lock(NEW.org_id, substr(NEW.title, 1, 8)));
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('core_pull_claimed:' || NEW.repo_id, 0));
    IF TG_OP = 'INSERT' THEN
      NEW.claimed := hub.core_pull_claimed_now(NEW.repo_id, NEW.number, NEW.org_id);
    END IF;
    NEW.responsible_task := hub.core_pull_responsible_now(NEW.repo_id, NEW.number, NEW.org_id, NEW.title);
    RETURN NEW;
  END IF;
  IF TG_TABLE_NAME = 'core_pull_task' THEN
    -- 2: a link of a role the rule reads by its task's state takes the task's lock shared, so a close or reopen of the
    -- task waits for this transaction, and this one for a close or reopen not yet committed (none during a restore)
    IF NEW.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked')
        AND current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
      PERFORM pg_advisory_xact_lock_shared(hashtextextended('core_pull_task_state:' || NEW.task_id, 0));
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('core_pull_claimed:' || NEW.repo_id, 0));
    UPDATE hub.core_pull p SET claimed = p.claimed OR n.claimed, responsible_task = n.task
      FROM (SELECT hub.core_pull_claimed_now(NEW.repo_id, NEW.number, NEW.org_id) AS claimed) c
      CROSS JOIN LATERAL (SELECT c.claimed,
        hub.core_pull_responsible_now(q.repo_id, q.number, q.org_id, q.title) AS task
        FROM hub.core_pull q WHERE q.repo_id = NEW.repo_id AND q.number = NEW.number AND q.org_id = NEW.org_id) n
      WHERE p.repo_id = NEW.repo_id AND p.number = NEW.number AND p.org_id = NEW.org_id
        AND ((n.claimed AND NOT p.claimed) OR p.responsible_task IS DISTINCT FROM n.task);
    RETURN NULL;
  END IF;
  IF TG_TABLE_NAME = 'core_repo' THEN
    -- 5: the title match of a repository's not claimed pull requests follows `coordinated` (the sync took the locks of
    -- its repositories in the order of their keys already, `sync.write_list`; reentrant)
    PERFORM pg_advisory_xact_lock(hashtextextended('core_pull_claimed:' || NEW.id, 0));
    UPDATE hub.core_pull p SET responsible_task = n.task
      FROM (SELECT q.id, t.task
        FROM hub.core_pull q CROSS JOIN LATERAL (SELECT hub.core_pull_title_task(q.repo_id, q.org_id, q.title) AS task) t
        WHERE q.repo_id = NEW.id AND NOT q.claimed AND q.title ~ '^[0-9a-f]{8} - '
          AND q.responsible_task IS DISTINCT FROM t.task
        ORDER BY q.number FOR NO KEY UPDATE OF q) n
      WHERE p.id = n.id;
    RETURN NULL;
  END IF;
  IF TG_OP = 'INSERT' THEN
    -- 4: a new task: the audit lock (the header's order; the hub creates a task under it already) and the lock of its
    -- organization and prefix exclusive, so a writer of a title of that prefix not yet committed has committed and
    -- one that comes later waits for this transaction (branch 1), as does a second task of the prefix; then the not
    -- claimed pull requests of its organization whose title has its prefix (one probe of the index
    -- `core_pull_title_prefix`; none for almost every task, which then takes no other lock), their repositories' locks
    -- in the order of their keys, then their values; the prefix's lock is its bucket's (`hub.core_pull_title_lock`), so
    -- a transaction of many tasks holds at most 256 in all; a restore takes none (the header)
    PERFORM pg_advisory_xact_lock(742180101);
    IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
      PERFORM pg_advisory_xact_lock(hub.core_pull_title_lock(NEW.org_id, substr(NEW.id::text, 1, 8)));
    END IF;
    IF NOT EXISTS (SELECT 1 FROM hub.core_pull p
        WHERE p.org_id = NEW.org_id AND left(p.title, 11) = substr(NEW.id::text, 1, 8) || ' - ' AND NOT p.claimed) THEN
      RETURN NULL;
    END IF;
    FOR repo_key IN
      SELECT k FROM (SELECT DISTINCT hashtextextended('core_pull_claimed:' || p.repo_id, 0) AS k FROM hub.core_pull p
        WHERE p.org_id = NEW.org_id AND left(p.title, 11) = substr(NEW.id::text, 1, 8) || ' - ' AND NOT p.claimed) keys
      ORDER BY k
    LOOP
      PERFORM pg_advisory_xact_lock(repo_key);
    END LOOP;
    UPDATE hub.core_pull p SET responsible_task = n.task
      FROM (SELECT q.id, t.task
        FROM hub.core_pull q CROSS JOIN LATERAL (SELECT hub.core_pull_title_task(q.repo_id, q.org_id, q.title) AS task) t
        WHERE q.org_id = NEW.org_id AND left(q.title, 11) = substr(NEW.id::text, 1, 8) || ' - ' AND NOT q.claimed
          AND q.responsible_task IS DISTINCT FROM t.task
        ORDER BY q.repo_id, q.number FOR NO KEY UPDATE OF q) n
      WHERE p.id = n.id;
    RETURN NULL;
  END IF;
  -- 3: a task closed or opened again (its row locked by the update): the audit lock (`AUDIT_LOCK`, the header's order),
  -- the task's lock exclusive (a link not yet committed has committed then and is read below), the locks of the
  -- repositories of its links in a role the rule reads by the state, in the order of their keys (the index
  -- `core_pull_task_task`), then their claims and tasks in one grouped pass over their rows
  PERFORM pg_advisory_xact_lock(742180101);
  PERFORM pg_advisory_xact_lock(hashtextextended('core_pull_task_state:' || NEW.id, 0));
  -- a task without such a link has no repository to lock and nothing to set
  IF NOT EXISTS (SELECT 1 FROM hub.core_pull_task x
      WHERE x.task_id = NEW.id AND x.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked')) THEN
    RETURN NULL;
  END IF;
  FOR repo_key IN
    SELECT k FROM (SELECT DISTINCT hashtextextended('core_pull_claimed:' || x.repo_id, 0) AS k
      FROM hub.core_pull_task x
      WHERE x.task_id = NEW.id AND x.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked')) keys
    ORDER BY k
  LOOP
    PERFORM pg_advisory_xact_lock(repo_key);
  END LOOP;
  UPDATE hub.core_pull p SET claimed = n.claimed, responsible_task = n.task
    FROM (SELECT q.id, r.claimed, COALESCE(r.task, hub.core_pull_title_task(q.repo_id, q.org_id, q.title)) AS task
      FROM hub.core_pull q
      JOIN (SELECT x.repo_id, x.number,
            bool_or(x.source = 'title' OR x.role = 'created'
              OR (x.role IN ('adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked') AND xt.state <> 'closed'))
              AS claimed,
            COALESCE(CASE WHEN (array_agg(xt.state <> 'closed' ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1] THEN (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1] END, (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked') AND xt.state <> 'closed'))[1], (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1], (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'title'))[1])
              AS task
          FROM hub.core_pull_task x JOIN hub.task xt ON xt.id = x.task_id
          WHERE x.org_id = NEW.org_id AND (x.repo_id, x.number) IN (SELECT w.repo_id, w.number FROM hub.core_pull_task w
            WHERE w.task_id = NEW.id AND w.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked'))
          GROUP BY x.repo_id, x.number) r ON r.repo_id = q.repo_id AND r.number = q.number
      WHERE q.org_id = NEW.org_id
        AND (q.claimed <> r.claimed
          OR q.responsible_task IS DISTINCT FROM COALESCE(r.task, hub.core_pull_title_task(q.repo_id, q.org_id, q.title)))
      ORDER BY q.repo_id, q.number FOR NO KEY UPDATE OF q) n
    WHERE p.id = n.id;
  RETURN NULL;
END
$$;
