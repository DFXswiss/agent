-- 20261221221500_core_pull_order_review2: an order of the guard of open pull requests names the model of a new Review 2, and a Review 2 record keeps whether it blocks the merge (ADR-1882 decision 8, amendment of 2026-12-21)
-- requires: 20261219185000_open_pull_counts
--
-- A head whose counted Review 2 the merge gate refuses for its model (`review_rule=review2_model`) learnt it only from
-- that refusal, so a task that finished its reviews never did. The guard of open pull requests
-- (`agent_hub.openpulls.store`, `review2_due`) now orders such a head at once, once per pull request and head: a notice
-- to the idle session or a new main session of a closed or ended task, whose notice asks for a new Review 2 with the
-- decided model (`agent_hub.notices.pull.text`).
--
-- `hub.core_pull_order.review2_model`: the model that notice names, only on `notice` and `start`; null on every other
-- order and on every existing row. An order of the head with it is the mark of that once. A model number of the
-- approval policy's form (`agent_hub.automerge.rules.policy.MODEL_RE`), no personal data.
--
-- `hub.core_review.blocks_merge`: whether a valid Review 2 record blocks the merge, as the guard reads its signal
-- (`agent_hub.automerge.rules.guard_copy._second_run_merge_signal`: true drafts, false clears). The gate checks the
-- model of a clearing record before its defects, so a record with defects that does not block, of another model, is
-- refused for its model. The reader writes it in each review row's own upsert (`agent_hub.pulls.store._write_reviews`);
-- null for Review 1, an invalid record and every existing row. A reconciliation reads an open pull request whose
-- current head has a valid Review 2 row with defects and a null flag once more, also when GitHub reports it unchanged
-- (`agent_hub.pulls.store.Stored.unflagged`, `agent_hub.pulls.reader._differs`); that read writes the flag, and a row
-- whose comment GitHub no longer lists is marked blocking (`mark_unlisted`), so each pull request is read at most once
-- for it. Until then such a record is no ground for the guard. A flag, no personal data.
--
-- The hub does not delete (E-66): no row changes; the history triggers copy the whole row (`hub.keep_row()`), so they
-- need no change. The previous hub code names its columns in its INSERT and UPDATE, so it runs unchanged and leaves
-- them null.

ALTER TABLE hub.core_pull_order
  ADD COLUMN review2_model text
  CONSTRAINT core_pull_order_review2_model CHECK (
    review2_model IS NULL
    OR (kind IN ('notice', 'start') AND char_length(review2_model) <= 64 AND review2_model ~ '^[a-z0-9][a-z0-9.-]*$')
  );

ALTER TABLE hub.core_review
  ADD COLUMN blocks_merge boolean
  CONSTRAINT core_review_blocks_merge CHECK (blocks_merge IS NULL OR (run = 2 AND result <> 'invalid'));
