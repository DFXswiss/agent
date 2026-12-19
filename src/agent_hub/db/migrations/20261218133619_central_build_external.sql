-- 20261218133619_central_build_external: the signed digest and revision tag of an external image build (ADR-538 section 4c, amendment of #1632)
-- requires: 20261216134418_central_builds
--
-- The external image rules of ADR-538 section 4c (amendment of pull request #1632) build a third party's source from
-- a recipe, pinned and immutable, and the central executor signs the digest of every image it publishes. Their
-- credentials never reach the hub: the executor reads them from its own device's secrets socket
-- (`agent_runner.central.credsocket`), so no kind of central secret changes here.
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
-- Every change is additive: the previous hub code starts on this schema and never reads or writes the new columns, and
-- its INSERT names its columns, so the new ones stay NULL and the new index stays empty.

ALTER TABLE hub.central_build
  ADD COLUMN digest text CHECK (digest ~ '^sha256:[0-9a-f]{64}$'),
  ADD COLUMN tag    text CHECK (tag ~ '^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'),
  ADD CONSTRAINT central_build_published_digest CHECK ((digest IS NULL) = (tag IS NULL));

-- the newest published image of every rule (`agent_hub.centralbuilds.store.PUBLISHED_ROWS`)
CREATE INDEX central_build_published ON hub.central_build (rule_id, n DESC)
  WHERE state = 'published' AND digest IS NOT NULL;
