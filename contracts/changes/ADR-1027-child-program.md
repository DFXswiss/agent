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
- The bound of the announcement: this hub keeps up to 68 tokens (`agent_hub.device.features.MAX_FEATURES`, before 64), so `child.program` fits beside every other feature of a fully configured device.
  `devices[].features` of `api/me-devices.response.json` takes 68 (`maxItems`, before 64).
  The difference of a device's features (`common.json#/$defs/device_feature_difference`) follows: `extra` takes 68 (before 64) and `missing` twice the bound, 136 (before 128).
- Mixed versions, in any order of release: a hub on a smaller bound accepts a longer announcement and keeps its first tokens in alphabetical order, so it always keeps `child.program`.
  The token it cuts first is `wait.self_pull`; without it the hub sends the device every hint, as before ADR-1191, and no function is lost.
  A hub on 64 cuts at most that one while the announcement holds one token more than its bound.
  A hub on 60 or less may cut further tokens of a fully configured device, `vnc` next: until that hub is updated it offers no screen of a login there.
  A shorter announcement stays whole on every hub, and an older runner with this hub changes nothing.
- One raise file, `runner_raises/PR-3388.json` in `agent_runner` and the same bytes in `agent_hub`, kind `rule` (ADR-1299, amendment of 2026-12-22); `MINIMUM` stays as it is (ADR-1932).
- `GET /v1/device/state`, `sessions[].program`: the same schema, moved to `api/objects.json#/$defs/session_program`.
- Fixtures: `api/device-operations.response/valid/subagent-program.json`, `invalid/child-program-without-decision.json`.
