-- 20261221221500_core_pull_order_review2: an order of the guard of open pull requests names the model of a new Review 2 (ADR-1882 decision 8, amendment of 2026-12-21)
-- requires: 20261219185000_open_pull_counts
--
-- A head whose Review 2 names another model than the one the hub decides for its base now is refused at the merge,
-- and a task that finished its reviews learnt it only from that refusal. The guard of open pull requests
-- (`agent_hub.openpulls.store`, `review2_due`) now orders such a head at once, once per pull request and head: a notice
-- to the idle session or a new main session of a closed or ended task, whose notice asks for a new Review 2 with the
-- decided model (`agent_hub.notices.pull.text`).
--
-- `hub.core_pull_order.review2_model`: the model that notice names, only on `notice` and `start`; null on every other
-- order and on every existing row. An order of the head with it is the mark of that once. A model number of the
-- approval policy's form (`agent_hub.automerge.rules.policy.MODEL_RE`), no personal data.
--
-- The hub does not delete (E-66): no row changes; the history trigger copies the whole row (`hub.keep_row()`), so it
-- needs no change. The previous hub code names its columns in its INSERT, so it runs unchanged and leaves it null.

ALTER TABLE hub.core_pull_order
  ADD COLUMN review2_model text
  CONSTRAINT core_pull_order_review2_model CHECK (
    review2_model IS NULL
    OR (kind IN ('notice', 'start') AND char_length(review2_model) <= 64 AND review2_model ~ '^[a-z0-9][a-z0-9.-]*$')
  );
