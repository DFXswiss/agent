-- 20270101073000_core_branch_stored_figures: whether a repository is blocked and how long the lists of a red branch are
-- requires: 20261231070500_core_branch_red
--
-- The pages show whether a red `develop` or `staging` blocks a repository, how many checks are red on a branch and how
-- many pull requests are in question for a cause (ADR-4679). KONZEPT E-101 wants each figure kept, not worked out on
-- asking:
--
-- - `core_branch_red.checks_total`: the entries of `checks`.
-- - `core_branch_red_cause.pulls_total`: the entries of `pulls`, null where the hub does not know them.
-- - `core_repo.blocked`: a listed `develop` or `staging` of it is red by the hub's verdict, or by its CI while there is
--   no verdict yet. The job `pulls.red_branches` keeps it (`agent_hub.pulls.redbranch.store.block`), no trigger on
--   `core_branch`: the reader of the repositories holds the row of the repository while it waits for its branches, and a
--   trigger would take the two in the opposite order.
--
-- Triggers count the two totals when the list is written and ignore what a writer sends for the column. A generated
-- column cannot hold them: a restore inserts every column of a backup by its name (`agent_hub.backup.restore.insert`),
-- which a generated column refuses.
--
-- The existing rows get their values here. Additive: the previous hub code starts on this schema and never names the
-- columns. Its writes keep the two totals current through the triggers; `blocked` stays as this migration found it until
-- the first pass of the job of the new code.

ALTER TABLE hub.core_branch_red ADD COLUMN checks_total integer;

CREATE FUNCTION hub.core_branch_red_checks_total() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.checks_total := cardinality(NEW.checks);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_branch_red_checks_total() FROM PUBLIC;

CREATE TRIGGER core_branch_red_checks_total BEFORE INSERT OR UPDATE OF checks, checks_total ON hub.core_branch_red
  FOR EACH ROW EXECUTE FUNCTION hub.core_branch_red_checks_total();

UPDATE hub.core_branch_red SET checks_total = NULL;
ALTER TABLE hub.core_branch_red ALTER COLUMN checks_total SET NOT NULL;

ALTER TABLE hub.core_branch_red_cause ADD COLUMN pulls_total integer;

CREATE FUNCTION hub.core_branch_red_cause_pulls_total() RETURNS trigger
  LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
BEGIN
  NEW.pulls_total := cardinality(NEW.pulls);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_branch_red_cause_pulls_total() FROM PUBLIC;

CREATE TRIGGER core_branch_red_cause_pulls_total BEFORE INSERT OR UPDATE OF pulls, pulls_total
  ON hub.core_branch_red_cause FOR EACH ROW EXECUTE FUNCTION hub.core_branch_red_cause_pulls_total();

UPDATE hub.core_branch_red_cause SET pulls_total = NULL WHERE pulls IS NOT NULL;

ALTER TABLE hub.core_repo ADD COLUMN blocked boolean NOT NULL DEFAULT false;

UPDATE hub.core_repo r SET blocked = true WHERE EXISTS (SELECT 1 FROM hub.core_branch b WHERE b.repo_id = r.id
  AND b.unlisted_at IS NULL AND b.name IN ('develop', 'staging')
  AND (b.light_state = 'red' OR (b.light_state IS NULL AND b.ci = 'failure')));
