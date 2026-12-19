# GitHub call inventory for E-93

Status: draft, compiled 2026-12-19 from `develop` b4b2455d.
Every GitHub read and write path across the platform, classified for the migration to Agent DB authority.

## Hub – Central synchronizer (reader)

These are the paths of the hub's own background reader (`agent_hub/pulls/reader.py`).
They **stay** as the sole GitHub reader under E-93, extended to cover every fact the platform needs.

| Module | Path | Kind | What it reads |
|---|---|---|---|
| `pulls/github_app.py` | REST, GraphQL | read | App JWT, installation token, all GraphQL queries |
| `pulls/graphql.py` | GraphQL | read | Pull requests, repositories, branches, comments, checks, guard file |
| `pulls/reader.py` | GraphQL | read | Reconciliation job: open PRs, repo facts, branches, `.github/pr-guard.json` |
| `pulls/store.py` | — | write (DB) | Stores read results into hub database |

## Hub – Direct GitHub reads (must switch to Agent DB)

These hub paths call GitHub directly outside the central sync.
Under E-93 they must read only the Agent DB.

| Module | Path | Kind | What it reads today |
|---|---|---|---|
| `automerge/rules/read.py` | GraphQL via `pulls/github_app.py` | read | Auto-merge rules: read PR guard config, checks, reviews from GitHub |
| `automerge/rules/gate.py` | via `read.py` | read | Gate decisions read GitHub facts |
| `automerge/conditions.py` | via store | read | Merge conditions read GitHub-derived facts |
| `mergepolicy/inputs.py` | GraphQL | read | Merge policy inputs: repo settings, branch protection |
| `mergepolicy/constraints.py` | via inputs | read | Merge constraints from GitHub |
| `merging/github_writer.py` | REST | write | Merge executor: calls GitHub merge API |
| `prflow/live.py` | REST | write | Live orchestration: status, ready, draft, CI dispatch, re-run, cancel |
| `prflow/plan.py` | — | assess | Orchestration plan reads DB facts from central sync |
| `prflow/assessors.py` | — | assess | Decision assessment from DB facts |
| `glance/github.py` | GraphQL | read | Glance checks: reads GitHub for PR checks |
| `glance/check.py` | via github | read | Check assessment from GitHub |
| `dfx_app/reader_app.py` | REST | read | DFX App: reads GitHub for app installation, repos, permissions |
| `dfx_app/tokens.py` | REST | read/write | DFX App tokens: installation tokens from GitHub |
| `coordinator/basemerge.py` | — | assess | Base merge coordination: reads DB |
| `coordinator/carry.py` | — | assess | Review carry-over: reads DB |
| `coordinator/checks.py` | — | assess | Check status: reads DB |
| `coordinator/scope.py` | — | assess | Review scope: reads DB |
| `profiles/routes.py` | via DB | read | Profile routes: read GitHub identities from DB |
| `github/identities.py` | — | read | GitHub identities in hub DB |
| `github/routes.py` | — | read | Hub routes for GitHub data |
| `github_budgets/store.py` | — | read | Budget records from synced data |
| `http/pipeline.py` | via DB | read | HTTP pipeline: reads GitHub-connected state |
| `storage/textfile.py` | via DB | read | Storage: reads GitHub-linked data |

## Hub – Central writes (must be the only writers)

Under E-93 these are the **only** paths that write to GitHub, all from the hub.

| Module | Path | Kind | What it writes |
|---|---|---|---|
| `merging/github_writer.py` | REST | write | Merge command for exact approved head |
| `prflow/live.py` | REST | write | Commit status (`agent/hub`), ready/draft, CI dispatch/re-run/cancel |

## Runner – GitHub access (must move to hub)

These runner paths call GitHub directly.
Under E-93 their reading logic moves to the hub's central sync; their writing logic moves to the hub's central executors.

| Module | Path | Kind | What it does today |
|---|---|---|---|
| `github/client.py` | REST/GraphQL | read/write | Runner GitHub client: token, requests |
| `github/operator.py` | REST/GraphQL | read/write | GitHub operator for sessions |
| `github/reach.py` | REST | read | Repository reachability checks |
| `github/approval_gate.py` | REST | read/write | Approval gate: reads PR state, writes checks |
| `github/ready_shapes.py` | REST | write | Ready/draft mutations |
| `github/review_once.py` | REST | read | Read review comments |
| `github/merge.py` | REST | read | Merge state checks |
| `github/people.py` | REST | read | People/permission checks |
| `github/device_flow.py` | OAuth | credential | Device flow OAuth |
| `github/app.py` | REST | credential | App installation |
| `github/tasks.py` | REST | read/write | Branch keeper, watch, moved target |
| `github/events.py` | webhook | read | Webhook events from GitHub |
| `github/budgets.py` | REST | read | Budget/rate-limit audit |
| `github/autofix.py` | — | coordination | Fix orders from hub |
| `github/revoke.py` | REST | write | Token revocation |
| `ci/controller.py` | REST | read/write | CI controller: dispatch, cancel, re-run |
| `ci/github.py` | REST | read | CI GitHub reads |
| `ci/repos.py` | REST | read | CI repository checks |
| `reviews/criteria.py` | REST | read | Review criteria from GitHub |
| `operations/rules.py` | REST | read | Operation rules from GitHub |
| `operations/pipeline.py` | REST | read | Operation pipeline GitHub checks |
| `operations/settings.py` | REST | read | Operation settings from GitHub |
| `doctor/checks.py` | REST | read | Doctor checks: GitHub connectivity |
| `sync/ws.py` | — | coordination | WebSocket sync with hub |
| `relay/secrets.py` | — | credential | Relay secrets |
| `central/buildrun.py` | REST | read | Central build run GitHub checks |
| `workvm/public_ci.py` | REST | read | Public CI checks from GitHub |
| `vaultuse/web.py` | REST | read | Web vault GitHub access |
| `crypto/centralsecrets/` | — | credential | Central secrets for GitHub App |

## Guest – GitHub access (must be removed)

| Module | Path | Kind | What it does today |
|---|---|---|---|
| (guest has no direct GitHub access; confirmed by inventory) | — | — | — |

## CLI – GitHub access (must go through Agent API)

| Module | Path | Kind | What it does today |
|---|---|---|---|
| `a38_guard.py` | REST | read | A38 guard: reads PR state, reviews, checks from GitHub |
| `a38_review.py` | REST | read | A38 review: reads PR data from GitHub |
| `a38_head_class.py` | REST | read | Head class: reads PR files from GitHub |
| `a38.py` | git | read | A38: reads git origins, workflow files |
| `github_accounts.py` | REST | read | GitHub accounts from API |
| `pr_lifecycle.py` | REST | read/write | PR lifecycle: reads and writes PR state |
| `lane.py` | REST | read | Lane execution: GitHub data |
| `runner_worker.py` | REST | read | Runner worker: GitHub checks |
| `coordinator_exec.py` | — | coordination | Coordinator execution |

## Platform shared – GitHub access

| Module | Path | Kind | What it does today |
|---|---|---|---|
| `agent_platform/githubapp.py` | REST | read/write | Shared GitHub App client |
| `agent_platform/pulls.py` | — | types | PR types and shapes |
| `agent_platform/identities.py` | — | types | Identity types |
| `agent_platform/credentials.py` | — | types | Credential types |
| `agent_platform/creds.py` | — | types | Credential types |
| `agent_platform/automerge.py` | — | types | Auto-merge types |
| `agent_platform/errors.py` | — | types | Error types |
| `agent_platform/wgsettings.py` | — | types | Workgroup settings types |

## Core – GitHub access

| Module | Path | Kind | What it does today |
|---|---|---|---|
| `agent_core/github.py` | REST | read | Core GitHub client (legacy) |
| `agent_core/app.py` | — | types | Core app types |
| `agent_core/config.py` | — | types | Core config |

## Mocks / doubles (test infrastructure, not production paths)

| Module | Path | Kind |
|---|---|---|
| `agent_doubles/github/server.py` | mock | GitHub server double |
| `agent_doubles/github/webhooks.py` | mock | Webhook double |
| `agent_doubles/github/render.py` | mock | Render double |
| `agent_doubles/ci/github.py` | mock | CI GitHub double |
| `agent_doubles/ci/web.py` | mock | CI web double |

## Summary

- **Hub central sync** (stays): 4 modules — reader, github_app, graphql, store
- **Hub direct reads** (must switch to DB): ~18 modules
- **Hub central writes** (only writers): 2 modules — merging/github_writer, prflow/live
- **Runner GitHub** (must move to hub): ~30 modules
- **Guest GitHub** (already clean): 0 modules
- **CLI GitHub** (must go through Agent API): ~8 modules
- **Platform shared types** (no direct API calls): ~7 modules
- **Core legacy** (must switch): 3 modules
- **Test doubles** (not production): 5 modules