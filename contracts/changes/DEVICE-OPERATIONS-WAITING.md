# DEVICE-OPERATIONS-WAITING – the operations of a device that wait for their start

Additive changes (ADR-027 section 3).
Task 01a2cba7 (the backlog of 2026-12-31), `agent_hub.operations.waiting`, 03-api.md section 4.5.

- `common.json`: `$defs/device_operations_waiting` (`{count, oldest_seconds, limit_seconds}`): the operations the hub accepted for the device more than `limit_seconds` (120) ago whose start the device has not reported, and the age of the oldest (null without one).
  The device is the central executor an operation was routed to, else the session's.
- `api/org-devices.response.json` and `api/platform-fleet.response.json`: optional `operations_waiting` per device.
  An older hub does not send it.
- No new error code. The job `operations.waiting` counts every 30 s by the existing partial index `operation_unstarted` and stores the figures (migration `20261231183000_device_operations_waiting`); a request only reads them.
- Fixtures: `fixtures/api/org-devices.response/{valid/operations-waiting.json,invalid/operations-waiting-without-limit.json}`.

Rollout: the hub alone; no runner or guest change.
