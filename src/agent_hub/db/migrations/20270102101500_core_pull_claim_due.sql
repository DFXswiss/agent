-- 20270102101500_core_pull_claim_due: A route that closes, reopens or creates a task never waits for the rows of pull requests a push holds (ADR-3826, fifth amendment)
-- requires: 20261231205001_core_pull_lock_order
--
-- A push, the first page of a reconciliation and the read of a pull request lock up to all open pull requests of a
-- repository until their transaction ends. A device's involvement row and a task that is closed, opened again or created
-- write `claimed` and `responsible_task` of such rows (`hub.core_pull_claimed()`), the task under the global audit lock.
-- So the route waited for the whole hold, and every other route behind the audit lock waited with it
-- (`WORK core_heads.routes_beside_holders`, over its maximum of 500 ms).
--
-- The two columns are derived, so they need not be written by the route. The branches 2 (a link), 3 (a task closed or
-- opened again) and 4 (a new task) only try the claim lock of each repository. Where it is free they find what to write
-- as before and write every row nobody holds at once; for a row another transaction holds they leave a mark in
-- `hub.core_pull_claim_due`. Where a read, a reconciliation or the job holds the claim lock they mark every pull request
-- the change reaches. So they wait for neither. The commit wakes the job `pulls.claims` (`agent_hub.pulls.claims`), which
-- waits for the holders in the background and then stores what the rule says.
--
-- Nothing is lost: the mark is written in the transaction of the change, so whoever reads the mark also reads the change.
-- The job removes only marks it read before it asked the rule, and it stores under the claim lock; whoever worked out an
-- older value under that lock removes no mark. Until then the row keeps the value from before the change. The decisions
-- about a session's work read the responsible task with `hub.core_pull_task_now()`, which applies the rule itself while a
-- mark stands.
--
-- The two locks by which the writers of the rule's inputs see each other stay, and only such writers hold them: the lock
-- of the task's state (a link and the close of its task) and that of the organization and prefix (a title and the new
-- task it names). A new task still waits for the second one while the writer of a title of its bucket waits for a row.
--
-- Branch 4 looks for the not claimed pull requests of the task's prefix. One whose claim ended but whose row still waits
-- reads as claimed, so the branch counts a marked one as well.
--
-- Branches 1 (a pull request written) and 5 (a changed `coordinated`, a background sync) are unchanged. The triggers and
-- the rights of `hub.core_pull_claimed()` stay (`CREATE OR REPLACE`). The previous hub code writes the same rows and
-- leaves the same marks; it has no job for them, so they wait for the first pass of a hub process of this release. No row
-- is written here. A restore writes alone and holds every row itself, so it leaves no mark.

CREATE TABLE hub.core_pull_claim_due (
  id      bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  repo_id uuid    NOT NULL,
  number  integer NOT NULL
);
CREATE INDEX core_pull_claim_due_pull ON hub.core_pull_claim_due (repo_id, number);
REVOKE ALL ON hub.core_pull_claim_due FROM PUBLIC;
GRANT SELECT, INSERT, DELETE ON hub.core_pull_claim_due TO {writer};

-- Writes the values of the pull requests (three arrays of one length) whose rows are free, in the order of repository and
-- number, and marks the others; how many it marked. The caller holds the claim lock of their repositories.
CREATE FUNCTION hub.core_pull_claim_store(pulls uuid[], claims boolean[], owners uuid[]) RETURNS integer
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  marked integer;
BEGIN
  WITH held AS MATERIALIZED (
    SELECT q.id FROM hub.core_pull q WHERE q.id = ANY(pulls)
      ORDER BY q.repo_id, q.number FOR NO KEY UPDATE SKIP LOCKED
  ), written AS (
    UPDATE hub.core_pull p SET claimed = n.claimed, responsible_task = n.owner
      FROM unnest(pulls, claims, owners) AS n(id, claimed, owner) JOIN held h ON h.id = n.id
      WHERE p.id = n.id
  )
  INSERT INTO hub.core_pull_claim_due (repo_id, number)
    SELECT q.repo_id, q.number FROM hub.core_pull q
      WHERE q.id = ANY(pulls) AND NOT EXISTS (SELECT 1 FROM held h WHERE h.id = q.id);
  GET DIAGNOSTICS marked = ROW_COUNT;
  IF marked > 0 THEN
    -- delivered with the commit, once per transaction however many marks it leaves
    PERFORM pg_notify('hub_job_wake', 'pulls.claims');
  END IF;
  RETURN marked;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_claim_store(uuid[], boolean[], uuid[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_pull_claim_store(uuid[], boolean[], uuid[]) TO {writer};

-- Marks the pull requests (two arrays of one length) whose repository's claim lock somebody else holds.
CREATE FUNCTION hub.core_pull_claim_leave(repos uuid[], numbers integer[]) RETURNS void
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.core_pull_claim_due (repo_id, number) SELECT n.repo, n.num FROM unnest(repos, numbers) AS n(repo, num);
  IF FOUND THEN
    PERFORM pg_notify('hub_job_wake', 'pulls.claims');
  END IF;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_claim_leave(uuid[], integer[]) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_pull_claim_leave(uuid[], integer[]) TO {writer};

-- The responsible task of a pull request as a decision reads it: the stored one, or that of the rule while a mark stands.
CREATE FUNCTION hub.core_pull_task_now(repo uuid, num integer, org uuid, title text, stored uuid) RETURNS uuid
  LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT CASE WHEN EXISTS (SELECT 1 FROM hub.core_pull_claim_due d WHERE d.repo_id = repo AND d.number = num)
    THEN hub.core_pull_responsible_now(repo, num, org, title) ELSE stored END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_task_now(uuid, integer, uuid, text, uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.core_pull_task_now(uuid, integer, uuid, text, uuid) TO {writer};

-- The locks (the header of `20261222190503_core_pull_responsible_task`): every branch takes them before it reads, and
-- each statement of this function reads with a new snapshot (READ COMMITTED, a volatile function), so it reads what the
-- transaction it waited for committed. Nobody else writes the two columns of a repository while its claim lock is held,
-- so the values found stay right until they are stored, or a mark stands. Trying a lock never waits; once it is held
-- others may wait for it, and the branches that only try wait for nothing after it.
CREATE OR REPLACE FUNCTION hub.core_pull_claimed() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  repo_key bigint;
  reached boolean := false;
  repos uuid[];
  numbers integer[];
  pulls uuid[];
  claims boolean[];
  owners uuid[];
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
    IF NOT pg_try_advisory_xact_lock(hashtextextended('core_pull_claimed:' || NEW.repo_id, 0)) THEN
      -- by its number: the holder may be the writer of the pull request itself, whose row is not there to read yet
      PERFORM hub.core_pull_claim_leave(ARRAY[NEW.repo_id], ARRAY[NEW.number]);
      RETURN NULL;
    END IF;
    SELECT array_agg(q.id), array_agg(q.claimed OR n.claimed), array_agg(n.task) INTO pulls, claims, owners
      FROM hub.core_pull q CROSS JOIN LATERAL (SELECT
        hub.core_pull_claimed_now(q.repo_id, q.number, q.org_id) AS claimed,
        hub.core_pull_responsible_now(q.repo_id, q.number, q.org_id, q.title) AS task) n
      WHERE q.repo_id = NEW.repo_id AND q.number = NEW.number AND q.org_id = NEW.org_id
        AND ((n.claimed AND NOT q.claimed) OR q.responsible_task IS DISTINCT FROM n.task);
    IF pulls IS NOT NULL THEN
      PERFORM hub.core_pull_claim_store(pulls, claims, owners);
    END IF;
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
    -- claimed or marked pull requests of its organization whose title has its prefix (one probe of the index
    -- `core_pull_title_prefix`; none for almost every task, which then takes no other lock), tries their repositories' locks
    -- in the order of their keys, then their values; the prefix's lock is its bucket's (`hub.core_pull_title_lock`), so
    -- a transaction of many tasks holds at most 256 in all; a restore takes none (the header)
    PERFORM pg_advisory_xact_lock(742180101);
    IF current_setting('agent_hub.restoring', true) IS DISTINCT FROM 'on' THEN
      PERFORM pg_advisory_xact_lock(hub.core_pull_title_lock(NEW.org_id, substr(NEW.id::text, 1, 8)));
    END IF;
    FOR repo_key IN
      SELECT k FROM (SELECT DISTINCT hashtextextended('core_pull_claimed:' || p.repo_id, 0) AS k FROM hub.core_pull p
        WHERE p.org_id = NEW.org_id AND left(p.title, 11) = substr(NEW.id::text, 1, 8) || ' - ' AND (NOT p.claimed
          OR EXISTS (SELECT 1 FROM hub.core_pull_claim_due d WHERE d.repo_id = p.repo_id AND d.number = p.number))) keys
      ORDER BY k
    LOOP
      reached := true;
      IF NOT pg_try_advisory_xact_lock(repo_key) THEN
        SELECT array_agg(p.repo_id), array_agg(p.number) INTO repos, numbers FROM hub.core_pull p
          WHERE p.org_id = NEW.org_id AND left(p.title, 11) = substr(NEW.id::text, 1, 8) || ' - ' AND (NOT p.claimed
            OR EXISTS (SELECT 1 FROM hub.core_pull_claim_due d WHERE d.repo_id = p.repo_id AND d.number = p.number));
        PERFORM hub.core_pull_claim_leave(repos, numbers);
        RETURN NULL;
      END IF;
    END LOOP;
    IF NOT reached THEN
      RETURN NULL;
    END IF;
    SELECT array_agg(q.id), array_agg(q.claimed), array_agg(t.task) INTO pulls, claims, owners
      FROM hub.core_pull q CROSS JOIN LATERAL (SELECT hub.core_pull_title_task(q.repo_id, q.org_id, q.title) AS task) t
      WHERE q.org_id = NEW.org_id AND left(q.title, 11) = substr(NEW.id::text, 1, 8) || ' - ' AND NOT q.claimed
        AND q.responsible_task IS DISTINCT FROM t.task;
    IF pulls IS NOT NULL THEN
      PERFORM hub.core_pull_claim_store(pulls, claims, owners);
    END IF;
    RETURN NULL;
  END IF;
  -- 3: a task closed or opened again (its row locked by the update): the audit lock (`AUDIT_LOCK`, the header's order),
  -- the task's lock exclusive (a link not yet committed has committed then and is read below), then tries the locks of the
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
    IF NOT pg_try_advisory_xact_lock(repo_key) THEN
      SELECT array_agg(w.repo_id), array_agg(w.number) INTO repos, numbers
        FROM (SELECT DISTINCT x.repo_id, x.number FROM hub.core_pull_task x WHERE x.task_id = NEW.id
          AND x.role IN ('created', 'adopted', 'pushed', 'rebased', 'resolved_conflicts', 'asked')) w;
      PERFORM hub.core_pull_claim_leave(repos, numbers);
      RETURN NULL;
    END IF;
  END LOOP;
  SELECT array_agg(n.id), array_agg(n.claimed), array_agg(n.task) INTO pulls, claims, owners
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
          OR q.responsible_task IS DISTINCT FROM COALESCE(r.task, hub.core_pull_title_task(q.repo_id, q.org_id, q.title)))) n;
  IF pulls IS NOT NULL THEN
    PERFORM hub.core_pull_claim_store(pulls, claims, owners);
  END IF;
  RETURN NULL;
END
$$;
