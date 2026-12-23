-- 20261223190000_pull_record_agreement: how often a review record agreed with the review comment of the same head and run (docs/platform/pull-request-records.md, "Records in addition")
-- requires: 20261223134000_pull_records
--
-- While the switch `records_decide` is off the review comment still decides and the hub stores the review record in
-- addition (switch `pull_records`). Both must say the same: the hub compares them where the second of them arrives -
-- the record in the registration of its `review.verdict`, the comment in the reader's first write of it
-- (`agent_hub.records.store.compare_with_comment`, `compare_with_record`) - and counts the outcome on the pull
-- request's row. `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` answers both counts.
--
-- - `core_pull.record_agreed`: the comparisons in which comment and record agreed (a valid comment whose defects are
--   the record's merge blockers and to-dos, and for Review 2 whose model is the model of every lane).
-- - `core_pull.record_differed`: the comparisons in which they differed.
--
-- Two counters on the existing row, changed by key in the transaction that writes the second of the two; 0 for every
-- existing row. The row's history (`core_pull_history`) and the backup keep them with the row; no new table, so no new
-- bound.

ALTER TABLE hub.core_pull
  ADD COLUMN record_agreed integer NOT NULL DEFAULT 0 CONSTRAINT core_pull_record_agreed CHECK (record_agreed >= 0),
  ADD COLUMN record_differed integer NOT NULL DEFAULT 0
    CONSTRAINT core_pull_record_differed CHECK (record_differed >= 0);
