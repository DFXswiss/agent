-- 20261222190503_core_pull_responsible_task: A core pull request keeps its responsible task, so the filter by responsible person reads it by index (ADR-1191 V47)
-- requires: 20261219004512_task_close_triggers
-- requires: 20261215213012_core_pull_facts
-- requires: 20261214173809_core_pull_stages
-- requires: 20261218204032_core_pull_changed_ci
--
-- `core_pull.responsible_task` is the responsible task of ADR-1137 section 6 (`agent_hub.pulls.tasks.responsible`) of the
-- pull request: the task the rule takes from its rows of `hub.core_pull_task` (`created` while open, `working`,
-- `created_closed`, `title` - `tasks.RESPONSIBLE_BY_ROWS`), else the one task the prefix of its stored title names in a
-- coordinated repository (`tasks.responsible_join`'s title match), else null. The filter by responsible person of the
-- Pull Requests page (ADR-1516 sections 6 and 11, `agent_hub.pulls.overview`, `agent_hub.pulls.every`) reads it by the
-- index `core_pull_open_responsible` for the person's tasks, instead of running the rule over the person's or every open
-- pull request at each request (ADR-1191 V47: up to 154 ms on a work VM of 1 core). The column is derived like
-- `claimed` (migration `20261214231556_core_pull_claimed`), so a change of it alone keeps no version (a bump column of
-- `hub.keep_row()`, `agent_hub.storage.history`); every existing pull request gets its value here. For the same reason
-- a change of it alone moves no `changed_at` (ADR-1316 P5): `hub.core_pull_changed()` is replaced with the function of
-- `20261218204032_core_pull_changed_ci`, unchanged except that `responsible_task` joins the columns whose change alone
-- moves nothing, before the back-fill, so neither the back-fill nor a link, a task closed, opened again or created or
-- a change of `coordinated` moves it; a changed title still does.
--
-- The database keeps it in the transaction of every write of its inputs, so a read never sees a value older than the rows
-- it reads and needs no fallback to the rule:
--   1. a pull request written (insert) or its title changed: its own value (`core_pull_claimed`, `core_pull_responsible`);
--   2. a link written (`core_pull_task_claims`): the value of its pull request;
--   3. a task closed or opened again (`task_core_pull_claims`): the values of the pull requests with a row of the task
--      in a role the rule reads by the task's state (`agent_hub.contexts.watch.WORKING_ROLES`, `created` among them),
--      in one grouped pass;
--   4. a task created (`task_core_pull_titles`): the values of the not claimed pull requests of the organization whose
--      title has the task's prefix (the index `core_pull_title_prefix`) - a second task of the same prefix ends a match;
--   5. a repository's `coordinated` changed (`core_repo_core_pull_titles`): the values of its not claimed pull requests
--      with a prefix in their title.
-- The links are append-only, the hub deletes no task and changes no task's organization, and nothing else writes the
-- inputs, so nothing else changes it.
--
-- Locks: the order of `20261214231556_core_pull_claimed` (the audit lock, the task, the repositories' locks
-- `core_pull_claimed:<repo_id>` in the order of their keys, the rows of `hub.core_pull`), with a new lock between the
-- task and the repositories - the lock of an organization and a task prefix - so the order is the audit lock, the task,
-- the prefix, the repositories, the rows. The prefix's lock is one of 256 in all (`hub.core_pull_title_lock`: the key
-- of `core_pull_title:<bucket>`, the bucket the hash of the organization and the prefix together modulo 256), so a
-- transaction that writes many tasks or titles holds at most 256 of them, whatever the number of organizations, never
-- one per task (a seed of 20,000 tasks in one statement ran out of shared memory, `max_locks_per_transaction`, and with
-- a bucket per organization 100,000 tasks of 100 organizations did); two prefixes of one bucket, of one organization or
-- of two, only wait for each other, and each still reads what the other committed:
--   - a link of role `created` takes its task's lock shared, as a working link did: the value of rule `created` depends
--     on the task's state (the device's involvement row takes the audit lock before any link,
--     `agent_hub.contexts.involvement.register`, so the order holds);
--   - a created task takes the audit lock, then its prefix's lock exclusive before it looks for pull requests of its
--     prefix, then their repositories' locks, as a close does; a task without such pull requests takes no other lock;
--   - a writer of a pull request whose title has a prefix takes the prefix's lock shared before the repository's
--     (`agent_hub.pulls.tasks.lock_claims` with the title, before it locks the row; the trigger again, reentrant), so
--     a title and a task of its prefix never write at once: whichever comes second reads what the first committed;
--   - a change of `coordinated` (the sync of the list, under its own lock `agent_hub.pulls.sync.LOCK_KEY`, which no
--     holder of a repository's lock waits for) takes the locks of every repository whose `coordinated` it changes, in
--     the order of their keys, before its first change (`agent_hub.pulls.sync.write_list`; the trigger again,
--     reentrant), so it never holds one while it waits for another that a close holds.
-- A backup restore (`agent_hub.backup.restore`, alone on the database under its `ACCESS EXCLUSIVE` locks and the setting
-- `agent_hub.restoring`) takes no prefix lock, neither for a task nor for a title, as it takes no task lock (lines 30-31
-- of `20261214231556_core_pull_claimed`): it inserts every row in one transaction, so one lock per organization and
-- prefix would exhaust the lock table (`max_locks_per_transaction`); it never calls `tasks.lock_claims`.
--
-- The previous hub code writes the same rows; the column is nullable and the triggers set it. Its writers of a pull
-- request take the repository's lock before the row without the prefix's, so a title write of that code can deadlock
-- with a task insert of the same prefix (the trigger then takes the prefix's lock after the repository's); PostgreSQL's
-- deadlock detector ends one of the two transactions.

ALTER TABLE hub.core_pull ADD COLUMN responsible_task uuid;

-- the key of the advisory lock of an organization and a task prefix (the header): one of 256 in all, the organization
-- and the prefix hashed together, taken by the triggers and by `agent_hub.pulls.tasks.lock_claims` alike
CREATE FUNCTION hub.core_pull_title_lock(org uuid, prefix text) RETURNS bigint
  LANGUAGE sql IMMUTABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT hashtextextended('core_pull_title:' || (hashtextextended(org::text || ':' || prefix, 0) & 255)::text, 0)
$$;
REVOKE ALL ON FUNCTION hub.core_pull_title_lock(uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_pull_title_lock(uuid, text) TO {writer};

-- the title match of `tasks.responsible_join` (`tm`): the one task of the organization whose ID starts with the 8 hex
-- digits before ` - ` at the start of the title, only in a coordinated repository (ADR-1516 section 2); null otherwise
CREATE FUNCTION hub.core_pull_title_task(repo uuid, org uuid, title text) RETURNS uuid
  LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT CASE WHEN count(*) = 1 THEN (array_agg(y.id))[1] END FROM (
    SELECT y.id FROM hub.task y
    WHERE title ~ '^[0-9a-f]{8} - '
      AND y.id BETWEEN (CASE WHEN title ~ '^[0-9a-f]{8} - '
                          THEN (substr(title, 1, 8) || '-0000-0000-0000-000000000000')::uuid END)
                   AND (CASE WHEN title ~ '^[0-9a-f]{8} - '
                          THEN (substr(title, 1, 8) || '-ffff-ffff-ffff-ffffffffffff')::uuid END)
      AND y.org_id = org
      AND EXISTS (SELECT 1 FROM hub.core_repo cr WHERE cr.id = repo AND cr.coordinated)
    LIMIT 2) y
$$;
REVOKE ALL ON FUNCTION hub.core_pull_title_task(uuid, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_pull_title_task(uuid, uuid, text) TO {writer};

-- the responsible task of one pull request: the rule by its rows (`tasks.RESPONSIBLE_BY_ROWS`, word for word; a test
-- compares them), else the title match
CREATE FUNCTION hub.core_pull_responsible_now(repo uuid, num integer, org uuid, title text) RETURNS uuid
  LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT COALESCE(
    (SELECT COALESCE(CASE WHEN (array_agg(xt.state <> 'closed' ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1] THEN (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1] END, (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked') AND xt.state <> 'closed'))[1], (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1], (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'title'))[1])
       FROM hub.core_pull_task x JOIN hub.task xt ON xt.id = x.task_id
       WHERE x.repo_id = repo AND x.number = num AND x.org_id = org),
    hub.core_pull_title_task(repo, org, title))
$$;
REVOKE ALL ON FUNCTION hub.core_pull_responsible_now(uuid, integer, uuid, text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_pull_responsible_now(uuid, integer, uuid, text) TO {writer};

-- The locks (the header): every branch takes them before it reads, and each statement of this function reads with a
-- new snapshot (READ COMMITTED, a volatile function), so it reads what the transaction it waited for committed.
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
      FROM hub.core_pull q CROSS JOIN LATERAL (SELECT hub.core_pull_title_task(q.repo_id, q.org_id, q.title) AS task) n
      WHERE q.repo_id = NEW.id AND NOT q.claimed AND q.title ~ '^[0-9a-f]{8} - ' AND p.id = q.id
        AND p.responsible_task IS DISTINCT FROM n.task;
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
      FROM hub.core_pull q CROSS JOIN LATERAL (SELECT hub.core_pull_title_task(q.repo_id, q.org_id, q.title) AS task) n
      WHERE q.org_id = NEW.org_id AND left(q.title, 11) = substr(NEW.id::text, 1, 8) || ' - ' AND NOT q.claimed
        AND p.id = q.id AND p.responsible_task IS DISTINCT FROM n.task;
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
  UPDATE hub.core_pull p
    SET claimed = r.claimed, responsible_task = COALESCE(r.task, hub.core_pull_title_task(p.repo_id, p.org_id, p.title))
    FROM (SELECT x.repo_id, x.number,
            bool_or(x.source = 'title' OR x.role = 'created'
              OR (x.role IN ('adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked') AND xt.state <> 'closed'))
              AS claimed,
            COALESCE(CASE WHEN (array_agg(xt.state <> 'closed' ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1] THEN (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1] END, (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked') AND xt.state <> 'closed'))[1], (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1], (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'title'))[1])
              AS task
          FROM hub.core_pull_task x JOIN hub.task xt ON xt.id = x.task_id
          WHERE x.org_id = NEW.org_id AND (x.repo_id, x.number) IN (SELECT w.repo_id, w.number FROM hub.core_pull_task w
            WHERE w.task_id = NEW.id AND w.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked'))
          GROUP BY x.repo_id, x.number) r
    WHERE p.repo_id = r.repo_id AND p.number = r.number AND p.org_id = NEW.org_id
      AND (p.claimed <> r.claimed
        OR p.responsible_task IS DISTINCT FROM COALESCE(r.task, hub.core_pull_title_task(p.repo_id, p.org_id, p.title)));
  RETURN NULL;
END
$$;

-- 1: a changed title (the insert is `core_pull_claimed` of `20261214231556_core_pull_claimed`); 2: a link of every role
-- the rule reads (the condition of `core_pull_task_claims` already names them all: `created` and the working roles, and
-- the title rows); 3: `task_core_pull_claims` as it is; 4 and 5 new
CREATE TRIGGER core_pull_responsible BEFORE UPDATE OF title ON hub.core_pull
  FOR EACH ROW WHEN (OLD.title IS DISTINCT FROM NEW.title)
  EXECUTE FUNCTION hub.core_pull_claimed();
CREATE TRIGGER task_core_pull_titles AFTER INSERT ON hub.task
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_claimed();
CREATE TRIGGER core_repo_core_pull_titles AFTER UPDATE OF coordinated ON hub.core_repo
  FOR EACH ROW WHEN (OLD.coordinated IS DISTINCT FROM NEW.coordinated)
  EXECUTE FUNCTION hub.core_pull_claimed();

-- the history trigger of `20261215213012_core_pull_facts` with `responsible_task` among its bump columns
DROP TRIGGER core_pull_history ON hub.core_pull;
CREATE TRIGGER core_pull_history AFTER UPDATE OR DELETE ON hub.core_pull
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'id', '', '', '',
    'read_at,written_by,delivery_seq,claimed,changed_at,responsible_task');

-- the function of `20261218204032_core_pull_changed_ci` with `responsible_task` among the columns whose change alone
-- moves no `changed_at` (the header); the trigger and the function's rights stay as they are (`CREATE OR REPLACE`)
CREATE OR REPLACE FUNCTION hub.core_pull_changed() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    NEW.changed_at := COALESCE(NEW.changed_at, NEW.read_at);
  ELSIF (to_jsonb(NEW) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at', 'ci', 'ci_counts',
        'class', 'merge_ready', 'responsible_task'])
      IS DISTINCT FROM
      (to_jsonb(OLD) - ARRAY['read_at', 'written_by', 'delivery_seq', 'claimed', 'changed_at', 'ci', 'ci_counts',
        'class', 'merge_ready', 'responsible_task']) THEN
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.read_at);
  ELSE
    NEW.changed_at := GREATEST(OLD.changed_at, NEW.changed_at);  -- a check or review comment set it, never back
  END IF;
  RETURN NEW;
END
$$;

-- the back-fill: every pull request's task in one grouped pass over the rows, the title match for the others
UPDATE hub.core_pull p SET responsible_task = COALESCE(r.task, hub.core_pull_title_task(p.repo_id, p.org_id, p.title))
  FROM hub.core_pull q
  LEFT JOIN (SELECT x.repo_id, x.number,
      COALESCE(CASE WHEN (array_agg(xt.state <> 'closed' ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1] THEN (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1] END, (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked') AND xt.state <> 'closed'))[1], (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'operation' AND x.role = 'created'))[1], (array_agg(x.task_id ORDER BY x.at DESC, x.id DESC) FILTER (WHERE x.source = 'title'))[1])
        AS task
      FROM hub.core_pull_task x JOIN hub.task xt ON xt.id = x.task_id
      GROUP BY x.repo_id, x.number) r ON r.repo_id = q.repo_id AND r.number = q.number
  WHERE p.id = q.id AND COALESCE(r.task, hub.core_pull_title_task(q.repo_id, q.org_id, q.title)) IS NOT NULL;

-- the person's open pull requests: the reads of the filter by responsible person (`agent_hub.pulls.overview`)
CREATE INDEX core_pull_open_responsible ON hub.core_pull (responsible_task, repo_id) WHERE state = 'open';
