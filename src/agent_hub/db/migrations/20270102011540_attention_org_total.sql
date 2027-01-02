-- 20270102011540_attention_org_total: the open tasks of each person per organization and situation and how many other organizations have some, kept by a job so that no request counts them
-- requires: 0001_hub
-- requires: 0021_task_attention
--
-- KONZEPT E-101 wants what a page shows kept in the hub's database before a page asks for it. The start page names how
-- many other organizations of a person have tasks of a situation and lists them (`GET /v1/me/attention/organizations`).
-- `attention_org_total` holds per person, situation and organization the number of these tasks the person may read, also
-- a 0, and how many of the person's other organizations have some. The job `attention.organizations`
-- (`agent_hub.attention.organizations`) counts both.
--
-- The triggers write only a mark into `attention_org_due`, in the transaction of the change: the organization whose
-- tasks moved, or the person whose memberships or accesses did. A mark is only inserted, never unique and refers to
-- nothing, so no writer waits for another one or for the job. The job counts in later statements and removes the marks
-- it read, so its count holds every change whose mark it removes. While a mark of a person stands, a request of that
-- person answers no stored number: it may come from before the change of the person's rights.
--
-- A change of a membership, of an access or the deletion of a record is rare and wakes the job with its commit: the
-- trigger notifies the channel `hub_job_wake` (`agent_hub.stream.bus`). The records themselves are written often, and a
-- commit that notifies holds the server's one lock of these commits until it is on the disk (ADR-1191): their mark
-- notifies nothing, and the hub that wrote them wakes the job after its commit (`agent_hub.attention.store.MOVED`).
--
-- The triggers are enabled always: a restore carries neither table, and the marks its rows leave make the job count them
-- all. Additive: the previous hub code starts on this schema and names neither table; its writes leave their marks
-- through the triggers, and the job's timed pass counts them. The existing records are counted by the first pass.

LOCK TABLE hub.org_member, hub.wg_access, hub.task_attention IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE hub.attention_org_total (
  person_id uuid    NOT NULL,
  of        text    NOT NULL,  -- a situation of the open tasks, or `open`, all of them
  org_id    uuid    NOT NULL,
  tasks     integer NOT NULL CHECK (tasks >= 0),
  others    integer NOT NULL CHECK (others >= 0),  -- the person's other organizations with tasks of it
  PRIMARY KEY (person_id, of, org_id)
);
CREATE INDEX attention_org_total_org ON hub.attention_org_total (org_id);
REVOKE ALL ON hub.attention_org_total FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.attention_org_total TO {writer};

CREATE TABLE hub.attention_org_due (
  id        bigint  GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id uuid    NULL,
  org_id    uuid    NULL,  -- neither a person nor an organization: everybody
  closed_wg uuid    NULL,  -- the workgroup whose closed tasks moved: its readers' "Finished today", which no number holds
  CHECK (person_id IS NULL OR org_id IS NULL),
  CHECK (closed_wg IS NULL OR org_id IS NOT NULL)
);
-- every request asks whether a mark of its person waits
CREATE INDEX attention_org_due_person ON hub.attention_org_due (person_id) WHERE org_id IS NULL;
REVOKE ALL ON hub.attention_org_due FROM PUBLIC;
GRANT SELECT, DELETE ON hub.attention_org_due TO {writer};

-- The argument names the column that says whose mark it is, before and after the change.
CREATE FUNCTION hub.attention_org_mark() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  IF TG_ARGV[0] = 'org_id' THEN
    INSERT INTO hub.attention_org_due (org_id, closed_wg)
      SELECT DISTINCT r.org_id, CASE WHEN OLD.reason = 'closed' OR NEW.reason = 'closed' THEN r.wg_id END
        FROM (VALUES (OLD.org_id, OLD.wg_id), (NEW.org_id, NEW.wg_id)) AS r(org_id, wg_id) WHERE r.org_id IS NOT NULL;
    IF TG_OP <> 'DELETE' THEN
      RETURN NULL;
    END IF;
  ELSE
    INSERT INTO hub.attention_org_due (person_id)
      SELECT DISTINCT (r.changed ->> TG_ARGV[0])::uuid
        FROM unnest(ARRAY[to_jsonb(OLD), to_jsonb(NEW)]) AS r(changed) WHERE r.changed ->> TG_ARGV[0] IS NOT NULL;
  END IF;
  -- delivered with the commit, once per transaction however many marks it leaves
  PERFORM pg_notify('hub_job_wake', 'attention.organizations');
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.attention_org_mark() FROM PUBLIC;

CREATE TRIGGER org_member_attention_org_new AFTER INSERT ON hub.org_member
  FOR EACH ROW WHEN (NEW.role IN ('admin', 'member') AND NEW.removed_seq IS NULL)
  EXECUTE FUNCTION hub.attention_org_mark('principal_id');
CREATE TRIGGER org_member_attention_org AFTER UPDATE ON hub.org_member
  FOR EACH ROW WHEN ((OLD.org_id, OLD.principal_id, OLD.role IN ('admin', 'member') AND OLD.removed_seq IS NULL)
    IS DISTINCT FROM (NEW.org_id, NEW.principal_id, NEW.role IN ('admin', 'member') AND NEW.removed_seq IS NULL))
  EXECUTE FUNCTION hub.attention_org_mark('principal_id');
CREATE TRIGGER org_member_attention_org_gone AFTER DELETE ON hub.org_member
  FOR EACH ROW WHEN (OLD.role IN ('admin', 'member') AND OLD.removed_seq IS NULL)
  EXECUTE FUNCTION hub.attention_org_mark('principal_id');

CREATE TRIGGER wg_access_attention_org_new AFTER INSERT ON hub.wg_access
  FOR EACH ROW WHEN (NEW.revoked_seq IS NULL) EXECUTE FUNCTION hub.attention_org_mark('user_id');
CREATE TRIGGER wg_access_attention_org AFTER UPDATE ON hub.wg_access
  FOR EACH ROW WHEN ((OLD.wg_id, OLD.user_id, OLD.revoked_seq IS NULL)
    IS DISTINCT FROM (NEW.wg_id, NEW.user_id, NEW.revoked_seq IS NULL))
  EXECUTE FUNCTION hub.attention_org_mark('user_id');
CREATE TRIGGER wg_access_attention_org_gone AFTER DELETE ON hub.wg_access
  FOR EACH ROW WHEN (OLD.revoked_seq IS NULL) EXECUTE FUNCTION hub.attention_org_mark('user_id');

CREATE TRIGGER task_attention_org_new AFTER INSERT ON hub.task_attention
  FOR EACH ROW EXECUTE FUNCTION hub.attention_org_mark('org_id');
CREATE TRIGGER task_attention_org AFTER UPDATE OF org_id, wg_id, category, reason ON hub.task_attention
  FOR EACH ROW WHEN ((OLD.org_id, OLD.wg_id, OLD.category, OLD.reason)
    IS DISTINCT FROM (NEW.org_id, NEW.wg_id, NEW.category, NEW.reason))
  EXECUTE FUNCTION hub.attention_org_mark('org_id');
CREATE TRIGGER task_attention_org_gone AFTER DELETE ON hub.task_attention
  FOR EACH ROW EXECUTE FUNCTION hub.attention_org_mark('org_id');

ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_attention_org_new;
ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_attention_org;
ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_attention_org_gone;
ALTER TABLE hub.wg_access ENABLE ALWAYS TRIGGER wg_access_attention_org_new;
ALTER TABLE hub.wg_access ENABLE ALWAYS TRIGGER wg_access_attention_org;
ALTER TABLE hub.wg_access ENABLE ALWAYS TRIGGER wg_access_attention_org_gone;
ALTER TABLE hub.task_attention ENABLE ALWAYS TRIGGER task_attention_org_new;
ALTER TABLE hub.task_attention ENABLE ALWAYS TRIGGER task_attention_org;
ALTER TABLE hub.task_attention ENABLE ALWAYS TRIGGER task_attention_org_gone;

INSERT INTO hub.attention_org_due (person_id, org_id)
  SELECT NULL::uuid, NULL::uuid WHERE EXISTS (SELECT 1 FROM hub.org_member);
