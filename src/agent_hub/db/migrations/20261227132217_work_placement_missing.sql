-- 20261227132217_work_placement_missing: since when the source no longer names a running placement in its reports (ML-18)
-- requires: 20261222222426_work_placement
--
-- The source of placed work VMs reports every minute which placements it still holds
-- (`POST /v1/device/work-placements/cancel` with `held`, `agent_hub.workplace.store.held`). `missing_since` is the time
-- of the first report in a row that did not name a running placement; a report that names it again clears it, and the
-- next report without it ends the placement `cancelled` with the reason `source_forgot`.
--
-- A report that names the placement again clears a time no other place holds, so the history trigger of
-- `20261222222426_work_placement` watches `missing_since` beside `state` and keeps its old value (rule E-66), as
-- `20261223022051_ci_placement_history_started_at` did for `ci_placement`. A report of the target that only renews the
-- lease still calls no trigger function (ADR-1191).
--
-- Additive: one column that may be NULL, without a default, so no row is rewritten and the previous hub code runs on
-- this schema unchanged; the trigger only adds rows to `hub.row_history`.

ALTER TABLE hub.work_placement ADD COLUMN missing_since timestamptz;

DROP TRIGGER work_placement_history ON hub.work_placement;
CREATE TRIGGER work_placement_history AFTER UPDATE ON hub.work_placement
  FOR EACH ROW WHEN (OLD.state IS DISTINCT FROM NEW.state OR OLD.missing_since IS DISTINCT FROM NEW.missing_since)
  EXECUTE FUNCTION hub.keep_row('session', 'session_id', 'id', '', 'state,missing_since', '');
