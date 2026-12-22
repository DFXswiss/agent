# GitHub call inventory for E-93

Status: compiled 2026-12-22 from `develop` 549ec89 for [ADR-1869](adr/1869-e93-agent-db-authority-implementation.md).
It lists the modules that call the GitHub API, so the parts of ADR-1869 can move each of them onto the Agent DB or the central synchronizer ([KONZEPT E-93](KONZEPT.md#e-93)).

Method: a scan of `src/` for the GitHub API address (`api.github.com`), `gh api`, the hub's App client (`GitHubApp`, its `rest` and `graphql` calls, `GitHubRead` and its `read.file`, `read.get` and `read.items` calls, `github_access`, the writer's read scope reused with `httpx`) and the runner's client (`agent_runner.github.client`); the hub's part was scanned again at the head of pull request #1869.
A module that only names these in a text, a type or a configuration is listed where it matters for the move, and the column "Kind" says so.
The scan finds call sites, not every path that reaches them: each later part confirms the paths of the modules it moves before it moves them.

Column "Part" names the part of ADR-1869 that covers the module: `1` is this pull request, `-` stays as it is under E-93, `2` to `7` are the later parts of ADR-1869 section 4.
Part 1 moves no call site: it adds the stored decision that the later parts move the consumers onto.

## Hub - the central synchronizer (stays the one reader of GitHub)

| Module | Kind | What it does | Part |
|---|---|---|---|
| `pulls/github_app.py` | client | The hub's App client: installation tokens, REST and GraphQL, rate guard | - |
| `pulls/graphql.py` | read | The reader's queries of pull requests, branches, checks and review comments | - |
| `pulls/reader.py`, `pulls/sync.py`, `pulls/store.py` | read, DB write | The reader's reconciliation and reads, stored into `hub.core_*` | - |
| `pulls/handoff.py` | DB write | Stores the webhook deliveries (E-94); reads nothing at GitHub | - |
| `automerge/hubfacts.py`, `automerge/rules/*.py`, `mergepolicy/inputs.py` | read | The build of the kept facts of a head (`hub.core_pull_facts`) in the reader's job, through `GitHubRead` | 4 (confirm that no path outside the reader's build reaches them) |
| `github_access.py`, `config.py`, `cli.py` | configuration | Which App credentials the hub loads and which repositories it may read (ADR-1778) | - |

## Hub - reads outside the central synchronizer (gaps of E-93)

| Module | Kind | What it reads today | Part |
|---|---|---|---|
| `merging/github_writer.py` | read | The merge executor's look after a write: whether GitHub merged the pinned head (`merged_at`) and whether the request waits in the merge queue (`queued`, `dequeue`) | 2 |
| `glance/github.py`, `glance/check.py` | read | The job `glance.stages`: the stages and reverts of merged core pull requests | 4 |
| `automerge/declared.py` | read | The declared switch file of a head (`read.file`) and the compare of a base merge (`read.get` in `merge_base`) | 4 |
| `coordinator/carry.py`, `coordinator/scope.py` | read | The coordinator's carry-over of reviews and the Review 1 scope: commits and compares | 4 |
| `coordinator/basemerge.py` | read | The coordinator's prepared base merge: two compares in `overlap` | 4 |
| `coordinator/checks.py` | read | The coordinator's triage of red checks: check-run annotations and Actions runs | 4 |
| `release/facts.py` | read | The job `release.facts`: one GraphQL read of the release pull request `staging` -> `main` (state, branches, head, GitHub's computed merge, head of `main`) | 4 |
| `centralbuilds/jobs.py` | read | The head read of a central build | 4 |
| `dfx_app/provider.py`, `dfx_app/reader_app.py`, `dfx_app/scoped_reader.py` | read, credential | The installations and repositories of the DFX App and its tokens | 4 |

## Hub - central writers (the only writers under E-93 point 7)

| Module | Kind | What it writes | Part |
|---|---|---|---|
| `merging/github_writer.py`, `merging/jobs.py` | write | The merge command for exactly the pinned head | - (its reads: 2) |
| `prflow/live.py` | write | Commit status, ready, back to draft, dispatch, re-run, cancel of the orchestration | - |

## Runner - GitHub access (moves to the hub)

Every module below calls GitHub through the runner's client `agent_runner/github/client.py` or the API address itself.
Their reads move to the central synchronizer and the Agent API, their writes to the hub's central executors (part 5).

| Area | Modules |
|---|---|
| `agent_runner/github/` | `a38.py`, `a38_report.py`, `access.py`, `actions.py`, `app.py`, `approval_gate.py`, `archives.py`, `automerge.py`, `branches.py`, `budgets.py`, `bundle.py`, `checkout.py`, `checks_rule.py`, `client.py`, `comments.py`, `commit.py`, `device_flow.py`, `dispatch.py`, `events.py`, `fork.py`, `identity.py`, `issues.py`, `keeper.py`, `keeper_migrations.py`, `label_ci.py`, `merge.py`, `merge_base.py`, `migration_numbers.py`, `moved_target.py`, `operator.py`, `ops.py`, `pages.py`, `people.py`, `precheck.py`, `pull_list.py`, `pull_text.py`, `pull_update.py`, `pullbatch.py`, `pullquery.py`, `pulls.py`, `push.py`, `quota.py`, `reach.py`, `ready_rule.py`, `ready_shapes.py`, `rebase.py`, `repos.py`, `review_once.py`, `review_rule.py`, `revoke.py`, `text_gate.py`, `vendor_names.py`, `watch.py` |
| other runner areas | `central/buildrun.py`, `ci/github.py`, `ci/migrations.py`, `ci/repos.py`, `config.py`, `contexts/obligations.py`, `contexts/outcomes.py`, `doctor/checks.py`, `metrics/sampler.py`, `operations/pipeline.py`, `operations/register.py`, `skills/fetch.py`, `vaultuse/web.py`, `workvm/public_ci.py` |

## CLI - GitHub access (moves behind the Agent API)

| Module | Part |
|---|---|
| `a38.py`, `a38_guard.py`, `pr_guard_config.py` | 6 |
| `coordinator.py`, `coordinator_a38.py`, `coordinator_common.py`, `coordinator_git.py`, `coordinator_github.py`, `coordinator_lanes.py`, `coordinator_runtime.py` | 6 |
| `conflict_mandate_github.py`, `git_act.py`, `github_act.py`, `github_accounts.py`, `github_request_share.py`, `ingest.py`, `main.py`, `runner_cmd.py`, `runner_worker.py`, `workspace.py` | 6 |

## Shared and legacy

| Module | Kind | Part |
|---|---|---|
| `agent_platform/githubapp.py`, `agent_platform/prwho.py` | client | 5 |
| `agent_core/github.py` | client (legacy) | 5 |
| `agent_guest/` | none found | - |
| `agent_doubles/github/` | test doubles, no production path | - |
