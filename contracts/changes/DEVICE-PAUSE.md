# DEVICE-PAUSE – a platform operator closes a device for new sessions

Additive changes (ADR-027 section 3).
ADR-075 addendum 11, 03-api.md sections 4.6.2 and 4.11,
02-data-model.md section 2.1.

- `api/platform-device-pause.{request,response}.json`, row `PUT /v1/platform/devices/{device}/pause` in
  `api/INDEX.json` (auth `browser`, new right `platform:operator`: the platform role `operator` of the platform log,
  not `inviter`): `{paused: true, reason}` closes the device for new sessions, `{paused: false}` opens it again; the
  answer is `{device_id, changed, pause}`.
  Idempotent: a device closed or open already is left as it is
  (`changed: false`; a closed one keeps its time, operator and reason).
  `404 not_found` for an unknown or removed
  device, `403 forbidden` without the role, `400 request_invalid` for a reason without `paused: true` or none with it.
- `common.json`: `$defs/placement_pause_reason` (one line of 1-200 code points, not only spaces) and
  `$defs/placement_pause` (`{at, by, reason}`).
- `api/platform-fleet.response.json`: optional `pause` per device (null while open); an older hub does not send it.
- `audit/device.pause.json` (empty detail: the reason stays on the device row), `audit/device.resume.json`
  (`{since}`), `enums/audit-actions.json` (group `device`).
- No new error code: a new choice of a closed device as a task's or a workgroup's device (`POST /v1/tasks`,
  `PUT /v1/tasks/{task}/placement`, `PUT /v1/workgroups/{wg}/placement`) is `409 placement_invalid` with the pointer
  of `device_id` (before: only a VM that is no live VM, with the pointer of `vm_id`); the web's text of the code now
  names both causes.
  The workgroup default's stored device sent again is no new choice: with the `PUT` of the
  workgroup default it is kept, as the `placement` of `POST /v1/tasks` (picked again in the web composer, or sent by
  another client such as the agent tool) the task is created and waits `placement_offline`.
  The composer's untouched
  preselection sends no `placement`; the hub applies its default itself (06-web.md §4.1).
- Fixtures: `fixtures/api/platform-device-pause.{request,response}/{valid,invalid}/…`, `fixtures/audit/device.pause`,
  `fixtures/audit/device.resume`; the valid fleet fixture `basic.json` carries a `pause`.

Rollout: hub migration `0091_device_placement_pause`, then the hub code; the CLI (`agent-platform device pause` and
`device resume`) after the hub.
An older hub answers the new route `404`.
The runner and the guest are not changed.

> Changed by [E-78-A.md](E-78-A.md) (rule E-78, pull request #960): a workgroup default device is refused and never
> applied, and a task whose chosen device is closed goes to another device instead of waiting `placement_offline`.
