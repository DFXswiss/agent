# The responsible task of a core pull request – contract changes

ADR-027 section 3 (additive: every message that was valid stays valid).
The task join of the pull requests of the core repositories
([ADR-1137](../../docs/platform/adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md) section 6).

## Device API

Producer: the hub (the list) and the runner (the involvement row); consumer: the other one.

- `api/device-core-repos.request.json` / `.response.json` (new, `GET /v1/device/core-repos`, `device:wg`): no query
  parameter → `{repositories}`, the listed core repositories (`owner/name`, lower case, sorted, unique) for a device
  of the organization of `AGENT_HUB_CORE_REPOS_ORG`, else empty.
  An older hub answers `404`; the runner then sends every involvement row without `pull`.
  Fixtures: request `valid/basic.json`, `invalid/extra-field.json`; response `valid/basic.json`, `valid/empty.json`,
  `invalid/missing-repositories.json`, `invalid/upper-case.json`, `invalid/repeated.json`, `invalid/extra-field.json`.
- `api/device-pr-involvement-post.request.json`: optional `pull {repo, number}` (`$defs/pull`), the pull request in the
  clear, sent only for a repository of that list.
  A hub before this change refuses the field; the runner sends it only for a repository a hub with the change named.
  New fixtures: `valid/core-pull.json`, `invalid/pull-no-number.json`, `invalid/pull-number-zero.json`,
  `invalid/pull-extra-field.json`, `invalid/pull-repo-malformed.json`; `invalid/repo-in-clear.json` (a top-level
  `repo`) stays invalid.
- `api/INDEX.json`: the route above (owner `ADR-1137`).

## Audit

- `audit/read.device.core_repos.json` (new read action); fixtures `valid/basic.json`, `invalid/extra-field.json`,
  `invalid/wrong-type.json`.
- `enums/audit-actions.json`: the action.

No guest or MCP contract changes: the guest version stays.
