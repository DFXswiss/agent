-- 20270101203000_release_total: the totals of the reviews and of the grants of a release across the organizations of a person, kept by a job so that no request counts them
-- requires: 20261214110324_core_pulls
-- requires: 20261215213012_core_pull_facts
-- requires: 20261218170000_merge_requests
--
-- KONZEPT E-101 wants what a page shows kept in the hub's database before a page asks for it. `GET /v1/me/release-reviews`
-- counted two totals while the hub answered: the organizations of a person that keep a release pull request, and the
-- workgroups of the person's live grants in them. `release_total` holds both per person and release, and the job
-- `release.totals` (`agent_hub.release.totals`) counts them.
--
-- The triggers write only a mark into `release_total_due`, in the transaction of the change: the person whose totals it
-- moves, or the organization whose members' totals it moves. A mark is only inserted, never unique and refers to
-- nothing, so no writer waits for another one or for the job. The job reads the marks, finds the members of a marked
-- organization and counts in later statements and removes the marks it read, so its count holds every change whose mark
-- it removes. A reader shows a total only while no mark of the person or of an organization of the person stands: a
-- total is missing for a moment and never wrong. The end of a grant (`merge_grant.until`) changes no row: `until` keeps
-- the earliest one among the counted grants, from then on the total of the grants counts no more and the job, which waits
-- for the first of these moments, counts it again.
--
-- The change wakes the job with its commit (CONTRIBUTING E-105): the trigger notifies the channel `hub_job_wake`, which
-- every hub process listens to (`agent_hub.stream.bus`). A commit that notifies holds the server's one lock of these
-- commits until it is on the disk (ADR-1191), so the conditions of the triggers let only a change through that moves a
-- total: a member, an access, a grant, a workgroup, a listed repository or a release that comes, goes or changes.
--
-- The triggers are enabled always: a restore inserts the rows of a backup with the other triggers off, and carries
-- neither table. Additive: the previous hub code starts on this schema, names neither table, and its writes leave their
-- marks through the triggers. The existing rows are counted by the first pass of the job. All tables are locked at
-- once, so the triggers cannot meet a writer that holds one of them and asks for the next.

LOCK TABLE hub.org_member, hub.wg, hub.wg_access, hub.merge_grant, hub.core_repo, hub.core_pull, hub.core_pull_facts
  IN SHARE ROW EXCLUSIVE MODE;

CREATE TABLE hub.release_total (
  person_id uuid        NOT NULL,
  repo      text        NOT NULL,  -- owner/name in lower case, as hub.core_repo.full_name
  number    integer     NOT NULL,
  reviews   integer     NOT NULL CHECK (reviews > 0),  -- without an organization that keeps the release there is no row
  places    integer     NOT NULL CHECK (places >= 0),
  until     timestamptz NULL,  -- the earliest end of a grant counted in places
  PRIMARY KEY (person_id, repo, number)
);
CREATE INDEX release_total_until ON hub.release_total (until) WHERE until IS NOT NULL;
REVOKE ALL ON hub.release_total FROM PUBLIC;
GRANT SELECT, INSERT, UPDATE, DELETE ON hub.release_total TO {writer};

CREATE TABLE hub.release_total_due (
  id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  person_id uuid   NULL,
  org_id    uuid   NULL,  -- every member of it; neither a person nor an organization: everybody
  CHECK (person_id IS NULL OR org_id IS NULL)
);
CREATE INDEX release_total_due_person ON hub.release_total_due (person_id);
CREATE INDEX release_total_due_org ON hub.release_total_due (org_id);
REVOKE ALL ON hub.release_total_due FROM PUBLIC;
GRANT SELECT, DELETE ON hub.release_total_due TO {writer};

-- The first argument says whom the column of the second one names, a person or an organization, before and after the
-- change.
CREATE FUNCTION hub.release_total_mark() RETURNS trigger
  LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  INSERT INTO hub.release_total_due (person_id, org_id)
    SELECT DISTINCT CASE WHEN TG_ARGV[0] = 'person' THEN c.named END, CASE WHEN TG_ARGV[0] = 'org' THEN c.named END
      FROM (SELECT (r.changed ->> TG_ARGV[1])::uuid AS named
              FROM unnest(ARRAY[to_jsonb(OLD), to_jsonb(NEW)]) AS r(changed)) AS c
      WHERE c.named IS NOT NULL;
  -- delivered with the commit, once per transaction however many marks it leaves
  PERFORM pg_notify('hub_job_wake', 'release.totals');
  RETURN NULL;
END
$$;
REVOKE ALL ON FUNCTION hub.release_total_mark() FROM PUBLIC;

CREATE TRIGGER org_member_release_total_new AFTER INSERT ON hub.org_member
  FOR EACH ROW WHEN (NEW.role IN ('admin', 'member') AND NEW.removed_seq IS NULL)
  EXECUTE FUNCTION hub.release_total_mark('person', 'principal_id');
CREATE TRIGGER org_member_release_total AFTER UPDATE ON hub.org_member
  FOR EACH ROW WHEN ((OLD.org_id, OLD.principal_id, OLD.role IN ('admin', 'member') AND OLD.removed_seq IS NULL)
    IS DISTINCT FROM (NEW.org_id, NEW.principal_id, NEW.role IN ('admin', 'member') AND NEW.removed_seq IS NULL))
  EXECUTE FUNCTION hub.release_total_mark('person', 'principal_id');
CREATE TRIGGER org_member_release_total_gone AFTER DELETE ON hub.org_member
  FOR EACH ROW WHEN (OLD.role IN ('admin', 'member') AND OLD.removed_seq IS NULL)
  EXECUTE FUNCTION hub.release_total_mark('person', 'principal_id');

CREATE TRIGGER wg_access_release_total_new AFTER INSERT ON hub.wg_access
  FOR EACH ROW WHEN (NEW.access = 'write' AND NEW.revoked_seq IS NULL)
  EXECUTE FUNCTION hub.release_total_mark('person', 'user_id');
CREATE TRIGGER wg_access_release_total AFTER UPDATE ON hub.wg_access
  FOR EACH ROW WHEN ((OLD.wg_id, OLD.user_id, OLD.access = 'write' AND OLD.revoked_seq IS NULL)
    IS DISTINCT FROM (NEW.wg_id, NEW.user_id, NEW.access = 'write' AND NEW.revoked_seq IS NULL))
  EXECUTE FUNCTION hub.release_total_mark('person', 'user_id');
CREATE TRIGGER wg_access_release_total_gone AFTER DELETE ON hub.wg_access
  FOR EACH ROW WHEN (OLD.access = 'write' AND OLD.revoked_seq IS NULL)
  EXECUTE FUNCTION hub.release_total_mark('person', 'user_id');

CREATE TRIGGER merge_grant_release_total_new AFTER INSERT ON hub.merge_grant
  FOR EACH ROW WHEN (NEW.base = 'main' AND NEW.revoked_at IS NULL)
  EXECUTE FUNCTION hub.release_total_mark('person', 'person_id');
CREATE TRIGGER merge_grant_release_total AFTER UPDATE ON hub.merge_grant
  FOR EACH ROW WHEN ((OLD.wg_id, OLD.person_id, OLD.repo, OLD.until, OLD.base = 'main' AND OLD.revoked_at IS NULL)
    IS DISTINCT FROM (NEW.wg_id, NEW.person_id, NEW.repo, NEW.until, NEW.base = 'main' AND NEW.revoked_at IS NULL))
  EXECUTE FUNCTION hub.release_total_mark('person', 'person_id');
CREATE TRIGGER merge_grant_release_total_gone AFTER DELETE ON hub.merge_grant
  FOR EACH ROW WHEN (OLD.base = 'main' AND OLD.revoked_at IS NULL)
  EXECUTE FUNCTION hub.release_total_mark('person', 'person_id');

CREATE TRIGGER wg_release_total_new AFTER INSERT ON hub.wg
  FOR EACH ROW WHEN (NEW.archived_seq IS NULL) EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');
CREATE TRIGGER wg_release_total AFTER UPDATE ON hub.wg
  FOR EACH ROW WHEN ((OLD.org_id, OLD.archived_seq IS NULL) IS DISTINCT FROM (NEW.org_id, NEW.archived_seq IS NULL))
  EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');
CREATE TRIGGER wg_release_total_gone AFTER DELETE ON hub.wg
  FOR EACH ROW WHEN (OLD.archived_seq IS NULL) EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');

CREATE TRIGGER core_repo_release_total_new AFTER INSERT ON hub.core_repo
  FOR EACH ROW WHEN (NEW.coordinated AND NEW.unlisted_at IS NULL)
  EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');
CREATE TRIGGER core_repo_release_total AFTER UPDATE OF org_id, full_name, coordinated, unlisted_at ON hub.core_repo
  FOR EACH ROW WHEN ((OLD.org_id, OLD.full_name, OLD.coordinated AND OLD.unlisted_at IS NULL)
    IS DISTINCT FROM (NEW.org_id, NEW.full_name, NEW.coordinated AND NEW.unlisted_at IS NULL))
  EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');
CREATE TRIGGER core_repo_release_total_gone AFTER DELETE ON hub.core_repo
  FOR EACH ROW WHEN (OLD.coordinated AND OLD.unlisted_at IS NULL)
  EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');

CREATE TRIGGER core_pull_release_total_new AFTER INSERT ON hub.core_pull
  FOR EACH ROW WHEN (NEW.release AND NEW.head = 'staging' AND NEW.base = 'main')
  EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');
CREATE TRIGGER core_pull_release_total AFTER UPDATE OF org_id, repo_id, number, release, head, base ON hub.core_pull
  FOR EACH ROW WHEN (
    ((OLD.release AND OLD.head = 'staging' AND OLD.base = 'main')
      OR (NEW.release AND NEW.head = 'staging' AND NEW.base = 'main'))
    AND (OLD.org_id, OLD.repo_id, OLD.number, OLD.release AND OLD.head = 'staging' AND OLD.base = 'main')
      IS DISTINCT FROM (NEW.org_id, NEW.repo_id, NEW.number, NEW.release AND NEW.head = 'staging' AND NEW.base = 'main'))
  EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');
CREATE TRIGGER core_pull_release_total_gone AFTER DELETE ON hub.core_pull
  FOR EACH ROW WHEN (OLD.release AND OLD.head = 'staging' AND OLD.base = 'main')
  EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');

CREATE TRIGGER core_pull_facts_release_total_new AFTER INSERT ON hub.core_pull_facts
  FOR EACH ROW WHEN (NEW.facts ->> 'fork' = 'true') EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');
CREATE TRIGGER core_pull_facts_release_total AFTER UPDATE ON hub.core_pull_facts
  FOR EACH ROW WHEN ((OLD.facts ->> 'fork' IS NOT DISTINCT FROM 'true')
    <> (NEW.facts ->> 'fork' IS NOT DISTINCT FROM 'true'))
  EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');
CREATE TRIGGER core_pull_facts_release_total_gone AFTER DELETE ON hub.core_pull_facts
  FOR EACH ROW WHEN (OLD.facts ->> 'fork' = 'true') EXECUTE FUNCTION hub.release_total_mark('org', 'org_id');

ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_release_total_new;
ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_release_total;
ALTER TABLE hub.org_member ENABLE ALWAYS TRIGGER org_member_release_total_gone;
ALTER TABLE hub.wg_access ENABLE ALWAYS TRIGGER wg_access_release_total_new;
ALTER TABLE hub.wg_access ENABLE ALWAYS TRIGGER wg_access_release_total;
ALTER TABLE hub.wg_access ENABLE ALWAYS TRIGGER wg_access_release_total_gone;
ALTER TABLE hub.merge_grant ENABLE ALWAYS TRIGGER merge_grant_release_total_new;
ALTER TABLE hub.merge_grant ENABLE ALWAYS TRIGGER merge_grant_release_total;
ALTER TABLE hub.merge_grant ENABLE ALWAYS TRIGGER merge_grant_release_total_gone;
ALTER TABLE hub.wg ENABLE ALWAYS TRIGGER wg_release_total_new;
ALTER TABLE hub.wg ENABLE ALWAYS TRIGGER wg_release_total;
ALTER TABLE hub.wg ENABLE ALWAYS TRIGGER wg_release_total_gone;
ALTER TABLE hub.core_repo ENABLE ALWAYS TRIGGER core_repo_release_total_new;
ALTER TABLE hub.core_repo ENABLE ALWAYS TRIGGER core_repo_release_total;
ALTER TABLE hub.core_repo ENABLE ALWAYS TRIGGER core_repo_release_total_gone;
ALTER TABLE hub.core_pull ENABLE ALWAYS TRIGGER core_pull_release_total_new;
ALTER TABLE hub.core_pull ENABLE ALWAYS TRIGGER core_pull_release_total;
ALTER TABLE hub.core_pull ENABLE ALWAYS TRIGGER core_pull_release_total_gone;
ALTER TABLE hub.core_pull_facts ENABLE ALWAYS TRIGGER core_pull_facts_release_total_new;
ALTER TABLE hub.core_pull_facts ENABLE ALWAYS TRIGGER core_pull_facts_release_total;
ALTER TABLE hub.core_pull_facts ENABLE ALWAYS TRIGGER core_pull_facts_release_total_gone;

INSERT INTO hub.release_total_due (person_id, org_id)
  SELECT NULL::uuid, NULL::uuid WHERE EXISTS (SELECT 1 FROM hub.org_member);
