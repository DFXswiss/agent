-- 20261212055535_auto_merge_restarted: a person's setting on a link whose auto-merge outcome is pending keeps that attempt for the report only (ADR-695 section 10)
-- requires: 20261211124936_auto_merge
--
-- `restarted` is true while a person's setting of the link (`PUT` of the link's `auto-merge`, 03-api.md section 4.6)
-- restarted it during an attempt whose outcome the hub has not taken (`merging`): the device may have merged it
-- already, so the attempt stays for the report only - it is never ordered again - and the hub takes its outcome when
-- the device reports it (`merged` ends auto-merge of the link; a refusal or an outdated attempt starts the link afresh
-- as the person's setting asks). Only a `merging` row holds it. Additive: the default is false, and the previous hub
-- code starts on this schema and ignores the column.

ALTER TABLE hub.auto_merge_state ADD COLUMN restarted boolean NOT NULL DEFAULT false;
ALTER TABLE hub.auto_merge_state ADD CONSTRAINT auto_merge_state_restarted CHECK (NOT restarted OR state = 'merging');
