-- 20261219183000_review_claim_model: the live review claim names the model of a Review 2 (ADR-1145, #1839)
-- requires: 20261214181503_review_claims
--
-- DFXswiss/agent#1839 and #1841: ADR-1153 decision 3 counts a Review 2 whose pass lanes do not name the base's
-- `review2_model` as missing, so the Review 2 of the policy model after one of another model with the same result is
-- owed, not a repetition. `hub.review_claim.model`: the model of a Review 2 - the `model_number` every pass lane of its
-- block names alike, as the registering device read it (`agent_hub.operations.reviews.claim`) -, null for Review 1 and
-- when unknown; bound like the contract's `review_once.model` (`agent_hub.operations.reviews.MODEL_PATTERN`). The
-- unique index `review_claim_live` now holds at most one live row per workgroup, pull request, head, kind, result and
-- model (`NULLS NOT DISTINCT`), so a Review 2 of another model is not held by the live row of the earlier one; the hub
-- itself refuses a claim next to a live row of an unknown model, and a claim of an unknown model next to any live row
-- of the same result (fail closed).
--
-- `hub.review_claim.model_read`: the registration named the key `model` (a runner of `limits.api` 7 or later), so a
-- null model means the lanes named none alike. False for every existing row (the default: written before the model was
-- recorded) and for a registration without the key (an older runner): such a row's model was never recorded. The hub
-- lets it hold every model while its operation (`hub.operation`) is not `succeeded`, and lets it stop holding a
-- Review 2 of a known model once that operation succeeded (`agent_hub.operations.reviews.SETTLED` ago): its comment is
-- on GitHub then, and the runner reads its model in the posted reviews. A succeeded claim is never released, so without
-- this every head whose Review 2 of another model was posted before this release would refuse the owed one. A known
-- model is always read (`review_claim_model_read`). The columns hold a model number and a flag, no personal data. The
-- previous hub code names the old index's columns in its `ON CONFLICT`, which no index matches any more.

ALTER TABLE hub.review_claim
  ADD COLUMN model text
  CONSTRAINT review_claim_model CHECK (
    model IS NULL
    OR (run = 'second' AND char_length(model) BETWEEN 1 AND 128 AND model ~ '^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$')
  ),
  ADD COLUMN model_read boolean NOT NULL DEFAULT false,
  ADD CONSTRAINT review_claim_model_read CHECK (model IS NULL OR model_read);

DROP INDEX hub.review_claim_live;

CREATE UNIQUE INDEX review_claim_live ON hub.review_claim (wg_id, tag, head, run, defects, blocks_merge, model)
  NULLS NOT DISTINCT WHERE released_at IS NULL;
