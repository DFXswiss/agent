-- 20261224090002_pull_record_automerge_class: the auto-merge class a review record confirms (docs/platform/pull-request-records.md, "Shapes")
-- requires: 20261223213000_pull_record_pull
--
-- A review confirms the class of auto-merge its pull request declares (ADR-1276: `bugfix`, `feature_off` or `tests`);
-- today it writes the line `Auto-merge class confirmed: <class>` into its comment. The review record keeps that class
-- in its clear half, so auto-merge takes it from the record instead of the comment's text, which the hub cannot read
-- in a sealed half. Nothing writes the column while the switch `pull_records` of `src/agent_hub/features.json` is
-- off; it is read by the record's answer of the Agent API and, while `records_decide` is on, by the review columns of
-- the decisions (`agent_hub.automerge.review_columns`).
--
-- - `automerge_class`: the class the review confirms, from the closed list `agent_hub.records.lists.AUTOMERGE_CLASSES`;
--   NULL for a review that confirms none and on every other kind.
--
-- `pull_record_automerge_class_review` ties it to a review record by the review's run, which only a review record
-- carries (`agent_hub.records.store._check`), so the CHECK names no value of another column's closed list. Every
-- existing row keeps NULL. No default, no foreign key and no new index: it is read only with its row, found by
-- the indexes of the record. The table stays append-only.

ALTER TABLE hub.pull_record
  ADD COLUMN automerge_class text NULL CHECK (automerge_class IN ('bugfix', 'feature_off', 'tests')),
  ADD CONSTRAINT pull_record_automerge_class_review CHECK (automerge_class IS NULL OR run IS NOT NULL);
