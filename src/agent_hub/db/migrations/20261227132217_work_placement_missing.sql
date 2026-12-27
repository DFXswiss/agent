-- 20261227132217_work_placement_missing: since when the source no longer names a running placement in its reports (ML-18)
-- requires: 20261222222426_work_placement
--
-- The source of placed work VMs reports every minute which placements it still holds
-- (`POST /v1/device/work-placements/cancel` with `held`, `agent_hub.workplace.store.held`). `missing_since` is the time
-- of the first report in a row that did not name a running placement; a report that names it again clears it, and the
-- next report without it ends the placement `cancelled` with the reason `source_forgot`.
--
-- Additive: one column that may be NULL, without a default, so no row is rewritten and the previous hub code runs on
-- this schema unchanged. The history trigger watches `state` alone, so a mark by itself writes no history.

ALTER TABLE hub.work_placement ADD COLUMN missing_since timestamptz;
