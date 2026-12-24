-- 20261224133446_pull_record_pull_recheck: the hub reads closed and out-of-scope pull requests outside the core repositories again, and settles the claims a stopped hub left
-- requires: 20261224111500_pull_record_pull_light
--
-- The review findings of #2549 (docs/platform/pull-request-records.md, "The hub acts outside the core repositories"),
-- behind the switch `pull_records_outside_hub` of `src/agent_hub/features.json`; while it is off nothing reads or
-- writes the rows these indexes hold.
--
-- - `pull_record_pull_due` is made anew on every row that is not merged: a closed row and one `out_of_scope` are read
--   again every half hour (`agent_hub.records.outside_read.DUE`), so a pull request that reopens or a repository the
--   installation reaches since is seen; a row unchanged for a week gets the next read `infinity` and leaves the range.
-- - `pull_record_pull_ready_claimed` holds the Readies `claimed` or `reverting`, and `pull_record_pull_light_claimed`
--   the starts of the light checks `claimed`, so the jobs `records.outside_write` and `records.outside_light` settle a
--   claim a stopped hub left behind (`outside_write.SETTLE`, `outside_light.SETTLE`) from one bounded range each.
--
-- Indexes hold no data of their own, and nothing is deleted.

DROP INDEX hub.pull_record_pull_due;
CREATE INDEX pull_record_pull_due ON hub.pull_record_pull (org_id, read_due_at NULLS FIRST, id)
  WHERE state IS DISTINCT FROM 'merged';
CREATE INDEX pull_record_pull_ready_claimed ON hub.pull_record_pull (updated_at, id)
  WHERE ready_outcome IN ('claimed', 'reverting');
CREATE INDEX pull_record_pull_light_claimed ON hub.pull_record_pull (updated_at, id)
  WHERE light_outcome = 'claimed';
