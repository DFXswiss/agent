-- 20270101183500_pull_record_pull_no_checks: Partial index of the open pull requests outside the core repositories whose head has no check, so a review record that finishes one shows its hold at once (KONZEPT E-105)
-- requires: 20270101062000_pull_record_pull_judged_again
--
-- The hub holds a finished head for which GitHub names no check (`held:no_checks`). Only the hub's read of GitHub wrote
-- that hold, so after a review record that finished the head the page named no reason until the next read. The job
-- `records.outside_follow`, which every such record wakes after its commit, now looks for these rows
-- (`agent_hub.records.outside_merge.FINISHED_LATER`).
--
-- Additive: an index alone, no row changes. The previous hub code runs on this schema unchanged.

CREATE INDEX pull_record_pull_no_checks ON hub.pull_record_pull (org_id, id)
  WHERE state = 'open' AND (facts ->> 'draft') = 'false' AND (facts ->> 'checks') = 'none'
    AND (facts ->> 'mergeable') = 'clean';
