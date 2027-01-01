# DEVICE-OPERATIONS-WAITING – the operations of a device that wait for their start

Additive changes (ADR-027 section 3).
Task 01a2cba7 (the backlog of 2026-12-31), `agent_hub.operations.waiting`, 03-api.md section 4.5.

- `common.json`: `$defs/device_operations_waiting` (`{count, oldest_seconds, limit_seconds, at?}`): the operations the hub accepted for the device more than `limit_seconds` (120) ago whose start the device has not reported, and the age of the oldest in whole minutes (null without one).
  The device is the central executor an operation was routed to, else the session's.
  `at` is the hub time the figures were stored at, absent while no operation of the device ever waited.
- `api/org-devices.response.json` and `api/platform-fleet.response.json`: optional `operations_waiting` per device.
  An older hub does not send it.
- `ws/sse/device_waiting.json`: the new frame `device_waiting` of `GET /v1/stream`, `{device_id, operations_waiting}`, with every change of the stored figures ([KONZEPT E-105](../../docs/platform/KONZEPT.md#e-105)).
  It goes to the organizations that list the device and to the people who read the platform overview.
  Of a list and a frame the newer `at` counts; a client that does not know the frame reads past it.
- No new error code.
  The job `operations.waiting` counts by the existing partial index `operation_unstarted` and stores the figures (migration `20261231235917_device_operations_waiting`); a request only reads them.
- The stored answer of the platform overview gets the form 6 (`fleet_store.FORM`).
- Fixtures: `fixtures/api/org-devices.response/{valid/operations-waiting.json,invalid/operations-waiting-without-limit.json}` and `fixtures/ws/sse/frame/{valid/device-waiting.json,invalid/device-waiting-without-device.json}`.

Rollout: the hub alone; no runner or guest change.
