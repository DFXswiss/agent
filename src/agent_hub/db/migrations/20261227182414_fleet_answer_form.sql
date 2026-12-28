-- 20261227182414_fleet_answer_form: the stored fleet answer names the form of its fields, so an answer of an earlier release is never served
-- requires: 20261226202027_fleet_answer_lz4
--
-- A hub serves the stored answer of `GET /v1/platform/fleet` at once and builds the next one outside the request
-- (`agent_hub.platform.fleet_store`). After a release that changed the fields of the answer, a reader got the answer
-- the release before had stored until the first build, or for as long as that build failed: with fields the contract
-- no longer has (contracts/changes/VM-SLOTS.md). `form` is the number of the form the answer was written in
-- (`fleet_store.FORM`); a hub reads only an answer of its own form. The answer stored before this migration
-- keeps 0, which no hub reads: the next build replaces it. An older hub would store its answer without touching
-- `form`; none does, because the hub is stopped before it migrates and going back needs a restore.

ALTER TABLE hub.fleet_answer ADD COLUMN form smallint NOT NULL DEFAULT 0;
