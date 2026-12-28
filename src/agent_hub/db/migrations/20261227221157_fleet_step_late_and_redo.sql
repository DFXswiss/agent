-- 20261227221157_fleet_step_late_and_redo: the fleet's charts take in work measured late and recompute their stored steps once with the load rounded per measurement (ADR-3035)
-- requires: 20261226213000_fleet_steps
--
-- `received_through`: the newest `received_at` of the metric samples whose work the pass of the fleet's steps
-- (`agent_hub.platform.fleet_steps`) has taken in: each pass reads the samples of the sessions and work VMs the rollup
-- pass took in since then (`metric_sample.received_at`'s index, in bounded slices) and recomputes the platform steps of
-- every longest step they fall in that the pass computed before, so work that arrives after its steps were computed
-- reaches them (Review 2 of #3035, point 4). NULL before the first pass that reads it, which starts at the rollup
-- pass's cursor: everything before is in the steps computed so far or in those still to come.
--
-- `redo_before`: the steps from here backwards to `backfill_before` are recomputed once more, one longest step per
-- pass, then it is NULL. This migration sets it to `computed_through`, so the steps stored before it are recomputed
-- with the load figure rounded up per measurement as the device table rounds it (`agent_hub.scheduler.load.use_pct`;
-- point 5), without deleting a row and without leaving a step uncomputed meanwhile: a row is replaced only by its own
-- recomputation (E-66 class 3c). NULL on a hub without a pass yet.

ALTER TABLE hub.fleet_step_cursor ADD COLUMN received_through timestamptz NULL;
ALTER TABLE hub.fleet_step_cursor ADD COLUMN redo_before timestamptz NULL;

UPDATE hub.fleet_step_cursor SET redo_before = computed_through WHERE id = 1;
