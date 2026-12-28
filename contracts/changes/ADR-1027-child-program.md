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
- The next attempt of a chosen child starts from its entry of the device state, which names its program, so its parent's device may take it once it announced `subagent.beside` (ADR-2928) and runs that program.
- The bound of the announcement: with `child.program`, `model.program_personal` and `work.placed` a fully configured central executor announces 65 tokens, within the 72 the hub keeps (`agent_hub.device.features.MAX_FEATURES`).
  A hub still on 64 cuts `work.placed` alone and places no work VM from or to such an executor.
  A hub still on 60 also cuts `vm.choice`, `vm.cpus`, `vnc` and `wait.self_pull`: it offers no choice and no size of a VM and no screen of a login there, and sends it every hint.
- One raise file, `runner_raises/PR-3388.json` in `agent_runner` and the same bytes in `agent_hub`, kind `rule` (ADR-1299, amendment of 2026-12-22); `MINIMUM` stays as it is (ADR-1932).
- `GET /v1/device/state`, `sessions[].program`: the same schema, moved to `api/objects.json#/$defs/session_program`.
- Fixtures: `api/device-operations.response/valid/subagent-program.json`, `invalid/child-program-without-decision.json`.
