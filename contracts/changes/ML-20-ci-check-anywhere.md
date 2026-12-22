# ML-20 – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).

A CI check whose controller's device has no room for its VM runs on another eligible device of the pull request's
workgroup with room (ML-20 of `docs/platform/runner-host-inventory.md`, ADR-2020 D-2020-14, spec 16 section 18.1a).
Everything below exists only while the feature `ci_check_anywhere` is on.

## Hub routes (03-api.md section 6.1)

- `POST /v1/device/ci-placements/room`: `api/device-ci-placements-room-post.request.json` -> `{room}`.
- `POST /v1/device/ci-placements`: `api/device-ci-placements-post.request.json` -> the request, stored `requested`
  (`target_id` null); the hub's job `ciplace.place` places it outside the request.
- `POST /v1/device/ci-placements/poll`: `{ids}` -> `{placements}`, states `requested`, `placed`, `running`, `ended`,
  `gone` (`gone` with `no_room` when no device had room).
- `POST /v1/device/ci-placements/cancel`: `{id, reason}` -> the placement; the reason `withdrawn` ends only a request
  the job has not placed yet.
- `POST /v1/device/ci-placements/report`: `{id, state, result_sealed?}` -> `{state, cancel, claimed}`; `running` is
  the target's claim, sent before it obtains the VM, and `claimed` true (the check is `running` on the caller) is the
  acknowledgement without which the target starts nothing; after `refused` (also after the claim) the check is
  `requested` again until the job places it on the next device; a check the controller cancelled ends `ended` with
  `cancelled` instead, and the job never places a request that carries a cancel.

All with the right `device`; `403 forbidden` for a session the caller may not ask for, `404 not_found` for a placement
that is not the caller's. No route takes or waits for the global audit lock; their write log rows wait for their place
in the audit chain while another transaction holds it (`agent_hub.audit.readwait.CI_PLACEMENT_ROUTES`, migration
`20261222210500_audit_wait_ci_placement`).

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

## Behaviour of the job `ciplace.place` (no change of a message)

- Every 2 s, at most 20 rows a round: the requests, then the placements whose target has been offline past their
  bound (selected in SQL, so rows within their bound never hold back one past it).
  The offline bounds (120 s placed, 900 s running) count from the time the target went offline, never from the
  placement's age or before the claim; a claimed (`running`) check is never placed anew or ended `lost`.
  Each row is decided in its own transaction under its row lock (`FOR UPDATE SKIP LOCKED`), the placement lock only
  tried.
- The source polls a `requested` check for at most `place_s` (30 s), then withdraws it and runs the check itself only
  once the hub confirmed the withdrawal (`gone` with `withdrawn`); a check placed meanwhile is followed as placed.

## Sealed parts

- 04-crypto.md section 4.11e: the order and the result under `k_placement = HKDF(WK_e, info=P‖"ci-placement")`.
