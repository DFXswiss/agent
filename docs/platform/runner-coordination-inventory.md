# Coordination on the device: inventory and moves

Status: working basis, 2026-12-15, read at `develop` 6bb135b.
Owner's rule [E-88](KONZEPT.md#e-88) (2026-12-15): hub work runs only on the hub; a runner device runs CI jobs, the sessions of tasks and Ubuntu VMs, plus only what these strictly need ([ADR-1316](adr/1316-hub-work-runs-only-on-the-hub.md)).
This inventory lists every daemon job of the runner, every device request kind, every route of the hub's device API the device calls and every module of the device that calls GitHub, each with its class.
It is the counterpart of [runner-logic-inventory.md](runner-logic-inventory.md) (rule [E-76](KONZEPT.md#e-76), decisions) for coordination.
The guard `tests/platform/test_runner_coordination.py` keeps it true: its allow-list `tests/platform/runner_coordination/allow.json` names every entry with the same class, and the work package of a coordination entry.

## Classes

- `execution:CI`: running a CI check in a VM the hub ordered.
- `execution:session`: running the session of a task: its agent program, operations, prompts, subagents, checkpoints and model use.
- `execution:VM`: running Ubuntu VMs: work VMs, guests, the pool, the Mac.
- `execution:support`: what the three strictly need: pairing, heartbeat, capacity, transport, the local store and its sync, retention of the device's own files, metrics, the self-check, receiving the device's own jobs and reporting their results.
- `credential`: a credential function of [ADR-538](adr/538-a-runner-is-only-hardware.md) (logins, quota and subscription measuring, the model relay, DFX keys); it moves to the central executor with ADR-538, not with ADR-1316.
- coordination: everything else; the entry names the work package (P1 to P12) that moves it to the hub.

## Daemon jobs

Every `TaskSpec` of a `tasks.py` of `src/agent_runner` (`src/agent_guest` has none).

| Job | Module | Class |
|---|---|---|
| `github_branch_keeper` | `github/tasks.py` (watch, keeper, moved target) | P9 |
| `github_approval_gate` | `github/approval_gate.py` | P10 |
| `github_repo_overview` | `github/overview.py` | P1 |
| `github_events` | `github/events.py` | P12 |
| `github_operator_users` | `github/operator_audit.py` | P12 |
| `telegram` | `telegram/tasks.py` | P12 |
| `github_budgets` | `github/budgets.py` (its App webhook audit `read_apps` is P12) | execution:support |
| `github_fix_orders` | `github/autofix.py` (hands the hub's fix orders) | execution:support |
| `contexts` | `contexts/tasks.py` (outcomes and obligations are P8) | execution:support |
| `ci` | `ci/tasks.py` (its coordination part is P11a) | execution:CI |
| `operations` | `operations/tasks.py` | execution:session |
| `prompts` | `prompts/tasks.py` | execution:session |
| `guestlink` | `sessions/tasks.py` | execution:session |
| `subagents` | `subagents/tasks.py` | execution:session |
| `agent_liveness` | `startguard/tasks.py` | execution:session |
| `model_fallback` | `model/tasks.py` | execution:session |
| `usage_merge` | `model/tasks.py` | execution:session |
| `vm-pool` | `vm/tasks.py` | execution:VM |
| `vm-idle` | `vm/tasks.py` | execution:VM |
| `vm-class` | `vm/tasks.py` | execution:VM |
| `workvm` | `workvm/tasks.py` | execution:VM |
| `workvm_health` | `workvm/tasks.py` | execution:VM |
| `mac` | `mac/tasks.py` | execution:VM |
| `inbox` | `inbox/tasks.py` | execution:support |
| `sync` | `sync/tasks.py` | execution:support |
| `ws` | `sync/tasks.py` | execution:support |
| `reconcile` | `reconcile/tasks.py` | execution:support |
| `requests` | `requests/tasks.py` | execution:support |
| `retention` | `retention/tasks.py` | execution:support |
| `self-check` | `selfcheck/tasks.py` | execution:support |
| `metrics` | `metrics/tasks.py` | execution:support |
| `loop-watch` | `metrics/tasks.py` | execution:support |
| `files-watch` | `metrics/tasks.py` | execution:support |
| `threads-watch` | `metrics/tasks.py` | execution:support |
| `billing_meter` | `billing/tasks.py` | execution:support |
| `revocation` | `assignments/tasks.py` | execution:support |
| `store-watch` | `store/tasks.py` | execution:support |
| `operator_subscriptions` | `model/tasks.py` | credential |
| `quota` | `quota/tasks.py` | credential |
| `model_relay` | `relay/tasks.py` | credential |
| `dfx_keys` | `dfxkeys/tasks.py` | credential |

## Coordination items

Paths are below `src/agent_runner`, except where a path names its package.

- **Pull request watch** (P3, P5, P6, P7): `github/watch.py` with the route `GET`/`POST /v1/device/pr-watch` reads every linked pull request of a session on this device, its conflict, the pull request text rule (`github/pull_text.py`, P7) and the auto-merge facts (`github/automerge.py` `facts_of`, `read_facts`, from `watch._auto_merge`, P5).
  - The merge, the ready marking and the gate dispatch of auto-merge run there as well, reported with `POST /v1/device/auto-merge-attempts` (P6).
  - Moves to: the hub's reader of ADR-1137 for the state (P3), the hub for facts, text rule and merge (P5, P7, P6).
- **Branch keeper and moved target** (P9): `github/keeper.py`, `github/keeper_migrations.py`, `github/moved_target.py` and the batch reads `github/pullbatch.py`, in the loop `github_branch_keeper`.
  - Moves to: the hub (open decisions D-4 and D-5).
- **Repository overview** (P1): `github/overview.py`, `GET`/`POST /v1/device/repo-overview`, retired by ADR-1137 section 9.
  - Moves to: nothing; it is deleted.
- **Pull request status on request** (P2): the device request `github.pull_status` (`github/requests.py`, `github/pull_status.py`), asked by `agent-platform pr show --fresh` and `pr fix-conflicts` (`src/agent_platform/pulls.py`) through `GET /v1/me/devices?purpose=pull_status`.
  - Moves to: answers from the hub's state.
- **Outcomes and obligations** (P8): `contexts/outcomes.py`, `contexts/obligations.py`, `POST /v1/device/pr-outcomes`.
  - Moves to: the hub's state of merged pull requests.
- **Notices to sessions** (P4): `monitor/notices.py` (`PUT /v1/device/monitor/notices/{}`) hands the hub's monitor notices to the hosted orchestrator.
  - Moves to: one route for orders from the hub to a session; the hub writes every notice.
- **Approval gate** (P10): `github/approval_gate.py`, the check run `agent/approval`.
  - Moves to: a job of the hub.
- **CI controller, coordination part** (P11a): `ci/controller.py`, `ci/github.py`, `ci/setup.py`, `ci/migrations.py`, `ci/attribution.py`, `ci/publish.py`, `ci/links.py`: polling of pull requests, the start rule, the Review 1 hold, the gate dispatch, `/agent-ci` orders, the status `agent/migrations`, release pull requests and statuses.
  - The side effects of session operations that serve coordination belong here as well: `pull_update.start_gate` (the gate dispatch) and the label `ci` of the platform's Review 1 (`comments.label_first`).
  - Running a check itself stays `execution:CI`.
  - Moves to: the hub.
- **CI job queue** (P11b): the queue of CI jobs of the controller (WP-20 of ADR-820, E-78).
  - Moves to: the hub (open decision D-6).
- **Leftovers** (P12): the App webhook audit of `github/budgets.py` (`read_apps`) and the operator audit `github/operator_audit.py`.
  - The event feed `github/events.py` (`GET /v1/device/github-events`) and its wake-ups of keeper and gate.
  - The mode drivers `modes/drivers.py` (`PUT /v1/device/tasks/{}/modes/{}/driver`, WP-12 of ADR-820).
  - The Telegram bridge `telegram/` (`PUT /v1/device/telegram/{}`, WP-34).
  - Moves to: the hub.

## Hub routes that serve only coordination

| Route | Package |
|---|---|
| `GET`/`POST /v1/device/pr-watch` | P3 |
| `POST /v1/device/auto-merge-attempts` | P6 |
| `POST /v1/device/pr-outcomes` | P8 |
| `GET`/`POST /v1/device/repo-overview` | P1 |
| `PUT /v1/device/tasks/{task}/modes/{mode}/driver` | P12 |
| `/v1/device/telegram/{owner}` | P12 |
| request kind `github.pull_status`, `GET /v1/me/devices?purpose=pull_status` | P2 |

## Modules that call GitHub

Every module the guard finds (a GitHub API path, a GraphQL call or an identity client), below `src/agent_runner`.

| Module | Class |
|---|---|
| `github/watch.py` | P3 |
| `github/automerge.py` | P5 |
| `github/pull_text.py` | P7 |
| `github/keeper.py`, `github/keeper_migrations.py`, `github/moved_target.py`, `github/pullbatch.py` | P9 |
| `github/overview.py` | P1 |
| `github/pull_status.py` | P2 |
| `contexts/outcomes.py`, `contexts/obligations.py` | P8 |
| `github/approval_gate.py` | P10 |
| `ci/github.py`, `ci/setup.py` | P11a |
| `github/budgets.py`, `github/events.py` | P12 |
| `ci/repos.py` (configuration paths only) | execution:CI |
| `github/app.py`, `github/device_flow.py` | credential |
| `github/client.py`, `github/ops.py`, `github/quota.py` | execution:support |
| the other 31 modules of `github/` and `skills/fetch.py` | execution:session (session operations) |

## Work packages

Each package is its own pull request: it moves its items to the hub, removes their entries from `allow.json` and lowers its `ceiling`.

- **P1** Delete the device reader of ADR-1035: `github/overview.py`, the job `github_repo_overview` and `/v1/device/repo-overview`.
- **P2** `pr show`, `pr list` and `pr fix-conflicts` answer from the hub's state; the request kind `github.pull_status` goes.
- **P3** The watch's state comes from the hub's reader of ADR-1137: `github/watch.py`, `/v1/device/pr-watch`.
- **P4** One route for orders from the hub to a session; the hub writes every notice (`monitor/notices.py`).
- **P5** The auto-merge facts are read on the hub, with every read error shown with GitHub's error and the quota (`github/automerge.py`).
- **P6** The auto-merge is carried out on the hub (`/v1/device/auto-merge-attempts`); needs D-1.
- **P7** The pull request text rule runs on the hub (`github/pull_text.py`).
- **P8** Outcomes and obligations come from the hub's state (`contexts/outcomes.py`, `contexts/obligations.py`).
- **P9** Branch keeper and moved-target check run on the hub (the job `github_branch_keeper`); needs D-4 and D-5.
- **P10** The approval gate runs as a job of the hub (the job `github_approval_gate`).
- **P11a** The coordination part of the CI controller moves to the hub (`ci/github.py`, `ci/setup.py`, `ci/links.py`, `start_gate`, `label_first`).
- **P11b** The CI job queue lives on the hub (WP-20, E-78); needs D-6.
- **P12** The leftovers: App webhook alarms, the event feed, the operator audit, WP-12 and WP-34 (the jobs `github_events`, `github_operator_users`, `telegram`).

## Limits of the guard

- The guard lists a GitHub caller by module, not by function: a module whose main role is a session operation is `execution:session` even where one of its functions serves coordination (`pull_update.start_gate`, `comments.label_first`); the items above name them, and the review finds them.
- A coordination job that calls GitHub only through a helper of another module is found by its task, its route or the helper's module, not by its own name.
- The scan is a net, not a proof (`REVIEW.md`, "Hub work runs only on the hub").
