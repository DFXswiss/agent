# DEVICE-RETIRE – a device is retired for good, online or offline

Changes within ADR-027 section 3.
ADR-1006 as amended by ADR-5845, 03-api.md section 4.11, 02-data-model.md section 2.1.

- `api/platform-device-retire.{request,response}.json`, row `POST /v1/platform/devices/{device}/retire` in
  `api/INDEX.json` (auth `browser`, rights `platform:operator`, `org:admin`; behind the feature `device_retirement`):
  `{reason, confirm}` with `confirm` the device ID of the path again; the answer is
  `{device_id, changed, retired, kind, owner_org, owed, sessions, vms}`.
  A platform operator retires every device, an admin of an organization the devices that organization owns.
  Idempotent by its effect: a device retired already answers `200` with `changed: false`, the first user, time and reason and the counts 0 (nothing written).
  `400 request_invalid` for a body out of form or a `confirm` that differs (pointer `/confirm`).
  `403 forbidden` without the right; an admin of an organization gets it for a platform device, another organization's device and an unknown one alike.
  `404 not_found` for an operator who names an unknown device, or one that is removed without a retirement.
  Whether the device is online is no condition: the route has no `409 conflict`.
  `sessions` and `vms` are optional, because an older hub does not send them: the sessions of the device that had not ended when it was retired, and the VMs marked deleted.
  `owed` is computed at every answer: `platform_decertify` (a platform device the verified platform log still certifies) and `org_removal` (the owning org of an org device that is still an active member there).
- `common.json`: `$defs/device_retirement` (`{at, by, reason}`, the reason under the rule of
  `$defs/placement_pause_reason`).
- `api/org-devices.response.json`: optional `retired` per device (`$defs/device_retirement` for a retired device, whose
  state is `removed`; null for every other one).
  An older hub does not send it.
- `audit/device.retire.json` (`{kind, state_before, sessions, vms, requests, dfx_keys}`; `sessions` is optional, because a row written before ADR-5845 has none; the reason stays on the device row),
  `enums/audit-actions.json` (group `device`).
  The end of a connection the retirement ended is audited as `device.disconnect`.
- `api/config.response.json`: optional `features.device_retirement` (`src/agent_hub/features.json`); the hub always sends it, a hub older than the feature does not (a client reads its absence as off).
- `ws/sse/device_retired.json`: the new frame `device_retired` of `GET /v1/stream`, `{device_id}`, after a retirement ([KONZEPT E-105](../../docs/platform/KONZEPT.md#e-105)).
  It goes to the organizations that list the device and to the people who read the platform overview; the client reads its device lists again.
  A client that does not know the frame ignores it and learns of the retirement with its next read.
- `POST /v1/guest/health` and `POST /v1/guest/enroll` treat a link of a retired device as ended (`401 key_revoked`, `404 not_found`); their contracts are unchanged.
- No new error code and no new session reason: the sessions of a retired device end `stopped` with `device_failed`, which `GET /v1/tasks/{task}` shows.
- Fixtures: `fixtures/api/platform-device-retire.{request,response}/{valid,invalid}/…`, `fixtures/audit/device.retire`,
  `fixtures/api/org-devices.response/{valid/retired.json,invalid/retired-without-reason.json}`,
  `fixtures/ws/sse/frame/{valid/device-retired.json,invalid/device-retired-with-reason.json}`.

Rollout: the hub migration `20261212091414_device_retirement`, then the hub (behind its switch), then the CLI
(`agent-platform device retire`) and the web.
A hub from before ADR-5845 refuses an online device (`409 conflict`, `detail.reason` `device_online`) and an admin who is no operator (`403 forbidden`); a client shows both as a refusal of the hub.
An older hub answers the route `404`; an older client shows a retired org
device as a log member with state `removed` and no presence.
The guest is not changed.
A runner of this release ends its push and its connection once the hub's refusal of its key is confirmed (raise file `ADR-5845`); an older one asks again every 30 s and is refused.
