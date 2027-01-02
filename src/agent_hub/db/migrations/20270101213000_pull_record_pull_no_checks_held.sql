-- 20270101213000_pull_record_pull_no_checks_held: Partial index of the open pull requests outside the core repositories held for a head without a check, so an event that ends such a hold finds it whatever the last read says (KONZEPT E-105)
-- requires: 20270101183500_pull_record_pull_no_checks
--
-- The job `records.outside_follow` found a hold `held:no_checks` only among the rows whose last read of GitHub names no
-- check. A read that failed empties those facts and keeps the hold, so a merge blocker recorded after it could not end
-- the hold until the next read that answers. The job now looks for the held rows themselves
-- (`agent_hub.records.outside_merge.FINISHED_LATER`).
--
-- Additive: an index alone, no row changes. The previous hub code runs on this schema unchanged.

CREATE INDEX pull_record_pull_no_checks_held ON hub.pull_record_pull (org_id, id)
  WHERE state = 'open' AND merge_failure = 'held:no_checks';
