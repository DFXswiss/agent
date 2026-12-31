# ML-20 – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).

A CI check whose controller's device has no room for its VM runs on another eligible device of the pull request's
workgroup with room (ML-20 of `docs/platform/runner-host-inventory.md`, ADR-2020 D-2020-14, spec 16 section 18.1a).
The feature `ci_check_anywhere` gates only new placements: the routes `room` and `place` and the placing of the
hub's job.
Switched off, `poll`, `cancel`, `report` and `ci_placements` of a device with open placements stay served and the job
ends every `requested` row `gone` with `unplaced` at once, so no placement is stranded.

## Hub routes (03-api.md section 6.1)

- `POST /v1/device/ci-placements/room`: `api/device-ci-placements-room-post.request.json` -> `{room}`.
  Without room the hub keeps for 60 seconds that the check waits (ADR-2852); no message changes.
- `POST /v1/device/ci-placements`: `api/device-ci-placements-post.request.json` -> the request, stored `requested`
  (`target_id` null); the hub's job `ciplace.place` places it outside the request.
- `POST /v1/device/ci-placements/poll`: `{ids}` -> `{placements}`, states `requested`, `placed`, `running`, `ended`,
  `gone` (`gone` with `no_room` when no device had room, `unplaced` when the job could not place it within 30 s or the
  switch is off).
- `POST /v1/device/ci-placements/cancel`: `{id, reason}` (`superseded`, `closed`, `stopped`) -> the placement.
  With `{ticket, session_id, cpus, reason}` it settles a request whose answer was lost (`PR-4544.md`).
- `POST /v1/device/ci-placements/report`: `{id, state, result_sealed?}` -> `{state, cancel, claimed}`; `running` is
  the target's claim, sent before it obtains the VM, and `claimed` true (the check is `running` on the caller) is the
  acknowledgement without which the target starts nothing; after `refused` (also after the claim) the check is
  `requested` again until the job places it on the next device; a check the controller cancelled ends `ended` with
  `cancelled` instead, and the job never places a request that carries a cancel.
  A target without the workgroup key of the order's epoch reports `refused` before its claim (nothing ran); `gone`
  (without `result_sealed`) is a target's report that it cannot seal the result of a claimed check: the check ends
  `gone` with the reason `unsealed`, is never placed anew, and its source ends it `error` with that reason.
  The target bounds the sealed result to 32,768 characters itself: it cuts the failure tail from its start until the
  result fits, else it reports `error` `result_too_large` without a tail.

All with the right `device`; `403 forbidden` for a session the caller may not ask for, `404 not_found` for a placement
that is not the caller's. No route takes or waits for the global audit lock; their write log rows wait for their place
in the audit chain while another transaction holds it (`agent_hub.audit.readwait.CI_PLACEMENT_ROUTES`, migration
`20261222210500_audit_wait_ci_placement`).

## `ci_placements` and `ci_place` of `GET /v1/device/state`

- `api/device-state.response.json`, active device: the optional array `ci_placements` (at most 1000) of
  `{id, wg_id, epoch, ticket, cpus, state, cancel, order_sealed}`, only for a device that announced `ci.placed_check`
  while the feature is on or, with it off, while checks placed on the device have not ended; absent otherwise, so an older runner's parser never sees it.
  The runner reads an absent list as empty while it still keeps a placed check or its end, so it stops and forgets
  them once the hub omits the list.
- The optional boolean `ci_place`, sent with `ci_placements` and only with it: true only while the feature is on.
  The controller's device asks `room` and hands a check to the hub only while it is true, never on the presence of
  `ci_placements` alone.

## Device feature and runner version

- The runner announces `ci.placed_check` with a CI area (`agent_runner.sync.ws.PLACED_CHECK`); the hub places a check
  only on such a device.
  The hub keeps up to 56 announced tokens (`agent_hub.device.features.MAX_FEATURES`, 52 since ADR-1776's `run.placed`;
  with both and ADR-1939's `ready.hub` the largest valid announcement is 50 tokens;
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
  Each row is decided in its own transaction: a step that may place takes the placement lock first, waiting in its queue
  for at most 50 ms a try, then every step its row lock (`FOR UPDATE SKIP LOCKED`); none takes the global audit lock.
- A request the job could not place within `UNPLACED_AFTER` (30 s; the placement lock held for every try) ends `gone`
  with `unplaced` by a step that places nothing and takes no placement lock; switched off, every `requested` row ends
  so at once.
- The source keeps no deadline of its own and runs a check itself only on the hub's answer (`no_room`, `refused`,
  `lost`, `unplaced`).
- The ticket is the digest of the check's key and the run nonce of the source's record of that run of the check: a
  re-run of the same key gets a new row and never adopts the ended placement of an earlier run.

## Sealed parts

- 04-crypto.md section 4.11e: the order and the result under `k_placement = HKDF(WK_e, info=P‖"ci-placement")`.
