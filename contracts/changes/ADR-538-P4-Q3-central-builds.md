# ADR-538 P4 (Q3) part B: the central image builds

ADR-538 section 4c points 2 and 3 (pull request #1419, after #1397 and #1384).

## Added

- `POST /v1/device/central-builds/steps` (device:session): `{build_id, step, outcome, reason?}` -> `{state}`, the central executor's report of a step of an image build (`device-central-builds-steps-post.request.json`).
- `POST /v1/device/central-builds/reports` (device:session): `{build_id, outcome, reason?, size?, sha256?}` -> `{state}`, the runner device's report of a build placed on it (`device-central-builds-reports-post.request.json`).
- Both answer the build's state after the report (`device-central-builds-steps-post.response.json`, `device-central-builds-reports-post.response.json`).
- `GET /v1/device/state`: `central.builds` and `central.build_rules` (the newest signed item of every rule) for a central executor that announced `central.builds`, and `central_builds` for a platform device that announced `ci.central_build`; an older runner ignores both.
- The audit action `central_build.state` (`contracts/audit/central_build.state.json`): every state the hub appends to a build.
- The audit action `central_build.read` (`contracts/audit/central_build.read.json`): a read of a rule's branch that gave another result than the read before, with the head or GitHub's code, HTTP status and the App account's quota (no message).
- The hub tables `central_build` and `central_build_read` (migration `20261216134418_central_builds`), appended only.
- Pull request #1461: every order of `central_builds` also names `org_id`, `wg_id` and `session_id`, the fixed task's organization, workgroup and newest main session (required).
  The device bills the build's CI VM to that session and checks and ends it by that organization's credit.
  No device announces `ci.central_build` before the archive channel exists, so no device of an earlier version reads such an order.
- Pull request #1461: the `ci.job` row `ended` of a central build the device cancelled because the hub no longer ordered it carries the reason `withdrawn` (`contracts/audit/ci.job.json` and its copy in `contracts/outbox/objects.json`, the description of `reason`; the pattern is unchanged).

## Compatibility

- Additive: no field or route changes its meaning, and a runner that announces neither feature sees nothing new.
- The hub orders no build while no rule is in force (#1397) and no central executor reported its archive channel (#1384).
