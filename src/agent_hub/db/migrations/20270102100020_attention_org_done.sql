-- 20270102100020_attention_org_done: the tasks closed since a start of a person's day per organization, and how many other organizations have some, kept by a job so that only the first request with a start waits for a count
-- requires: 0001_hub
-- requires: 0021_task_attention
-- requires: 20270102011540_attention_org_total
--
-- "Finished today" of `GET /v1/me/attention/organizations` was the one situation the hub still counted while it
-- answered (KONZEPT E-101): its day begins at the local midnight of the browser, which the hub did not store.
-- `attention_org_day` keeps the starts a person's browsers named, and `attention_org_done` per person, start and
-- organization what `attention_org_total` holds of the open tasks. The job `attention.organizations`
-- (`agent_hub.attention.organizations`) counts both tables.
--
-- The hub learns a start only from the request that names it first. That request stores it, wakes the job with its
-- commit and answers no number; the job counts the start once, outside the request, and tells the person. Every later
-- request reads the stored number. This first count is what remains open of E-101 (KONZEPT, part D). The job removes a
-- start once it is older than a request may name.
--
-- These numbers have their own marks, `attention_org_done_due`. During a rollout the previous hub code counts beside the
-- new one: it removes the marks of `attention_org_due` it counted and knows nothing of the numbers of this migration, so
-- with one queue a person would keep reading a number from before a change of their rights. A trigger copies each mark
-- that moves a closed task or a right, in the transaction of the change, and only code that counts these numbers removes
-- the copy. The marks that stand already are copied here.
--
-- A closed task whose `since` alone changes moves a number of a start and none of the open tasks, so it leaves its mark
-- and wakes the job with its commit by a trigger of its own, disjoint from `task_attention_org`.
--
-- Locks: a running hub writes `task_attention` and the marks in one transaction and in either order. So both tables are
-- locked first in the order of their names and in the weak mode, then as strongly as the triggers need them, without
-- waiting, and given back while a transaction holds one (as 20270101060005_core_check_lock_order). In one run with that
-- step `task_attention` is held already, and nobody else knows the queue. The triggers are enabled always, so also in a
-- restore. Additive: the previous hub code starts on this schema and names none of the three tables.

DO $$
DECLARE
  last_try timestamptz := clock_timestamp() + interval '60 seconds';
BEGIN
  LOCK TABLE hub.attention_org_due, hub.task_attention IN SHARE UPDATE EXCLUSIVE MODE;
  LOOP
    BEGIN
      LOCK TABLE hub.attention_org_due, hub.task_attention IN SHARE ROW EXCLUSIVE MODE NOWAIT;
      EXIT;
    EXCEPTION WHEN lock_not_available THEN
      IF clock_timestamp() > last_try THEN
        RAISE;
      END IF;
    END;
    PERFORM pg_sleep(0.02);
  END LOOP;
END
$$;

CREATE TABLE hub.attention_org_day (
  person_id uuid        NOT NULL,
  since     timestamptz NOT NULL,
  asked_at  timestamptz NOT NULL,  -- when a request named the start first
  counted   boolean     NOT NULL DEFAULT false,
  PRIMARY KEY (person_id, since)
);
CREATE INDEX attention_org_day_since ON hub.attention_org_day (since);
-- what the job has to count first
CREATE INDEX attention_org_day_new ON hub.attention_org_day (asked_at) WHERE NOT counted;
REVOKE ALL ON hub.attention_org_day FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.attention_org_day TO {writer};

CREATE TABLE hub.attention_org_done (
  person_id uuid        NOT NULL,
  since     timestamptz NOT NULL,
  org_id    uuid        NOT NULL,
  tasks     integer     NOT NULL CHECK (tasks >= 0),
  others    integer     NOT NULL CHECK (others >= 0),  -- the person's other organizations with such tasks
  PRIMARY KEY (person_id, since, org_id),
  FOREIGN KEY (person_id, since) REFERENCES hub.attention_org_day (person_id, since) ON DELETE CASCADE
);
REVOKE ALL ON hub.attention_org_done FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.attention_org_done TO {writer};

CREATE TABLE hub.attention_org_done_due (
  id        bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id uuid    NULL,
  org_id    uuid    NULL,  -- neither a person nor an organization: everybody
  closed_wg uuid    NULL,  -- the workgroup whose closed tasks moved
  CHECK (person_id IS NULL OR org_id IS NULL),
  CHECK ((closed_wg IS NULL) = (org_id IS NULL))
);
-- every request for "Finished today" asks whether a mark of its person waits
CREATE INDEX attention_org_done_due_person ON hub.attention_org_done_due (person_id) WHERE org_id IS NULL;
REVOKE ALL ON hub.attention_org_done_due FROM PUBLIC;
GRANT SELECT, DELETE ON hub.attention_org_done_due TO {writer};

CREATE FUNCTION hub.attention_org_done_mark() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.attention_org_done_due (person_id, org_id, closed_wg)
    VALUES (NEW.person_id, NEW.org_id, NEW.closed_wg);
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.attention_org_done_mark() FROM PUBLIC;

CREATE TRIGGER attention_org_due_done AFTER INSERT ON hub.attention_org_due
  FOR EACH ROW WHEN (NEW.org_id IS NULL OR NEW.closed_wg IS NOT NULL) EXECUTE FUNCTION hub.attention_org_done_mark();
ALTER TABLE hub.attention_org_due ENABLE ALWAYS TRIGGER attention_org_due_done;

CREATE FUNCTION hub.attention_org_since() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.attention_org_due (org_id, closed_wg) VALUES (NEW.org_id, NEW.wg_id);
  -- rare, and no hub code makes this change today: the one lock of the commits that notify (ADR-1191) is no concern
  PERFORM pg_notify('hub_job_wake', 'attention.organizations');
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.attention_org_since() FROM PUBLIC;

CREATE TRIGGER task_attention_org_since AFTER UPDATE OF since ON hub.task_attention
  FOR EACH ROW WHEN (OLD.category = 'done' AND OLD.reason = 'closed' AND OLD.since IS DISTINCT FROM NEW.since
    AND (OLD.org_id, OLD.wg_id, OLD.category, OLD.reason)
      IS NOT DISTINCT FROM (NEW.org_id, NEW.wg_id, NEW.category, NEW.reason))
  EXECUTE FUNCTION hub.attention_org_since();
ALTER TABLE hub.task_attention ENABLE ALWAYS TRIGGER task_attention_org_since;

INSERT INTO hub.attention_org_done_due (person_id, org_id, closed_wg)
  SELECT person_id, org_id, closed_wg FROM hub.attention_org_due
    WHERE org_id IS NULL OR closed_wg IS NOT NULL ORDER BY id;
