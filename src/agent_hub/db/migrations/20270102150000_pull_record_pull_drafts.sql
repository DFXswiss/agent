-- 20270102150000_pull_record_pull_drafts: Partial indexes of the open drafts outside the core repositories, so the hub finds a finished one and one whose head has no check without a scan
-- requires: 20270101213000_pull_record_pull_no_checks_held
--
-- - `pull_record_pull_drafts`: the green and mergeable drafts by the time of their last read. The job
--   `records.outside_write` takes the finished ones out of draft by itself (`agent_hub.records.outside_own.CANDIDATES`).
-- - `pull_record_pull_no_checks_draft`: the drafts whose head has no check, as `pull_record_pull_no_checks` holds them for
--   a pull request out of draft. The job `records.outside_follow` names that as the reason the hub leaves one a draft
--   (`agent_hub.records.outside_merge.FINISHED_LATER`).
--
-- Additive: two indexes alone, no row changes. The previous hub code runs on this schema unchanged.

CREATE INDEX pull_record_pull_drafts ON hub.pull_record_pull (read_at, id)
  WHERE state = 'open' AND (facts ->> 'draft') = 'true' AND (facts ->> 'checks') = 'success'
    AND (facts ->> 'mergeable') = 'clean';

CREATE INDEX pull_record_pull_no_checks_draft ON hub.pull_record_pull (org_id, id)
  WHERE state = 'open' AND (facts ->> 'draft') = 'true' AND (facts ->> 'checks') = 'none'
    AND (facts ->> 'mergeable') = 'clean';
