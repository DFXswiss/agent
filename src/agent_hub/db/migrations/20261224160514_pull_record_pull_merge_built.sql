-- 20261224160514_pull_record_pull_merge_built: the reader builds the facts of the merge outside the core repositories the oldest build first
-- requires: 20261224121328_pull_record_pull_merge
--
-- The review findings of #2558 (docs/platform/pull-request-records.md, "The hub acts outside the core repositories"),
-- behind the switch `pull_records_outside_hub` of `src/agent_hub/features.json`; while it is off nothing reads or
-- writes the rows this index holds.
--
-- `pull_record_pull_merge_due` is made anew on (`org_id`, `merge_built_at` NULLS FIRST, `id`) over the same open,
-- ready, green and mergeable rows: the reader builds the row never built first, then the oldest build
-- (`agent_hub.records.outside_merge.BUILD_DUE`), so a row held for good that is rebuilt every ten minutes no longer
-- starves the rows that changed later.
--
-- Indexes hold no data of their own, and nothing is deleted.

DROP INDEX hub.pull_record_pull_merge_due;
CREATE INDEX pull_record_pull_merge_due ON hub.pull_record_pull (org_id, merge_built_at NULLS FIRST, id)
  WHERE state = 'open' AND (facts ->> 'draft') = 'false' AND (facts ->> 'checks') = 'success'
    AND (facts ->> 'mergeable') = 'clean';
