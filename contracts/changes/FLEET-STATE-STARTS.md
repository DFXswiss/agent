# FLEET-STATE-STARTS – failed starts are no reason of a device's state

Change of FLEET-STATE (ADR-027 section 3), after Review 2 of #3035.
03-api.md section 4.11, 08-monitoring.md sections 1.2 and 6.2, 06-web.md section 7.6, ADR-3035 point 2.

- `api/platform-fleet.response.json`: `$defs/status_reason` no longer has the code `start_failures`, and `$defs/device_status` holds at most six reasons.
- Failed starts are VM lifecycle events, no host health (08-monitoring.md section 1.2), and the hub's count (`agent_hub.scheduler.health`) also counts starts without a model access because of the device.
- They no longer make a device `restricted` and change neither `status` nor `summary.states`, for a listed device and for one beyond the bound of the list alike (`agent_hub.platform.fleet_state.status_of`).
- `start_failures` of every device stays as it was (`common.json#/$defs/device_start_failures`), and the scheduler still takes a device out of the placement by it.
- The web shows it apart from the state, as a detail of the scheduling, and it sets no "needs attention".
- An answer only loses a value: a client that reads the code from a hub before this change reads it as another reason (fixture `invalid/status-reason-start-failures.json`; `valid/start-failures-online.json` shows a device whose starts fail and that is online).
- The hub's stored answer takes form 2 (`agent_hub.platform.fleet_store.FORM`): an answer a release before stored may still name `start_failures` and is never served after the update; the next build replaces it.
- Operational data only: reason codes and counts.
