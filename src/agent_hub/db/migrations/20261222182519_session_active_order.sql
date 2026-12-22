-- 20261222182519_session_active_order: the order key of the visible sessions and the number of open sessions per workgroup and VM, kept without a shared row
-- requires: 20261216070634_task_history_when
--
-- `GET /v1/monitoring/overview` (`agent_hub.monitoring.read.org_view`, V57 of docs/platform/hub-call-inventory.md)
-- lists the visible sessions of a member, the most recently active first, at most `read.SESSIONS_MAX`, and counts every
-- visible session (`sessions_total`) and those without a listed VM (ADR-086). It read every visible session, probed
-- its newest transition per row for the order and counted all rows with window functions before the top 2,000 were
-- kept: up to 83 ms of a request of up to 125 ms at 20,001 visible sessions on a work VM with 1 core (#2093).
--
-- `hub.session.active_at` is the order key: the `received_at` of the session's newest transition (highest `seq`), else
-- its `created_at`. The trigger `session_active_at` sets it on every insert from the transitions the session already
-- has (none for a new session: its `created_at`). The hub's transition writer sets it with the session's new state
-- (`agent_hub.sessions.transitions._UPDATE_ALL`); the deferred trigger `session_transition_active_at` moves it to the
-- newest added transition at the commit for every other writer (the previous hub code during a rollout, a test's seed)
-- and writes nothing when the value is already right. `hub.session_transition` is append-only
-- (`session_transition_no_change`), so nothing else changes the newest transition. A restore (`agent_hub.restoring`)
-- writes `active_at` as it was exported. The partial index `session_wg_active` reads the newest open sessions of one
-- workgroup in order; `session_wg_ended` the sessions of a workgroup that ended since a time.
--
-- The number of open sessions (`ended_at` IS NULL) per workgroup and VM (`''`: none) is the sum of
-- `hub.session_open_count` (the folded totals) and `hub.session_open_delta` (the changes not folded yet). The statement
-- triggers `session_open_delta`, `session_open_delta_change` and `session_open_delta_delete` of every insert, update and
-- delete of sessions only INSERT new delta rows, one per workgroup and VM a statement changes: no writer updates or
-- locks a shared row, so two writers never wait for each other's counts (#2093 Review 1: an in-place counter row made
-- unrelated writers wait up to 302.7 ms and two of them deadlock). The job `monitoring.session_counts` calls
-- `hub.session_open_fold()` every 10 s: in one transaction it deletes the delta rows it sees, adds their sums to the
-- totals and removes the totals that reach 0; only the fold writes the totals, under an advisory lock. A reader's single
-- statement sees either the deltas or the totals that took them in. Both tables are derived
-- (`agent_hub.storage.history` class 3c), no export carries them: a restore inserts the sessions, and the trigger counts
-- them again. The functions run with the owner's rights, so the hub code reads the numbers but cannot write them.
--
-- Back-fill: `active_at` of every session from its newest transition and the totals of the open sessions. The hub is
-- stopped while it migrates (runbooks/platform-release.md steps 4 and 5), so no request waits for these statements.
-- The previous hub code runs on this schema unchanged: it neither writes nor reads the new column and tables, and the
-- triggers keep them for its writes.

ALTER TABLE hub.session ADD COLUMN active_at timestamptz;
UPDATE hub.session s SET active_at = COALESCE((SELECT t.received_at FROM hub.session_transition t
  WHERE t.session_id = s.id ORDER BY t.seq DESC LIMIT 1), s.created_at);
ALTER TABLE hub.session ALTER COLUMN active_at SET NOT NULL;

CREATE INDEX session_wg_active ON hub.session (wg_id, active_at DESC, id DESC) WHERE ended_at IS NULL;
CREATE INDEX session_wg_ended ON hub.session (wg_id, ended_at) WHERE ended_at IS NOT NULL;

CREATE FUNCTION hub.session_active_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' AND NEW.active_at IS NOT NULL THEN
    RETURN NEW;  -- a restore writes `active_at` as it was kept
  END IF;
  NEW.active_at := COALESCE((SELECT t.received_at FROM hub.session_transition t WHERE t.session_id = NEW.id
    ORDER BY t.seq DESC LIMIT 1), NEW.created_at);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.session_active_at() FROM PUBLIC;
CREATE TRIGGER session_active_at BEFORE INSERT ON hub.session
  FOR EACH ROW EXECUTE FUNCTION hub.session_active_at();
ALTER TABLE hub.session ENABLE ALWAYS TRIGGER session_active_at;

-- Deferred to the commit: the hub's writer of transitions sets `active_at` in the row version it writes anyway, so the
-- trigger finds it equal and writes nothing; an immediate trigger would write a second version of the session row in
-- every transition, before the writer's own.
CREATE FUNCTION hub.session_transition_active_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_setting('agent_hub.restoring', true) IS NOT DISTINCT FROM 'on' THEN
    RETURN NULL;  -- a restore writes `active_at` as it was kept
  END IF;
  UPDATE hub.session s SET active_at = NEW.received_at
    WHERE s.id = NEW.session_id AND s.active_at IS DISTINCT FROM NEW.received_at
      AND NOT EXISTS (SELECT 1 FROM hub.session_transition t WHERE t.session_id = NEW.session_id AND t.seq > NEW.seq);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.session_transition_active_at() FROM PUBLIC;
CREATE CONSTRAINT TRIGGER session_transition_active_at AFTER INSERT ON hub.session_transition
  DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION hub.session_transition_active_at();
ALTER TABLE hub.session_transition ENABLE ALWAYS TRIGGER session_transition_active_at;

CREATE TABLE hub.session_open_count (
  wg_id    uuid    NOT NULL,
  vm_id    text    NOT NULL CHECK (vm_id = '' OR vm_id ~ '^vm-[0-9a-f]{{8}}$'),
  sessions integer NOT NULL,
  PRIMARY KEY (wg_id, vm_id)
);

CREATE TABLE hub.session_open_delta (
  id       bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  wg_id    uuid    NOT NULL,
  vm_id    text    NOT NULL CHECK (vm_id = '' OR vm_id ~ '^vm-[0-9a-f]{{8}}$'),
  sessions integer NOT NULL
);
CREATE INDEX session_open_delta_wg ON hub.session_open_delta (wg_id);

INSERT INTO hub.session_open_count (wg_id, vm_id, sessions)
  SELECT wg_id, COALESCE(vm_id, ''), count(*) FROM hub.session WHERE ended_at IS NULL GROUP BY 1, 2;

-- One statement trigger per kind of change: the changed rows of the statement (its transition tables) give one new
-- delta row per workgroup and VM whose number changes; an update that changes none of `ended_at`, `vm_id` and `wg_id`
-- (and a delete of ended sessions) adds up to no change and inserts nothing.
CREATE FUNCTION hub.session_open_delta() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    INSERT INTO hub.session_open_delta (wg_id, vm_id, sessions)
      SELECT n.wg_id, COALESCE(n.vm_id, ''), count(*) FROM added n WHERE n.ended_at IS NULL GROUP BY 1, 2;
  ELSIF TG_OP = 'DELETE' THEN
    INSERT INTO hub.session_open_delta (wg_id, vm_id, sessions)
      SELECT o.wg_id, COALESCE(o.vm_id, ''), -count(*) FROM removed o WHERE o.ended_at IS NULL GROUP BY 1, 2;
  ELSE
    INSERT INTO hub.session_open_delta (wg_id, vm_id, sessions)
      SELECT x.wg_id, x.vm_id, sum(x.d) FROM (
        SELECT o.wg_id, COALESCE(o.vm_id, '') AS vm_id, -1 AS d FROM before_rows o WHERE o.ended_at IS NULL
        UNION ALL SELECT n.wg_id, COALESCE(n.vm_id, ''), 1 FROM after_rows n WHERE n.ended_at IS NULL) x
      GROUP BY 1, 2 HAVING sum(x.d) <> 0;
  END IF;
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.session_open_delta() FROM PUBLIC;
CREATE TRIGGER session_open_delta AFTER INSERT ON hub.session
  REFERENCING NEW TABLE AS added FOR EACH STATEMENT EXECUTE FUNCTION hub.session_open_delta();
CREATE TRIGGER session_open_delta_change AFTER UPDATE ON hub.session
  REFERENCING OLD TABLE AS before_rows NEW TABLE AS after_rows FOR EACH STATEMENT
  EXECUTE FUNCTION hub.session_open_delta();
CREATE TRIGGER session_open_delta_delete AFTER DELETE ON hub.session
  REFERENCING OLD TABLE AS removed FOR EACH STATEMENT EXECUTE FUNCTION hub.session_open_delta();
ALTER TABLE hub.session ENABLE ALWAYS TRIGGER session_open_delta;
ALTER TABLE hub.session ENABLE ALWAYS TRIGGER session_open_delta_change;
ALTER TABLE hub.session ENABLE ALWAYS TRIGGER session_open_delta_delete;

-- The fold of the job `monitoring.session_counts`: the delta rows its snapshot sees go into the totals in one
-- transaction; the number of folded delta rows, or -1 when another fold holds the lock.
CREATE FUNCTION hub.session_open_fold() RETURNS integer
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
DECLARE
  folded integer;
BEGIN
  IF NOT pg_try_advisory_xact_lock(hashtextextended('hub.session_open_fold', 0)) THEN
    RETURN -1;
  END IF;
  WITH moved AS (DELETE FROM hub.session_open_delta RETURNING wg_id, vm_id, sessions),
    summed AS (SELECT wg_id, vm_id, sum(sessions) AS sessions FROM moved GROUP BY 1, 2 HAVING sum(sessions) <> 0),
    written AS (INSERT INTO hub.session_open_count AS c (wg_id, vm_id, sessions)
      SELECT wg_id, vm_id, sessions FROM summed ORDER BY 1, 2
      ON CONFLICT (wg_id, vm_id) DO UPDATE SET sessions = c.sessions + EXCLUDED.sessions RETURNING 1)
  SELECT count(*) INTO folded FROM moved;
  DELETE FROM hub.session_open_count WHERE sessions = 0;
  RETURN folded;
END
$$;
REVOKE ALL ON FUNCTION hub.session_open_fold() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION hub.session_open_fold() TO {writer};

REVOKE ALL ON hub.session_open_count FROM PUBLIC;
GRANT SELECT ON hub.session_open_count TO {writer};
REVOKE ALL ON hub.session_open_delta FROM PUBLIC;
GRANT SELECT ON hub.session_open_delta TO {writer};
