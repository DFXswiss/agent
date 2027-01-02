-- 20270102094514_pull_counted_named: whether the stored state of an overview setting names its repositories without a current count, stored with the row by every writer
-- requires: 20261229140500_pull_figures
--
-- KONZEPT E-101: every request only reads what is stored. `GET /v1/orgs/{org}/pulls/open-counts?show=uncounted` names
-- the repositories of the setting without a current count by the mark each entry of `hub.core_pull_counted.repos`
-- carries (the entry's key `uncounted`), and says beside them whether the stored entries carry that mark at all
-- (`uncounted_named`): a row the hub of the release before stored has entries without it, and such a hub can write the
-- row again during a deployment or after a rollback. The read looked through the entries for that at the request
-- (Review 2 of #5365). Now the statement lies in the row: `uncounted_named` is true exactly when every entry of
-- `repos` has the key, also for a row without an entry.
--
-- `core_pull_counted_named` sets it on every insert and update, whichever code writes the row: the pass of the job
-- `coordinator.next_steps` and the first save of a setting (`agent_hub.pulls.shown.settle`, `first`), the previous hub
-- code, which neither reads nor writes the column and stores entries without the key, and the fixtures of the tests.
-- It is enabled always, so a writer in the replica role sets it as well. It reads no other row and takes no lock. A
-- value of `repos` that is no array names nothing.
--
-- Back-fill: one row per organization with a setting, rewritten once so that the trigger sets the column; the table
-- keeps no versions (derived, class `3c`). The lock of the table is the one 20270101060002_pull_counted_lock_order
-- took with the other tables of the pending migrations, before the first of them, so this file waits for no request
-- while it holds another table. The previous hub code runs on this schema unchanged.
--
-- One truth value per row.

ALTER TABLE hub.core_pull_counted ADD COLUMN uncounted_named boolean NULL;

CREATE FUNCTION hub.core_pull_counted_named() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF jsonb_typeof(NEW.repos) = 'array' THEN
    NEW.uncounted_named := NOT EXISTS (
      SELECT 1 FROM jsonb_array_elements(NEW.repos) AS e(entry)
        WHERE jsonb_typeof(e.entry) <> 'object' OR (e.entry -> 'uncounted') IS NULL);
  ELSE
    NEW.uncounted_named := false;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.core_pull_counted_named() FROM PUBLIC;
CREATE TRIGGER core_pull_counted_named BEFORE INSERT OR UPDATE ON hub.core_pull_counted
  FOR EACH ROW EXECUTE FUNCTION hub.core_pull_counted_named();
ALTER TABLE hub.core_pull_counted ENABLE ALWAYS TRIGGER core_pull_counted_named;

UPDATE hub.core_pull_counted SET repos = repos;
ALTER TABLE hub.core_pull_counted ALTER COLUMN uncounted_named SET NOT NULL;
