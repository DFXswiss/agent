-- 20261221172108_core_review_model: A core review comment keeps the model of its Review 2 (ADR-1417 amendment, second live test)
-- requires: 20261214110324_core_pulls
--
-- Second live test of the coordinator mode (2026-12-21): a Review 2 by another model than the one the approval policy
-- requires for develop (`claude-fable-5-2`) moved the coordinator on, because `hub.core_review` kept no model and the
-- machine counted every Review 2 of the head. `hub.core_review.model`: the model number every pass lane of a valid
-- Review 2 names alike (`agent_hub.pulls.a38_reviews.model_of`), null for Review 1, an invalid record and lanes that
-- name none or not one alike; bound like `hub.review_claim.model` (`agent_hub.operations.reviews.MODEL_PATTERN`). The
-- coordinator counts only a Review 2 of the base's model (`agent_hub.coordinator.store.reviews_of`, ADR-1153 decision
-- 3). The reader writes it at every read of a pull request (`agent_hub.pulls.store._write_reviews`), so an existing row
-- gets its model at the next read of its pull request; until then it is null, and the coordinator orders Review 2 of
-- the base's model once more for a head whose only Review 2 row has none (fail closed). The column holds a model
-- number, no personal data; the history trigger copies the whole row (`hub.keep_row()`), so it needs no change. The
-- previous hub code names its columns in its INSERT and UPDATE, so it runs unchanged and leaves the column null.

ALTER TABLE hub.core_review
  ADD COLUMN model text
  CONSTRAINT core_review_model CHECK (
    model IS NULL
    OR (run = 2 AND char_length(model) BETWEEN 1 AND 128 AND model ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$')
  );
