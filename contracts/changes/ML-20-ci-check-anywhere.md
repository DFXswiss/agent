# ML-20 – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).

A CI check whose controller's device has no room for its VM runs on another eligible device of the pull request's
workgroup with room (ML-20 of `docs/platform/runner-host-inventory.md`, ADR-2020 D-2020-14, spec 16 section 18.1a).
Everything below exists only while the feature `ci_check_anywhere` is on.

## Hub routes (03-api.md section 6.1)

- `POST /v1/device/ci-placements/room`: `api/device-ci-placements-room-post.request.json` -> `{room}`.
- `POST /v1/device/ci-placements`: `api/device-ci-placements-post.request.json` -> the placement or `{state: no_room}`.
- `POST /v1/device/ci-placements/poll`: `{ids}` -> `{placements}`.
- `POST /v1/device/ci-placements/cancel`: `{id, reason}` -> the placement.
- `POST /v1/device/ci-placements/report`: `{id, state, result_sealed?}` -> `{state, cancel}`.

All with the right `device`; `403 forbidden` for a session the caller may not ask for, `404 not_found` for a placement
that is not the caller's.

## `ci_placements` of `GET /v1/device/state`

- `api/device-state.response.json`, active device: the optional array `ci_placements` (at most 1000) of
  `{id, wg_id, epoch, ticket, cpus, state, cancel, order_sealed}`, only for a device that announced `ci.placed_check`
  while the feature is on; absent otherwise, so an older runner's parser never sees it.

## Device feature and runner version

- The runner announces `ci.placed_check` with a CI area (`agent_runner.sync.ws.PLACED_CHECK`); the hub places a check
  only on such a device.
  The hub keeps up to 56 announced tokens (`agent_hub.device.features.MAX_FEATURES`, before 48;
  `api/me-devices.response.json` `devices[].features` up to 56).
- One raise file of the runner version, `PR-2098.json` in `src/agent_hub/runner_raises/` and `src/agent_runner/runner_raises/` (kind `rule`): the minimum does not rise.

## The runner's CI area (local socket, not a contract of the hub)

- Op `capacity` takes the optional `owner`; without room on the device it answers `{fits: true, reason: null,
  elsewhere: true}` when the hub says another device of the owner's workgroup has room.
  A controller before it never names the owner and reads `fits` as before.
- Op `check` takes the optional `fetch: {url}`, the head's short-lived codeload link; with it and without room on the
  device the area hands the check to the hub.
  `result`, `cancel` and `report` answer as for a check of the device.
- The device a check is placed on passes the order's link into its CI VM, which downloads the head itself (the link
  on stdin, `area.FETCH_SCRIPT`); its runner downloads nothing and keeps no spool for it (D-2020-14).

## Behaviour of `poll` (no change of a message)

- The offline bounds (120 s placed, 900 s running) count from the time the target went offline, never from the
  placement's age; one request places at most one check anew; every change is conditional on the state it read.

## Sealed parts

- 04-crypto.md section 4.11e: the order and the result under `k_placement = HKDF(WK_e, info=P‖"ci-placement")`.
