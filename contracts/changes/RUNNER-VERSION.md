# RUNNER-VERSION – the minimum runner version of the hub

Additive changes (ADR-027 section 3).
KONZEPT E-88, ADR-1299, 03-api.md sections 4.5 and 6.2, 02-data-model.md section 2.1.

- Header `Agent-Runner-Version: <version>` of the signed upgrade request of `GET /v1/device/ws`, next to `Agent-Features`: the whole number of the runner's release (`agent_runner.sync.ws.RUNNER_VERSION`, 1 to 2147483647, no sign, no leading zero).
  It is not signed, like `Agent-Features`: a device that lies about it only harms itself.
  An older hub ignores the header; a value out of form counts as none.
- `common.json`: `$defs/device_runner_version` (`{state, running, expected}`; `state` is `ok` or `below_minimum_version`, `running` null for a runner that named no version).
- `api/org-devices.response.json` and `api/platform-fleet.response.json`: optional `runner_version` per device.
  An older hub does not send it.
- `POST /v1/device-requests`: a new request (no `follows`) to a device below the minimum is `409 peer_outdated` with `detail.devices`, the answer of an outdated device the route already gives; `GET /v1/me/devices` names no purpose (`can: []`) for such a device.
- No new error code and no new waiting reason: a task whose only online devices are below the minimum waits `device_outdated`; a `subagent.request` whose parent device is below it and whose child no other device takes is denied with the existing `workvm_unavailable`.
- Fixtures: `fixtures/api/org-devices.response/{valid/runner-version.json,invalid/runner-version-state-unknown.json}`.

Rollout: the runners first (an older hub ignores the header), then the hub migration `20261215141500_device_runner_version` and the hub (`docs/platform/runbooks/platform-release.md` §1.2).
A device whose runner did not switch takes no new work from then on, and its work waits visibly or goes to a device whose runner runs this release.
The guest is not changed.
