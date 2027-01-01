-- 20270101220502_pull_overview_unsettled: the entries of an overview setting no pass has settled yet, stored with the setting
-- requires: 20261231082400_pull_overview_size
--
-- KONZEPT E-101: every request only reads what is stored. Until the organization's row of `hub.core_pull_counted`
-- exists - the first save left it out beside a lock and its holder rolled back (`agent_hub.pulls.shown.first`) - the
-- reads of the page "Pull Requests" answer the stored setting with nothing counted (`agent_hub.pulls.shown.counted`).
-- They built the entry of each name at the request, with the mark `uncounted` that `show=uncounted` of
-- `GET /v1/orgs/{org}/pulls/open-counts` selects by (Review 2 of #5076). Now the entries lie beside the names:
-- `unsettled` holds one entry per name of `repos`, in its order, exactly as `shown.first` stores them in
-- `hub.core_pull_counted.repos`: not counted, and one of the repositories without a current count.
--
-- `core_pull_overview_unsettled` sets it on every insert and update, whichever code writes the row: the save of the
-- setting (`agent_hub.pulls.overview.put`), the previous hub code during a rollout or after a rollback, which neither
-- reads nor writes the column, a restore of a backup from before this migration, and the fixtures of the tests. It is
-- enabled always, so a writer in the replica role sets it as well. It reads no other row and takes no lock.
--
-- Back-fill: at most one row per organization. The history trigger is dropped for it and created again unchanged after
-- it, in this file's transaction, so filling the derived column keeps no version in `hub.row_history`; later the
-- column changes only with `repos`, and the version of that update keeps both. The hub is stopped while it migrates
-- (runbooks/platform-release.md steps 4 and 5); the locks of the table last as long as its few rows take.
--
-- Names of repositories as `repos` holds them, and fixed words.

DROP TRIGGER core_pull_overview_history ON hub.core_pull_overview;

ALTER TABLE hub.core_pull_overview ADD COLUMN unsettled jsonb NULL CHECK (jsonb_typeof(unsettled) = 'array');

CREATE FUNCTION hub.core_pull_overview_unsettled() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.unsettled := coalesce(
    (SELECT jsonb_agg(
              jsonb_build_object('name', s.name, 'id', NULL, 'current', false, 'worked_at', NULL, 'uncounted', true)
              ORDER BY s.position)
       FROM unnest(NEW.repos) WITH ORDINALITY AS s(name, position)),
    '[]'::jsonb);
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_overview_unsettled() FROM PUBLIC;
CREATE TRIGGER core_pull_overview_unsettled BEFORE INSERT OR UPDATE ON hub.core_pull_overview
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_overview_unsettled();
ALTER TABLE hub.core_pull_overview ENABLE ALWAYS TRIGGER core_pull_overview_unsettled;

UPDATE hub.core_pull_overview SET repos = repos;
ALTER TABLE hub.core_pull_overview ALTER COLUMN unsettled SET NOT NULL;

CREATE TRIGGER core_pull_overview_history AFTER UPDATE OR DELETE ON hub.core_pull_overview
  FOR EACH ROW EXECUTE FUNCTION hub.keep_row('org', 'org_id', 'org_id', '', '', '');
