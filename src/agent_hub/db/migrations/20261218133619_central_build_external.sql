-- 20261218133619_central_build_external: the central secret kind image_signing and the signed digest and revision tag of an external image build (ADR-538 section 4c, amendment of #1632)
-- requires: 20261216134418_central_builds
--
-- The external image rules of ADR-538 section 4c (amendment of pull request #1632) build a third party's source from
-- a recipe, pinned and immutable, and the central executor signs the digest of every image it publishes. The signing
-- key is a central secret of a new kind, `image_signing`, authored and signed by the platform root and sealed to
-- exactly one central executor, like `registry_token` and `github_app` (the DFX credential policy: a renewable value
-- exists once, for one recipient; `agent_hub.central.secretformat`, `agent_hub.central.secrets`, 04-crypto.md section
-- 4.15e); the hub stores ciphertext and opens none, so only the kind CHECK widens.
--
-- A build of an external rule ends `published` with the digest of the signed manifest and the immutable revision tag
-- the executor wrote (`<TAG>-<sha8>-r<REVISION>`), which a consumer pins (`agent_hub.centralbuilds.store`). Both are
-- new nullable columns of `central_build`, set only on the row `published` of such a build; a branch rule's build
-- leaves them NULL.
--
-- `central_build_published` holds exactly those rows, by rule and newest first, so the listing of the published images
-- (`agent_hub.centralbuilds.store.PUBLISHED_ROWS`, `GET /v1/platform/build-rules`) reads them without walking the
-- append-only table (E-87; measured in `tests/platform/hub/central/test_build_rules_timing.py`). The table is small
-- in production (a handful of rules), so the index is built inside the migration's transaction.
--
-- Every change is additive: the previous hub code starts on this schema, never writes the new kind and never reads or
-- writes the new columns, and its INSERT names its columns, so the new ones stay NULL and the new index stays empty.

ALTER TABLE hub.central_secret DROP CONSTRAINT central_secret_kind_check;
ALTER TABLE hub.central_secret ADD CONSTRAINT central_secret_kind_check
  CHECK (kind IN ('platform_model_key', 'platform_management_key', 'operator_subscription', 'registry_token',
                  'github_app', 'image_signing'));

ALTER TABLE hub.central_build
  ADD COLUMN digest text CHECK (digest ~ '^sha256:[0-9a-f]{64}$'),
  ADD COLUMN tag    text CHECK (tag ~ '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'),
  ADD CONSTRAINT central_build_published_digest CHECK ((digest IS NULL) = (tag IS NULL));

-- the newest published image of every rule (`agent_hub.centralbuilds.store.PUBLISHED_ROWS`)
CREATE INDEX central_build_published ON hub.central_build (rule_id, n DESC)
  WHERE state = 'published' AND digest IS NOT NULL;
