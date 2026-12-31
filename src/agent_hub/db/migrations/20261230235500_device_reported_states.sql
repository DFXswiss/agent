-- 20261230235500_device_reported_states: the session states a device names in its heartbeat (ADR-371, addendum of 2026-12-31)
-- requires: 0095_device_presence_kept
-- requires: 20261210092540_row_history
--
-- A device reports the transitions of its sessions through its outbox, one ordered queue. On 2026-12-30 these reports
-- reached the hub minutes late, and the watchdog (`agent_hub.failover.watchdog`) ended sessions that worked. Every
-- heartbeat names the state of each open session of the device and does not pass the outbox; the hub checked the list
-- and dropped it. `reported_states` keeps the newest one: a JSON object, session ID to state, NULL after a connect until
-- the first heartbeat.
--
-- The history trigger of the table watches named columns only, so a heartbeat still writes no history row. Additive: no
-- existing row is rewritten, and the previous hub code never names the column.

ALTER TABLE hub.device_presence ADD COLUMN reported_states jsonb NULL;
