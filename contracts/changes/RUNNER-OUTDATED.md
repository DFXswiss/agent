# RUNNER-OUTDATED – the hub's compatibility window for older runners

ADR-027 section 3.
Additive.
Rule: `docs/platform/runbooks/platform-release.md` §0.2, `src/agent_hub/compat.py`.

- `enums/operation-error-codes.json` (and `common.json#/$defs/operation_error_code`): `runner_outdated` - the hub refuses a registration because the runner of the device is older than the hub's release and does not send what the hub needs to judge the operation.
  Only the hub answers it; the guest never writes it.
  Today the hub refuses with it a type that sets labels whose registration names no `label_ci` (check H3a, ADR-983), which it refused with `params_invalid` before, and a `github.merge` whose registration names no `merge_release` (check H3c), which it refused with `rights_denied` before.
  Check H3b is gated on the runner's feature `review.once` (ADR-1145 as amended 2026-12-15): an older runner's comment passes, and a device that announced the feature and names no `review_once` is refused with `params_invalid` as before, never with `runner_outdated`.
- Device feature `code.runner_outdated` (`Agent-Features`): the runner knows the code and the field below.
  The hub answers `runner_outdated` only to such a device.
  Every other device reads the code of the same refusal before, by the operation's type (`params_invalid`, for a `github.merge` `rights_denied`), in the registration answer, in `GET /v1/device/tasks/{task}` and in `GET /v1/device/workgroups/{wg}/operations` (list and counts).
  The hub's own record (operation row, transitions, audit, the browsers' frames) names `runner_outdated`.
- `api/device-operations.response.json`: `runner_outdated` `{needs}` of a refusal with that code, only to a device that announced `code.runner_outdated`, also on a repetition: the registration field the hub needs.
- A guest without the change `RUNNER-OUTDATED` (`src/agent_guest/contract_changes/RUNNER-OUTDATED.json`) gets the code of the same refusal before, by the operation's type (`params_invalid`, for a `github.merge` `rights_denied`), with the same message.

Rollout: hub and runners in either order; an older runner keeps reading the code of the same refusal before (`params_invalid`, for a `github.merge` `rights_denied`) until it runs this release.
