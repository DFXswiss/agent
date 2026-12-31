-- 20261231005000_device_worked_at: when a device's heartbeat last named a session at work (ADR-371, second addendum of 2026-12-31)
-- requires: 20261230235500_device_reported_states
--
-- `reported_states` holds the newest heartbeat only. A session that took a prompt, worked and waits again while its
-- reports are still on their way looks there as if it had never taken the prompt, and the watchdog gave the prompt to
-- a new session. `worked_at` keeps the hub's time of the last heartbeat that named each session `working`: a JSON
-- object, session ID to seconds since 1970, without entries older than two hours (`agent_hub.stream.presence`).
--
-- The history trigger of the table watches named columns only, so a heartbeat still writes no history row. Additive: no
-- existing row is rewritten, and the previous hub code never names the column.

ALTER TABLE hub.device_presence ADD COLUMN worked_at jsonb NULL;
