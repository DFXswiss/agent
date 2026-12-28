-- 20261228174450_fleet_step_free: every stored step of the fleet's charts holds the free percentages the pages show (ADR-3035, E-101)
-- requires: 20261226213000_fleet_steps
-- requires: 20261227221157_fleet_step_late_and_redo
--
-- The pages show what is free of a device and of the platform (contracts/changes/FLEET-FREE-CAPACITY.md). A shown figure
-- lies in the database as the page shows it before the page asks for it (KONZEPT E-101), so each stored step carries its
-- free percentages, 0 to 100 with one decimal place:
--
-- - `fleet_platform_step.free_pct`: 100 less the load of the platform (`use_core_milli` over `cores`), NULL while no
--   device with a figure and known cores was measured;
-- - `fleet_device_step.free_cpu_pct`, `free_memory_pct`: 100 less the averaged CPU and memory use of the measurements;
--   `free_disk_pct` and `free_pct`: 100 less the averaged use of the disk share and the averaged load figure, NULL while
--   no measurement of the step carried a free figure.
--
-- The triggers `fleet_platform_step_free` and `fleet_device_step_free` write them with every insert and update of a row,
-- from the sums of that row: the one definition of these figures, which also holds for the steps the hub of the release
-- before writes during a rollout (it knows none of the columns).
--
-- The steps stored before get theirs from the redo of the pass (`agent_hub.platform.fleet_steps`): `redo_before` is set
-- to `computed_through`, so one longest step per pass is recomputed backwards. No row is rewritten here: an UPDATE of the
-- steps would run under the lock of the ALTERs and hold every request for the charts until this transaction ends. Until
-- the redo reached a step, its free figures are NULL.
--
-- Additive only: four plain ALTERs of the catalog, no row read or rewritten, and one row of the cursor.

ALTER TABLE hub.fleet_platform_step ADD COLUMN free_pct double precision NULL;
ALTER TABLE hub.fleet_device_step
  ADD COLUMN free_pct double precision NULL,
  ADD COLUMN free_cpu_pct double precision NULL,
  ADD COLUMN free_memory_pct double precision NULL,
  ADD COLUMN free_disk_pct double precision NULL;

CREATE FUNCTION hub.fleet_platform_step_free() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.free_pct := CASE WHEN NEW.cores > 0
    THEN 100 - round(least(NEW.use_core_milli / NEW.cores / 10, 100), 1) END;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.fleet_platform_step_free() FROM PUBLIC;
CREATE TRIGGER fleet_platform_step_free BEFORE INSERT OR UPDATE ON hub.fleet_platform_step
  FOR EACH ROW EXECUTE FUNCTION hub.fleet_platform_step_free();

CREATE FUNCTION hub.fleet_device_step_free() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.free_cpu_pct := 100 - round(least(NEW.cpu_use_sum::numeric / NEW.measurements, 100), 1);
  NEW.free_memory_pct := 100 - round(least(NEW.memory_use_sum::numeric / NEW.measurements, 100), 1);
  NEW.free_disk_pct := CASE WHEN NEW.figures > 0
    THEN 100 - round(least(NEW.disk_use_milli_sum::numeric / NEW.figures / 10, 100), 1) END;
  NEW.free_pct := CASE WHEN NEW.figures > 0
    THEN 100 - round(least(NEW.use_milli_sum::numeric / NEW.figures / 10, 100), 1) END;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION hub.fleet_device_step_free() FROM PUBLIC;
CREATE TRIGGER fleet_device_step_free BEFORE INSERT OR UPDATE ON hub.fleet_device_step
  FOR EACH ROW EXECUTE FUNCTION hub.fleet_device_step_free();

UPDATE hub.fleet_step_cursor SET redo_before = computed_through WHERE id = 1;
