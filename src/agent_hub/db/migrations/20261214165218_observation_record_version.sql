-- 20261214165218_observation_record_version: The record version a refusal of a further subscription names (ADR-818 section 6, amendment 2026-12-14)
-- requires: 20261210235036_retry_wait
--
-- `hub.access_observation.record_version`: the version of the further subscription record the session's gateway held
-- when the guest journaled a `401`, `403` or `402` (the item's `record_version`; NULL: the runner did not name one -
-- a runner before this change, another access, or a gateway whose version it does not know). The hub judges such a
-- refusal by it (`agent_hub.models.limits`): another version than the record's current one blocks nothing, the
-- current one blocks that version. Additive: the previous hub code never reads the column.
ALTER TABLE hub.access_observation ADD COLUMN record_version integer NULL CHECK (record_version >= 1);
