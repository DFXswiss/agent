-- 20270102010000_pull_record_pull_no_ci: Partial indexes of the open pull requests outside the core repositories for whose head GitHub can show no check, so the hub finds, lifts and merges them (ADR-695, addendum of 2027-01-02)
-- requires: 20270101213000_pull_record_pull_no_checks_held
--
-- Where Actions is off in a repository, or no workflow of it runs for a pull request, no check ever comes: the hub's
-- read keeps that as the fact `no_ci` beside `checks` `none`, and the two clean review records of the head stand in for
-- the checks (`agent_hub.records.outside_ci.STANDS`).
--
-- - `pull_record_pull_merge_finished`: the rows the reader may build the facts of auto-merge of, green ones and those
--   (`agent_hub.records.outside_merge.BUILD_DUE`), the oldest build first.
-- - `pull_record_pull_unchecked`: the mergeable rows whose head has no check, drafts as well, which the job
--   `records.outside_follow` holds or marks ready (`agent_hub.records.outside_merge.FINISHED_LATER`).
-- - `pull_record_pull_bare`: the rows held without a build, whose hold that job ends.
--
-- Additive: indexes alone, no row changes. The previous hub code runs on this schema unchanged and still reads
-- `pull_record_pull_merge_due`, `pull_record_pull_no_checks` and `pull_record_pull_no_checks_held`. They stay: dropping
-- an index locks the table against every reader, which 20270101060100_release_tables_lock_order does not take before.

CREATE INDEX pull_record_pull_merge_finished ON hub.pull_record_pull (org_id, merge_built_at NULLS FIRST, id)
  WHERE state = 'open' AND (facts ->> 'draft') = 'false' AND ((facts ->> 'checks') = 'success'
    OR ((facts ->> 'checks') = 'none' AND (facts ->> 'no_ci') = ANY (ARRAY['actions_off', 'no_workflow'])))
    AND (facts ->> 'mergeable') = 'clean';
CREATE INDEX pull_record_pull_unchecked ON hub.pull_record_pull (org_id, id)
  WHERE state = 'open' AND (facts ->> 'checks') = 'none' AND (facts ->> 'mergeable') = 'clean';
CREATE INDEX pull_record_pull_bare ON hub.pull_record_pull (org_id, id)
  WHERE state = 'open' AND merge_facts = '{}'::jsonb;
