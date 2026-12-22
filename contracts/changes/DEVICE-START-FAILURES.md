# DEVICE-START-FAILURES – the start failures of a device in the device lists

Additive changes (ADR-027 section 3).
Rule E-78 point 6, task 01a29cae (the incident of 2026-12-22), `agent_hub.scheduler.health`, 03-api.md section 4.5.

- `common.json`: `$defs/device_start_failures` (`{count, failing, threshold, window_seconds}`): the starts that failed on the device in the hub's window (`window_seconds`, 1800) and whether they take it out of the placement of new sessions (`failing`: `count` at least `threshold`, 3).
  A start counts as before (`health.START_CAUSES`, a failed work VM start) and, new, a start without a model access because of the device: `model_access_unavailable` or `combination_unavailable` whose access decision excluded a subscription because the device's runner refused the record for a reason of the device (`missing`, `unreadable`, `record_invalid`, `sealed_use`).
- `api/org-devices.response.json` and `api/platform-fleet.response.json`: optional `start_failures` per device.
  An older hub does not send it.
- No new error code, no new waiting reason, no migration: the count reads the existing partial index `session_start_failed` and the unique index `(session_id, seq)` of `hub.access_decision`.
- Fixtures: `fixtures/api/org-devices.response/{valid/start-failures.json,invalid/start-failures-without-failing.json}`.

Rollout: the hub alone; no runner or guest change.
