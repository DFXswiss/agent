# MERGE-RELEASE-BASE – contract changes

ADR-027 section 3.
Additive.
Decision: the addendum of 2026-12-14 to `docs/platform/adr/695-auto-merge-per-task-and-pull-request.md`.

- `enums/operation-error-codes.json` (and `common.json#/$defs/operation_error_code`): `merge_release_base` - `github.merge` refuses a release, which only a person merges.
  A release is a pull request into `staging` or `main`, or one from `develop`, `staging` or `main` of the same repository into any base.
  A pull request whose base or head branch cannot be read is refused with it as well.
  The runner answers it in the pre-check and again right before the merge call; the hub only stores it.
  A guest without the change `MERGE-RELEASE-BASE` (`src/agent_guest/contract_changes/MERGE-RELEASE-BASE.json`) gets `rights_denied` with the same message instead.
  The hub is updated before the runners, as for every contract change (`runbooks/hub-operation.md`).
