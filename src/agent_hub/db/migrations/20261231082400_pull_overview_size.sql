-- 20261231082400_pull_overview_size: the size of the overview setting, stored with the setting for the reads before the first pass
-- requires: 20261229140500_pull_figures
--
-- KONZEPT E-101: no request counts, adds up or compares; what a page shows lies stored before the request. Until the
-- first pass of `coordinator.next_steps` writes the organization's row of `hub.core_pull_counted`, the reads of the
-- page "Pull Requests" answer the stored setting with nothing counted (`agent_hub.pulls.shown.counted`, Review 2 of
-- #4651). They took its size and `uncounted` from the number of its names at the request (Review 2 of #4672). Now the
-- size lies beside the names: `size` is the number of entries of `repos`, written in the statement that writes them.
--
-- `core_pull_overview_size` sets it on every insert and update, whichever code writes the row: the save of the setting
-- (`agent_hub.pulls.overview.put`), the previous hub code during a rollout or after a rollback, which neither reads nor
-- writes the column, a restore of a backup from before this migration, and the fixtures of the tests. It is enabled
-- always, so a writer in the replica role sets it as well. It reads no other row and takes no lock.
--
-- Back-fill: at most one row per organization. The history trigger is dropped for it and created again unchanged after
-- it, in this file's transaction, so filling the derived column keeps no version in `hub.row_history`; later the
-- column changes only with `repos`, and the version of that update keeps both. The hub is stopped while it migrates
-- (runbooks/platform-release.md steps 4 and 5); the locks of the table last as long as its few rows take.
--
-- Numbers only.

DROP TRIGGER core_pull_overview_history ON hub.core_pull_overview;

ALTER TABLE hub.core_pull_overview ADD COLUMN size integer NULL CHECK (size >= 0);

CREATE FUNCTION hub.core_pull_overview_size() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.size := cardinality(NEW.repos);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_overview_size() FROM PUBLIC;
CREATE TRIGGER core_pull_overview_size BEFORE INSERT OR UPDATE ON hub.core_pull_overview
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_overview_size();
ALTER TABLE hub.core_pull_overview ENABLE ALWAYS TRIGGER core_pull_overview_size;

UPDATE hub.core_pull_overview SET size = cardinality(repos);
ALTER TABLE hub.core_pull_overview ALTER COLUMN size SET NOT NULL;

CREATE TRIGGER core_pull_overview_history AFTER UPDATE OR DELETE ON hub.core_pull_overview
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');
