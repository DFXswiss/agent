-- 20261211210149_device_start_failures: indexes of the start failures per device the scheduler counts on every placement (rule E-78 point 6)
--
-- `agent_hub.scheduler.health` counts, per candidate device and within the last 30 minutes, the sessions that ended
-- `failed` with a start cause (one the runner reports, `delivery_failed` of the first prompt included, or `stalled`
-- from the hub's watchdog) before they ever worked
-- and the sessions whose `workvm.request` failed `upstream_error`
-- (the runner's answer when the clone, boot or resume of a work VM failed, or the request went wrong unexpectedly:
-- an executor exception, or a code outside the closed list that the runner's pipeline replaces by it). It
-- runs on every placement (`agent_hub.scheduler.load.candidates`) and every minute in the hub's textfile job; the
-- hub keeps every row (KONZEPT E-66), so both counts read through these partial indexes only the failures of a device
-- in the window.

CREATE INDEX session_start_failed ON hub.session (device_id, ended_at)
  WHERE state = 'failed' AND first_working_at IS NULL;

CREATE INDEX operation_workvm_start_failed ON hub.operation (device_id, finished_at)
  WHERE type = 'workvm.request' AND state = 'failed' AND error_code = 'upstream_error';
