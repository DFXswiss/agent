# GitHub request inventory: every other component (CLI, scripts, workflows, web client, guest)

This file is part of [ADR-2032](../adr/2032-webhook-deliveries-replace-github-reads.md), the decision to replace requests to GitHub by the webhook deliveries the hub stores, and of the plan [github-request-inventory.md](../github-request-inventory.md).
It was read from the code at commit `a3896471`, the base of the branch of that pull request.

It covers everything outside `src/agent_hub`, `src/agent_platform`, `src/agent_core` and `src/agent_runner`, which have their own parts.
Tests (`tests/`, `e2e/platform/tests/`, `web/tests/`) and the doubles of `src/agent_doubles` send no request to GitHub and are left out.

## 1. Packages and directories

Each entry names the verdict and, for "no request", the search that shows it.
The search `P1` is `rg -l -e 'api\.github\.com|\bgh (api|pr|run|issue|workflow|repo|release)\b|git (clone|fetch|push|pull|ls-remote)\b'` without test directories.

Packages under `src/`:

- `src/agent_cli`: calls GitHub at run time (rows X-001 to X-174 below).
- `src/agent_core`: covered by another part.
- `src/agent_doubles`: no request; these are the doubles of GitHub, mail and the model for tests (`P1`: one file, `github/webhooks.py`, which only builds a URL text for a fake payload).
- `src/agent_guest`: no request (`P1`: 0 files; `rg 'github\.com' src/agent_guest`: 0 lines; every `github.` match is an operation type name such as `github.commit`).
- `src/agent_hub`: covered by another part.
- `src/agent_platform`: covered by another part.
- `src/agent_runner`: covered by another part.

Top-level directories and files:

- `.agent/`: no request (`P1`: 0 files); `ci.json` names four commands of `scripts/agent_ci_check.py`, whose one fetch is row X-191.
- `.github/workflows/`: calls GitHub at run time (rows X-201 to X-232, X-238 to X-250 and X-253 to X-261 below).
- `.github/actions/a38-guard/`: calls GitHub at run time through the guard of `src/agent_cli` (rows X-001 to X-071); no workflow of this repository uses the action.
- `contracts/`: no request (`P1`: 3 files, all schema descriptions and change notes that name operations).
- `deploy/`: calls GitHub at run time (row X-200, the queue exporter of the monitoring host); the monitoring test stack downloads release archives from `github.com` (row X-236), and `deploy/runner/Dockerfile` downloads the `gh` program from a GitHub host at image build (row X-237).
- `docs/`: no request; documentation only.
- `e2e/`: calls GitHub only in the live test (rows X-195 to X-199); every other scenario runs against the doubles.
- `examples/`: no request (`P1`: 0 files).
- `images/`: no API request; the guest image build downloads two archives from `github.com` (rows X-234 and X-235); `P1` finds 1 file, the session rules text.
- `native/`: no request (`P1`: 0 files; `Cargo.lock` names the crate index, and `macos-menu-bar/` only runs `agent-platform`).
- `pilots/`: no request (`P1`: 0 files; `browser_use/bench.py` opens public web pages, none of GitHub's API).
- `scripts/`: calls GitHub at run time (rows X-175 to X-194, X-233, X-251 and X-252 below).
- `skills/`: no request (`P1`: 0 files).
- `tests/`: excluded; tests run against doubles.
- `web/`: no request; the proof is in section 2.4.
- `Dockerfile`, `Makefile`, `keys.yaml`, `teams.yaml`: no request (`P1`: 0 files).
- `docker-compose.yaml`: no request of its own; it sets the sign-in addresses of GitHub for the legacy hub `agent_core`, which another part covers.

## 2. Exit functions and the proof of completeness

### 2.1 Exit functions

An exit function is the place where a request leaves the process.

- `src/agent_cli/a38_guard.py`, `default_request`: one HTTPS request to `https://api.github.com` with `urllib`, bearer token, no redirect.
- `src/agent_cli/a38_guard.py`, `GitHubApi.request`: the only caller of `default_request`; it counts, caches immutable reads and retries a `GET`.
- `src/agent_cli/a38_guard.py`, `GitHubApi.get_json`, `GitHubApi.get_optional`, `GitHubApi.paginate`, `GitHubApi.iter_pages_newest_first`: wrappers of `GitHubApi.request`.
- `src/agent_cli/a38_review.py`, `drive_sync`: sends the `GET` paths a read plan of `a38_visual.py` yields through the same `api.request`.
- `src/agent_cli/a38_head_class.py`, `GitHubReader._read`: sends `GET /repos/{repo}/{path}` through the same `api.request`.
- `src/agent_cli/github_accounts.py`, `Account.runner`: runs a `gh` or `git` argument vector as a subprocess with the `gh` configuration directory of one configured account.
- `src/agent_cli/main.py`, the `run_argv` and `runner` arguments of its command functions: the plain subprocess runner the legacy commands hand to the modules that build `gh` argument vectors.
- `scripts/measure_pr_process.py`, `GitHub.get` and `GitHub.pages`: `urllib` requests to `https://api.github.com`.
- `scripts/github_enforcement_inventory.py`, `Client.get` and `Client.pages`: `urllib` requests to `https://api.github.com`.
- `scripts/probes/probelib/github_identity.py`, `http_sender`: `urllib` requests of the two probes.
- `scripts/release/runner_update.py`, `fetch`: `git clone` and `git fetch` of the release commit as a subprocess.
- `scripts/agent_ci_check.py`, `history`: `git fetch` as a subprocess.
- `scripts/light_consistency.py`, `ui_tests`: `git fetch` as a subprocess.
- `deploy/monitoring/agent_monitoring/actions_queue.py`, `fetch_json`: `urllib` requests to `https://api.github.com`.
- `e2e/platform/live/driver.py`, `GitHubCleaner.call`: `urllib` requests to `https://api.github.com`.
- `e2e/platform/orchestrator/live_bridge.py`, `Bridge`: a relay that forwards the requests of the runner under test to `api.github.com` and `codeload.github.com`; the requests themselves are the runner's and belong to its part.
- `.github/workflows/*.yml`: the `gh` program and `git` in `run` steps, and the action `actions/checkout`.

### 2.2 Searches run

Each search ran with `rg` over `src/agent_cli src/agent_guest scripts deploy e2e pilots images .github .agent web/src`, without test directories.

- `api\.github\.com|uploads\.github\.com|raw\.githubusercontent|codeload\.github`: the files of section 2.3 and no other.
- `urllib\.request|urlopen|http\.client|HTTPSConnection|import httpx|import aiohttp|import requests|socket\.create_connection`: 31 files, each judged in section 2.3.
- `\["gh"|"gh",|which\("gh"\)`: 23 files of `src/agent_cli`, no file elsewhere.
- A syntax-tree scan of every Python file for a list or tuple literal that starts with `gh`, or with `git` and a network verb (`fetch`, `push`, `clone`, `pull`, `ls-remote`, `remote`, `submodule`): 101 literals in 28 files.
- `"(push|fetch|ls-remote|clone|pull)"`: the `git` calls that are not one literal (`push_branch`, `fetch_branch`, `push_with_lease`, `adopt_published_head`, `phase_tests`).
- `(api|client|self\.api|github)\.(request|get_json|paginate|get_optional|graphql)\(`: every caller of the guard's client in `src/agent_cli`.
- `graphql`: `a38_guard.py`, `a38_review.py`, `pr_lifecycle.py`, `outputs.py` in `src/agent_cli`; 0 files in `web/src`.
- `octokit`: 0 files.
- `gh (api|pr|run|issue|workflow|repo|release|label|cache|variable|secret)|github-script|curl |create-github-app-token` in `.github/`: the workflows of section 2.3.
- `fetch\(` in `web/src`: 7 files, judged in section 2.4.

### 2.3 Files that matched and their verdict

Files of `src/agent_cli` that send requests to GitHub (rows in section 3):

- `a38_guard.py`, `a38_review.py`, `a38_visual.py`, `a38_head_class.py`, `readme_only.py`, `pr_lifecycle.py`, `workflow_approval.py`, `environment_approval.py`, `held_run_drain.py`: REST and GraphQL through `GitHubApi.request`.
- `pr_guard_config.py`, `a38.py`, `main.py`, `git_act.py`, `github_act.py`, `watch.py`, `supervise.py`, `ingest.py`, `runner_worker.py`, `outputs.py`, `workspace.py`, `runner_cmd.py`, `github_accounts.py`, `error_fix_act.py`: the `gh` program or `git`.
- `conflict_mandate_github.py`, `conflict_mandate_git.py`: the `gh` program and `git`.
- `coordinator.py`, `coordinator_a38.py`, `coordinator_check_lane.py`, `coordinator_common.py`, `coordinator_git.py`, `coordinator_github.py`, `coordinator_lanes.py`, `coordinator_runtime.py`, `github_request_share.py`: the `gh` program and `git`.

Files of `src/agent_cli` that matched and send no request to GitHub:

- `usage.py`, `keys.py`, `hub.py`, `errors.py`, `main.py` (its `httpx` import): requests to the legacy hub and to usage sources of model providers, none to GitHub.
- `telegram_act.py`: requests to the messenger's API.
- `stub.py`: a local socket.
- `a38_job_adapters/http_smoke.py`: a smoke request to the service under test.
- `a38_job_adapters/common.py`: compares remote addresses as text, sends nothing.
- `conflict_mandate.py`, `coordinator_checks.py`, `coordinator_exec.py`, `coordinator_orders.py`, `drivers.py`, `order_ops.py`, `allow.py`: call the functions above or name `gh` in text, with no call site of their own.
- `github_accounts.py` line 235, `git ls-remote --get-url`: prints the configured address and contacts no server.

Files of `src/agent_guest` that matched:

- `gateway.py`, `relay_gateway.py`: connect to the model provider a credential names; no GitHub host is a credential target.
- `api_routes/orchestrator_mcp.py`: a Unix socket to the guest's own control process.
- `sandbox/probe.py`: a connection probe of the sandbox test.

Files of `scripts/`:

- `measure_pr_process.py`, `github_enforcement_inventory.py`, `probes/probe_github_app.py`, `probes/probe_github_identity.py`, `probes/probelib/github_app.py`, `probes/probelib/github_identity.py`: requests to GitHub (rows X-175 to X-190).
- `agent_ci_check.py`, `light_consistency.py`, `release/runner_update.py`: `git` fetches (rows X-191 to X-194).
- `release/self_update.py`: the update service of a runner device fetches its approved release with `git` (row X-251), the owner's exception of 2026-12-26 ([KONZEPT E-93](../KONZEPT.md#e-93) point 11); the script of the service itself is row X-252.
- `release-ancestry.sh`: the two `git fetch origin` lines are text of a repair hint it prints; it runs no fetch itself.
- `hub_test_director.py`, `hub_test_requests.py`, `hub_test_operations.py`, `hub_test_orchestrator.py`, `probes/probe_live03.py`: requests to a hub under test, none to GitHub.
- `release/runner_update.py`, `_fetch`, called by `program_login`: downloads the pinned release archive of the second agent program from `github.com` (row X-233); the file's two Git calls are rows X-193 and X-194, and its other installs go to package registries (section 2.5).
- `macos-package/`: `lock.json` holds pinned download addresses; `runner_update.py` reads it (row X-233), and so does `src/agent_runner/install/build.py`, which the runner part covers.

Files of `deploy/` and `e2e/`:

- `deploy/monitoring/agent_monitoring/actions_queue.py`: requests to GitHub (row X-200).
- `deploy/monitoring/agent_monitoring/stack.py`, `sample.py`: requests to the monitoring stack; `sample.py` names a GitHub path only as a label text.
- `deploy/monitoring/test-stack/versions.env`: download addresses of the test stack, two of them on `github.com` (row X-236).
- `e2e/platform/live/driver.py`: requests to GitHub (rows X-195 to X-199).
- `e2e/platform/orchestrator/live_bridge.py`, `run.py`, `routes/quota.py`: the relay of the live test and its host list.
- `e2e/platform/orchestrator/device.py`, `relay.py`, `routes/sandbox_denials.py`: requests to the device under test.

Workflows:

- `agent-core-dev.yaml`, `agent-core-prd.yaml`, `auto-release-pr.yaml`, `ci-after-review-1.yml`, `due-tests.yml`, `heavy-results.yml`, `platform-release-gate.yml`, `platform-heavy-results-check.yml`, `platform-pr-check.yml`, `platform-release-source.yml`: `gh` or `git` in a `run` step (X-201 to X-224, X-230, X-231, X-239 to X-250, X-253 to X-261; X-225 to X-229 went with their workflow, ADR-2559).
- `platform-guest-linux.yml`, `platform-hub-volume.yml`, `platform-runner.yml`, `platform-static.yml`, `platform-web-e2e.yml`, `platform-web.yml`, `test.yml`: `actions/checkout`, the artifact and cache actions (row X-232), and in the heavy ones the requests of rows X-260 and X-261.
- `ci-cancel.yml`, `ci-cancel-nothing.yml`: no step that calls GitHub.
- No workflow uses `actions/github-script`, an App token action or `curl` to `api.github.com`.

### 2.4 The web client calls no GitHub address

- `rg -l -i 'api\.github|octokit|graphql|githubusercontent' web/src`: 0 files.
- `rg -l 'github\.com' web/src` without test files: 27 files; every match is a link target for the person (`href`), a placeholder text, a comment or the parser of a pasted pull request address.
- Of those 27 files, `rg -l 'fetch\('` finds 0.
- `rg 'fetch\([^\n]*github' web/src`: 0 lines.
- `rg -l 'new WebSocket\(|new EventSource\(|XMLHttpRequest|sendBeacon' web/src` without test files: 0 files.
- The 7 files with `fetch(` are `core/net/signedFetch.ts`, `core/account/session.ts`, `core/account/anon.ts`, `core/account/recover.ts`, `core/monitoring/longtasks.ts`, `core/config/check.ts` and `ui/screens/security/build.ts`; each requests a path of the client's own origin or of the configured Agent API origin.
- The hub's content security policy (`src/agent_hub/http/headers.py`) allows connections to `'self'` only, so a browser would refuse a request to GitHub as well.

### 2.5 Downloads from GitHub hosts

A download of an archive or a package from a GitHub host is a request as well, although it spends no API budget.
The search was `rg -e 'curl|wget|pip install|git\+https|releases/download|codeload|raw\.githubusercontent|ghcr\.io|github\.com'` over `scripts deploy images Dockerfile Makefile .github pyproject.toml docker-compose.yaml`.

Hits that reach a GitHub host, each with its row:

- `scripts/release/runner_update.py`, `program_login` through `_fetch`: the pinned release archive of the second agent program on `github.com`, named in `scripts/macos-package/lock.json` (row X-233).
- `scripts/release/runner_update.py`, `update_service`: the script of the update service from `raw.githubusercontent.com` (row X-252).
- `images/provision/install.sh`, `fetch`: the release archive of the second agent program on `github.com` (row X-234) and the source archive of the speech-to-text library by tag on `github.com` (row X-235), both pinned in `images/versions.json`.
- `deploy/monitoring/test-stack/archive.sh`: the release archives of two monitoring programs on `github.com`, named in `versions.env` (row X-236).
- `deploy/runner/Dockerfile`: the keyring and the package of the `gh` program from `cli.github.com` (row X-237).
- Every `uses:` step of a workflow or of the composite action: the Actions runner downloads the pinned action from GitHub (row X-238).
- `scripts/agent_ci_check.py`, `scripts/light_consistency.py`, `.github/workflows/auto-release-pr.yaml`: the Git fetches of rows X-191, X-192 and X-203.

Hits that reach no GitHub host and have no row:

- `pip install` in workflows, `Dockerfile`, `Makefile`, `deploy/runner/Dockerfile`, `scripts/agent_ci_check.py` and `runner_update.py`: the Python package index; `pyproject.toml` has no `git+https` dependency.
- `runner_update.py`, the `npm install -g` of the first agent program: the package registry of Node; on the hub host its pinned native package from the same registry, without npm.
- `curl` in `scripts/guest-ci.sh`, `scripts/agent_ci_check.py` and `images/workvm/provision.sh`: the download sites of Node and of the Rust installer.
- `images/provision/install.sh`, its other `fetch` calls: the Node download site, the Node and Python package registries, a model file host and a cloud storage host.
- `curl` in `images/workvm/*.sh` probes and in `deploy/monitoring/test-stack/provision.sh`: connection checks against a public trace address and the local stack.
- `curl` in the two `agent-core` workflows: the identity token of the run and an endpoint of the operator, not GitHub's API.
- `scripts/release/runner_update.py`, `install_python` through `_fetch`: the pinned Python build of the update service from its publisher's server `releases.astral.sh`; the word `github` in its address is a directory there.
- `scripts/macos-package/lock.json` also names a Python build and a VM tool on `github.com`; no script of this part downloads them, `src/agent_runner/install/build.py` reads the file and belongs to the runner part.
- `ghcr.io` and `codeload`: no hit outside tests.

## 3. The inventory

One row is one request call site.
An endpoint that does not start with `/` is relative to `/repos/{owner}/{name}`.
`{n}` is a pull request or issue number, `{id}` a comment or run id, "(pages)" a list read page by page.
No row of this part is counted in the platform's budget view (`hub.github_budget_count`): that table is written from the reports of the runner's own GitHub client, and no request below leaves through that client.
The one exception in substance is the guard code that the runner imports: section 4 says through which exit those reads leave then.

| ID | File | Function | API | Endpoint or query | Trigger | Frequency rule | Class | Answer used for | Freshness needed |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| X-001 | `src/agent_cli/a38_guard.py` | GitHubApi.resolve_own_user | REST | `GET /user` | `agent pr-guard` run, runner gate import (note 5) | once per process, cached | guard token (note 1); not counted | the guard's own account id | stable |
| X-002 | `src/agent_cli/a38_guard.py` | fetch_pull | REST | `GET pulls/{n}` | `agent pr-guard` run, runner gate import (note 5) | once per assessed pull request and re-read before a write | guard token (note 1); not counted | head, base, author, draft, state | current at the judgment |
| X-003 | `src/agent_cli/a38_guard.py` | fetch_pull_commits | REST | `GET pulls/{n}/commits` (pages) | `agent pr-guard` run, runner gate import (note 5) | once per assessment | guard token (note 1); not counted | commit list for the attribution scan | current at the judgment |
| X-004 | `src/agent_cli/a38_guard.py` | fetch_file_at_ref | REST | `GET contents/{path}?ref={ref}` | `agent pr-guard` run, runner gate import (note 5) | per policy or config file per assessment | guard token (note 1); not counted | trusted policy and guard configuration | immutable |
| X-005 | `src/agent_cli/a38_guard.py` | fetch_merge_base | REST | `GET compare/{base}...{head}?per_page=1` | `agent pr-guard` run, runner gate import (note 5) | once per assessment | guard token (note 1); not counted | merge base of head and base | current at the judgment |
| X-006 | `src/agent_cli/a38_guard.py` | resolve_default_branch_commit | REST | `GET commits/{default branch}` | `agent pr-guard` run, runner gate import (note 5) | once per assessment | guard token (note 1); not counted | tip of the default branch for trusted files | current at the judgment |
| X-007 | `src/agent_cli/a38_guard.py` | _fetch_git_blob | REST | `GET git/blobs/{sha}` | `agent pr-guard` run, runner gate import (note 5) | per workflow blob not prefetched | guard token (note 1); not counted | workflow file content | immutable |
| X-008 | `src/agent_cli/a38_guard.py` | _prefetch_git_blobs | GraphQL | `repository { object(oid) }` per blob, batched | `agent pr-guard` run, runner gate import (note 5) | one query per batch of blobs | guard token (note 1); not counted | workflow file contents | immutable |
| X-009 | `src/agent_cli/a38_guard.py` | workflow_blobs_at | REST | `GET git/trees/{commit sha}` | `agent pr-guard` run, runner gate import (note 5) | up to three commits per assessment | guard token (note 1); not counted | root tree to find `.github` | immutable |
| X-010 | `src/agent_cli/a38_guard.py` | workflow_blobs_at | REST | `GET git/trees/{.github tree sha}` | `agent pr-guard` run, runner gate import (note 5) | up to three commits per assessment | guard token (note 1); not counted | tree of `.github` | immutable |
| X-011 | `src/agent_cli/a38_guard.py` | workflow_blobs_at | REST | `GET git/trees/{workflows tree sha}` | `agent pr-guard` run, runner gate import (note 5) | up to three commits per assessment | guard token (note 1); not counted | workflow file list with blob ids | immutable |
| X-012 | `src/agent_cli/a38_guard.py` | collect_comments | REST | `GET issues/{n}/comments` (pages) | `agent pr-guard` run, runner gate import (note 5) | once per assessment | guard token (note 1); not counted | reports, review comments, waivers | current at the judgment |
| X-013 | `src/agent_cli/a38_guard.py` | collaborator_has_write | REST | `GET collaborators/{login}/permission` | `agent pr-guard` run, runner gate import (note 5) | per actor checked | guard token (note 1); not counted | write permission of an actor | current at the judgment |
| X-014 | `src/agent_cli/a38_guard.py` | _iter_timeline_events | REST | `GET issues/{n}/timeline` (newest pages first) | `agent pr-guard` run, runner gate import (note 5) | up to twice per assessment | guard token (note 1); not counted | who marked ready or draft, and when | current at the judgment |
| X-015 | `src/agent_cli/a38_guard.py` | migration_approval | REST | `GET pulls/{n}/reviews` (pages) | `agent pr-guard` run, runner gate import (note 5) | when a policy migration needs approval | guard token (note 1); not counted | approving reviews of the head | current at the judgment |
| X-016 | `src/agent_cli/a38_guard.py` | migration_approval | REST | `GET collaborators/{login}/permission` | `agent pr-guard` run, runner gate import (note 5) | per approving reviewer | guard token (note 1); not counted | permission of the reviewer | current at the judgment |
| X-017 | `src/agent_cli/readme_only.py` | list_pull_files | REST | `GET pulls/{n}/files` (pages) | `agent pr-guard` run, runner gate import (note 5) | once per assessment | guard token (note 1); not counted | changed paths (Markdown only or not) | current at the judgment |
| X-018 | `src/agent_cli/a38_review.py` | _load_threads | GraphQL | `pullRequest.reviewThreads(first: 50)` with comments, up to 20 pages | `agent pr-guard` run, runner gate import (note 5) | once per review gate | guard token (note 1); not counted | unresolved review threads | current at the judgment |
| X-019 | `src/agent_cli/a38_review.py` | _head_committed_at | REST | `GET commits/{head}` | `agent pr-guard` run, runner gate import (note 5) | once per review gate | guard token (note 1); not counted | commit time of the head | immutable |
| X-020 | `src/agent_cli/a38_review.py` | review_rules_bound | REST | `GET contents/REVIEW.md?ref={base}` | `agent pr-guard` run, runner gate import (note 5) | once per review gate | guard token (note 1); not counted | whether the base holds review rules | immutable |
| X-021 | `src/agent_cli/a38_review.py` | review_rules_bound | REST | `GET commits/{base}` | `agent pr-guard` run, runner gate import (note 5) | once per review gate | guard token (note 1); not counted | whether the base commit exists | immutable |
| X-022 | `src/agent_cli/a38_review.py` | _history_relation | REST | `GET compare/{earlier}...{later}` | `agent pr-guard` run, runner gate import (note 5) | up to twice per earlier reviewed head | guard token (note 1); not counted | whether a reviewed head is an ancestor, and the files since | immutable |
| X-023 | `src/agent_cli/a38_review.py` | _pull_facts | REST | `GET pulls/{n}` | `agent pr-guard` run, runner gate import (note 5) | once per checked review comment | guard token (note 1); not counted | head, base and author for a comment check | current at the judgment |
| X-024 | `src/agent_cli/a38_head_class.py` | GitHubReader._read | REST | `GET commits/{sha}` | `agent pr-guard` run, runner gate import (note 5) | per commit of a later head | guard token (note 1); not counted | parents and tree of a commit | immutable |
| X-025 | `src/agent_cli/a38_head_class.py` | GitHubReader._read | REST | `GET compare/{earlier}...{later}` | `agent pr-guard` run, runner gate import (note 5) | per later head | guard token (note 1); not counted | files changed since the reviewed head | immutable |
| X-026 | `src/agent_cli/a38_visual.py` | _tree | REST | `GET git/trees/{commit}` | `agent pr-guard` run, runner gate import (note 5) | per side of a visual baseline check | guard token (note 1); not counted | root tree of a commit | immutable |
| X-027 | `src/agent_cli/a38_visual.py` | _tree | REST | `GET git/trees/{subtree sha}` | `agent pr-guard` run, runner gate import (note 5) | per path segment | guard token (note 1); not counted | tree of the baseline directory | immutable |
| X-028 | `src/agent_cli/a38_visual.py` | _poster | REST | `GET collaborators/{login}/permission` | `agent pr-guard` run, runner gate import (note 5) | once per visual record | guard token (note 1); not counted | write permission of the record's poster | current at the judgment |
| X-029 | `src/agent_cli/a38_visual.py` | cover | REST | `GET commits/{head}` | `agent pr-guard` run, runner gate import (note 5) | once per visual record | guard token (note 1); not counted | parents of the head | immutable |
| X-030 | `src/agent_cli/a38_visual.py` | cover | REST | `GET git/blobs/{sha}` | `agent pr-guard` run, runner gate import (note 5) | per changed baseline image | guard token (note 1); not counted | size and hash of a baseline image | immutable |
| X-031 | `src/agent_cli/a38_guard.py` | _existing_status | REST | `GET commits/{sha}/statuses` (pages) | `agent pr-guard` run only (note 5) | per status context before a write | guard token (note 1); not counted | the status already posted | current at the judgment |
| X-032 | `src/agent_cli/a38_guard.py` | _sync_approval_comment | REST | `DELETE issues/comments/{id}` | `agent pr-guard` run only (note 5) | per stale approval comment | guard token (note 1); not counted | removes the guard's stale comment | none (write) |
| X-033 | `src/agent_cli/a38_guard.py` | _sync_approval_comment | REST | `PATCH issues/comments/{id}` | `agent pr-guard` run only (note 5) | when the approval comment changed | guard token (note 1); not counted | updates the guard's approval comment | none (write) |
| X-034 | `src/agent_cli/a38_guard.py` | _sync_approval_comment | REST | `POST issues/{n}/comments` | `agent pr-guard` run only (note 5) | when no approval comment exists | guard token (note 1); not counted | creates the guard's approval comment | none (write) |
| X-035 | `src/agent_cli/a38_guard.py` | publish_assessment._post_status | REST | `POST statuses/{sha}` | `agent pr-guard` run only (note 5) | per status context that changed | guard token (note 1); not counted | posts the guard's commit status | none (write) |
| X-036 | `src/agent_cli/a38_guard.py` | publish_assessment | REST | `PATCH issues/comments/{id}` | `agent pr-guard` run only (note 5) | when the guard comment changed | guard token (note 1); not counted | updates the guard's result comment | none (write) |
| X-037 | `src/agent_cli/a38_guard.py` | publish_assessment | REST | `POST issues/{n}/comments` | `agent pr-guard` run only (note 5) | when no guard comment exists | guard token (note 1); not counted | creates the guard's result comment | none (write) |
| X-038 | `src/agent_cli/a38_guard.py` | invalidate_status | REST | `POST statuses/{sha}` | `agent pr-guard` run only (note 5) | once after a failed run | guard token (note 1); not counted | sets the status to failed closed | none (write) |
| X-039 | `src/agent_cli/a38_guard.py` | list_open_pulls | REST | `GET pulls?state=open&sort=updated&direction=desc` (pages) | `agent pr-guard reconcile` with all open (note 5) | once per sweep | guard token (note 1); not counted | numbers of the open pull requests | current at the judgment |
| X-040 | `src/agent_cli/a38_guard.py` | _open_pull_numbers_for_commit | REST | `GET commits/{sha}/pulls` (pages) | `agent pr-guard` on a workflow run event (note 5) | once per event | guard token (note 1); not counted | pull requests of a run's commit | current at the judgment |
| X-041 | `src/agent_cli/a38_guard.py` | _open_pull_numbers_for_head | REST | `GET pulls?state=open&head={owner}:{branch}` (pages) | `agent pr-guard` on a workflow run event (note 5) | once per event or held run | guard token (note 1); not counted | pull requests of a run's branch | current at the judgment |
| X-042 | `src/agent_cli/pr_lifecycle.py` | _await_mergeable | REST | `GET pulls/{n}` | `agent pr-guard` run only (note 5) | re-read while `mergeable` is null, bounded attempts | guard token (note 1); not counted | the computed mergeability | current at the judgment |
| X-043 | `src/agent_cli/pr_lifecycle.py` | _save_record | REST | `PATCH issues/comments/{id}` or `POST issues/{n}/comments` | `agent pr-guard` run only (note 5) | per lifecycle record written | guard token (note 1); not counted | stores the lifecycle record comment | none (write) |
| X-044 | `src/agent_cli/pr_lifecycle.py` | note_authorized_run_results | REST | `GET actions/runs/{run_id}` | `agent pr-guard` run only (note 5) | per authorized run | guard token (note 1); not counted | state and conclusion of an approved run | current at the judgment |
| X-045 | `src/agent_cli/pr_lifecycle.py` | _checks | REST | `GET commits/{head}/check-runs?filter=latest&per_page=100&page={p}` | `agent pr-guard` run only (note 5) | per commit judged, all pages | guard token (note 1); not counted | check runs of the head | current at the judgment |
| X-046 | `src/agent_cli/pr_lifecycle.py` | _workflow_run_never_started | REST | `GET actions/runs/{run_id}/jobs` | `agent pr-guard` run only (note 5) | per held run | guard token (note 1); not counted | whether a held run has jobs | current at the judgment |
| X-047 | `src/agent_cli/pr_lifecycle.py` | ci_state | REST | `GET commits/{sha}/statuses` (pages) | `agent pr-guard` run only (note 5) | per commit judged | guard token (note 1); not counted | commit statuses of the head | current at the judgment |
| X-048 | `src/agent_cli/pr_lifecycle.py` | _transition | GraphQL | mutation `markPullRequestReadyForReview` or `convertPullRequestToDraft` | `agent pr-guard` run only (note 5) | per transition | guard token (note 1); not counted | moves the pull request between draft and ready | none (write) |
| X-049 | `src/agent_cli/pr_lifecycle.py` | _has_merge_conflicts | GraphQL | `node(id) { ... on PullRequest { mergeable } }` | `agent pr-guard` run only (note 5) | up to twice per reconcile | guard token (note 1); not counted | whether the head conflicts | current at the judgment |
| X-050 | `src/agent_cli/pr_lifecycle.py` | reconcile_lifecycle | REST | `GET pulls/{n}` (line 1383) | `agent pr-guard` run only (note 5) | once per reconcile | guard token (note 1); not counted | the pull request at the start | current at the judgment |
| X-051 | `src/agent_cli/pr_lifecycle.py` | reconcile_lifecycle | REST | `GET pulls/{n}` (line 1606) | `agent pr-guard` run only (note 5) | once before a transition | guard token (note 1); not counted | the pull request before the transition | current at the judgment |
| X-052 | `src/agent_cli/pr_lifecycle.py` | reconcile_lifecycle | REST | `GET pulls/{n}` (line 1766) | `agent pr-guard` run only (note 5) | once after a transition | guard token (note 1); not counted | confirms the transition | current at the judgment |
| X-053 | `src/agent_cli/workflow_approval.py` | _list_runs.once | REST | `GET actions/runs?{filters}&per_page={size}&page={p}` | `agent pr-guard` run only (note 5) | per filter, bounded pages | guard token (note 1); not counted | held workflow runs of the repository | current at the judgment |
| X-054 | `src/agent_cli/workflow_approval.py` | _belongs_to_pull | REST | `GET pulls?state=open` (pages) | `agent pr-guard` run only (note 5) | per candidate run | guard token (note 1); not counted | open pull requests to match a run | current at the judgment |
| X-055 | `src/agent_cli/workflow_approval.py` | _belongs_to_pull | REST | `GET issues/{n}/events` (pages) | `agent pr-guard` run only (note 5) | per open pull request examined | guard token (note 1); not counted | earlier heads of a pull request | current at the judgment |
| X-056 | `src/agent_cli/workflow_approval.py` | _assert_pull_unchanged | REST | `GET pulls/{n}` | `agent pr-guard` run only (note 5) | once before an approval | guard token (note 1); not counted | that the head did not move | current at the judgment |
| X-057 | `src/agent_cli/workflow_approval.py` | approve_workflow_runs.fresh_pull | REST | `GET pulls/{n}` | `agent pr-guard` run only (note 5) | per approval pass | guard token (note 1); not counted | the current head | current at the judgment |
| X-058 | `src/agent_cli/workflow_approval.py` | approve_workflow_runs | REST | `GET actions/runs/{id}` (line 586) | `agent pr-guard` run only (note 5) | per candidate run | guard token (note 1); not counted | the run before the approval | current at the judgment |
| X-059 | `src/agent_cli/workflow_approval.py` | approve_workflow_runs | REST | `POST actions/runs/{id}/approve` | `agent pr-guard` run only (note 5) | per approved run | guard token (note 1); not counted | approves a held fork run | none (write) |
| X-060 | `src/agent_cli/workflow_approval.py` | approve_workflow_runs | REST | `GET actions/runs/{id}` (line 680) | `agent pr-guard` run only (note 5) | per approved run | guard token (note 1); not counted | the run after the approval | current at the judgment |
| X-061 | `src/agent_cli/environment_approval.py` | _pending_environment_ids | REST | `GET actions/runs/{id}/pending_deployments` | `agent pr-guard` run only (note 5) | per waiting run | guard token (note 1); not counted | environments that wait for approval | current at the judgment |
| X-062 | `src/agent_cli/environment_approval.py` | approve_environment_deployments.fresh_pull | REST | `GET pulls/{n}` | `agent pr-guard` run only (note 5) | per approval pass | guard token (note 1); not counted | the current head | current at the judgment |
| X-063 | `src/agent_cli/environment_approval.py` | approve_environment_deployments | REST | `GET actions/runs/{id}` | `agent pr-guard` run only (note 5) | per candidate run | guard token (note 1); not counted | the run before the approval | current at the judgment |
| X-064 | `src/agent_cli/environment_approval.py` | approve_environment_deployments | REST | `POST actions/runs/{id}/pending_deployments` | `agent pr-guard` run only (note 5) | per approved run | guard token (note 1); not counted | approves a pending deployment | none (write) |
| X-065 | `src/agent_cli/held_run_drain.py` | _open_pull_protection | REST | `GET pulls?state=open` (pages) | `agent pr-guard` drain step (note 5) | once per drain | guard token (note 1); not counted | heads that open pull requests protect | current at the judgment |
| X-066 | `src/agent_cli/held_run_drain.py` | _open_pull_protection | REST | `GET pulls/{n}` | `agent pr-guard` drain step (note 5) | per open pull request | guard token (note 1); not counted | head and merge commit of each pull request | current at the judgment |
| X-067 | `src/agent_cli/held_run_drain.py` | drain_held_runs | REST | `GET /repos/{repo}` | `agent pr-guard` drain step (note 5) | once per drain | guard token (note 1); not counted | repository visibility and default branch | stable |
| X-068 | `src/agent_cli/held_run_drain.py` | _drain_enabled | REST | `GET actions/runs/{id}` (line 311) | `agent pr-guard` drain step (note 5) | per held run | guard token (note 1); not counted | the run before a deletion | current at the judgment |
| X-069 | `src/agent_cli/held_run_drain.py` | _drain_enabled | REST | `GET pulls/{n}` | `agent pr-guard` drain step (note 5) | per pull request of a held run | guard token (note 1); not counted | whether the run still belongs to a head | current at the judgment |
| X-070 | `src/agent_cli/held_run_drain.py` | _drain_enabled | REST | `GET actions/runs/{id}` (line 427) | `agent pr-guard` drain step (note 5) | per held run | guard token (note 1); not counted | the run right before the deletion | current at the judgment |
| X-071 | `src/agent_cli/held_run_drain.py` | _drain_enabled | REST | `DELETE actions/runs/{id}` | `agent pr-guard` drain step (note 5) | per never-started held run | guard token (note 1); not counted | deletes the held run | none (write) |
| X-072 | `src/agent_cli/pr_guard_config.py` | fetch_trusted_pr_guard | gh CLI | `gh api repos/{repo}` | `agent checklist`, `agent close-step`, `agent task` close, coordinator | once per lookup | device `gh` login (note 2); not counted | default branch name | stable |
| X-073 | `src/agent_cli/pr_guard_config.py` | fetch_trusted_pr_guard | gh CLI | `gh api repos/{repo}/commits/{default branch}` | same as the row above | once per lookup | device `gh` login (note 2); not counted | tip of the default branch | current at the judgment |
| X-074 | `src/agent_cli/pr_guard_config.py` | fetch_trusted_pr_guard | gh CLI | `gh api repos/{repo}/contents/.github/pr-guard.json?ref={sha}` (raw) | same as the row above | once per lookup | device `gh` login (note 2); not counted | trusted guard configuration | immutable |
| X-075 | `src/agent_cli/a38.py` | _resolve_private | gh CLI | `gh repo view {repo} --json isPrivate` | `agent a38 run` with a GitHub session and no visibility flag | once per run | device `gh` login (note 2); not counted | repository visibility | stable |
| X-076 | `src/agent_cli/main.py` | cmd_small_change | gh CLI | `gh api repos/{repo}/pulls/{n}` | `agent small-change` | once per call | device `gh` login (note 2); not counted | base commit of the pull request | current at the judgment |
| X-077 | `src/agent_cli/main.py` | _live_one_review | gh CLI | `gh pr view {n} --json author` | `agent checklist`, `agent close-step`, `agent task` close | once per call | device `gh` login (note 2); not counted | author of the pull request | stable |
| X-078 | `src/agent_cli/main.py` | _live_merge_base | gh CLI | `gh api repos/{repo}/compare/{base}...{head}` | `agent task` close | once per close | device `gh` login (note 2); not counted | merge base of the merged head | immutable |
| X-079 | `src/agent_cli/main.py` | _merge_commit_first_parent | gh CLI | `gh api repos/{repo}/commits/{merge sha}` | `agent task` close | once per close | device `gh` login (note 2); not counted | first parent of the merge commit | immutable |
| X-080 | `src/agent_cli/main.py` | _close_task_from_pr | gh CLI | `gh api repos/{repo}/pulls/{n}` | `agent task` close | once per close | device `gh` login (note 2); not counted | merged state, head and merge commit | current at the judgment |
| X-081 | `src/agent_cli/main.py` | _close_task_from_pr | gh CLI | `gh api repos/{repo}/commits/{merge sha}` | `agent task` close | once per close | device `gh` login (note 2); not counted | the merge commit | immutable |
| X-082 | `src/agent_cli/main.py` | _close_task_from_pr | gh CLI | `gh api repos/{repo}/compare/{start}...{end}` | `agent task` close | once per close | device `gh` login (note 2); not counted | files between two commits | immutable |
| X-083 | `src/agent_cli/git_act.py` | push_branch | git | `git fetch -- {remote}` | `agent run` | once per push step | device `gh` login (note 2); not counted | refs of the remote before the push | current at the judgment |
| X-084 | `src/agent_cli/git_act.py` | push_branch | git | `git push -- {remote} HEAD:{ref}` | `agent run` | once per push step | device `gh` login (note 2); not counted | pushes the head | none (write) |
| X-085 | `src/agent_cli/git_act.py` | measure_mergeable | gh CLI | `gh pr view {selector} --json mergeable,state,url,number,headRefOid,statusCheckRollup` | `agent run` | once or twice per run | device `gh` login (note 2); not counted | mergeability, head and every check of the pull request | current at the judgment |
| X-086 | `src/agent_cli/git_act.py` | measure_mergeable | gh CLI | `gh pr checks {n} --json name,state,workflow,link,startedAt,completedAt` | `agent run` | once per run | device `gh` login (note 2); not counted | check states of the pull request | current at the judgment |
| X-087 | `src/agent_cli/github_act.py` | _posted_comment_created_at | gh CLI | `gh api repos/{repo}/issues/comments/{id}` | `agent github pending` (note 7) | per posted comment | device `gh` login (note 2); not counted | creation time of the posted comment | immutable |
| X-088 | `src/agent_cli/github_act.py` | _run_pr_open | gh CLI | `gh pr view {head} --json number,url,state,isDraft` | `agent github pending` (note 7) | per `pr.open` activity | device `gh` login (note 2); not counted | whether the pull request exists already | current at the judgment |
| X-089 | `src/agent_cli/github_act.py` | _run_pr_open | gh CLI | `gh pr create --draft` | `agent github pending` (note 7) | per `pr.open` activity | device `gh` login (note 2); not counted | opens the draft pull request | none (write) |
| X-090 | `src/agent_cli/github_act.py` | _run_pr_body | gh CLI | `gh pr edit {n} --body` | `agent github pending` (note 7) | per `pr.body` activity | device `gh` login (note 2); not counted | replaces the pull request text | none (write) |
| X-091 | `src/agent_cli/github_act.py` | _run_issue_write | gh CLI | `gh issue list --state open --limit 100 --json number,title,url,body` | `agent github pending` (note 7) | per `issue.write` activity | device `gh` login (note 2); not counted | whether the issue exists already | current at the judgment |
| X-092 | `src/agent_cli/github_act.py` | _run_issue_write | gh CLI | `gh issue create` | `agent github pending` (note 7) | per `issue.write` activity | device `gh` login (note 2); not counted | opens the issue | none (write) |
| X-093 | `src/agent_cli/github_act.py` | _login | gh CLI | `gh api user` | `agent github pending` (note 7) | once per pass that posts | device `gh` login (note 2); not counted | login of the acting account | stable |
| X-094 | `src/agent_cli/github_act.py` | _run_review_post | gh CLI | `gh api --paginate repos/{repo}/pulls/{n}/reviews` | `agent github pending` (note 7) | per `review.post` activity | device `gh` login (note 2); not counted | whether the review was posted already | current at the judgment |
| X-095 | `src/agent_cli/github_act.py` | _run_review_post | gh CLI | `gh api -X POST repos/{repo}/pulls/{n}/reviews` | `agent github pending` (note 7) | per `review.post` activity | device `gh` login (note 2); not counted | posts the review | none (write) |
| X-096 | `src/agent_cli/github_act.py` | _run_comment_post | gh CLI | `gh api --paginate repos/{repo}/issues/{n}/comments` | `agent github pending` (note 7) | per `comment.post` activity | device `gh` login (note 2); not counted | whether the comment was posted already | current at the judgment |
| X-097 | `src/agent_cli/github_act.py` | _run_comment_post | gh CLI | `gh api -X PATCH repos/{repo}/issues/comments/{id}` | `agent github pending` (note 7) | per comment that is updated | device `gh` login (note 2); not counted | updates the posted comment | none (write) |
| X-098 | `src/agent_cli/github_act.py` | _run_comment_post | gh CLI | `gh pr comment {n} --body` | `agent github pending` (note 7) | per `comment.post` activity on a pull request | device `gh` login (note 2); not counted | posts the comment | none (write) |
| X-099 | `src/agent_cli/github_act.py` | _run_comment_post | gh CLI | `gh issue comment {n} --body` | `agent github pending` (note 7) | per `comment.post` activity on an issue | device `gh` login (note 2); not counted | posts the comment | none (write) |
| X-100 | `src/agent_cli/watch.py` | scan_merged | gh CLI | `gh pr view {n} --json state,mergedAt,mergeCommit,url,number` | `agent watch pr.merged` (note 7) | per open pull request activity per scan | device `gh` login (note 2); not counted | whether the pull request merged | within a minute |
| X-101 | `src/agent_cli/watch.py` | scan_assigned | gh CLI | `gh issue list --assignee {login} --state open --json number,title,url,body` | `agent watch assigned` | per watched repository per scan | device `gh` login (note 2); not counted | issues assigned to the account | within a scan |
| X-102 | `src/agent_cli/watch.py` | scan_assigned | gh CLI | `gh api --paginate repos/{repo}/issues/{n}/events` | `agent watch assigned` | per newly found issue | device `gh` login (note 2); not counted | who assigned the issue | stable |
| X-103 | `src/agent_cli/supervise.py` | enqueue_assigned | gh CLI | `gh api repos/{repo}/issues/{n}` | `agent supervise` with a repository and number | once per call | device `gh` login (note 2); not counted | title, text and assignee of the issue | current at the judgment |
| X-104 | `src/agent_cli/ingest.py` | scan_mentions | gh CLI | `gh api --paginate notifications` | `agent runner ingest` (note 8) | once per ingest step | device `gh` login (note 2); not counted | unread mention notifications | within a loop interval |
| X-105 | `src/agent_cli/ingest.py` | scan_mentions | gh CLI | `gh api repos/{repo}/issues/{ref}/comments --paginate` | `agent runner ingest` (note 8) | per mention notification | device `gh` login (note 2); not counted | the comment that mentions the account | current at the judgment |
| X-106 | `src/agent_cli/ingest.py` | _head_sha | gh CLI | `gh api repos/{repo}/pulls/{ref} --jq .head.sha` | `agent runner ingest` (note 8) | per admitted pull request mention | device `gh` login (note 2); not counted | head of the pull request | current at the judgment |
| X-107 | `src/agent_cli/ingest.py` | _repo_is_private | gh CLI | `gh api repos/{repo} --jq .private` | `agent runner ingest` (note 8) | per admitted mention | device `gh` login (note 2); not counted | repository visibility | stable |
| X-108 | `src/agent_cli/ingest.py` | mark_read_argv | gh CLI | `gh api -X PATCH notifications/threads/{id}` | `agent runner ingest` (note 8) | per handled notification | device `gh` login (note 2); not counted | marks the notification read | none (write) |
| X-109 | `src/agent_cli/runner_worker.py` | _base_of | gh CLI | `gh api repos/{repo}/pulls/{n} --jq .base.ref` | legacy runner worker job (note 8) | once per `pr-review` job | device `gh` login (note 2); not counted | base branch of the pull request | current at the judgment |
| X-110 | `src/agent_cli/runner_worker.py` | _comment_material | gh CLI | `gh api repos/{repo}/issues/comments/{id}` | legacy runner worker job (note 8) | once per `log-error` job | device `gh` login (note 2); not counted | the trigger comment | immutable |
| X-111 | `src/agent_cli/runner_worker.py` | _issue_material | gh CLI | `gh api repos/{repo}/issues/{n}` | legacy runner worker job (note 8) | once per `log-error` job | device `gh` login (note 2); not counted | the issue or pull request text | current at the judgment |
| X-112 | `src/agent_cli/outputs.py` | _graphql_argv | GraphQL | `gh api graphql` with comments and reviews of a pull request, last 100 | legacy runner dispatch and finalize (note 8) | twice per job | device `gh` login (note 2); not counted | outputs before and after a job | current at the judgment |
| X-113 | `src/agent_cli/workspace.py` | clone_argv | git | `git clone --bare https://github.com/{repo}.git` | legacy runner dispatch (note 8) | once per repository per device | device `gh` login (note 2); not counted | the bare clone | current at the judgment |
| X-114 | `src/agent_cli/workspace.py` | fetch_argv | git | `git fetch --prune origin +refs/heads/*` | legacy runner dispatch (note 8) | once per job | device `gh` login (note 2); not counted | all branch heads | current at the judgment |
| X-115 | `src/agent_cli/workspace.py` | pull_request_probe_argv | gh CLI | `gh api repos/{repo}/issues/{n}` (is it a pull request) | legacy runner dispatch (note 8) | once per job | device `gh` login (note 2); not counted | whether a number is a pull request | stable |
| X-116 | `src/agent_cli/workspace.py` | default_branch_argv | gh CLI | `gh api repos/{repo} --jq .default_branch` | legacy runner dispatch (note 8) | once per issue job | device `gh` login (note 2); not counted | default branch name | stable |
| X-117 | `src/agent_cli/workspace.py` | fetch_pull_argv | git | `git fetch origin +refs/pull/{n}/head` | legacy runner dispatch (note 8) | once per pull request job | device `gh` login (note 2); not counted | the pull request head | current at the judgment |
| X-118 | `src/agent_cli/runner_cmd.py` | verify_gh_login | gh CLI | `gh api user --jq .login` | `agent runner` commands (note 8) | once per command | device `gh` login (note 2); not counted | login of the device's account | stable |
| X-119 | `src/agent_cli/runner_cmd.py` | _cmd_doctor | gh CLI | `gh api user --jq .login` | `agent runner doctor` | once per call | device `gh` login (note 2); not counted | that `gh` is signed in | stable |
| X-120 | `src/agent_cli/github_accounts.py` | Account.runner | gh CLI | `gh api user --jq .login` | first scoped command of an account in a process | once per account per process | device `gh` login (note 2); not counted | that the account is the configured one | stable |
| X-121 | `src/agent_cli/error_fix_act.py` | _scan_error_fix | git | `git clone -- https://github.com/{repo}.git` | `agent watch error-fix` (note 7) | once per new error-fix task | device `gh` login (note 2); not counted | the isolated worktree | current at the judgment |
| X-122 | `src/agent_cli/conflict_mandate_github.py` | list_repository_comments | gh CLI | `gh api --paginate repos/{repo}/issues/comments?since={since}` | `agent conflicts` pass (note 6) | once per pass per repository | device `gh` login (note 2); not counted | new mandate comments | within a pass |
| X-123 | `src/agent_cli/conflict_mandate_github.py` | list_pull_comments | gh CLI | `gh api --paginate repos/{repo}/issues/{n}/comments` | `agent conflicts` pass (note 6) | per mandated pull request per pass | device `gh` login (note 2); not counted | mandate and marker comments | current at the judgment |
| X-124 | `src/agent_cli/conflict_mandate_github.py` | read_pull | gh CLI | `gh api repos/{repo}/pulls/{n}` | `agent conflicts` pass (note 6) | per mandated pull request per pass | device `gh` login (note 2); not counted | head, base, mergeability | current at the judgment |
| X-125 | `src/agent_cli/conflict_mandate_github.py` | read_optional_pull | gh CLI | `gh api repos/{repo}/pulls/{n}` | `agent conflicts` pass (note 6) | per comment on an unknown number | device `gh` login (note 2); not counted | whether the number is a pull request | current at the judgment |
| X-126 | `src/agent_cli/conflict_mandate_github.py` | read_branch_protection | gh CLI | `gh api repos/{head repo}/branches/{branch}` | `agent conflicts` pass (note 6) | once per mandate | device `gh` login (note 2); not counted | whether the head branch is protected | current at the judgment |
| X-127 | `src/agent_cli/conflict_mandate_github.py` | read_remote_head | gh CLI | `gh api repos/{head repo}/git/ref/heads/{branch}` | `agent conflicts` pass (note 6) | before and after a push | device `gh` login (note 2); not counted | the head of the branch | current at the judgment |
| X-128 | `src/agent_cli/conflict_mandate_github.py` | add_eyes | gh CLI | `gh api --paginate repos/{repo}/issues/comments/{id}/reactions` | `agent conflicts` pass (note 6) | once per mandate comment | device `gh` login (note 2); not counted | whether the reaction exists | current at the judgment |
| X-129 | `src/agent_cli/conflict_mandate_github.py` | add_eyes | gh CLI | `gh api -X POST repos/{repo}/issues/comments/{id}/reactions` | `agent conflicts` pass (note 6) | once per mandate comment | device `gh` login (note 2); not counted | adds the reaction | none (write) |
| X-130 | `src/agent_cli/conflict_mandate_github.py` | post_comment_once | gh CLI | `gh api -X POST repos/{repo}/issues/{n}/comments` | `agent conflicts` pass (note 6) | once per result | device `gh` login (note 2); not counted | posts the result comment | none (write) |
| X-131 | `src/agent_cli/conflict_mandate_git.py` | clone | git | `git clone --no-checkout https://github.com/{head repo}.git` | `agent conflicts` pass (note 6) | once per mandate | device `gh` login (note 2); not counted | the worktree | current at the judgment |
| X-132 | `src/agent_cli/conflict_mandate_git.py` | fetch_branch | git | `git fetch --no-tags {remote} refs/heads/{branch}` | `agent conflicts` pass (note 6) | per branch per mandate | device `gh` login (note 2); not counted | head and base branches | current at the judgment |
| X-133 | `src/agent_cli/conflict_mandate_git.py` | push_with_lease | git | `git push --force-with-lease` of the verified commit | `agent conflicts` pass (note 6) | once per resolved mandate | device `gh` login (note 2); not counted | pushes the merge commit | none (write) |
| X-134 | `src/agent_cli/coordinator.py` | module constant `_LOGIN_ARGV_TAIL` | gh CLI | `gh api user --jq .login` | `agent coordinate` tick (note 6) | at most once per 15 minutes per device (shared file) | device `gh` login (note 2); not counted | login of the worker's account | 15 minutes |
| X-135 | `src/agent_cli/github_request_share.py` | _assignment_argv | gh CLI | `gh api --include --paginate repos/{repo}/issues?assignee={login}&state=open` | `agent coordinate` tick (note 6) | per repository per discovery, with `If-None-Match` | device `gh` login (note 2); not counted | issues assigned to the account | within a poll |
| X-136 | `src/agent_cli/coordinator_runtime.py` | discover_assignments | gh CLI | `gh api users/{owner}` | `agent coordinate` tick (note 6) | once per owner per discovery | device `gh` login (note 2); not counted | whether the owner is a user or an organization | stable |
| X-137 | `src/agent_cli/coordinator_runtime.py` | discover_assignments | gh CLI | `gh api --paginate search/issues?q=is:issue+is:open+assignee:{login}` | `agent coordinate` tick (note 6) | once per owner per discovery | device `gh` login (note 2); not counted | assigned open issues of an owner | within a poll |
| X-138 | `src/agent_cli/coordinator_common.py` | repository_push_permission | gh CLI | `gh api repos/{repo}` | `agent coordinate` tick (note 6) | once per task setup | device `gh` login (note 2); not counted | whether the account may push | stable |
| X-139 | `src/agent_cli/coordinator_github.py` | verify_issue_assigned | gh CLI | `gh api repos/{repo}/issues/{n}` | `agent coordinate` tick (note 6) | once per tick of a task | device `gh` login (note 2); not counted | that the issue is still assigned and open | current at the judgment |
| X-140 | `src/agent_cli/coordinator_github.py` | _fork_list_argv | gh CLI | `gh api --paginate repos/{repo}/forks?per_page={size}` | `agent coordinate` tick (note 6) | once per fork lookup | device `gh` login (note 2); not counted | the account's fork of the repository | stable |
| X-141 | `src/agent_cli/coordinator_github.py` | _fork_lookup | gh CLI | `gh api repos/{publication repo}` | `agent coordinate` tick (note 6) | once per fork lookup | device `gh` login (note 2); not counted | that the fork exists and its parent | stable |
| X-142 | `src/agent_cli/coordinator_github.py` | _request_fork | gh CLI | `gh api -X POST repos/{repo}/forks` | `agent coordinate` tick (note 6) | once when no fork exists | device `gh` login (note 2); not counted | creates the fork | none (write) |
| X-143 | `src/agent_cli/coordinator_github.py` | _owner_repository_config | gh CLI | `gh api repos/{repo} --jq .default_branch` | `agent coordinate` tick (note 6) | once per task setup | device `gh` login (note 2); not counted | default branch name | stable |
| X-144 | `src/agent_cli/coordinator_github.py` | phase_accept | gh CLI | `gh api --paginate repos/{repo}/issues/{n}/events` | `agent coordinate` tick (note 6) | once per accepted issue | device `gh` login (note 2); not counted | who assigned the issue | stable |
| X-145 | `src/agent_cli/coordinator_github.py` | phase_accept | gh CLI | `gh api repos/{repo}/issues/{n}` | `agent coordinate` tick (note 6) | once per accepted issue | device `gh` login (note 2); not counted | title and text of the issue | current at the judgment |
| X-146 | `src/agent_cli/coordinator_github.py` | _paginate_workflow_runs | gh CLI | `gh api repos/{repo}/actions/runs?head_sha={head}&per_page=100&page={p}` | `agent coordinate` tick (note 6) | per tick while a task waits for CI | device `gh` login (note 2); not counted | workflow runs of the head | within a park poll |
| X-147 | `src/agent_cli/coordinator_github.py` | _fetch_pr_json | gh CLI | `gh pr view {n} --json {fields}` | `agent coordinate` tick (note 6) | per tick of a task with a pull request | device `gh` login (note 2); not counted | state, draft, head, checks rollup | within a park poll |
| X-148 | `src/agent_cli/coordinator_github.py` | fetch_failure_logs | gh CLI | `gh run view {run} --log-failed --attempt {a}` | `agent coordinate` tick (note 6) | per failed run handed to a fix lane | device `gh` login (note 2); not counted | the failed log lines | immutable |
| X-149 | `src/agent_cli/coordinator_github.py` | _compare_behind_by | gh CLI | `gh api repos/{repo}/compare/{base}...{head}` | `agent coordinate` tick (note 6) | per tick that judges the base | device `gh` login (note 2); not counted | how far the head is behind the base | current at the judgment |
| X-150 | `src/agent_cli/coordinator_github.py` | _inspect_formal_approve | gh CLI | `gh api --paginate repos/{repo}/pulls/{n}/reviews` | `agent coordinate` tick (note 6) | per tick in the approval phase | device `gh` login (note 2); not counted | approving reviews of the head | current at the judgment |
| X-151 | `src/agent_cli/coordinator_github.py` | phase_leave_draft | gh CLI | `gh pr ready {n}` | `agent coordinate` tick (note 6) | once per task | device `gh` login (note 2); not counted | marks the pull request ready | none (write) |
| X-152 | `src/agent_cli/coordinator_github.py` | phase_leave_draft | gh CLI | `gh pr view {n} --json isDraft,headRefOid,state` | `agent coordinate` tick (note 6) | once after the transition | device `gh` login (note 2); not counted | confirms the transition | current at the judgment |
| X-153 | `src/agent_cli/coordinator_github.py` | phase_leave_draft | gh CLI | `gh pr ready {n} --undo` (lines 3060 and 3070) | `agent coordinate` tick (note 6) | only when the confirmation fails | device `gh` login (note 2); not counted | moves the pull request back to draft | none (write) |
| X-154 | `src/agent_cli/coordinator_github.py` | phase_await_merge | gh CLI | `gh api repos/{repo}/pulls/{n}` | `agent coordinate` tick (note 6) | per tick while a task waits for the merge | device `gh` login (note 2); not counted | merged state and merge commit | within a park poll |
| X-155 | `src/agent_cli/coordinator_github.py` | phase_read_replies | gh CLI | `gh api --paginate repos/{repo}/issues/{n}/comments` | `agent coordinate` tick (note 6) | per tick while a task waits for a reply | device `gh` login (note 2); not counted | replies of people | within a park poll |
| X-156 | `src/agent_cli/coordinator_a38.py` | _pull_a38_context | gh CLI | `gh pr view {n} --json headRefOid,baseRefOid,baseRefName,state` | `agent coordinate` tick (note 6) | once per A38 phase | device `gh` login (note 2); not counted | head and base of the pull request | current at the judgment |
| X-157 | `src/agent_cli/coordinator_a38.py` | _pull_a38_context | gh CLI | `gh api --paginate repos/{repo}/pulls/{n}/files?per_page=100` | `agent coordinate` tick (note 6) | once per A38 phase | device `gh` login (note 2); not counted | changed paths | current at the judgment |
| X-158 | `src/agent_cli/coordinator_a38.py` | _repository_visibility | gh CLI | `gh api repos/{repo} --jq .private` | `agent coordinate` tick (note 6) | once per A38 phase | device `gh` login (note 2); not counted | repository visibility | stable |
| X-159 | `src/agent_cli/coordinator_a38.py` | _stable_live_pr_context | gh CLI | `gh pr view {n} --json number,headRefOid,baseRefOid,baseRefName,state` | `agent coordinate` tick (note 6) | twice per report, before and after | device `gh` login (note 2); not counted | that head and base did not move | current at the judgment |
| X-160 | `src/agent_cli/coordinator_a38.py` | phase_tests | git | `git fetch --no-tags origin +refs/heads/{base}` | `agent coordinate` tick (note 6) | once per test phase | device `gh` login (note 2); not counted | the base branch for the local CI run | current at the judgment |
| X-161 | `src/agent_cli/coordinator_a38.py` | fresh_pr_head | gh CLI | `gh pr view {n} --json headRefOid` | `agent coordinate` tick (note 6) | per check before a write | device `gh` login (note 2); not counted | the current head | current at the judgment |
| X-162 | `src/agent_cli/coordinator_a38.py` | pr_state | gh CLI | `gh pr view {n} --json state` | `agent coordinate` tick (note 6) | per check before a write | device `gh` login (note 2); not counted | open, closed or merged | current at the judgment |
| X-163 | `src/agent_cli/coordinator_a38.py` | phase_await_ready | gh CLI | `gh pr view {n} --json isDraft,headRefOid,baseRefOid,state` | `agent coordinate` tick (note 6) | per tick while a task waits for ready | device `gh` login (note 2); not counted | draft state and head | within a park poll |
| X-164 | `src/agent_cli/coordinator_a38.py` | phase_await_ready | gh CLI | `gh api --paginate repos/{repo}/commits/{head}/statuses` | `agent coordinate` tick (note 6) | per tick while a task waits for ready | device `gh` login (note 2); not counted | the guard status of the head | within a park poll |
| X-165 | `src/agent_cli/coordinator_check_lane.py` | resolve_duplicates_checked | gh CLI | `gh api --paginate repos/{repo}/pulls?state=open&per_page=100` | `agent coordinate` tick (note 6) | once per duplicate check | device `gh` login (note 2); not counted | open pull requests of the same issue | current at the judgment |
| X-166 | `src/agent_cli/coordinator_git.py` | push_branch | git | `git push -- publication HEAD:refs/heads/{branch}` | `agent coordinate` tick (note 6) | per push of a signed head | device `gh` login (note 2); not counted | pushes the task branch | none (write) |
| X-167 | `src/agent_cli/coordinator_git.py` | adopt_published_head | git | `git fetch --no-tags publication +refs/heads/{branch}` | `agent coordinate` tick (note 6) | once per adoption | device `gh` login (note 2); not counted | the published head | current at the judgment |
| X-168 | `src/agent_cli/coordinator_git.py` | phase_checkout | git | `git clone --no-checkout --single-branch --branch {base}` | `agent coordinate` tick (note 6) | once per task | device `gh` login (note 2); not counted | the task worktree | current at the judgment |
| X-169 | `src/agent_cli/coordinator_git.py` | phase_checkout | git | `git fetch -- origin refs/heads/{base}` | `agent coordinate` tick (note 6) | once per task | device `gh` login (note 2); not counted | the base branch | current at the judgment |
| X-170 | `src/agent_cli/coordinator_git.py` | _verify_draft | gh CLI | `gh api repos/{repo}/pulls/{n}` | `agent coordinate` tick (note 6) | once after the pull request is opened | device `gh` login (note 2); not counted | that the pull request is a draft of the head | current at the judgment |
| X-171 | `src/agent_cli/coordinator_git.py` | close_pull_request.state | gh CLI | `gh pr view {n} --json state` | `agent coordinate` tick (note 6) | before and after a close | device `gh` login (note 2); not counted | state of the pull request | current at the judgment |
| X-172 | `src/agent_cli/coordinator_git.py` | close_pull_request | gh CLI | `gh pr close {n}` | `agent coordinate` tick (note 6) | once per closed duplicate | device `gh` login (note 2); not counted | closes the pull request | none (write) |
| X-173 | `src/agent_cli/coordinator_lanes.py` | write_review_context | gh CLI | `gh issue view {n} --json body` | `agent coordinate` tick (note 6) | once per review lane start | device `gh` login (note 2); not counted | issue text for the reviewer | current at the judgment |
| X-174 | `src/agent_cli/coordinator_lanes.py` | write_review_context | gh CLI | `gh pr view {n} --json body` | `agent coordinate` tick (note 6) | once per review lane start | device `gh` login (note 2); not counted | pull request text for the reviewer | current at the judgment |
| X-175 | `scripts/measure_pr_process.py` | list_pulls | REST | `GET pulls?state=all&sort=created&direction=desc` (pages) | a person runs the script | once per repository per run | a person's token or anonymous (note 4); not counted | pull requests of the measured period | none (history) |
| X-176 | `scripts/measure_pr_process.py` | collect_pull | REST | `GET issues/{n}/comments` (pages) | a person runs the script | per measured pull request | a person's token or anonymous (note 4); not counted | review and report comments | none (history) |
| X-177 | `scripts/measure_pr_process.py` | collect_pull | REST | `GET git/commits/{sha}` | a person runs the script | per head of a pull request | a person's token or anonymous (note 4); not counted | commit time of a head | immutable |
| X-178 | `scripts/measure_pr_process.py` | collect_pull | REST | `GET compare/{base}...{head}` (lines 336 and 340) | a person runs the script | once or twice per head | a person's token or anonymous (note 4); not counted | own diff of a head | immutable |
| X-179 | `scripts/measure_pr_process.py` | list_runs | REST | `GET actions/runs` (pages) | a person runs the script | once per repository per run | a person's token or anonymous (note 4); not counted | workflow runs of the period | none (history) |
| X-180 | `scripts/measure_pr_process.py` | run_attempts | REST | `GET actions/runs/{id}/attempts/{a}` | a person runs the script | per earlier attempt of a run | a person's token or anonymous (note 4); not counted | times of an attempt | immutable |
| X-181 | `scripts/measure_pr_process.py` | run_attempts | REST | `GET actions/runs/{id}/attempts/{a}/jobs` (pages) | a person runs the script | per attempt of a run | a person's token or anonymous (note 4); not counted | jobs of an attempt | immutable |
| X-182 | `scripts/github_enforcement_inventory.py` | read_org | REST | `GET /orgs/{org}` and eight lists below it (note 9) | a person runs `inventory` | once per run | a person's token or anonymous (note 4); not counted | organization rules, admins, teams, installations | current at the run |
| X-183 | `scripts/github_enforcement_inventory.py` | read_repo | REST | `GET /repos/{repo}` and the rule, protection and access lists below it (note 9) | a person runs `inventory` | once per repository, plus two per branch and one per ruleset | a person's token or anonymous (note 4); not counted | repository rules and access | current at the run |
| X-184 | `scripts/github_enforcement_inventory.py` | read_outage_team | REST | `GET /orgs/{org}/teams/{slug}` and its members | a person runs `inventory` | once per run | a person's token or anonymous (note 4); not counted | the outage team and its members | current at the run |
| X-185 | `scripts/probes/probelib/github_app.py` | run | REST | App reads (`/app`, installation, token), then reads and commit writes in a test repository (note 9) | a person runs `probe_github_app.py` | once per probe run | an App key the person supplies; not counted | facts about App commits and rights | none (probe) |
| X-186 | `scripts/probes/probelib/github_app.py` | _issue_writes | REST | `POST issues/{n}/comments`, `PATCH issues/{n}` | a person runs `probe_github_app.py` | once per probe run | an App key the person supplies; not counted | whether the App may write issues | none (probe) |
| X-187 | `scripts/probes/probelib/github_app.py` | _pull | REST | `POST git/refs`, `POST pulls`, `PATCH pulls/{n}` | a person runs `probe_github_app.py` | once per probe run | an App key the person supplies; not counted | whether the App may open a pull request | none (probe) |
| X-188 | `scripts/probes/probelib/github_identity.py` | run | REST | `GET /user`, repository and ref reads, `POST git/commits`, `POST git/refs` (note 9) | a person runs `probe_github_identity.py` | once per probe run | a person's token or anonymous (note 4); not counted | how GitHub signs and attributes commits | none (probe) |
| X-189 | `scripts/probes/probelib/github_identity.py` | _attribution | REST | `GET commits/{sha}` | a person runs `probe_github_identity.py` | once per probe commit | a person's token or anonymous (note 4); not counted | author and committer GitHub shows | none (probe) |
| X-190 | `scripts/probes/probelib/github_identity.py` | _signed | REST | `POST /user/ssh_signing_keys`, `POST git/commits`, `DELETE /user/ssh_signing_keys/{id}` | a person runs `probe_github_identity.py` | once per probe run | a person's token or anonymous (note 4); not counted | whether a signed commit verifies | none (probe) |
| X-191 | `scripts/agent_ci_check.py` | history | git | `git fetch --filter=blob:none origin {sha} +refs/heads/{base}` | a platform check of `.agent/ci.json` in a test VM without `.git` | once per check run | anonymous (public repository); not counted | history of the head and the base | immutable |
| X-192 | `scripts/light_consistency.py` | ui_tests | git | `git fetch --depth=1 origin refs/heads/develop` | `platform-pr-check` on a manual dispatch of a branch | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | the tip of develop to compare paths | current at the judgment |
| X-193 | `scripts/release/runner_update.py` | fetch | git | `git clone --bare {repository address}` | the release update of a device | once per device, first update | anonymous (public repository); not counted | the device's bare clone | current at the judgment |
| X-194 | `scripts/release/runner_update.py` | fetch | git | `git fetch {repository address} {sha}` | the release update of a device | once per device per release | anonymous (public repository); not counted | the release commit | immutable |
| X-195 | `e2e/platform/live/driver.py` | GitHubCleaner.check_private | REST | `GET /repos/{repo}` | the live GitHub test (LIVE-02), started by a person | once per run | token of the live test account; not counted | that the test repository is private | current at the run |
| X-196 | `e2e/platform/live/driver.py` | GitHubCleaner.cleanup | REST | `GET pulls?state=open&per_page=100` | the live GitHub test (LIVE-02), started by a person | once per run | token of the live test account; not counted | pull requests the run left open | current at the run |
| X-197 | `e2e/platform/live/driver.py` | GitHubCleaner.cleanup | REST | `PATCH pulls/{n}` (state closed) | the live GitHub test (LIVE-02), started by a person | per left pull request | token of the live test account; not counted | closes it | none (write) |
| X-198 | `e2e/platform/live/driver.py` | GitHubCleaner.cleanup | REST | `GET git/matching-refs/heads/{prefix}` | the live GitHub test (LIVE-02), started by a person | once per run | token of the live test account; not counted | branches the run left | current at the run |
| X-199 | `e2e/platform/live/driver.py` | GitHubCleaner.cleanup | REST | `DELETE git/refs/heads/{branch}` | the live GitHub test (LIVE-02), started by a person | per left branch | token of the live test account; not counted | deletes it | none (write) |
| X-200 | `deploy/monitoring/agent_monitoring/actions_queue.py` | runs | REST | `GET actions/runs?status={queued or in_progress}&per_page=100&page={p}` | a timer of the monitoring host | every 5 minutes, two lists per repository, bounded pages | anonymous or a read-only token of that host; not counted | queued and running workflow runs per workflow | 5 minutes |
| X-201 | `.github/workflows/agent-core-dev.yaml` | build-and-push / Notify infrastructure to pull :beta | gh CLI | `gh api repos/{repo}/dispatches` (POST) | `workflow_dispatch` only (the step is skipped on a push) | once per run | secret `DISPATCH_TOKEN` (note 10); not counted | tells another repository that an image exists | none (write) |
| X-202 | `.github/workflows/agent-core-prd.yaml` | build-and-push / Notify infrastructure to pull :latest | gh CLI | `gh api repos/{repo}/dispatches` (POST) | `workflow_dispatch` only (the step is skipped on a push) | once per run | secret `DISPATCH_TOKEN` (note 10); not counted | tells another repository that an image exists | none (write) |
| X-203 | `.github/workflows/auto-release-pr.yaml` | create-release-pr / Open the missing release pull requests | git | `git fetch --filter=tree:0 origin +refs/heads/*` | push to `develop` or `staging`, `workflow_dispatch` | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | the commit graph of every branch | current at the judgment |
| X-204 | `.github/workflows/auto-release-pr.yaml` | create-release-pr / Open the missing release pull requests | gh CLI | `gh pr list --base {base} --head {head} --state open` | push to `develop` or `staging`, `workflow_dispatch` | once or twice per branch pair, two pairs | workflow `GITHUB_TOKEN` (note 3); not counted | whether the release pull request is open | current at the judgment |
| X-205 | `.github/workflows/auto-release-pr.yaml` | create-release-pr / Open the missing release pull requests | gh CLI | `gh pr create`, with `--draft` into `staging` | push to `develop` or `staging`, `workflow_dispatch` | at most once per branch pair | workflow `GITHUB_TOKEN` (note 3); not counted | opens the release pull request | none (write) |
| X-206 | `.github/workflows/ci-after-review-1.yml` | dispatch / Check the Review 1 comment of the head and dispatch the light checks | gh CLI | `gh api repos/{repo}/pulls/{n}` | `issue_comment` created, `workflow_dispatch` | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | head, branch, base, draft, labels | current at the judgment |
| X-207 | `.github/workflows/ci-after-review-1.yml` | same job and step | gh CLI | `gh api repos/{repo}/issues/comments/{id}` | `issue_comment` created | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | the comment as GitHub stores it | current at the judgment |
| X-208 | `.github/workflows/ci-after-review-1.yml` | same job and step | gh CLI | `gh api --paginate repos/{repo}/issues/{n}/comments?per_page=100` | `workflow_dispatch` | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | the Review 1 comments of the head | current at the judgment |
| X-209 | `.github/workflows/ci-after-review-1.yml` | same job and step | gh CLI | `gh api repos/{repo}/collaborators/{login}/permission` | `issue_comment` created, `workflow_dispatch` | per Review 1 comment of the head | workflow `GITHUB_TOKEN` (note 3); not counted | write permission of the poster | current at the judgment |
| X-210 | `.github/workflows/ci-after-review-1.yml` | same job and step | gh CLI | `gh api --paginate repos/{repo}/pulls/{n}/files?per_page=100` | `issue_comment` created, `workflow_dispatch` | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | changed paths to choose the light checks | current at the judgment |
| X-211 | `.github/workflows/ci-after-review-1.yml` | same job and step | gh CLI | `gh api repos/{repo}/contents/.github/workflows/{file}?ref={head}` (raw) | `issue_comment` created, `workflow_dispatch` | per light workflow, up to two | workflow `GITHUB_TOKEN` (note 3); not counted | the inputs the head's workflow declares | immutable |
| X-212 | `.github/workflows/ci-after-review-1.yml` | same job and step | gh CLI | `gh api repos/{repo}/actions/workflows/{file}/runs?event=workflow_dispatch&head_sha={head}` | `issue_comment` created, `workflow_dispatch` | per light workflow, up to two | workflow `GITHUB_TOKEN` (note 3); not counted | whether the head was dispatched already | current at the judgment |
| X-213 | `.github/workflows/ci-after-review-1.yml` | same job and step | gh CLI | `gh workflow run {file} --ref {branch} -f head={sha}` | `issue_comment` created, `workflow_dispatch` | per light workflow, up to two | workflow `GITHUB_TOKEN` (note 3); not counted | dispatches the light check | none (write) |
| X-214 | `.github/workflows/platform-release-gate.yml` | gate / Judge the release pull request and post the release gate statuses | gh CLI | `gh api repos/{repo}/pulls/{n}` | `pull_request` from `staging` into `main`, the dispatch X-257, a re-run | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | the pull request that started the run | current at the judgment |
| X-215 | `.github/workflows/platform-release-gate.yml` | same job and step | gh CLI | `gh api repos/{repo}/actions/workflows/platform-release-gate.yml/runs?{query}` | `pull_request` from `staging` into `main`, the dispatch X-257, a re-run | two per look for older runs, one per page of newer ones (loops below) | workflow `GITHUB_TOKEN` (note 3); not counted | other runs of the gate | seconds |
| X-216 | `.github/workflows/platform-release-gate.yml` | same job and step | gh CLI | `gh api --paginate repos/{repo}/actions/runs/{id}/jobs?filter=latest` | `pull_request` from `staging` into `main`, the dispatch X-257, a re-run | per look at a gate run and per completed light run judged | workflow `GITHUB_TOKEN` (note 3); not counted | jobs and conclusions of a run | current at the judgment |
| X-217 | `.github/workflows/platform-release-gate.yml` | same job and step | gh CLI | `gh api repos/{repo}/actions/workflows/{file}/runs?head_sha={head}&per_page=100` | `pull_request` from `staging` into `main`, the dispatch X-257, a re-run | per light workflow, two workflows | workflow `GITHUB_TOKEN` (note 3); not counted | the runs of the release head | current at the judgment |
| X-218 | `.github/workflows/platform-release-gate.yml` | same job and step | gh CLI | `gh api --paginate repos/{repo}/issues/{n}/comments?per_page=100` | `pull_request` from `staging` into `main`, the dispatch X-257, a re-run | once per release pull request | workflow `GITHUB_TOKEN` (note 3); not counted | the release record comments | current at the judgment |
| X-219 | `.github/workflows/platform-release-gate.yml` | same job and step | gh CLI | `gh api repos/{repo}/collaborators/{login}/permission` | `pull_request` from `staging` into `main`, the dispatch X-257, a re-run | per login whose permission is checked (`C` of the release gate below) | workflow `GITHUB_TOKEN` (note 3); not counted | permission of a record's poster | current at the judgment |
| X-220 | `.github/workflows/platform-release-gate.yml` | same job and step | gh CLI | `gh api repos/{repo}/commits/{sha}/status?per_page=100` | `pull_request` from `staging` into `main`, the dispatch X-257, a re-run | once per release head | workflow `GITHUB_TOKEN` (note 3); not counted | the statuses already posted | current at the judgment |
| X-221 | `.github/workflows/platform-release-gate.yml` | same job and step | gh CLI | `gh api -X POST repos/{repo}/statuses/{sha}` | `pull_request` from `staging` into `main`, the dispatch X-257, a re-run | per status that changed | workflow `GITHUB_TOKEN` (note 3); not counted | posts a release gate status | none (write) |
| X-222 | `.github/workflows/platform-heavy-results-check.yml` | check / Judge the head of the release pull request develop -> staging and post the status | gh CLI | `gh api repos/{repo}/pulls?state=open&base=staging&head={owner}:develop` | `workflow_dispatch` by a person | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | the head of the release pull request | at the judgment |
| X-223 | `scripts/heavy_results_check.py` | fetch of `--commit` | git | `git fetch --depth=1 --filter=blob:none {repository address} {sha}`, then `git checkout` and `git sparse-checkout add` | the run of row X-222 and every judging run of the release gate | two transfers per judged head | anonymous (public repository); not counted | the files of the release head | immutable |
| X-224 | `.github/workflows/platform-heavy-results-check.yml` | check / its two posting steps | gh CLI | `gh api -X POST repos/{repo}/statuses/{sha}` | `workflow_dispatch` by a person | up to three posts of `pending` over an old verdict, up to three of the verdict; cut off, one of `error` | workflow `GITHUB_TOKEN` (note 3); not counted | posts the status `heavy results check` | none (write) |
| X-230 | `.github/workflows/platform-pr-check.yml` | check / the step with the consistency tests | git | `git fetch --filter=blob:none origin +refs/heads/develop` | `workflow_dispatch` on a feature branch | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | develop's history without file contents, for the merge base | current at the judgment |
| X-231 | `.github/workflows/platform-release-source.yml` | source / The head has one merge base with the base branch | git | `git fetch origin +refs/heads/{base}` | `pull_request` into `staging` or `main`, `workflow_dispatch` | once per run that judges its head | workflow `GITHUB_TOKEN` (note 3); not counted | the base branch for the ancestry check | current at the judgment |
| X-232 | .github/workflows/ (twelve workflow files) | every job step `actions/checkout` | git | `git fetch` of the run's commit or of the one an input names (23 steps, note 11) | each run of the workflow | once per job | workflow `GITHUB_TOKEN` (note 3); not counted | the working tree of the job | immutable |
| X-233 | `scripts/release/runner_update.py` | program_login | HTTPS download | release archive of the second agent program on `github.com`, pinned in the lock file | the release command on a device, never its own update | once per device when the pinned version differs | unauthenticated, no API bucket; not counted | the program binary, checked against its digest | immutable |
| X-234 | `images/provision/install.sh` | fetch | HTTPS download | release archive of the second agent program on `github.com`, pinned in `images/versions.json` | the guest image build | once per build, kept in the cache by digest | unauthenticated, no API bucket; not counted | the program binary of the guest image | immutable |
| X-235 | `images/provision/install.sh` | fetch | HTTPS download | source archive of the speech-to-text library by tag on `github.com`, pinned in `images/versions.json` | the guest image build | once per build, kept in the cache by digest | unauthenticated, no API bucket; not counted | the source the image build compiles | immutable |
| X-236 | `deploy/monitoring/test-stack/archive.sh` | the script | HTTPS download | release archives of two monitoring programs on `github.com`, named in `versions.env` | `fetch.sh` or `provision.sh` of the monitoring test stack, started by a person | once per archive, kept by digest | unauthenticated, no API bucket; not counted | the programs of the test stack | immutable |
| X-237 | `deploy/runner/Dockerfile` | the first `RUN` step | HTTPS download | keyring and package of the `gh` program from `cli.github.com` | a build of the legacy runner image | once per image build | unauthenticated, no API bucket; not counted | the `gh` program of the legacy runner | none (build) |
| X-238 | .github/workflows/ and `.github/actions/a38-guard` | every `uses:` step of an action | HTTPS download | the pinned archive of each action, fetched by the Actions runner (61 steps, 9 actions) | each job that has the step | once per action per job | the job's own token, no API bucket; not counted | the code of the action | immutable |
| X-239 | `.github/workflows/auto-release-pr.yaml` | create-release-pr / Open the missing release pull requests | gh CLI | `gh workflow run platform-release-source.yml --ref {head} -f pr={n}` | push to `develop` or `staging`, `workflow_dispatch` | once per release pull request it opened | workflow `GITHUB_TOKEN` (note 3); not counted | starts the release source check | none (write) |
| X-240 | `.github/workflows/platform-release-source.yml` | source / The head is the branch before the base on the release path | gh CLI | `gh api repos/{repo}/pulls/{n}` | `pull_request` into `staging` or `main`, `workflow_dispatch` | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | state, base, head, author, merged | current at the judgment |
| X-241 | `.github/workflows/platform-release-source.yml` | source / Report the result of the dispatched run as a commit status | gh CLI | `gh api -X POST repos/{repo}/statuses/{sha}` | `workflow_dispatch` | once per run, up to three tries | workflow `GITHUB_TOKEN` (note 3); not counted | posts the status `release source branch` | none (write) |
| X-242 | `.github/workflows/heavy-results.yml` | commit / The newest commit of develop, or the given one when it is on develop | git | `git fetch --no-tags --filter=tree:0 https://github.com/{repo}.git +refs/heads/develop:refs/heads/develop` | `workflow_dispatch` | once per run | unauthenticated, no API bucket; not counted | the commits of develop | current at the start of the run |
| X-243 | `.github/workflows/heavy-results.yml` | enter / The jobs of this run | gh CLI | `gh api --paginate repos/{repo}/actions/runs/{id}/jobs?per_page=100` | `workflow_dispatch` | once per run, one page per 100 jobs | workflow `GITHUB_TOKEN` (note 3); not counted | the jobs of the run and their times | current when the suites ended |
| X-244 | `.github/workflows/heavy-results.yml` | open / Open the pull request with the result file | gh CLI | `gh api repos/{repo}/git/refs -f ref={branch} -f sha={sha}` | `workflow_dispatch` | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | creates the branch of the result file | none (write) |
| X-245 | `.github/workflows/heavy-results.yml` | open / Open the pull request with the result file | gh CLI | `gh api -X PUT repos/{repo}/contents/docs/platform/test-results.csv` | `workflow_dispatch` | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | commits the result file | none (write) |
| X-246 | `.github/workflows/heavy-results.yml` | open / Open the pull request with the result file | gh CLI | `gh api repos/{repo}/pulls --input {file}` | `workflow_dispatch` | once per run | workflow `GITHUB_TOKEN` (note 3); not counted | opens the pull request | none (write) |
| X-247 | `.github/workflows/heavy-results.yml` | open / Open the pull request with the result file | gh CLI | `gh api --paginate repos/{repo}/pulls?state=open&base=develop&per_page=100` | `workflow_dispatch` | once per run, one page per 100 open pull requests | workflow `GITHUB_TOKEN` (note 3); not counted | the open pull requests of older runs | current at the read |
| X-248 | `.github/workflows/heavy-results.yml` | open / Open the pull request with the result file | gh CLI | `gh pr close {n} --comment {text}` | `workflow_dispatch` | per open pull request of an older run | workflow `GITHUB_TOKEN` (note 3); not counted | closes the older pull request | none (write) |
| X-249 | `.github/workflows/heavy-results.yml` | open / Open the pull request with the result file | gh CLI | `gh api -X DELETE repos/{repo}/git/refs/heads/{branch}` | `workflow_dispatch` | per pull request X-248 closed; once when X-245 or X-246 fails | workflow `GITHUB_TOKEN` (note 3); not counted | deletes the closed one's branch, or the one of X-244 | none (write) |
| X-250 | `scripts/response_times_check.py` | fetch of `--commit` | git | `git fetch --depth=1 --filter=blob:none {repository address} {sha}`, then the contents of the needed files | every judging run of the release gate | once per judged head | anonymous (public repository); not counted | the route files and the response times of the release head | immutable |
| X-251 | `scripts/release/self_update.py` | fetch | git | `git fetch {repository address} {sha}`, then the needed files | the hub's order to install an approved release | once per device per release, repeated only when it fails | anonymous (public repository); not counted | the approved release commit, checked against the approval's signature | immutable |
| X-252 | `scripts/release/runner_update.py` | update_service | HTTPS download | `raw.githubusercontent.com/{repository}/{sha}/scripts/release/self_update.py` | the release update of a Mac | once per device when the script, its settings or its service differ | unauthenticated, no API bucket; not counted | the update service's script, checked against its checksum | immutable |
| X-253 | `.github/workflows/platform-pr-check.yml` | check / Post the verdicts on the two lists of the release gate | gh CLI | `gh api -X POST repos/{repo}/statuses/{sha}` | push to `develop`, `workflow_dispatch` on a feature branch | per status and run, ≤ 3 tries | workflow `GITHUB_TOKEN` (note 3); not counted | posts the two lists' statuses, a final `heavy test rows` | none (write) |
| X-254 | `.github/workflows/auto-release-pr.yaml` | create-release-pr / Show the light checks as open | gh CLI | `gh api` on the statuses and `platform-pr-check.yml` runs of `{sha}`, and `.../git/ref/heads/develop` | push to `develop`, or by hand | up to 16 reads of each per commit | workflow `GITHUB_TOKEN` (note 3); not counted | top status, light runs | current at the judgment |
| X-255 | `.github/workflows/auto-release-pr.yaml` | create-release-pr / Show the light checks as open | gh CLI | `gh api -X POST repos/{repo}/statuses/{sha}` | push to `develop`, `workflow_dispatch` on it | once per commit without the status, up to six | workflow `GITHUB_TOKEN` (note 3); not counted | posts `light checks of develop` as `pending`, or a light run's status again | none (write) |
| X-256 | `.github/workflows/platform-pr-check.yml` | check / the light result of this head of develop | gh CLI | `gh api -X POST repos/{repo}/statuses/{sha}` | push to `develop`, `workflow_dispatch` on its head | once per run, up to three tries | workflow `GITHUB_TOKEN` (note 3); not counted | posts `light checks of develop`: the result | none (write) |
| X-257 | `.github/workflows/auto-release-pr.yaml` | create-release-pr / Open the missing release pull requests | gh CLI | `gh workflow run platform-release-gate.yml --ref {head} -f pr={n}` | push to `develop` or `staging`, `workflow_dispatch` | once per release pull request into `main` it opened | workflow `GITHUB_TOKEN` (note 3); not counted | starts the release gate | none (write) |
| X-258 | `.github/workflows/platform-release-source.yml` | source / The head is the branch before the base on the release path | gh CLI | `gh api repos/{repo}/compare/{sha}...{head}?per_page=1` | `pull_request` into `staging` or `main`, `workflow_dispatch` | once per run of another head | workflow `GITHUB_TOKEN` (note 3); not counted | whether the head replaced it | immutable |
| X-259 | `.github/workflows/platform-release-source.yml` | source / Show the replaced or merged head as not judged | gh CLI | `gh api -X POST repos/{repo}/statuses/{sha}` | `pull_request` into `staging` or `main`, `workflow_dispatch` | once per such run, up to three tries | workflow `GITHUB_TOKEN` (note 3); not counted | posts the status `release source branch` as `pending` | none (write) |
| X-260 | the eight heavy workflows (note 11) | the first step | gh CLI | `gh api repos/{repo}/pulls?state=open&head={owner}:{branch}` | `workflow_dispatch` by the hub or a person | once per job without a predecessor, up to three tries | workflow `GITHUB_TOKEN` (note 3); not counted | whether the branch is the head of an open pull request (ADR-3794) | current at the start |
| X-261 | the suites, `platform-pr-check.yml`, `platform-heavy-results-check.yml` (note 11) | the steps for earlier results | gh CLI | `gh api --paginate .../commits/{sha}/status`, `gh api -X POST .../statuses/{sha}` | a run or its repeat | per step ≤ 3 reads, ≤ 3 posts per old result | workflow `GITHUB_TOKEN` (note 3); not counted | opens old results, keeps verdicts | current at the start |

Notes:

1. The guard token is the token the caller of the guard command line puts into `GH_TOKEN` or `GITHUB_TOKEN` (`_token_from_env` in `a38_guard.py`): in a workflow of an adopting repository the workflow token or the installation token of that repository's guard App, on a developer's machine a person's token.
   The guard prints its own request count per endpoint family at the end of a run (`_print_api_cost`); nothing reports it to the hub.
2. The device `gh` login is the account the `gh` program is signed in with on the device that runs the legacy `agent` command line, either the ambient login or the `gh` configuration directory of one account of `github-accounts.json` (`Account.runner`).
   It spends that account's personal budget (REST, GraphQL or search, as the endpoint decides), and `git` over HTTPS uses the same login as its credential helper.
3. The workflow `GITHUB_TOKEN` is the installation token GitHub issues to each job, with its own budget per repository; the workflow's `permissions` block bounds what it may do.
4. These scripts read `GITHUB_TOKEN` from the environment of the person who runs them and fall back to anonymous requests, which GitHub limits per address.
5. `agent pr-guard` is `main` of `a38_guard.py`, also started by the composite action `.github/actions/a38-guard` in a workflow of an adopting repository; this repository has no such workflow (section 4).
   "Runner gate import" marks the rows whose function the runner calls at run time with its own client (section 4).
6. `agent coordinate --session ID [--follow]` runs one bounded tick per call of each configured worker; a task that waits (for CI, a reply, ready or the merge) is polled every `park_poll_seconds`, 120 seconds by default (`coordinator_config.py`).
   `agent conflicts --session ID [--once|--follow]` runs one pass over the mandate comments of its repositories per call.
7. The daemon `agent knock` runs these scans every 60 seconds: pending activities, `pr.merged`, `github pending`, errors and error-fix (README, command list).
8. The legacy runner (`agent runner ingest`, `dispatch`, `worker`, or `agent runner loop --session ID --interval SECONDS`, 1 to 86400 seconds) repeats ingest, dispatch, supervise and prune at the interval the caller gives.
9. These developer scripts are listed per function, not per request: `read_org` sends nine requests, `read_repo` nine plus two per branch and one per ruleset, the two probes about twenty each.
10. `DISPATCH_TOKEN` is a stored token of an account or App that may send a repository dispatch to the repository named in the secret `DISPATCH_REPO`; the step ends without a request when either secret is unset.
11. `actions/checkout` fetches over Git with the workflow token; Git transfers do not count against the REST budget.
    `heavy-results.yml` and the suites it calls fetch the commit under test.
    The eight heavy workflows of row X-260 are `due-tests.yml`, `heavy-results.yml`, `platform-guest-linux.yml`, `platform-hub-volume.yml`, `platform-runner.yml`, `platform-web.yml`, `platform-web-e2e.yml` and `test.yml`.
    The suites of row X-261 are those of them that post a commit status: `platform-guest-linux.yml`, `platform-runner.yml`, `platform-web.yml`, `platform-web-e2e.yml` and `test.yml`.
    `platform-heavy-results-check.yml`, which a person starts, reads the statuses in its judging step, up to three times with every page; its posts are row X-224.
    Each step of row X-261 tries its read of all pages up to three times, and a job can have more than one such step.
    In `platform-pr-check.yml` the job `begin` has two of them, one for the results of the light checks and one for `light checks of develop` on `develop`.
    The job `check` has the same two in a repeat, and there a third read in the step that posts the verdicts on the two lists.
    That last read replaces nothing: when the part `platform` was not repeated, it finds the verdicts that stand, so the step posts no older one over them, and the job fails when GitHub refuses it three times.
    A repeat of a dispatch on the head of `develop` without `platform` so makes up to nine tries in `check`, each of every page.
    Only the calls of `heavy-results.yml` and a storage comparison skip its read, and `develop`, `staging` and `main` pass without it outside `due-tests.yml`.
    The artifact and cache actions talk to the Actions services of the run and are no request to the REST or GraphQL API.

## 4. Live versus legacy

Runs on the platform or in its CI today:

- The workflows of rows X-201 to X-232, X-239 to X-250 and X-253 to X-261; they are the CI and release automation of this repository.
- `scripts/agent_ci_check.py` (row X-191): the commands of `.agent/ci.json`, run by the platform's CI controller in a test VM.
- `scripts/light_consistency.py` (row X-192): run by `platform-pr-check`.
- `scripts/release/runner_update.py` (rows X-193, X-194, X-233 and X-252): run on a device when a release is rolled out.
- `scripts/release/self_update.py` (row X-251): run on a runner device when the rollout orders its update.
- `images/provision/install.sh` (rows X-234 and X-235): run when a guest image is built.
- The action downloads of the workflow jobs (row X-238).
- `deploy/monitoring/agent_monitoring/actions_queue.py` (row X-200): a timer of the monitoring host, not of a runner device.
- The guard modules of `src/agent_cli` that the runner imports (below).

Legacy, or only on a developer's machine:

- The `agent` command line (`agent_cli.main:main`): rows X-072 to X-174.
  The README names it the local session-store client and names its `watch assigned` path legacy; CONTRIBUTING.md names `src/agent_cli` and `src/agent_core` the legacy suite.
  Neither the hub nor the runner starts `gh`: `rg -l 'gh (pr|api|workflow|run)' src/agent_runner src/agent_hub` finds no Python file.
- The guard command line `agent pr-guard` and the composite action `.github/actions/a38-guard`: rows X-001 to X-071 with the guard token.
  CONTRIBUTING.md says that since phase 3 of ADR-871, the decision that makes agent.dfx.swiss the only approval authority and whose third phase removes the guard workflows, this repository has no guard workflow and no `a38 pr event`, and `rg 'a38-guard|a38_guard|pr-guard' .github/workflows` finds one line, in `platform-pr-check.yml`, and no step that runs the guard.
  The action remains for other repositories that still call it; this inventory cannot see their workflows.
- `scripts/measure_pr_process.py`, `scripts/github_enforcement_inventory.py` and the probes of `scripts/probes/` (rows X-175 to X-190): started by a person.
- `deploy/monitoring/test-stack/archive.sh` (row X-236): the monitoring test stack, started by a person.
- `deploy/runner/Dockerfile` (row X-237): the image of the legacy runner, which no workflow of this repository builds.
- `e2e/platform/live/driver.py` (rows X-195 to X-199): the live GitHub test, started by a person against a private test repository; no workflow runs it.

The A38 guard code inside the runner:

- The hub imports nothing of `agent_cli`; `tests/platform/test_import_boundaries.py` forbids it, and the hub holds copies (`src/agent_hub/automerge/rules/guard_copy.py`, `visual_copy.py`, `guard_config.py`, `src/agent_hub/pulls/a38_reviews.py`).
- The runner imports guard modules at run time: `agent_runner/github/approval_gate.py`, `review_rule.py`, `a38_report.py`, `a38.py`, `text_rules.py`, `review_once.py`, `a38_models.py`, `label_ci.py`, `pull_text.py`, `vendor_names.py`, `automerge.py`, `ci/github.py` and `workvm/full_suite.py`.
- Most of these imports are parsers and constants that send nothing (`parse_review_block`, `check_comment` with injected facts, `load_pr_guard_config`, `REVIEW_BEGIN`).
- Three runner modules call guard functions that read GitHub: `approval_gate.py` (`current_pull`, `reviews_sync`, `assess_sync`), `review_rule.py` (`read_sync`) and `a38_report.py` (`reasons_sync`, `gate_reasons`, `order_reasons`).
- They call `fetch_pull`, `fetch_merge_base`, `collect_comments`, `resolve_trusted_guard_config`, `evaluate_review_gate`, `pull_markdown_and_guard_docs`, `list_pull_files`, `review_rules_bound`, `_head_committed_at`, `_covering_review_heads`, `_active_policy`, `_report_body_outcome` and `assess_pull` with `dry_run=True`.
- Through these, every read of rows X-001 to X-030 can be sent from the runner; the writes and the lifecycle, approval and drain rows X-031 to X-071 are reached only from `reconcile_pull` and `_run` of the command line, never from the runner.
- The guard's own exit `GitHubApi` is constructed in one place only, `main` of `a38_guard.py` (`rg 'GitHubApi\(' src`), so the runner never uses it.
- In the runner the `api` argument is `GateApi` (`agent_runner/github/approval_gate.py`), which answers the same calls on the runner's GitHub client: REST through the client's `request`, GraphQL through `graphql_read`, with the gate's App installation token.
- Those requests therefore leave through the runner's exit, spend the App's budget and are reported like every other request of the runner's client; the runner part of this inventory counts them, and rows X-001 to X-030 name what they ask.

## 5. Schedules and polling loops

Scheduled workflows:

- No workflow has a `schedule` trigger.

Polling loops in workflow steps:

- `platform-release-gate.yml`, `wait_for_older`: every 3 seconds (`POLL_SECONDS`) it lists the queued and the running gate runs and their jobs (rows X-215 and X-216), then the newer runs (`check_superseded`), for at most 60 seconds (`ORDER_WAIT_SECONDS`).
  The older runs are read with `status={status}&per_page=100`, the newer ones with `per_page=10&page={n}` up to the first run that is not newer.
  It looks for older runs once and again after every wait, and for newer ones at the start, after every wait and before each changed status it posts, but not before the `pending` of a run that broke or ran out of time.
- `platform-release-gate.yml`, `gh`: a transient failure of a read is retried after 1 second times the attempt number (`RETRY_SECONDS`).
- `platform-web-e2e.yml` and `platform-hub-volume.yml`, "Start PostgreSQL 16": a loop with `sleep 1` that waits for the local database and sends nothing to GitHub.
- `ci-after-review-1.yml` and `auto-release-pr.yaml` have no loop over time.

Timers and loops outside workflows:

- `deploy/monitoring/agent_monitoring/actions_queue.py`: a timer every 5 minutes; two lists of at most two pages per repository and tick, at most 48 reads an hour for one repository by its own account.
- Legacy `agent knock`: every 60 seconds (note 7); `scan_merged` sends one `gh pr view` per open pull request activity per tick (row X-100).
- Legacy `agent coordinate --follow`: every tick, and every 120 seconds for a parked task (rows X-146, X-147, X-154, X-155, X-163, X-164).
- Legacy `agent runner loop`: at the caller's interval; each tick lists the notifications (row X-104).
- Legacy coordinator login check: at most once per 15 minutes per device (`LOGIN_REUSE_SECONDS`, row X-134).
- Guard `_await_mergeable` (row X-042): up to 3 re-reads after pauses of 2, 4 and 6 seconds, while GitHub has not computed `mergeable`.
- Legacy conflict mandate, `read_pull` (row X-124): up to 4 reads while `mergeable` is not computed (`MERGEABLE_ATTEMPTS`).
- Guard `GitHubApi.request`: a failed `GET` is retried with a growing pause (`GET_RETRIES`, `RETRY_BACKOFF_S`).

## 6. What a webhook event can tell instead

The list is by ID range; "content read" means the answer is file or Git content that no event carries, "write" means the request changes GitHub.

Guard and review modules:

- X-001: no event; the token's own account, stable, read once.
- X-002, X-023, X-042, X-050 to X-052, X-056, X-057, X-062, X-066, X-069: `pull_request` (head, base, draft, state, labels); the `mergeable` field of X-042 is in no event and stays a read.
- X-003: `push` (the commits of a branch) for a branch of the same repository; a fork's commits stay a read.
- X-004, X-007 to X-011, X-020, X-026, X-027, X-030: content read.
- X-005, X-022, X-025: no event (a comparison of two commits); content read.
- X-006: `push` to the default branch.
- X-012: `issue_comment` (created, edited, deleted).
- X-013, X-016, X-028: `member` and `team` events tell a change of access; the effective permission stays a read.
- X-014: `pull_request` (`ready_for_review`, `converted_to_draft`) with its sender and time.
- X-015: `pull_request_review`.
- X-017: `pull_request` and `push` tell that the head changed, not the file list; content read.
- X-018: `pull_request_review_thread` and `pull_request_review_comment`.
- X-019, X-021, X-024, X-029: `push` carries each commit with its time for a branch of the repository; else content read.
- X-031, X-047: `status`.
- X-032 to X-038, X-043, X-048, X-059, X-064, X-071: write.
- X-039, X-041, X-054, X-065: `pull_request` (the set of open pull requests and their head branches).
- X-040: `pull_request` together with `push` (which pull requests hold a commit).
- X-044, X-053, X-058, X-060, X-063, X-068, X-070: `workflow_run`.
- X-045: `check_run` and `check_suite`.
- X-046: `workflow_job`.
- X-049: no event tells `mergeable`; a read.
- X-055: `pull_request` (`synchronize` carries `before` and `after`).
- X-061: `deployment_review` and `workflow_run` (a run that waits).
- X-067: `repository` (visibility, default branch).

Legacy command line:

- X-072, X-075, X-107, X-116, X-143, X-158: `repository` (visibility, default branch).
- X-073: `push` to the default branch.
- X-074: content read.
- X-076, X-077, X-080, X-085, X-088, X-100, X-106, X-109, X-124, X-125, X-147, X-152, X-154, X-156, X-159, X-161 to X-163, X-170, X-171, X-174: `pull_request`; mergeability and the checks rollup stay reads.
- X-078, X-079, X-081, X-082, X-149: content read (a commit or a comparison of two commits).
- X-083, X-113, X-114, X-117, X-121, X-131, X-132, X-160, X-167 to X-169: content read over Git.
- X-084, X-089, X-090, X-092, X-095, X-097 to X-099, X-108, X-129, X-130, X-133, X-142, X-151, X-153, X-166, X-172: write.
- X-086: `check_run` and `status`.
  Which entries only show something it reads from the hub, never from GitHub: `displays` of `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}`.
- X-087, X-096, X-105, X-110, X-122, X-123, X-155: `issue_comment`.
- X-091, X-101, X-103, X-111, X-115, X-135, X-137, X-139, X-145, X-173: `issues` (opened, edited, assigned, closed).
- X-093, X-118 to X-120, X-134, X-136: no event; the account or owner itself.
- X-094, X-150: `pull_request_review`.
- X-102, X-144: `issues` (`assigned`, with its sender).
- X-104: the notifications of an account have no webhook; `issue_comment` and `issues` of a repository tell the same mentions.
- X-112: `issue_comment` and `pull_request_review`.
- X-126: `branch_protection_rule`.
- X-127: `push`.
- X-128: no event for a reaction; a read.
- X-138: the effective permission of the account stays a read.
- X-140, X-141: `fork`.
- X-146: `workflow_run`.
- X-148: content read (a log).
- X-157: content read (the file list).
- X-164: `status`.
- X-165: `pull_request` (the set of open pull requests).

Scripts, live test and monitoring:

- X-175 to X-181: history reads of a measurement; the stored deliveries hold the same facts only from the day they were first stored.
- X-182 to X-184: settings of the organization and its repositories; `repository_ruleset`, `branch_protection_rule`, `member`, `team` and `organization` tell changes, the full state stays a read.
- X-185 to X-190: probes; reads and writes of a test, no event replaces them.
- X-191 to X-194: content read over Git.
- X-195 to X-199: cleanup of a test; reads and writes.
- X-200: `workflow_run` (requested, in progress, completed) tells the queue of a repository whose events the hub receives.

Workflows:

- X-201, X-202: write.
- X-203: content read over Git.
- X-204: `pull_request`.
- X-205: write.
- X-206: `pull_request`; the triggering `issue_comment` event names only the number.
- X-207, X-208: `issue_comment`; the event that triggers the run already carries the comment.
- X-209: the effective permission stays a read.
- X-210, X-211: content read.
- X-212: `workflow_run` (requested, with event and head).
- X-213: write.
- X-214: `pull_request`.
- X-215 to X-217: `workflow_run` and `workflow_job`.
- X-218: `issue_comment`.
- X-219: the effective permission stays a read.
- X-220: `status`.
- X-221: write.
- X-222: `pull_request`; X-223: content read over Git.
- X-224: write.
- X-230 to X-232: content read over Git.
- X-233 to X-238: content read (a download of an archive or a package).
- X-251: content read over Git; X-252: content read (a download of one file of the release).
- X-239: write.
- X-240: `pull_request`.
- X-241: write.
- X-242: content read over Git.
- X-243: `workflow_job`.
- X-244 to X-246, X-248, X-249: write.
- X-247: `pull_request`.
- X-250: content read over Git.

A workflow cannot read the hub's stored deliveries, so the workflow rows keep their requests unless the platform takes the job over; they spend the workflow token's budget, not the platform's.

## 7. Verdict per row

The verdict is the one the ADR's rule "every read gets one of three verdicts" asks for, in the plan's codes.

- `a`: replaced completely; a delivery carries the fact, and "Why" names the event.
- `b`: replaced except for a read on a stated interval or at a stated trigger.
- `c-key`: cannot be replaced; asked once per immutable key.
- `c-event`: cannot be replaced; asked once per event that can change it.
- `c-content`: cannot be replaced; file or Git content, a log or a download.
- `c-token`: cannot be replaced; a token exchange or the read of the account a token belongs to (`GET /user`).
- `write`: a write at GitHub.

The scope says where the request runs and whether the plan touches it.

- `runner`: the function is live only through the runner, where its requests leave through the runner's exit and are rows of the runner parts.
- `legacy`: the legacy `agent` command line, the guard's own command line or the legacy runner image, not run by the platform today; not planned.
- `outside`: the request spends a workflow token, a person's token, a test account's token or none, and runs where the hub's stored deliveries cannot be read; not planned unless the platform takes the job over.

A row that asks for several facts carries the verdict of the fact that binds it: a pull request read that is sent for the merge state is `c-event` (one read per pair of head and base commit after a `push`), and a probe that reads and writes is `write`.
A range holds only rows of the same verdict, scope and reason.

| IDs | Verdict | Scope | Why | What the plan does |
| --- | --- | --- | --- | --- |
| X-001 | `c-token` | `runner` | no delivery names the account of a token; one read per token | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-002 | `a` | `runner` | `pull_request` carries head, base, draft, state, labels, author and text | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-003 | `b` | `runner` | `push` carries the commits of own branches; a fork's commits need a read | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-004 | `c-content` | `runner` | file content, trees or blobs, which the hub never stores | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-005 | `c-key` | `runner` | no payload carries a comparison; one read per pair of commits | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-006 | `a` | `runner` | `push` carries the new tip of a branch | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-007 to X-011 | `c-content` | `runner` | file content, trees or blobs, which the hub never stores | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-012 | `a` | `runner` | `issue_comment` carries the comments | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-013 | `b` | `runner` | events report direct grants only; the effective permission is read at the delivery that needs it | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-014 | `a` | `runner` | `pull_request` carries ready and draft transitions with sender and time | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-015 | `a` | `runner` | `pull_request_review` and the review thread events carry reviews and threads | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-016 | `b` | `runner` | events report direct grants only; the effective permission is read at the delivery that needs it | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-017 | `c-key` | `runner` | no payload lists the files of a pull request; one read per head and base | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-018 | `a` | `runner` | `pull_request_review` and the review thread events carry reviews and threads | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-019 | `c-key` | `runner` | `push` omits parents and verification of a commit; one read per commit | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-020 | `c-content` | `runner` | file content, trees or blobs, which the hub never stores | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-021 | `c-key` | `runner` | `push` omits parents and verification of a commit; one read per commit | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-022 | `c-key` | `runner` | no payload carries a comparison; one read per pair of commits | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-023 | `a` | `runner` | `pull_request` carries head, base, draft, state, labels, author and text | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-024 | `c-key` | `runner` | `push` omits parents and verification of a commit; one read per commit | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-025 | `c-key` | `runner` | no payload carries a comparison; one read per pair of commits | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-026 to X-027 | `c-content` | `runner` | file content, trees or blobs, which the hub never stores | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-028 | `b` | `runner` | events report direct grants only; the effective permission is read at the delivery that needs it | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-029 | `c-key` | `runner` | `push` omits parents and verification of a commit; one read per commit | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-030 | `c-content` | `runner` | file content, trees or blobs, which the hub never stores | rows R-043 to R-049, B-035, B-043, B-044 and B-062 of the runner parts decide it |
| X-031 | `a` | `legacy` | `status` carries the commit statuses | not planned |
| X-032 to X-038 | `write` | `legacy` | a write at GitHub | not planned |
| X-039 | `a` | `legacy` | `pull_request` carries the set of open pull requests and their heads | not planned |
| X-040 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-041 | `a` | `legacy` | `pull_request` carries the set of open pull requests and their heads | not planned |
| X-042 | `c-event` | `legacy` | GitHub computes the merge state on demand; one read per pair of head and base commit after a `push` | not planned |
| X-043 | `write` | `legacy` | a write at GitHub | not planned |
| X-044 | `a` | `legacy` | `workflow_run` carries runs, attempts and conclusions | not planned |
| X-045 | `a` | `legacy` | `check_run`, `check_suite` and `status` carry the checks of a head | not planned |
| X-046 | `a` | `legacy` | `workflow_job` carries the jobs of a run | not planned |
| X-047 | `a` | `legacy` | `status` carries the commit statuses | not planned |
| X-048 | `write` | `legacy` | a write at GitHub | not planned |
| X-049 | `c-event` | `legacy` | GitHub computes the merge state on demand; one read per pair of head and base commit after a `push` | not planned |
| X-050 to X-052 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-053 | `a` | `legacy` | `workflow_run` carries runs, attempts and conclusions | not planned |
| X-054 | `a` | `legacy` | `pull_request` carries the set of open pull requests and their heads | not planned |
| X-055 to X-057 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-058 | `a` | `legacy` | `workflow_run` carries runs, attempts and conclusions | not planned |
| X-059 | `write` | `legacy` | a write at GitHub | not planned |
| X-060 | `a` | `legacy` | `workflow_run` carries runs, attempts and conclusions | not planned |
| X-061 | `a` | `legacy` | `deployment_review` carries the environments that wait | not planned |
| X-062 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-063 | `a` | `legacy` | `workflow_run` carries runs, attempts and conclusions | not planned |
| X-064 | `write` | `legacy` | a write at GitHub | not planned |
| X-065 | `a` | `legacy` | `pull_request` carries the set of open pull requests and their heads | not planned |
| X-066 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-067 | `a` | `legacy` | `repository` and each payload's repository object carry visibility and default branch | not planned |
| X-068 | `a` | `legacy` | `workflow_run` carries runs, attempts and conclusions | not planned |
| X-069 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-070 | `a` | `legacy` | `workflow_run` carries runs, attempts and conclusions | not planned |
| X-071 | `write` | `legacy` | a write at GitHub | not planned |
| X-072 | `a` | `legacy` | `repository` and each payload's repository object carry visibility and default branch | not planned |
| X-073 | `a` | `legacy` | `push` carries the new tip of a branch | not planned |
| X-074 | `c-content` | `legacy` | file content, trees or blobs, which the hub never stores | not planned |
| X-075 | `a` | `legacy` | `repository` and each payload's repository object carry visibility and default branch | not planned |
| X-076 to X-077 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-078 | `c-key` | `legacy` | no payload carries a comparison; one read per pair of commits | not planned |
| X-079 | `c-key` | `legacy` | `push` omits parents and verification of a commit; one read per commit | not planned |
| X-080 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-081 | `c-key` | `legacy` | `push` omits parents and verification of a commit; one read per commit | not planned |
| X-082 | `c-key` | `legacy` | no payload carries a comparison; one read per pair of commits | not planned |
| X-083 | `c-content` | `legacy` | a Git transfer of code | not planned |
| X-084 | `write` | `legacy` | a write at GitHub | not planned |
| X-085 | `c-event` | `legacy` | GitHub computes the merge state on demand; one read per pair of head and base commit after a `push` | not planned |
| X-086 | `a` | `legacy` | `check_run`, `check_suite` and `status` carry the checks of a head | not planned |
| X-087 | `a` | `legacy` | `issue_comment` carries the comments | not planned |
| X-088 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-089 to X-090 | `write` | `legacy` | a write at GitHub | not planned |
| X-091 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-092 | `write` | `legacy` | a write at GitHub | not planned |
| X-093 | `c-token` | `legacy` | no delivery names the account of a token; one read per token | not planned |
| X-094 | `a` | `legacy` | `pull_request_review` and the review thread events carry reviews and threads | not planned |
| X-095 | `write` | `legacy` | a write at GitHub | not planned |
| X-096 | `a` | `legacy` | `issue_comment` carries the comments | not planned |
| X-097 to X-099 | `write` | `legacy` | a write at GitHub | not planned |
| X-100 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-101 to X-103 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-104 | `b` | `legacy` | `issue_comment` and `issues` carry mentions only for repositories the hub receives | not planned |
| X-105 | `a` | `legacy` | `issue_comment` carries the comments | not planned |
| X-106 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-107 | `a` | `legacy` | `repository` and each payload's repository object carry visibility and default branch | not planned |
| X-108 | `write` | `legacy` | a write at GitHub | not planned |
| X-109 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-110 | `a` | `legacy` | `issue_comment` carries the comments | not planned |
| X-111 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-112 | `a` | `legacy` | `pull_request_review` and the review thread events carry reviews and threads | not planned |
| X-113 to X-114 | `c-content` | `legacy` | a Git transfer of code | not planned |
| X-115 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-116 | `a` | `legacy` | `repository` and each payload's repository object carry visibility and default branch | not planned |
| X-117 | `c-content` | `legacy` | a Git transfer of code | not planned |
| X-118 to X-120 | `c-token` | `legacy` | no delivery names the account of a token; one read per token | not planned |
| X-121 | `c-content` | `legacy` | a Git transfer of code | not planned |
| X-122 to X-123 | `a` | `legacy` | `issue_comment` carries the comments | not planned |
| X-124 | `c-event` | `legacy` | GitHub computes the merge state on demand; one read per pair of head and base commit after a `push` | not planned |
| X-125 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-126 | `c-event` | `legacy` | events carry rule definitions, not the evaluated protection of a branch | not planned |
| X-127 | `a` | `legacy` | `push` carries the new tip of a branch | not planned |
| X-128 | `c-key` | `legacy` | no delivery carries the reactions of a comment; one read per comment | not planned |
| X-129 to X-130 | `write` | `legacy` | a write at GitHub | not planned |
| X-131 to X-132 | `c-content` | `legacy` | a Git transfer of code | not planned |
| X-133 | `write` | `legacy` | a write at GitHub | not planned |
| X-134 | `c-token` | `legacy` | no delivery names the account of a token; one read per token | not planned |
| X-135 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-136 | `c-key` | `legacy` | no delivery names the account or owner behind a login; one read per login | not planned |
| X-137 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-138 | `b` | `legacy` | events report direct grants only; the effective permission is read at the delivery that needs it | not planned |
| X-139 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-140 to X-141 | `b` | `legacy` | `fork` carries new forks; a fork older than the stored deliveries needs one read | not planned |
| X-142 | `write` | `legacy` | a write at GitHub | not planned |
| X-143 | `a` | `legacy` | `repository` and each payload's repository object carry visibility and default branch | not planned |
| X-144 to X-145 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-146 | `a` | `legacy` | `workflow_run` carries runs, attempts and conclusions | not planned |
| X-147 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-148 | `c-content` | `legacy` | the log of a run; payloads carry only a link | not planned |
| X-149 | `c-key` | `legacy` | no payload carries a comparison; one read per pair of commits | not planned |
| X-150 | `a` | `legacy` | `pull_request_review` and the review thread events carry reviews and threads | not planned |
| X-151 | `write` | `legacy` | a write at GitHub | not planned |
| X-152 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-153 | `write` | `legacy` | a write at GitHub | not planned |
| X-154 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-155 | `a` | `legacy` | `issue_comment` carries the comments | not planned |
| X-156 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-157 | `c-key` | `legacy` | no payload lists the files of a pull request; one read per head and base | not planned |
| X-158 | `a` | `legacy` | `repository` and each payload's repository object carry visibility and default branch | not planned |
| X-159 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-160 | `c-content` | `legacy` | a Git transfer of code | not planned |
| X-161 to X-163 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-164 | `a` | `legacy` | `status` carries the commit statuses | not planned |
| X-165 | `a` | `legacy` | `pull_request` carries the set of open pull requests and their heads | not planned |
| X-166 | `write` | `legacy` | a write at GitHub | not planned |
| X-167 to X-169 | `c-content` | `legacy` | a Git transfer of code | not planned |
| X-170 to X-171 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-172 | `write` | `legacy` | a write at GitHub | not planned |
| X-173 | `a` | `legacy` | `issues` carries title, text, state and assignment with its sender | not planned |
| X-174 | `a` | `legacy` | `pull_request` carries head, base, draft, state, labels, author and text | not planned |
| X-175 to X-176 | `b` | `outside` | deliveries carry these facts only from the day they were first stored | not planned |
| X-177 | `c-key` | `outside` | `push` omits parents and verification of a commit; one read per commit | not planned |
| X-178 | `c-key` | `outside` | no payload carries a comparison; one read per pair of commits | not planned |
| X-179 to X-181 | `b` | `outside` | deliveries carry these facts only from the day they were first stored | not planned |
| X-182 to X-184 | `b` | `outside` | rule, member and team events carry changes; the full state needs a reconciliation read | not planned |
| X-185 to X-188 | `write` | `outside` | a probe that reads and writes to learn GitHub's behaviour; nothing replaces it | not planned |
| X-189 | `c-key` | `outside` | `push` omits parents and verification of a commit; one read per commit | not planned |
| X-190 | `write` | `outside` | a probe that reads and writes to learn GitHub's behaviour; nothing replaces it | not planned |
| X-191 to X-194 | `c-content` | `outside` | a Git transfer of code | stays |
| X-195 | `a` | `outside` | `repository` and each payload's repository object carry visibility and default branch | not planned |
| X-196 | `a` | `outside` | `pull_request` carries the set of open pull requests and their heads | not planned |
| X-197 | `write` | `outside` | a write at GitHub | not planned |
| X-198 | `a` | `outside` | `create`, `delete` and `push` carry the branches of a repository | not planned |
| X-199 | `write` | `outside` | a write at GitHub | not planned |
| X-200 | `a` | `outside` | `workflow_run` carries runs, attempts and conclusions | stays; a candidate if the platform takes the job over |
| X-201 to X-202 | `write` | `outside` | a write at GitHub | stays |
| X-203 | `c-content` | `outside` | a Git transfer of code | stays |
| X-204 | `a` | `outside` | `pull_request` carries the set of open pull requests and their heads | stays; a candidate if the platform takes the job over |
| X-205 | `write` | `outside` | a write at GitHub | stays |
| X-206 | `a` | `outside` | `pull_request` carries head, base, draft, state, labels, author and text | stays; a candidate if the platform takes the job over |
| X-207 to X-208 | `a` | `outside` | `issue_comment` carries the comments | stays; a candidate if the platform takes the job over |
| X-209 | `b` | `outside` | events report direct grants only; the effective permission is read at the delivery that needs it | stays |
| X-210 | `c-key` | `outside` | no payload lists the files of a pull request; one read per head and base | stays |
| X-211 | `c-content` | `outside` | file content, trees or blobs, which the hub never stores | stays |
| X-212 | `a` | `outside` | `workflow_run` carries runs, attempts and conclusions | stays; a candidate if the platform takes the job over |
| X-213 | `write` | `outside` | a write at GitHub | stays |
| X-214 | `a` | `outside` | `pull_request` carries the set of open pull requests and their heads | stays; a candidate if the platform takes the job over |
| X-215 | `a` | `outside` | `workflow_run` carries runs, attempts and conclusions | stays; a candidate if the platform takes the job over |
| X-216 | `a` | `outside` | `workflow_job` carries the jobs of a run | stays; a candidate if the platform takes the job over |
| X-217 | `a` | `outside` | `workflow_run` carries runs, attempts and conclusions | stays; a candidate if the platform takes the job over |
| X-218 | `a` | `outside` | `issue_comment` carries the comments | stays; a candidate if the platform takes the job over |
| X-219 | `b` | `outside` | events report direct grants only; the effective permission is read at the delivery that needs it | stays |
| X-220 | `a` | `outside` | `status` carries the commit statuses | stays; a candidate if the platform takes the job over |
| X-221 | `write` | `outside` | a write at GitHub | stays |
| X-222 | `a` | `outside` | `pull_request` carries the head of a pull request | stays |
| X-223 | `c-content` | `outside` | a Git transfer of code | stays |
| X-224 | `write` | `outside` | a write at GitHub | stays |
| X-230 to X-232 | `c-content` | `outside` | a Git transfer of code | stays |
| X-233 to X-236 | `c-content` | `outside` | a download of an archive or package from a GitHub host | stays |
| X-237 | `c-content` | `legacy` | a download of an archive or package from a GitHub host | not planned |
| X-238 | `c-content` | `outside` | a download of an archive or package from a GitHub host | stays |
| X-239 | `write` | `outside` | a write at GitHub | stays |
| X-240 | `a` | `outside` | `pull_request` carries head, base, state and author | stays; a candidate if the platform takes the job over |
| X-241 | `write` | `outside` | a write at GitHub | stays |
| X-242 | `c-content` | `outside` | a Git transfer of code | stays |
| X-243 | `a` | `outside` | `workflow_job` carries the jobs of a run | stays; a candidate if the platform takes the job over |
| X-244 to X-246 | `write` | `outside` | a write at GitHub | stays |
| X-247 | `a` | `outside` | `pull_request` carries the set of open pull requests and their heads | stays; a candidate if the platform takes the job over |
| X-248 to X-249 | `write` | `outside` | a write at GitHub | stays |
| X-250 | `c-content` | `outside` | a Git transfer of code | stays |
| X-251 | `c-content` | `outside` | a Git transfer of code | stays |
| X-252 | `c-content` | `outside` | a download of one file of the release from a GitHub host | stays |

The runner rows are in [runner-operations.md](runner-operations.md) (R-043 to R-049: the guard's reads for a review or report comment) and in [runner-background.md](runner-background.md) (B-035, B-043, B-044 and B-062 with its notes 6 and 7: the review facts, the approval gate and Review 1 of the CI controller).
The runner sends them through two bridges, `GuardApi` (`agent_runner/github/a38.py`) and its subclass `GateApi`; section 4 above names only the second.
The verdicts those rows get are given there; the verdicts of X-001 to X-030 here say what each guard read asks for, so the two can be compared.
The reads with a `c` verdict are the kinds the ADR lists under "What cannot be replaced": merge state, file lists and comparisons, file contents, parents of a commit, logs and evaluated branch rules, and three kinds the ADR does not list: the reactions of a comment, the kind of an owner and the account of a token; the effective permission of a person is `b`, read at the delivery that needs it.

Counts per verdict (245 rows):

- `a`: 106 rows.
- `b`: 18 rows.
- `c-key`: 20 rows.
- `c-event`: 5 rows.
- `c-content`: 41 rows.
- `c-token`: 6 rows.
- `write`: 49 rows.

Counts per scope:

- `runner`: 30 rows (`a` 7, `b` 4, `c-key` 8, `c-content` 10, `c-token` 1).
- `legacy`: 145 rows (`a` 80, `b` 4, `c-key` 8, `c-event` 5, `c-content` 14, `c-token` 5, `write` 29).
- `outside`: 70 rows (`a` 19, `b` 10, `c-key` 4, `c-content` 17, `write` 20).

Of the `outside` rows, 15 are candidates (`a`, and "a candidate if the platform takes the job over"): X-200, X-204, X-206 to X-208, X-212, X-214 to X-218, X-220, X-240, X-243 and X-247.

Candidates outside the plan:

- The release gate (`platform-release-gate.yml`, X-214 to X-218 and X-220).
  Requests per run: `4 + 3 × P + G + R × (W + S + 2 + C + N) + F` reads, the Git transfers of the two lists per run that is not superseded at its start (X-223 and X-250: two each, the commit with its trees, then file contents) and one write per status that changed.
  `P` is the number of poll rounds of 3 seconds, `R` 1 while the pull request that started the run is open into `main`, else 0, `W` the light workflows judged (2) and `S` the completed light runs that decide, whose jobs are read.
  `C` is the number of different logins whose permission is checked: listed recorders of the type `User` with an unedited record of this head that no App posted.
  `G` is the number of times the jobs of another gate run are listed, in every look for older or newer runs: the same run counts again in each look that reads it.
  `N` is the number of looks for newer runs before a changed status, and `F` the further pages of all listings.
  A read that is repeated after HTTP 502, 503 or 504 is not in the formula, and a run that stops early can send fewer.
  A run that broke or ran out of time also tries to post its `pending`, without a read before it.
  A run that judges to its end without waiting sends at least 8 reads.
  Trigger: `pull_request` into `main` from `staging` (opened, reopened, synchronize), one dispatch per pull request the release automation opened (X-257) and a person's re-run.
  Events that carry its facts: `pull_request`, `workflow_run`, `workflow_job`, `issue_comment`, `status`.
- The Review 1 gate (`ci-after-review-1.yml`, X-206 to X-208 and X-212).
  Requests per run: `3 + C + 2 × L` reads and `L` dispatches, with `C` Review 1 comments of the head whose poster is checked and `L` light workflows the change touches (at most 2).
  Trigger: `issue_comment` created with a defect-free Review 1 block, or a manual dispatch.
  Events that carry its facts: `pull_request`, `issue_comment`, `workflow_run`; the permission, the file list and the workflow file stay reads.
- The release pull request automation (`auto-release-pr.yaml`, X-204).
  Requests per run: 2 to 4 list reads (one per branch pair, one more after a failed create) and at most 2 creates.
  Trigger: a push to `develop` or `staging`, or a manual dispatch.
  Event that carries its fact: `pull_request`.
- The run of every heavy suite (`heavy-results.yml`, X-243 and X-247).
  Requests per run: one job list per 100 jobs of the run, one list of the open pull requests, three writes and two more per older pull request of its kind.
  Trigger: a manual dispatch.
  Events that carry its facts: `workflow_job`, `pull_request`.
- The Actions queue exporter of the monitoring host (`actions_queue.py`, X-200), no workflow but the same kind of reader.
  Requests per tick: 2 to 4 reads per repository (two lists of at most two pages).
  Trigger: a timer every 5 minutes.
  Event that carries its facts: `workflow_run`.
