# ADR-1027 – contract change (the program of a child kept on its parent's device)

Additive contract change (ADR-027 section 3): the hub names the agent program of every child its parent's device starts.
No new route, no new audit action, no new error code.

- `POST /v1/device/operations`, the answer of an accepted `subagent.request`: optional `child_program`, `{agent_program, program}`.
  Both are what the child's entry of `GET /v1/device/state` names (`sessions[].agent_program`, `sessions[].program`).
  The child starts before the next device state lists it, so without the field its runner starts the first agent program.
- The hub answers the field only for a child of another program than the first one that stays on its parent's device, and only to a device that announced the feature `child.program` (`agent_hub.device.features.CHILD_PROGRAM`).
  The parser of an older runner refuses unknown fields of this answer.
- A child of another program than the first one never stays with a parent whose device did not announce the feature: it goes to another device of the workgroup, waits for one, or the request is denied.
- A runner that announced the feature keeps the program per child until the device state lists the child.
- `GET /v1/device/state`, `sessions[].program`: the same schema, moved to `api/objects.json#/$defs/session_program`.
- Fixtures: `api/device-operations.response/valid/subagent-program.json`, `invalid/child-program-without-decision.json`.
