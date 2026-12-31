-- 20261231183000_device_operations_waiting: the operations that wait for their start, per device, as the pages show them
-- requires: 20261231005000_device_worked_at
--
-- `operations_waiting` holds the figure the device lists show (KONZEPT E-101): `{count, oldest_seconds, limit_seconds}`,
-- NULL while no operation of the device waits over the limit. The job `operations.waiting` counts it every 30 s
-- (`agent_hub.operations.waiting`); a request only reads it.
--
-- The history trigger of the table watches named columns only, so the job writes no history row. Additive: no existing
-- row is rewritten, and the previous hub code never names the column.

ALTER TABLE hub.device_presence ADD COLUMN operations_waiting jsonb NULL;
