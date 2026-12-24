# DEVICE-RELEASE – a production rollout closes a device and proves its release

Additive changes (ADR-027 section 3), except that `placement_pause.by` may be null.
ADR-075 addendum 12, 03-api.md sections 4.6.2, 4.11 and 6.2, 02-data-model.md section 2.1.

- Header `Agent-Runner-Commit: <commit>` of the signed upgrade request of `GET /v1/device/ws`, next to `Agent-Runner-Version`: the commit of the release directory the runner's code is imported from (40 lower-case hex).
  A runner outside a release directory (a checkout, an own device's package) sends none.
  It is not signed, like `Agent-Features`; an older hub ignores it; a value out of form counts as none.
- `common.json`: `$defs/placement_pause` is `{at, by, reason}` for a platform operator as before, and `{at, by: null, reason, release}` for a device the platform closed for a production release (`release`: the ID of the release request).
  The clients of this repository read `at` and `reason` only.
- `api/platform-fleet.response.json`: optional `runner_commit` per device (null while its runner named none); an older hub does not send it.
- `PUT /v1/platform/devices/{device}/pause` with `paused: true` on a device a release closed takes it over for the operator (`changed: true`, the time stays), so the end of that rollout does not open it.
- `audit/device.pause.json` and `audit/device.resume.json`: optional `release` and `commit`, written with `actor_kind` `hub` by the operator commands `agent-hub release pause` and `agent-hub release reopen`.
  A newer release request that takes over the pause of an older one writes `device.pause` as well; a device of an organization is never closed for a release.
  Optional `replaced` in `audit/device.pause.json`: the ID of the release request whose pause a platform operator took over (`actor_kind` `user`).
- No new route, error code or waiting reason: a device closed for a release counts as offline for every new placement, like every closed device.
- Fixtures: `fixtures/audit/device.pause/{valid/release.json,valid/replaced.json,invalid/short-commit.json,invalid/short-replaced.json}`, `fixtures/audit/device.resume/valid/release.json`, `fixtures/api/platform-device-pause.response/valid/release.json`, `fixtures/api/platform-fleet.response/valid/figures.json`.

Rollout: hub migration `20261224111851_device_release_pause` before the hub; hub and runners in either order, as a rule the hub first.
An older hub ignores the header, and a new hub stores the commit when the runner connects to it.
The raise file of the runners is `runner_raises/PR-2498.json` (kind `rule`, the hub's minimum stays).
A runner from before this change names no commit, so `agent-hub release runs` cannot prove its release.
The guest is not changed.
