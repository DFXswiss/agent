-- 20261221172108_core_review_model: A core review comment keeps the model of its Review 2 (ADR-1417 amendment, second live test)
-- requires: 20261214110324_core_pulls
--
-- Second live test of the coordinator mode (2026-12-21): a Review 2 by another model than the one the approval policy
-- requires for develop (`claude-fable-5-2`) moved the coordinator on, because `hub.core_review` kept no model and the
-- machine counted every Review 2 of the head. `hub.core_review.model`: the model number every pass lane of a valid
-- Review 2 names alike (`agent_hub.pulls.a38_reviews.model_of`), null for Review 1, an invalid record and lanes that
-- name none or not one alike; bound like `hub.review_claim.model` (`agent_hub.operations.reviews.MODEL_PATTERN`). The
-- coordinator counts only a Review 2 of the base's model (`agent_hub.coordinator.store.reviews_of`, ADR-1153 decision
-- 3). The reader writes it at every read of a pull request (`agent_hub.pulls.store._write_reviews`).
--
-- `hub.core_review.model_read`: the row was written by a reader that reads the model, so a null model means the lanes
-- name none alike. False for every existing row (the default). A reconciliation reads an open pull request whose current
-- head has a valid Review 2 row with `model_read` false once more, although GitHub reports it unchanged
-- (`agent_hub.pulls.reader._differs`, `store.Stored.unmodelled`); that read writes the model and the pull request's runs,
-- `review2_result`, `merge_ready` and its class anew under the counting of the base's model
-- (`agent_hub.pulls.store.counted_review`), and marks every row of the pull request read, also one whose comment GitHub
-- no longer lists, so each pull request is read at most once for it. Until that read the model of such a row is
-- unknown: the coordinator and the supervision hold their decision on the head
-- (`agent_hub.coordinator.store.review2_unread`), and `merge_ready` stays as stored. The columns hold a model number and
-- a flag, no personal data; the history trigger copies the whole row (`hub.keep_row()`), so it needs no change. The
-- previous hub code names its columns in its INSERT and UPDATE, so it runs unchanged and leaves them null and false.

-- `hub.core_pull.review2_model`: the Review 2 model of the approval policy the pull request's runs were counted under
-- (`agent_hub.pulls.store.write_pull`; null without a Review 2 comment or a model of the policy). The policy's model of
-- a base changes with a release (a changed policy, the preferred model's program accepted), and a reconciliation then
-- reads every open pull request with a Review 2 comment once more whose stored model is another one
-- (`agent_hub.pulls.reader._differs`), so its runs, `review2_result`, `merge_ready` and its class follow the policy.
-- Null for every existing row, so each open pull request with a Review 2 comment of a base the policy names a model
-- for is read once after this migration, together with the read of `model_read` below. The previous hub code names
-- its columns, so it runs unchanged and leaves the column null.

ALTER TABLE hub.core_pull
  ADD COLUMN review2_model text
  CONSTRAINT core_pull_review2_model CHECK (
    review2_model IS NULL
    OR (char_length(review2_model) BETWEEN 1 AND 128 AND review2_model ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$')
  );

ALTER TABLE hub.core_review
  ADD COLUMN model text
  CONSTRAINT core_review_model CHECK (
    model IS NULL
    OR (run = 2 AND char_length(model) BETWEEN 1 AND 128 AND model ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$')
  ),
  ADD COLUMN model_read boolean NOT NULL DEFAULT false,
  ADD CONSTRAINT core_review_model_read CHECK (model IS NULL OR model_read);
