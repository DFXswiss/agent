-- 20261231235917_device_operations_waiting: the operations that wait for their start, per device, as the pages show them
-- requires: 20261231005000_device_worked_at
--
-- `operations_waiting` holds the figure the device lists show (KONZEPT E-101): `{count, oldest_seconds, limit_seconds,
-- at}`, NULL until an operation of the device waited over the limit. The job `operations.waiting` counts it
-- (`agent_hub.operations.waiting`); a request only reads it.
--
-- The history trigger of the table watches named columns only, so the job writes no history row. Additive: no existing
-- row is rewritten, and the previous hub code never names the column.

ALTER TABLE hub.device_presence ADD COLUMN operations_waiting jsonb NULL;
