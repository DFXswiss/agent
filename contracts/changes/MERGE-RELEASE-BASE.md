# MERGE-RELEASE-BASE – contract changes

ADR-027 section 3.
Additive.
Decision: the addendum of 2026-12-14 to `docs/platform/adr/695-auto-merge-per-task-and-pull-request.md`.

- `enums/operation-error-codes.json` (and `common.json#/$defs/operation_error_code`): `merge_release_base` - `github.merge` refuses a release, which only a person merges.
  A release is a pull request into `staging` or `main`, or one from `develop`, `staging` or `main` of the same repository into any base.
  A pull request whose base or head branch cannot be read is refused with it as well.
  The hub answers it (check H3c, `agent_hub.operations.releases`); the runner never writes it.
  A guest without the change `MERGE-RELEASE-BASE` (`src/agent_guest/contract_changes/MERGE-RELEASE-BASE.json`) gets `rights_denied` with the same message instead.
  The hub is updated before the runners, as for every contract change (`runbooks/hub-operation.md`).
- `api/device-state.response.json`: `limits.api` 5 (4 is ADR-1259's `dispatch_pull`) and `limits.release_bases`, `limits.release_heads` - the release branches the hub names, against which the runner measures the facts.
- `api/device-operations.request.json`: `merge_release` `{base_release, head_release}` (each a boolean or null, not read) for a `github.merge` that passed the local checks, only to a hub with `limits.api` 5.
  The hub refuses `merge_release_base` when either is not `false`, and a `github.merge` without `merge_release` with `rights_denied`, a code every runner knows (fail closed, the pattern of ADR-983).
- `api/objects.json` (the auto-merge facts of `POST /v1/device/pr-watch`) and `audit/pr.auto_merge.json`: the optional fact `head_release`, the head is a branch of the same repository named in `limits.release_heads`; true when it cannot be told.
  The device sends it only for an item whose assignment carried `finished` (ADR-695.md, "Merge by default"), so an older hub, whose contract forbids an unknown fact, never gets it.
  The hub's reason `release_base` holds such a head, and a report without it, from an older device, as well (fail closed); the report is taken, so the older device's pull-request watch goes on.
