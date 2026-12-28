-- 20261228015409_fleet_marked_through: the rollup pass records up to where it marked the fleet's steps, so a pass of a writer that set no marks is seen and its work marked again (ADR-3035)
-- requires: 20261228004001_fleet_work_mark
--
-- `metric_rollup_cursor.fleet_marked_through`: the `received_through` up to which the rollup pass has marked the
-- longest steps of the fleet's charts whose work it changed (`hub.fleet_work_mark`). Each pass that marks sets it to
-- the `received_through` it sets, in the same transaction (`agent_hub.monitoring.rollup.mark_fleet_steps`). A pass of
-- the release before - during a rolling update the hubs of both releases run the rollup - moves `received_through` and
-- marks nothing (or marks without moving this column), so the next pass that marks finds the column NULL or before
-- the cursor it locked: it then marks every longest step of the rollups' retention once (one statement), and the pass
-- of the fleet's steps recomputes them at eight per pass. NULL until the first pass of this release: that pass marks
-- the retention once. The row is exported with the cursor, so a restored hub finds the two columns as they were.

ALTER TABLE hub.metric_rollup_cursor ADD COLUMN fleet_marked_through timestamptz NULL;
