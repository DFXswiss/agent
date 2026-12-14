# DEVICE-RETIRE – a platform operator retires a device that will not return

Additive changes (ADR-027 section 3).
ADR-1006, 03-api.md section 4.11, 02-data-model.md section 2.1.

- `api/platform-device-retire.{request,response}.json`, row `POST /v1/platform/devices/{device}/retire` in
  `api/INDEX.json` (auth `browser`, right `platform:operator`, the right of the pause; behind the feature
  `device_retirement`): `{reason, confirm}` with `confirm` the device ID of the path again; the answer is
  `{device_id, changed, retired, kind, owner_org, owed}`.
  Idempotent by its effect: a device retired already answers
  `200` with `changed: false` and the first operator, time and reason (nothing written).
  `400 request_invalid` for a
  body out of form or a `confirm` that differs (pointer `/confirm`), `403 forbidden` without the role, `404 not_found`
  for an unknown device, `409 conflict` with `detail.reason = "device_online"` for an online device.
  `owed` is computed
  at every answer: `platform_decertify` (a platform device the verified platform log still certifies) and
  `org_removal` (the owning org of an org device that is still an active member there).
- `common.json`: `$defs/device_retirement` (`{at, by, reason}`, the reason under the rule of
  `$defs/placement_pause_reason`).
- `api/org-devices.response.json`: optional `retired` per device (`$defs/device_retirement` for a retired device, whose
  state is `removed`; null for every other one).
  An older hub does not send it.
- `audit/device.retire.json` (`{kind, state_before, vms, requests, dfx_keys}`; the reason stays on the device row),
  `enums/audit-actions.json` (group `device`).
- `api/config.response.json`: optional `features.device_retirement` (on in `dev` and `local`, off in `stg` and
  `prd`); the hub always sends it, a hub older than the feature does not (a client reads its absence as off).
- No new error code and no new session reason: the sessions of a retired device end `stopped` with `device_failed`.
- Fixtures: `fixtures/api/platform-device-retire.{request,response}/{valid,invalid}/…`, `fixtures/audit/device.retire`,
  `fixtures/api/org-devices.response/{valid/retired.json,invalid/retired-without-reason.json}`.

Rollout: the hub migration `20261212091414_device_retirement`, then the hub (feature on in `dev`, `local`), then the CLI
(`agent-platform device retire`) and the web.
An older hub answers the route `404`; an older client shows a retired org
device as a log member with state `removed` and no presence.
The runner and the guest are not changed.
