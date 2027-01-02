# GitHub request inventory: the runner's background work and the CI controller

This document is part of [ADR-2032](../adr/2032-webhook-deliveries-replace-github-reads.md) and the plan [github-request-inventory.md](../github-request-inventory.md).
It was read from the code at commit `a3896471`.
The function of every row was checked again after WP-29a (RG-04) removed the device's merge attempt, and rows B-023 to B-027 name no call site since then.
Since ADR-1316 P9a (pull request #1965) the branch keeper (`github/keeper.py`, `github/keeper_migrations.py`, the task `github_branch_keeper`) is gone: rows B-005 to B-018 name no call site of the background work any more, and their IDs stay so that no other row is renumbered.
The tick is `github/tasks.py:run_watch` (task `github_pr_watch`, every `events.TICK_S`), which runs `watch.run_once` (until ADR-1316 P9b also `moved_target.run_once` after it).

It lists every request to GitHub that the runner sends outside the session operations `github.*`: the branch keeper (until P9a), the conflict watch, the moved-target check (until P9b), the device's auto-merge orders, the approval gate, the outcome reads, the CI controller, the central builds, the skill fetch and the leftovers.
The session operations and the client core (`github/client.py`, `github/quota.py`) are the subject of the sibling document of this inventory.
Paths are below `src/agent_runner` unless a path names its package.

Two things are not fully verified here.

- The A38 guard's own reads live in `src/agent_cli` and are grouped in notes 6 and 7 instead of one row per endpoint.
- Whether `identity.resolve` sends a request in a watch round was not traced: its stand-in operation names no repository, so none is expected.

## 1. Exit functions and completeness

### Exit functions

| Exit | File and function | Used by |
|---|---|---|
| REST | `github/client.py`, `GitHubClient.request` | every row unless named below |
| REST, paged | `github/client.py`, `GitHubClient.items` | file lists, comments, open pulls, check runs |
| GraphQL read | `github/client.py`, `GitHubClient.graphql_try` (calls `graphql_read`) | `pullbatch.Batch._ask`, `ci/github.open_pulls_query` |
| GraphQL read | `github/client.py`, `GitHubClient.graphql_read` | `approval_gate.GateApi.request` |
| GraphQL write | `github/client.py`, `GitHubClient.graphql` | none in the background since WP-29b (#1939): `automerge.ready` and the mutation `TO_READY` name no call site (B-031) |
| Tarball | `github/client.py`, `GitHubClient.download` | `archives.plain`, `AppGitHub.archive`, `AppReads.tarball` |
| Web form | `github/client.py`, `GitHubClient.web_form` | `device_flow` only, started by a person |
| App token | `github/app.py`, `mint` and `AppTokens.installation`, `_granted`, `first`, `grant` | every App identity |
| Guard bridge | `github/a38.py`, `GuardApi.request` and `GuardApi.paginate` | review facts, approval gate, Review 1 of the CI controller |
| Guard bridge | `github/approval_gate.py`, `GateApi` | the guard's reads of the gate and of `review_rule.facts` |

`GitHubClient.download` follows exactly one redirect to the codeload host and sends no token there.

Own clients that do not go through the daemon's shared `GitHubSettings` (its rate gates, response cache and meter):

- **CI controller**: `ci/github.py`, `AppGitHub._client` builds a `GitHubClient` with its own `gates`, its own `quota.ResponseCache` and no meter of the daemon.
  It runs in the separate process `agent-ci`.
- **Central builds**: `central/buildrun.py`, `AppReads._client` builds a `GitHubClient` with a fresh `RateGate()` per client and no response cache.
- **CI setup**: `ci/setup.py`, `AppApi._request` uses a plain `httpx.AsyncClient`; it is an operator command and has no timer.
- **Git subprocess**: `central/external.py`, `Git.resolve` and `Git.fetch` run `git ls-remote` and `git fetch --depth 1` through `run_git`, anonymous over https, to the source remote of an external image rule.
- **Scanner download**: `ci/build.py`, `_tool` writes a `curl` line into the build command of an external image rule; it runs in the build VM, anonymous, against github.com's release host.
- **Program install**: `ci/install.py`, `_build` runs `pip install` of the requirement `_source` forms, `git+https://github.com/DFXswiss/agent@<commit>`, anonymous git over https.
- **Image build**: `images/provision/install.sh`, `fetch` runs `curl` for every pinned URL of `images/versions.json`; two of its keys name github.com (rows B-095 and B-096).
- No other module of `src/agent_runner` runs `git` against GitHub.

The second search for downloads ran the patterns `curl`, `wget`, `pip install`, `git+https`, `git clone`, `git fetch`, `urlopen`, `releases/download`, `codeload` and `raw.githubusercontent` over `src/agent_runner` (without `github/client.py` and `install/`) and over `images/`.

- `ci/build.py` lines 74 and 152: row B-093.
- `ci/install.py` lines 200 and 990, and the docstring of `ci/controller.py` line 875: row B-094.
- `central/external.py` (`git ls-remote`, `git fetch`): row B-089.
- `ci/github.py` (codeload of a tarball): row B-059.
- `github/checkout.py`, `github/bundle.py`, `github/gitwire.py`: session operations, in the sibling document.
- `ci/definition.py` (an example command), `sync/http.py` (a comment): no request.
- `login/profile.py` (`pip install` of a browser library from the package index): no GitHub host.
- `vm/golden.py`, `vm/pool.py` (`curl` of the guest's own health route): no GitHub host.
- `images/provision/install.sh` line 131 (`install_runtime`) and line 252: rows B-095 and B-096.
- `images/provision/install.sh` and `images/workvm/provision.sh`, the other `fetch` calls: package registries and vendor download hosts, no GitHub host.
- `images/workvm/*.sh` probes (`attack-probes.sh`, `egress-check.sh`, `continuous-probe.sh`, `host-rehearsal.sh`): trace and speed-test hosts, no GitHub host.
- `images/harness/RULES.md`: text only.

### Grep patterns

The patterns ran over all of `src/agent_runner` and `src/agent_guest`.

1. An AST scan of every call named `request`, `graphql`, `paged` or `urlopen` with its enclosing function: 264 call sites in 110 modules.
2. `graphql_read\(|graphql_try\(|\.download\(|(client|github|api|jwt|wide|writer|self)\.items\(`
3. `api\.github\.com|urlopen|httpx|aiohttp|http\.client|HTTPSConnection|ls-remote|graphql`, without case.
4. `"git",|\bgit (clone|fetch|ls-remote|push)|github\.com|ghcr\.io|codeload|raw\.githubusercontent`
5. `CALLER\.set\(`
6. `from agent_runner\.github(\.\w+)? import` outside `github/`.
7. In `src/agent_guest`: `api\.github|github\.com|/repos/|graphql`.

### Modules that matched

Mine, with rows below:

- `github/watch.py`, `github/automerge.py` (`github/keeper.py` and `github/keeper_migrations.py` until ADR-1316 P9a, `github/moved_target.py` until P9b)
- `github/approval_gate.py`, `github/budgets.py`, `github/pullbatch.py`, `github/archives.py`, `github/app.py`
- `contexts/outcomes.py`, `contexts/obligations.py`
- `ci/github.py`, `ci/controller.py`, `ci/migrations.py`, `ci/budgets.py`, `ci/setup.py`
- `central/buildrun.py`, `central/builds.py`, `central/external.py`
- `skills/fetch.py`
- `github/people.py` (`operator_account_id`), `github/revoke.py`

Shared helpers in session-operation modules that my loops reach; the rows name the helper:

- `github/pulls.py` (`read_pull`), `github/merge_base.py`, `github/commit.py` (`upload_tree`), `github/push.py` (`workflows_between`)
- `github/pull_text.py`, `github/migration_numbers.py`, `github/merge.py`, `github/review_rule.py`
- `github/ready_rule.py`, `github/pull_update.py`: `ready_rule.check` and `TO_READY` name no call site since WP-29b (#1939), the hub decides and writes Ready (B-030, B-031)

Session operations, the subject of the sibling document:

- `github/access.py`, `actions.py`, `branches.py`, `bundle.py`, `checkout.py`, `comments.py`, `dispatch.py`, `fork.py`, `issues.py`, `label_ci.py`
- `github/listing.py`, `pull_list.py`, `pullquery.py`, `rebase.py`, `reach.py`, `repos.py`, `review_once.py`, `text_gate.py`, `precheck.py`, `identity.py`
- `github/a38.py` (`poster_id`), `github/connect_store.py`, `github/device_flow.py` (the request kind `github.connect`)
- `github/client.py` and `github/quota.py`, the client core
- `github/fork.py` has no caller in a background loop.

No request to GitHub:

| Module | Reason |
|---|---|
| `github/events.py` | reads the hub's feed `GET /v1/device/github-events` |
| `github/watch.py` (`assignment`, `report`, `settled`) | hub routes |
| `github/autofix.py`, `github/hubpull.py`, `github/budgets.py` (`exchange`) | hub routes |
| `contexts/outcomes.py` (`report`), `contexts/prlinks.py`, `contexts/involvement.py` | hub routes |
| `contexts/checkpoint.py`, `contexts/restore.py` | hub routes |
| `ci/links.py`, `ci/central_build.py` | hub routes |
| `ci/publish.py` | an OCI registry, not the GitHub API |
| `ci/repos.py` | configuration only |
| `central/buildseams.py`, `central/archive.py` | the archive channel between devices |
| `central/minted.py`, `central/renewals.py`, `central/session.py` | hub routes |
| `workvm/full_suite.py` | reads the task's operation records and sends nothing |
| `vaultuse/web.py` | one HTTPS request to the origin a vault item names, a session operation |
| `reviews/*` | SQL on the runner store |
| `relay/*` | the model relay; `relay/secrets.py` only holds the `github_app` record |
| `modes/drivers.py` | requests operations through the pipeline |
| `github/operator_audit.py` | local HMACs and an outbox audit |
| `doctor/checks.py` | checks a token file |
| `src/agent_guest/*` | pattern 7 matched only texts and operation type names |
| telegram, mail, dfxdebug, cfpages, quota readers, guestlink, sync, loki, enroll, login, orchestrator, httpshare, vm | other services |

## 2. The inventory table

`{r}` stands for `/repos/{owner}/{repo}`.
A "tick" is one pass of `github/tasks.py:run_watch` (task `github_pr_watch`), which runs `watch.run_once`; until ADR-1316 P9b `moved_target.run_once` ran after it, and until P9a `run_keeper` also ran `keeper.run_once` between them.
The class `keeper` below is the name of the request type (`quota.CALLER`), which the watch still sets (the moved-target check set it too until ADR-1316 P9b).

The identity of a row is named by a letter.

- **T**: the identity the task's operations use, the owner's account token or a company App installation token scoped to the repository.
- **M**: the merge account the hub names, a company App.
- **G**: the organization's App installation, for the approval gate.
- **C**: the CI controller's App installation token, not narrowed.
- **J**: an App JWT.
- **B**: the build rule's App, narrowed to Contents read.
- **O**: the task owner's own account token.

| ID | File | Function | API | Endpoint or query | Trigger | Frequency rule | Class | Answer used for | Freshness needed |
|---|---|---|---|---|---|---|---|---|---|
| B-001 | src/agent_runner/github/pullbatch.py | `Batch._ask` | GraphQL | `query BackgroundPulls` with the fields of note 1 | watch tick, first read of a repository in a round | 1 batch per tick x repositories x keys x ceil(pulls/50) (2 before P9a) | background, `keeper`, graphql, T | state, head, base, both branch tips, title and text | one tick of 120 s, early after `push` or `pull_request` |
| B-002 | src/agent_runner/github/pullbatch.py | `Batch._settle` | GraphQL | `BackgroundPulls` again for open pulls with `mergeable` UNKNOWN | watch round, after B-001 | up to 2 more per repository and key, after 1 s and 2 s | background, `keeper`, graphql, T | `mergeable` for the watch's conflict state | settled value of the current base tip |
| B-003 | src/agent_runner/github/pulls.py | `read_pull` | REST | `GET {r}/pulls/{n}` | watch tick, REST fallback of B-001 (notes 2 and 16) | per uncovered pull per round, 1 to 3; a due text only without a query's answer (17), none if the hub judged it (19) | background, `keeper`, core, T | open, merged, head, base, `mergeable` | one tick |
| B-004 | src/agent_runner/github/merge_base.py | `_tip` | REST | `GET {r}/git/ref/heads/{branch}` | watch tick, a base tip `watch._github_round` or `watch._text_round` reads (note 16), REST fallback of `pullbatch.ref` | at most 1 per such link and round, none when batched | background, `keeper`, core, T | the base tip the conflict is told on | one tick, `304` while unchanged (not counted) |
| B-005 | src/agent_runner/github/merge_base.py | `_merge_base` | REST | `GET {r}/compare/{base_tip}...{head}` | removed with the keeper (ADR-1316 P9a); was `keeper.read`, when a tip moved | per candidate per move of base or head | background, `keeper`, core, T | the merge base, so whether the branch is up to date | per base tip and head, immutable per SHA pair |
| B-006 | src/agent_runner/github/merge_base.py | `tree_files` | REST | `GET {r}/git/commits/{sha}` | removed with the keeper (ADR-1316 P9a); was `keeper.act`, `keeper.compute`, `keeper.recall`, `watch._paths` | 3 commits per candidate that left the quiet path | background, `keeper`, core, T | the tree of head, base tip and merge base for the 3-way merge | immutable per SHA |
| B-007 | src/agent_runner/github/merge_base.py | `tree_files` | REST | `GET {r}/git/trees/{tree}?recursive=1` | removed with the keeper (ADR-1316 P9a); was as B-006 | 3 trees per such candidate | background, `keeper`, core, T | file lists for the conflict and migration check | immutable per SHA |
| B-008 | src/agent_runner/github/merge_base.py | `blob` | REST | `GET {r}/git/blobs/{sha}` | removed with the keeper (ADR-1316 P9a); was `merge_base.fill`, `keeper_migrations.declared`, `rivals` | up to `BLOB_READS_CHEAP` 20, at most `MAX_BLOB_READS` 1000 | background, `keeper`, core, T | file contents both sides changed, migration declarations | immutable per SHA |
| B-009 | src/agent_runner/github/archives.py | `plain` | REST | `GET {r}/tarball/{sha}` with a redirect to codeload | removed with the keeper (ADR-1316 P9a); was `merge_base.fill`, more than 20 contents missing | once per commit and cache key, then kept on disk | background, `keeper`, core, T | contents of the base tip for the merge | immutable per SHA |
| B-010 | src/agent_runner/github/merge_base.py | `_contains` | REST | `GET {r}/compare/{merge_sha}...{head}` | removed with the keeper (ADR-1316 P9a); was `keeper._open`, `keeper._moved` | per leftover `merging` row or failed ref update | background, `keeper`, core, T | whether the branch holds the keeper's merge commit | current head |
| B-011 | src/agent_runner/github/keeper_migrations.py | `rivals` | REST | `GET {r}/pulls?state=open&base={base}` | removed with the keeper (ADR-1316 P9a); was `keeper.act`, branch adds an ID migration | pages up to `OTHERS_MAX_PAGES` 10 per such candidate | background, `keeper`, core, T | other open pulls for the ID tie-break | current open list at the round |
| B-012 | src/agent_runner/github/migration_numbers.py | `read_changes` | REST | `GET {r}/pulls/{n}/files` | removed from the background with the keeper (ADR-1316 P9a); was `rivals`, per other open pull on the base | up to 30 pages x other open pulls | background, `keeper`, core, T | migration IDs other pulls add | current heads of the other pulls |
| B-013 | src/agent_runner/github/keeper.py | `merge_commit` | REST | `GET {r}/git/commits/{head}` | removed with the keeper (ADR-1316 P9a); was the keeper's own merge (it renamed migrations) | once per merge | background, `keeper`, core, T | the head's tree as base of the new tree | immutable per SHA |
| B-014 | src/agent_runner/github/push.py | `workflows_between` | REST | `GET {r}/compare/{head}...{base_tip}` | removed from the background with the keeper (ADR-1316 P9a); was `keeper._write`, company App only | once per merge | background, `keeper`, core, T | whether the merge brings workflow files (token widening) | immutable per SHA pair |
| B-015 | src/agent_runner/github/commit.py | `upload_tree` | REST | `POST {r}/git/trees` and `POST {r}/git/blobs` WRITE | removed from the background with the keeper (ADR-1316 P9a); was the keeper's merge | 1 tree per merge, blobs only for non-text content | write method under `keeper`, core, T | the merged tree | not applicable |
| B-016 | src/agent_runner/github/keeper.py | `merge_commit` | REST | `POST {r}/git/commits` WRITE | removed with the keeper (ADR-1316 P9a); was the keeper's merge | once per merge | write method under `keeper`, core, T | the signed merge commit | not applicable |
| B-017 | src/agent_runner/github/keeper.py | `_merged` | REST | `PATCH {r}/git/refs/heads/{branch}` force false WRITE | removed with the keeper (ADR-1316 P9a); was the keeper's merge, under the session lock | once per merge | write method under `keeper`, core, T | moves the branch to the merge commit | not applicable |
| B-018 | src/agent_runner/github/keeper.py | `merge_note` | REST | `GET {r}/git/commits/{merge_sha}` | removed with the keeper (ADR-1316 P9a); was a late notice of a keeper merge | per untold merge row per round | background, `keeper`, core, T | migration note of the merge commit message | immutable per SHA |
| B-019 | src/agent_runner/github/pull_text.py | `contributing` | REST | `GET {r}/contents/{.github, then CONTRIBUTING path}?ref={base}` | `watch._rule_of`, base tip moved | the listing, then up to 3 paths per base, tip and cache key, `.github/` only if listed; none if the hub judged it (19) | background, `keeper`, core, T | the pull request text rule of the repository | per base tip |
| B-020 | src/agent_runner/github/pull_text.py | `markdown_only` | REST | `GET {r}/pulls/{n}/files` | `watch._text_round`, text key changed | per pull per change of head, title, text or rule; none for a text the hub judged itself (note 19) | background, `keeper`, core, T | whether the pull is Markdown-only (sections rule) | per head |
| B-021 | src/agent_runner/github/moved_target.py | `conflicted` | REST | `GET {r}/pulls/{n}` through `read_pull`, never batched | removed with ADR-1316 P9b (the hub decides); was the tick, session with a detected case not final | 1 to 3 per open pull of that session per tick | background, `keeper`, core, T | conflict or draft, so whether the turn end is a case | current `mergeable` |
| B-022 | src/agent_runner/github/automerge.py | `merged_now` | REST | `GET {r}/pulls/{n}` | watch round, attempt row without outcome | per unsettled attempt per round | background, `auto_merge`, core, M | whether the merge of the ordered head went through | current state |
| B-023 | src/agent_runner/github/automerge.py | none | - | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | - | - | - | - | - |
| B-024 | src/agent_runner/github/automerge.py | none | - | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | - | - | - | - | - |
| B-025 | src/agent_runner/github/automerge.py | none | - | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | - | - | - | - | - |
| B-026 | src/agent_runner/github/automerge.py | none | - | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | - | - | - | - | - |
| B-027 | src/agent_runner/github/automerge.py | none | - | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | - | - | - | - | - |
| B-028 | src/agent_runner/github/automerge.py | `dispatch` | REST | `GET {r}/pulls/{n}` | hub's answer orders `dispatch` | once per order | background, `auto_merge`, core, M | the head is still the ordered one | current head |
| B-029 | src/agent_runner/github/automerge.py | `dispatch` | REST | `POST {r}/actions/workflows/{workflow}/dispatches` WRITE | as B-028 | once per order | write method under `auto_merge`, core, M | starts the CI gate of the head | not applicable |
| B-030 | src/agent_runner/github/automerge.py | none | - | `automerge.ready` and `ready_rule.check` name no call site since WP-29b (#1939); the hub writes Ready | - | - | - | - | - |
| B-031 | src/agent_runner/github/automerge.py | none | - | `pull_update.TO_READY` names no call site since WP-29b (#1939); the hub's `prflow.ready` writes Ready (H-73) | - | - | - | - | - |
| B-032 | src/agent_runner/contexts/outcomes.py | `_read` | REST | `GET {r}/pulls/{n}` | `contexts` task, `ROUND_S` 300 s | at most `READS_PER_ROUND` 20 per round, a pull every `RECHECK` 15 min; none while the hub keeps it current (note 18) | background, `outcomes`, core, T | merged or closed, so the hub books the task completed | 15 minutes by the code's own rule |
| B-033 | src/agent_runner/contexts/obligations.py | `facts_of` | REST | `GET {r}/pulls/{n}` | outcomes round, hub answered `read_reviews` | once per merged pull the hub asks for; none while the hub keeps it current (note 18) | background, `outcomes`, core, T | merged head and base of the obligation | immutable after the merge |
| B-034 | src/agent_runner/github/approval_gate.py | `rule_of` | REST | `GET {r}` and `GET {r}/contents/{override}?ref={default}` | B-033 and each `judge_repo` of the gate | 2 per call; in the outcome round 2 per repository, identity and round (note 20) | as the caller, core, T or G | whether the base asks A38 reviews | per default-branch tip |
| B-035 | src/agent_runner/github/review_rule.py | `facts` | REST | the guard's review reads (note 6) | B-033, B-030 | once per call | as the caller, core, T or M | Review 1 and Review 2 of exactly the head | comments as of now |
| B-036 | src/agent_runner/github/approval_gate.py | `_open_numbers` | REST | `GET {r}/pulls`, up to 3 pages | gate sweep, `SWEEP_S` 600 s (note 4) | per repository an event named, per sweep | read, `other`, core, G | open pulls not judged within `REJUDGE_S` | 10 minutes, a fallback only |
| B-037 | src/agent_runner/github/approval_gate.py | `_open_numbers` | REST | `GET {r}/commits/{sha}/pulls` | gate round after an event, and `read_facts` | per commit event without known pull, 1 per judgment | read, `other`, core, G | the pull of a commit, and a shared head | current |
| B-038 | src/agent_runner/github/approval_gate.py | `read_facts` | REST | `GET {r}/pulls/{n}`, twice per judgment | gate round, `EVENT_MIN_S` 10 s after an event | 2 per judged pull | read, `other`, core, G | head, draft, mergeable, and the head unchanged after the reads | current head |
| B-039 | src/agent_runner/github/merge.py | `checks_of` | REST | `GET {r}/commits/{sha}/check-runs` paged, `GET {r}/commits/{sha}/status` | gate judgment | 1 or more pages plus 1 per judgment | read, `other`, core, G | all checks of the head green | current, ended by check events |
| B-040 | src/agent_runner/github/approval_gate.py | `required_of` | REST | `GET {r}/rules/branches/{base}`, up to 3 pages | gate judgment | 1 per judged pull | read, `other`, core, G | the checks the rulesets require | changes rarely |
| B-041 | src/agent_runner/github/merge.py | `statuses_of` | REST | `GET {r}/commits/{sha}/statuses` paged | gate `trusted_states` | 1 or more per judgment with policy checks | read, `other`, core, G | the newest status per context and its poster | current |
| B-042 | src/agent_runner/github/approval_gate.py | `changes_ci` | REST | `GET {r}/pulls/{n}/files`, up to 30 pages | gate judgment, base asks A38 | 1 or more per judged pull | read, `other`, core, G | whether the pull changes CI workflows | per head |
| B-043 | src/agent_runner/github/approval_gate.py | `reviews_sync` | REST, GraphQL | the guard's reads (note 7) | gate judgment, base asks A38 | once per judged pull | read, `other`, core and graphql, G | the A38 review rule and waiver on the head | current |
| B-044 | src/agent_runner/github/approval_gate.py | `assess_sync` | REST, GraphQL | `assess_pull` of the guard, read-only (note 7) | gate judgment, repository in `a38.inline` | once per judged pull | read, `other`, core and graphql, G | the guard's whole assessment against the current base | current |
| B-045 | src/agent_runner/github/approval_gate.py | `patterns_of` | REST | `GET {r}/actions/variables/{name}`, then the organization's | gate judgment, inline | 1 to 2 per judged pull | read, `other`, core, G | the attribution patterns of the guard | changes rarely |
| B-046 | src/agent_runner/github/approval_gate.py | `publish` | REST | `POST {r}/check-runs` WRITE | verdict new or changed, and `withdraw` | once per changed verdict and head | write, core, G | the check run `agent/approval` | not applicable |
| B-047 | src/agent_runner/github/approval_gate.py | `release` | REST | `GET {r}/actions/runs?head_sha&status=action_required&event=pull_request` | gate judgment, `release_held_runs` on | 1 per judged pull in a `guard_removed` repository | read, `other`, core, G | the runs GitHub holds for a fork | current |
| B-048 | src/agent_runner/github/approval_gate.py | `release` | REST | `POST {r}/actions/runs/{id}/approve` WRITE | as B-047 | per held run | write, core, G | releases a held first run | not applicable |
| B-049 | src/agent_runner/github/budgets.py | `read_apps` | REST | `GET /app` | task `github_budgets`: start, then `APPS_S` 3600 s | per App the daemon acted through, at most 20 | read, `other`, App's own gate, J | the webhook events the App sends (alarm) | hourly |
| B-050 | src/agent_runner/github/app.py | `mint` | REST | `POST /app/installations/{id}/access_tokens` WRITE | first use of a token key, and renewal | about hourly per App, installation, repository and permission set | App's own gate, J | the installation token of every App identity | token valid 1 h, margin 300 s |
| B-051 | src/agent_runner/github/app.py | `AppTokens.installation`, `_granted`, `first` | REST | `GET {r}/installation`, `GET /app/installations/{n}`, `GET /app/installations` | before a mint; the first also after a refused mint or a `404` of the repository | per repository per `INSTALLATION_TTL_S` 3600 s | App's own gate, J | installation ID and granted permissions | 1 h |
| B-052 | src/agent_runner/github/people.py | `operator_account_id` | REST | `GET /user` | first use on a platform device (`people` attribution; `keeper._person` until ADR-1316 P9a) | once per daemon start | read, `other`, core, operator token | whether the owner equals the committing account | static |
| B-053 | src/agent_runner/github/revoke.py | `revoke` | REST | `POST /credentials/revoke` WRITE, unauthenticated | owner disconnects GitHub (credential purge) | once per purged token this device minted | no identity | revokes the token | not applicable |
| B-054 | src/agent_runner/ci/github.py | `open_pulls_query` | GraphQL | `query CiOpenPulls` (note 3) | CI `poll`, every `poll_seconds` (default 60) | 1 per 100 open pulls per repository per poll, at most 10 | read, `ci`, graphql, C | open pulls, heads, draft, labels: start, supersede, close | one poll, and each change is an event |
| B-055 | src/agent_runner/ci/github.py | `AppGitHub.open_pulls` | REST | `GET {r}/pulls?state=open` | fallback of B-054 | up to `PULL_PAGES` 10 per repository per poll | read, `ci`, core, C | as B-054 | one poll |
| B-056 | src/agent_runner/ci/github.py | `AppGitHub.orders` | REST | `GET {r}/issues/comments?sort=created&direction=desc&per_page=100` | CI poll, `Controller._orders` | 1 per repository per poll | read, `ci`, core, C | the commands `/agent-ci run <sha>` | one poll, and `issue_comment` reports it |
| B-057 | src/agent_runner/ci/github.py | `AppGitHub.orders` | REST | `GET {r}/collaborators/{login}/permission` | a comment with the command | 1 per distinct command author per poll | read, `ci`, core, C | whether the author may start checks | at the time of the command |
| B-058 | src/agent_runner/ci/github.py | `read_file` | REST | `GET {r}/contents/.agent/ci.json?ref={base}` | `Controller._definition`, never for a start of ADR-4463 | per not-yet-followed pull handled per poll (note 5) | read, `ci`, core, C | which checks the base defines | per base tip, and `push` reports it |
| B-059 | src/agent_runner/ci/github.py | `AppGitHub.archive` | REST | `GET {r}/tarball/{sha}` | a check of a followed head is queued and the head has no archive, whoever ordered it | once per accepted head, again for a check queued after all ended | read, `ci`, core, C | the code the checks run on | immutable per SHA |
| B-060 | src/agent_runner/ci/github.py | `AppGitHub._first_review_posted` | REST | `GET {r}/issues/{n}/comments`, up to 10 pages | `_by_comments`, `_gate_outcome`, `_light` | per held head at most once per `poll_seconds` | read, `ci`, core, C | whether the defect-free Review 1 of the head is posted | one poll, and `issue_comment` reports it |
| B-061 | src/agent_runner/ci/github.py | `_author` | REST | `GET {r}/pulls/{n}` | B-060 with a candidate comment, and `gate_due` | 1 per such read | read, `ci`, core, C | the numeric ID of the pull's author | static per pull |
| B-062 | src/agent_runner/ci/github.py | `AppGitHub._first_review_posted` | REST | the guard's `check_comment` reads through `GuardApi` (note 6) | B-060, per candidate comment | per candidate comment of the author | read, `ci`, core, C | whether the guard counts the comment as Review 1 | current head |
| B-063 | src/agent_runner/ci/github.py | `AppGitHub.gate_started` | REST | `GET {r}/actions/workflows/{w}/runs?head_sha={sha}&per_page=1` | `_gate_outcome`, Review 1 exists | 2 workflows per ungated head per poll | read, `ci`, core, C | whether every light workflow started on the head | one poll, and `workflow_run` reports it |
| B-064 | src/agent_runner/ci/github.py | `AppGitHub.gate_due` | REST | `GET {r}/issues/{n}/comments`, for a draft `GET {r}/issues/{n}/events` | after B-063 said not started | per ungated head per poll | read, `ci`, core, C | the label `ci` after the comment, and which comment | one poll |
| B-065 | src/agent_runner/ci/github.py | `_gate_runs` | REST | `GET {r}/actions/workflows/ci-after-review-1.yml/runs?event&created&page` | `gate_due` | up to `COMMENT_PAGES` 10 pages per call | read, `ci`, core, C | whether the comment's gate run ended or never came | within `GATE_RUN_CREATED_S` 600 s |
| B-066 | src/agent_runner/ci/github.py | `AppGitHub.dispatch_gate` | REST | `POST {r}/actions/workflows/ci-after-review-1.yml/dispatches` WRITE | gate due | once per pull and head (ledger `gated`) | write, `ci`, core, C | starts the gate of the light checks | not applicable |
| B-067 | src/agent_runner/ci/github.py | `AppGitHub.light_workflows` | REST | `GET {r}/contents/.github/pr-guard.json` without `ref` (the default branch; until 2026-12-22 `GET {r}` first, note 15) | `Controller._light_of` | at most once per `poll_seconds` per repository | read, `ci`, core, C | which light workflows the controller dispatches itself | per default-branch tip |
| B-068 | src/agent_runner/ci/github.py | `AppGitHub.light_started` | REST | `GET {r}/actions/workflows/{w}/runs?head_sha&created&per_page=1` | `Controller._light` | per listed workflow per ungated head per poll | read, `ci`, core, C | whether the workflow has a run since Review 1 | one poll |
| B-069 | src/agent_runner/ci/github.py | `AppGitHub.workflow_inputs` | REST | `GET {r}/contents/.github/workflows/{w}?ref={sha}` | `_light`, before a dispatch | per workflow per head | read, `ci`, core, C | the inputs the workflow declares | immutable per SHA |
| B-070 | src/agent_runner/ci/github.py | `AppGitHub.head_of` | REST | `GET {r}/pulls/{n}` | right before each light dispatch | 1 per dispatch | read, `ci`, core, C | the head has not moved | seconds |
| B-071 | src/agent_runner/ci/github.py | `AppGitHub.dispatch_light` | REST | `POST {r}/actions/workflows/{w}/dispatches` WRITE | `_light` | once per workflow, pull and head | write, `ci`, core, C | starts a light workflow on the head branch | not applicable |
| B-072 | src/agent_runner/github/migration_numbers.py | `_file` | REST | `GET {r}/contents/.agent/migrations.json?ref={base}`, then `migration-ids.json` | `MigrationGate.poll` through `AppGitHub.series` | 1 to 2 per base branch per repository per poll | read, `ci`, core, C | the series the base declares | per base tip, `304` while unchanged |
| B-073 | src/agent_runner/github/migration_numbers.py | `read_listing` | REST | `GET {r}/contents/{dir}?ref={base}` | `MigrationGate._assess` through `AppGitHub.listing` | per base and series directory per poll while a pull touches it | read, `ci`, core, C | the numbers the base took | per base tip |
| B-074 | src/agent_runner/github/migration_numbers.py | `read_changes` | REST | `GET {r}/pulls/{n}/files` | `MigrationGate._follow` through `AppGitHub.changes` | once per head of every open pull on a declaring base | read, `ci`, core, C | the pull's migration files | per head |
| B-075 | src/agent_runner/ci/github.py | `AppGitHub.blob` | REST | `GET {r}/git/blobs/{sha}` | `MigrationGate._requires` | once per new ID migration and head | read, `ci`, core, C | the `-- requires:` lines | immutable per SHA |
| B-076 | src/agent_runner/github/migration_numbers.py | `read_released` | REST | `GET {r}/contents/{dir}/released.txt?ref={base}` | `MigrationGate._released` | once per poll and base, when a head renames in the series | read, `ci`, core, C | released migrations (repair of a duplicate) | per base tip |
| B-077 | src/agent_runner/ci/github.py | `AppGitHub.ahead` | REST | `GET {r}/compare/{base}...{head}?per_page=1` | `Controller._releases` | per release rule without an open pull per poll | read, `ci`, core, C | whether the head branch has commits the base lacks | one poll, and `push` reports it |
| B-078 | src/agent_runner/ci/github.py | `AppGitHub.open_release` | REST | `POST {r}/pulls` WRITE | B-077 says ahead | once per rule while none is open | write, `ci`, core, C | opens the release pull request | not applicable |
| B-079 | src/agent_runner/ci/github.py | `AppGitHub.status` | REST | `POST {r}/statuses/{sha}` WRITE | every shown state change of a check, and `agent/migrations` | per check and state change, where the repository reports statuses | write, `ci`, core, C | the result of a check on the head | not applicable |
| B-080 | src/agent_runner/ci/github.py | `AppGitHub.check_run` | REST | `POST {r}/check-runs`, `PATCH {r}/check-runs/{id}` WRITE | as B-079, where the repository reports check runs or one stands on the commit | per state change, two at a start; a lost one, and any of the name after a `403`, only once the hub answered (ADR-4550) | write, `ci`, core, C | the result as a check run | not applicable |
| B-081 | src/agent_runner/ci/github.py | `AppGitHub.app_slug` | REST | `GET /app` | controller start (`announce`), `ci/budgets.read_events` every `APPS_S` | 1 per hour plus starts | read, `ci`, App's own gate, J | the App's slug for the merge gate, and its webhook events | hourly |
| B-082 | src/agent_runner/ci/github.py | `AppGitHub.token` | REST | `POST /app/installations/{id}/access_tokens` WRITE (`app.mint`) | token within `TOKEN_MARGIN_S` of expiry | about 1 per installation per 55 minutes | App's own gate, J | the controller's installation token | 1 h |
| B-083 | src/agent_runner/ci/setup.py | `AppApi._request` | REST | `POST /app-manifests/{code}/conversions`, `GET /orgs/{org}`, `GET /app/installations` | operator command `setup` | once per setup | own `httpx` client, J or none | creates the App and reads its installations | not applicable |
| B-084 | src/agent_runner/central/buildrun.py | `AppReads._token` | REST | `GET {r}/installation`, `POST /app/installations/{id}/access_tokens` | a step of an ordered image build | once per step | own client, J | the read token for the rule's repository | per step |
| B-085 | src/agent_runner/central/buildrun.py | `AppReads.head` | REST | `GET {r}/branches/{branch}` | `central/builds.py`, steps of a build | 1 to 2 per step | own client, core, B | the branch head is still the ordered one | at the step |
| B-086 | src/agent_runner/central/buildrun.py | `AppReads.compare` | REST | `GET {r}/compare/{a}...{b}` | `central/builds.py`, head moved or tag check | 0 to 2 per step | own client, core, B | whether the built head is contained in the branch | at the step |
| B-087 | src/agent_runner/central/buildrun.py | `AppReads.contents` | REST | `GET {r}/contents/{path}?ref={sha}` | external image rule | 2 files per fetch step | own client, core, B | the recipe at the head | immutable per SHA |
| B-088 | src/agent_runner/central/buildrun.py | `AppReads.tarball` | REST | `GET {r}/tarball/{sha}` | step `fetch` | once per build | own client, core, B | the head archive for the build VM | immutable per SHA |
| B-089 | src/agent_runner/central/external.py | `Git.resolve`, `Git.fetch` | git | `git ls-remote <url> refs/tags/<tag>`, `git fetch --depth 1 <url> <commit>` | external image rule, step `fetch` | once per build | anonymous https, no API quota | the source at the pinned commit | at the step |
| B-090 | src/agent_runner/skills/fetch.py | `pin` | REST | `GET {r}/commits/{ref}` | start of a session with an organization skill source | 1 per start, retried after 5 s and 20 s | read, `other`, core, O | the commit the skill set is pinned to | at session start |
| B-091 | src/agent_runner/skills/fetch.py | `_take` | REST | `GET {r}/git/trees/{sha}?recursive=1` | B-090 named a commit not kept on disk | once per repository, SHA and manifest | read, `other`, core, O | the skill files of the commit | immutable per SHA |
| B-092 | src/agent_runner/skills/fetch.py | `blob` | REST | `GET {r}/git/blobs/{sha}` | as B-091 | per planned file, `BLOB_PARALLEL` 8 at once | read, `other`, core, O | the content of each skill file | immutable per SHA |
| B-093 | src/agent_runner/ci/build.py | `_tool` | web | `curl` of `https://github.com/{owner}/{tool}/releases/download/v{version}/...` | build of an external image rule, in the build VM | 2 pinned scanner archives per build | anonymous, no API budget | the two scanners of the image, checked by SHA-256 | pinned by version and digest |
| B-094 | src/agent_runner/ci/install.py | `_build` | git | `pip install` of `git+https://github.com/DFXswiss/agent@{commit}` (from `_source`) | operator command `install --source <commit>` | once per install of a program environment | anonymous, no API budget | the platform's own code at the commit | pinned by commit |
| B-095 | images/provision/install.sh | `install_runtime` | web | `curl` (through `fetch`) of a `<KEY>_tarball_url` on github.com releases | build of the golden image | once per image build, kept in the build cache | anonymous, no API budget | the pinned release archive of a further agent program | pinned by version and digest |
| B-096 | images/provision/install.sh | `fetch` | web | `curl` of a tag's source archive on github.com (line 252) | build of the golden image | once per image build, kept in the build cache | anonymous, no API budget | the pinned source of the speech tool the image builds | pinned by tag and digest |

Notes:

1. `BackgroundPulls` asks per pull: `number state merged mergeable headRefName headRefOid headRepository{nameWithOwner databaseId} headRef{target{oid}} baseRefName baseRefOid baseRef{target{oid}} title body changedFiles author{__typename}`.
2. The callers of `read_pull` in the tick are `watch._github_round`, `watch._hub_text` (`moved_target.conflicted` until ADR-1316 P9b, `keeper.read` and `keeper.watch` until P9a).
   `watch.run_once` names the pull requests of the first to the batch, and `watch._hub_text` names one with the hub's state while the hub asks for its title and text (`text_due`) once its identity is picked (note 16), so either is read with REST only as the fallback of B-001.
3. `CiOpenPulls` asks: `repository{databaseId pullRequests(states: OPEN, first: 100){pageInfo nodes{number fullDatabaseId title isDraft createdAt headRefName headRefOid baseRefName headRepository{databaseId} labels(first: 100)}}}`.
4. The approval gate (B-036 to B-048) sends nothing while it is switched off: its switch is the key `environments` of `src/agent_runner/github/approval-policy.json`.
   `approval_gate.run` also returns at once unless the device is a platform device with `APPROVAL_GATE=on` (`placed`).
5. `Controller._definition` is called from `_waiting_version`, `_followed` (line 2159) and `_accept` (line 2214); how often each runs for a pull that is already followed was not traced.
6. The review facts (`review_rule.read_sync`, `agent_cli.a38_review.check_comment`) read through `GuardApi`: `GET {r}/pulls/{n}`, `GET {r}/issues/{n}/comments`, `GET {r}/pulls/{n}/files`, `GET {r}/commits/{head}`, compare reads for covering heads, and `REVIEW.md` at the base.
7. The gate's guard reads (`reviews_sync`, `assess_sync`, `current_pull`) add: `GET {r}/git/ref/heads/{base}`, a compare for the merge base, `.github/pr-guard.json` and policy files at the base, `GET {r}/pulls/{n}/reviews`, `GET {r}/pulls/{n}/commits`, tree and blob reads, statuses, and a GraphQL query for review threads.
8. The device carries out no auto-merge attempt at this commit (WP-29a, RG-04).
   `github/automerge.py` has no merge call and no read for one, and its docstring says that the module merges nothing, so rows B-023 to B-027 name no call site.
   Their IDs stay so that no other row is renumbered.
9. `ready_rule.check`, which read `GET {r}` (the default branch), `GET {r}/issues/{n}/timeline` and the review facts of note 6, names no call site since WP-29b (#1939): the hub decides Ready from its own facts, so rows B-030 and B-031 name no call site; their IDs stay so that no other row is renumbered.
10. `moved_target.run_once`, which ran after `pullbatch.running` had ended until ADR-1316 P9b, never used the batch.
11. `approval_gate.py` sets no `quota.CALLER`, so its requests count as type `other` in the read lane.
12. Only `watch.run_once` builds a `pullbatch.Batch` since ADR-1316 P9a; until then `keeper.run_once` built a second one, so a pull in both was asked twice per tick.
13. A conflicting link the hub's reader does not cover costs only B-004 for its base tip, and that comes from the batch when B-001 answered (`pullbatch.ref`); a `304` of an unchanged ref is not counted.
14. Of the device-side auto-merge code, B-022 and B-028 to B-031 are live at this commit: `agent_hub/contexts/watch.py` still sets `auto_merge` on assignment items.
    The hub's own merge executor merges, and an attempt an older hub still orders is recorded as `outdated` with no GitHub read or write.
    Whether the hub still orders `ready` and `dispatch` in production was not measured.
15. 2026-12-22 (#2069): `AppGitHub.light_workflows` reads `.github/pr-guard.json` without `ref`, so GitHub answers the file of the default branch; the `GET {r}` that named the default branch before is gone.
    That read changed with every push and was counted on almost every poll; the file's read stays conditional (`304` while unchanged), so B-067 is one request per read instead of two.
16. ADR-2032 (#2442, hardened by #2326): `watch.run_once` names to its batch by repository only the links whose state it reads at GitHub.
    A covered link whose title and text the hub asks for names its pull request in `watch._hub_text` only once `watch._scope` picked its identity and its client exists, for that client's key and repository alone (`pullbatch.want`, `Batch.keyed`); a link whose identity is ruled out names nothing.
    Only the query of that key asks for such a number; a number named after that key's query of the round was sent is asked by a further query (note 17).
    The read of such a covered link's pull request (`watch._hub_text`, `pulls.read_pull` with `text`) is answered from B-001 only when the query holds it, the entry holds the title, the text and the changed file count, each in its form (`pullbatch.textual`), and its author is a user or a bot (`pullbatch.pull`, `pullbatch.AUTHORS`).
    Otherwise it is B-003, one `GET {r}/pulls/{n}` as before: a missing count would judge Markdown-only as false, and `pullbatch.rest` names every other author kind a `User`.
    The base tip of that judgement (`merge_base._tip` in `watch._text_round`) comes from B-001 whenever the query names the base branch, else from B-004.
    The text is the `body` the query answers, taken as it is, with an empty one given as `null` as `GET {r}/pulls/{n}` gives it (`pullbatch.rest`).
    A due covered link joins the query of its repository and key, 50 pulls per query (`MAX_PULLS`), and sends that query itself when it is the first read of that repository and key in the round; the asks again of B-002 include it while its `mergeable` is unknown and another read of that repository and key uses `mergeable` or needs its count (note 17).
17. ADR-2032 S11 (#3032): two causes of B-003 for a due text ended.
    The hub asks for a text again when a base tip moves, exactly while GitHub computes the merge state (`UNKNOWN`) and GraphQL answers a new head's `changedFiles` as 0.
    Such an entry is taken with its count named as unknown (`changed_files` None).
    A text judged before under the same head, base, rule, title and text needs no count and costs no request.
    A new one reads the count from the asks again of B-002, and from one `GET {r}/pulls/{n}` only when GitHub has still not settled it (`pulls.read_counted`).
    The links of a round run eight at a time, so most numbers were named after the round's first query and read with REST.
    They are now asked together by further `BackgroundPulls` queries, one at a time per repository and key (`pullbatch.Batch.late`).
18. ADR-2032 S11 (#3032): a pull request no watch item of the daemon covers is first asked of the hub by its name (`outcomes._hub_outcome`, `hubpull.outcome`).
    The route is `GET /v1/device/core-pulls/{owner}/{name}/{number}` with `session` and `operation`, the operation that opened the pull request.
    The hub answers its state, GitHub's time of a merge or close (`ended_at`), the head and the base from its reader's row, at most 120 s old, and B-032 and B-033 send nothing.
    Only a pull request of a repository the hub lists as a core one is named; every other one, and every `kept` false, is read at GitHub as before.
19. #3054: the hub judges the title and text of a covered pull request itself, in the facts it builds for auto-merge, and names that judgement in the watch assignment (`text_kept`, `agent_hub.contexts.watch_text`).
    A round then reports it under the hub's mark and sends nothing for the text: no B-001, B-003, B-019 or B-020 (`watch._hub_kept`).
    The hub does not ask for the text while its own build is outstanding, for a bounded time.
    The device still judges a broken text, whose notice needs the codes, and one the hub has no usable facts of.
    For such a text the assignment names the reader's count of the changed files of the head (`changed_files`), so `pulls.read_counted` sends nothing.
    Counted against the double (`test_watch_hub_text.py`): 3 `core` requests and 1 query per due text before, none now.
20. #3054: the outcome round reads the rule of a repository once for all merged pull requests whose facts the hub asks for (`obligations.Kept.rules`).
    An override that is not there answers `404`, which carries no ETag and is counted on every read.
    Counted against the double (`test_watch_hub_text.py`): 1 read of the override instead of 3 for three merged pull requests.
21. ADR-2032 S10 (#3054): a file or directory a repository does not have costs one counted `404` and one listing of its directory, then nothing while that directory stays the same (`github.absent`).
    A `404` carries no ETag, so each repeated read of a missing file was counted, once per poll, base branch and repository for the CI controller.
    It holds for B-034, B-058, B-067, B-069, B-072, B-073 and B-076.
    Counted in `tests/platform/runner/github/test_absent.py`: 7 reads of a missing file cost 2 requests instead of 7.
22. ADR-2032 S10 (#3054): while the hub offers the start of checks as an action (`ci_start_action`), no comment command starts anything, so the controller reads neither the comments nor the permissions of their authors (B-056 and B-057).
    The repository is seeding meanwhile: after the way back its first read marks every command written until then handled, so none applies later (`Controller._orders`).

## 3. Timers and constants

| Name | File | Value | What it paces |
|---|---|---|---|
| `TICK_S` | `github/events.py` (in `github/keeper.py` until ADR-1316 P9a) | 120 s | pause after a tick ends, before the watch runs again |
| `KEEPER_MIN_S` | `github/events.py` | 15 s | pause after a `push` or `pull_request` event before the early tick |
| `PULL_S` | `github/events.py` | 60 s | the feed is pulled at least this often (a hub call) |
| `LIVE_S` | `github/events.py` | 180 s | how long an owner's hook counts as live after a feed answer |
| `REFUSED_S` | `github/events.py` | 3600 s | back-off after the hub answers `403` |
| `MAX_PAGES` | `github/events.py` | 20 | feed pages per pull |
| `PARALLEL` | `github/watch.py` | 8 | link rounds of the watch at the same time |
| `LOCAL_MAX` | `github/watch.py` | 200 | pulls a task continues without a link |
| `REHAND_S` | `github/watch.py` | 600 s | a notice not taken is handed again |
| `MAX_PULLS` | `github/pullbatch.py` | 50 | pulls per `BackgroundPulls` query |
| `REREAD_DELAYS` | `github/pulls.py` | 1 s, 2 s | re-reads while `mergeable` is unknown |
| `BLOB_READS_CHEAP` | `github/merge_base.py` | 20 | blobs read one by one before the archive is taken (a session's `github.merge_base` only since ADR-1316 P9a) |
| `MAX_BLOB_READS` | `github/merge_base.py` | 1000 | blob reads per merge (as above) |
| `MAX_FILE_PAGES` | `github/migration_numbers.py` | 30 | pages of a pull's files |
| `ROUND_S` | `contexts/outcomes.py` | 300 s | outcome rounds |
| `RECHECK` | `contexts/outcomes.py` | 15 min | re-read of an open pull |
| `READS_PER_ROUND` | `contexts/outcomes.py` | 20 | GitHub reads per outcome round |
| `ENDED_RECHECK` | `contexts/outcomes.py` | 1 h | re-read of an open pull of an ended task |
| `ENDED_PER_ROUND` | `contexts/outcomes.py` | 5 | of these reads, those of pulls of ended tasks |
| `SWEEP_S` | `github/approval_gate.py` | 600 s | fallback sweep of the gate |
| `REJUDGE_S` | `github/approval_gate.py` | 3600 s | a judged head is judged again by a sweep |
| `EVENT_MIN_S` | `github/approval_gate.py` | 10 s | wait after the first event of a burst |
| `QUIET_S` | `github/approval_gate.py` | 60 s | defers `check_suite` events of a commit the gate just published on |
| `PERIOD_S` | `github/budgets.py` | 10 s | budget reports to the hub (a hub call) |
| `APPS_S` | `github/budgets.py` | 3600 s | `GET /app` of the daemon and of the CI controller |
| `TOKEN_MARGIN_S` | `github/app.py` | 300 s | a token is renewed this long before it expires |
| `INSTALLATION_TTL_S` | `github/app.py` | 3600 s | kept installation and permissions |
| `poll_seconds` | `ci/repos.py` | default 60, 15 to 3600 | the CI controller's poll |
| `TICK_S` | `ci/controller.py` | 10 s | the controller's advance tick (status writes, runner calls) |
| `PULL_PAGES` | `ci/github.py` | 10 | pages of open pulls, REST or GraphQL |
| `COMMENT_PAGES` | `ci/github.py` | 10 | pages of comments, issue events and gate runs |
| `ORDER_PAGE` | `ci/github.py` | 100 | newest repository comments read for commands |
| `RUNS_PAGE` | `ci/github.py` | 100 | gate runs per page |
| `GATE_RUN_CREATED_S` | `ci/github.py` | 600 s | window in which a comment's gate run is looked for |
| `ARCHIVE_MAX` | `ci/github.py` | 2 GiB | tarball size |
| `FRESH_REPO_S` | `github/quota.py` | 300 s | fresh window of a repository's kept answer (client core) |
| `FRESH_CHECKS_S` | `github/quota.py` | 60 s | fresh window of a commit's checks (client core) |
| `FRESH_LIVE_S` | `github/quota.py` | 600 s | both windows while the owner's hook is live |
| `BACKGROUND_KINDS` | `github/quota.py` | `keeper`, `outcomes`, `auto_merge` | which kinds wait at the background floor |
| `UNFRESH_KINDS` | `github/quota.py` | `github.merge` | the kind that always asks GitHub |
| `REQUEST_TIMEOUT_S` | `skills/fetch.py` | 30 s | one skill set read |
| `RETRY_DELAYS_S` | `skills/fetch.py` | 5 s, 20 s | waits before the second and third load of a skill set |

## 4. What already uses deliveries

Starts early after an event:

- `github/events.py:apply` answers "wake the tick" for `push` and `pull_request`, and `route` sets `Feed.keeper` (the name stays from the keeper).
  `keeper_pause` then waits `KEEPER_MIN_S` and the whole tick of `github_pr_watch` runs: the watch.
- `github/approval_gate.py:wake` is called from `events.route` for `pull_request`, `pull_request_review`, `issue_comment`, `check_suite`, `workflow_run` and `status`.
  The gate has no poll besides the `SWEEP_S` sweep, and it sends nothing while it is switched off (note 4).

Skips work after an event, through the response cache only:

- `events.apply` ends kept answers: `push` ends everything of the repository.
- Since 2026-12-23 (#2272) a `push` no longer ends the repository's own answer (`GET /repos/{r}`).
- `check_run` (`created`, `rerequested`, or `completed` without success), `check_suite`, `workflow_run` and `status` end the checks of their commit.
- While an owner's hook is live, the fresh windows of the repository and of the checks are `FRESH_LIVE_S` (600 s).
- No background loop skips a round because no event came: the tick always runs after `TICK_S`.

Takes no delivery at all:

- The CI controller (`ci/controller.py`), every row B-054 to B-082.
  Its docstring says "No GitHub Actions, no GitHub runner, no webhook (decision of 2026-11-30)".
- `contexts/outcomes.py` and `contexts/obligations.py`.
- `github/budgets.read_apps`, the central builds and `skills/fetch.py`.
- The watch uses an event only to start early: the event's content (which pull, which head) is not used to narrow the round.

## 5. Requests per hour

### What one tick sends, and why `keeper` was the largest type

The type `keeper` is set by the callers `watch._github_round`, `watch._hub_text`; until ADR-1316 P9b also `moved_target._github`, until P9a also `keeper.keep`.
So the counter `type="keeper"` is now the conflict watch alone.

Per tick of `github_pr_watch`, in this order:

1. The watch (`watch.run_once`) runs for every link the hub assigns plus up to 200 local links.
   - A link the hub's reader covers is read nowhere: its state is the hub's (ADR-1316 P3), and GitHub is read only for its title and text while the hub asks (`watch._hub_text`), from the round's `BackgroundPulls` query (B-001).
     - The query's entry is taken only when the entry holds the title, the text and the changed file count, and the author is a user or a bot, else that read is B-003; the link names its pull request only to the query of its identity's key (note 16), and an unsettled merge state costs no REST read by itself (note 17).
   - For the other links it sends one `BackgroundPulls` query per repository, cache key and 50 pulls (B-001), and up to two more while `mergeable` is unknown (B-002).
   - With the batch answered, a clean link costs no `core` request.
   - A base whose tip moved costs up to 4 `contents` reads per base and key (B-019), and a pull whose text key changed costs its files (B-020).
     - Neither is read for a text the hub judged itself (note 19).
     - The 4 are the listing of `.github` and up to 3 paths of `CONTRIBUTING.md`.
   - A link GitHub reports as conflicting costs its base tip (B-004), from the batch when it answered; no merge and no compare.
2. Until ADR-1316 P9b the moved-target check read `GET {r}/pulls/{n}` with REST, 1 to 3 times per pull, only for sessions with a detected case that was not final (B-021); the hub decides it now.

Until ADR-1316 P9a the branch keeper ran between them for every pull a task opened here plus the watch's links: a second `BackgroundPulls` query per repository and key (note 12), one compare (B-005) per candidate whose base tip or head moved, and for a candidate that was behind 3 commit and 3 tree reads (B-006, B-007), blobs or one tarball and the migration reads (B-008, B-011, B-012).
That is why `keeper` was the largest type:

- It was the only reader that ran for every open pull of every live task every 120 s, whether or not anything changed, early after every `push` and `pull_request` event, at most one tick per 15 s.
- Each move of a base branch invalidated the base tip of every candidate on it, so every candidate paid B-005 again, and every candidate that was behind paid the tree reads again unless its row said the tip was acted on.
- Session operations are counted under their own operation types and spread over many `type` labels, while the loops share `keeper`.
- After a restart `Memory.rules`, `Memory.texts` and the response cache are empty, so the first rounds read everything again.

### Formulas

P is the number of pulls in the round, R of repositories, K of cache keys, M of base moves per hour and T of ticks per hour.
T is 30 at `TICK_S` alone and at most 240 with events.

| Rows | Formula per hour |
|---|---|
| B-001 | T x R x K x ceil(P/50) GraphQL points, P the uncovered links and the due texts (T x 2 x ... until ADR-1316 P9a) |
| B-001, due texts | a due text counts only in the query of its identity's key and repository (note 16) |
| B-002 | up to 2 x R x K per tick with unknown `mergeable` |
| B-003, B-004 | 0 while the batch answers, else T x P x (1 to 3) and T x (conflicting uncovered links + judged texts) x 1 |
| B-005 to B-018 | 0 since ADR-1316 P9a (the keeper's compare, merge, migration reads and writes) |
| B-019, B-020 | M x up to 4 per base and key with a text the device judges, plus 1 per such pull whose text key changed (note 19) |
| B-021 | T x (1 to 3) x open pulls of sessions with a non-final case |
| B-022, B-028, B-029 | per attempt row without outcome or order of the hub, no timer |
| B-030, B-031 | 0 since WP-29b (#1939) (the device's Ready read and write) |
| B-032 | at most 12 rounds x 20 = 240, and each open pull at most 4; 0 for a pull the hub keeps current (note 18) |
| B-033 to B-035 | per merged pull the hub asks facts for; B-033 0 if the hub is current (18), B-034 per repository, identity, round (20) |
| B-036 to B-048 | 0 while the gate is switched off (note 4) |
| B-049, B-081 | 1 per App per hour, plus starts |
| B-050, B-051, B-082 | about 1 mint per token key per hour, 1 installation read per repository per hour |
| B-054, B-055 | 60 x repositories x ceil(open pulls/100) GraphQL points, REST only as fallback |
| B-056 | 60 x repositories, `304` while no new comment |
| B-058 | up to 60 x pulls not yet followed (note 5) |
| B-060 to B-065, B-068 | up to 60 x heads that wait for Review 1 or are not gated |
| B-067 | 60 x repositories (until 2026-12-22: 60 x 2 x repositories, note 15) |
| B-072, B-073 | 60 x (bases x 1 to 2 plus bases x series directories) per repository |
| B-074 to B-076 | once per head, and once per poll and base for `released.txt` |
| B-077 | 60 x release rules without an open pull |
| B-079, B-080 | per check state change |
| B-084 to B-089 | per build step |
| B-090 to B-092 | per session start with a skill source, tree and blobs once per commit |
| B-093 | 2 per external image build |
| B-094 | 1 git transfer per install of a program environment |
| B-095, B-096 | 1 each per golden image build |

### Measured numbers in the docs

- [ADR-798](../adr/798-github-limit-never-holds-up-work.md), "Measured consumers": "Runner log of one device for 09:00-09:59 UTC (from the task's brief): 226 keeper rounds, 136 commit phases, 67 bundles, 39 checkouts, 15 merge bases, 132 quota reports; about ten tasks open".
- ADR-798, estimate for 2026-12-08 08:00-09:00: "the rest and the keeper about 500 - some 5 400 counted requests".
- ADR-798, keeper per pull and round: "Counted requests before this decision: 0-2 (`304` while the base and the head did not move)".
- [ADR-809](../adr/809-github-quota-installation-cache-inline-merges-graphql-rounds.md), ten tasks for 20 minutes, counted `core` requests before and after:
  - `GET /repos/{r}/pulls/*` (keeper): 200, then 0.
  - `GET /repos/{r}/git/ref/heads/*` (keeper): 10, then 0.
  - `GET /repos/{r}/compare/*` (keeper, merge base after a move of the base): 100, then 100.
  - `POST /graphql`: 0, then 10.
- ADR-809: "Per hour: about 2 220 `core` requests before, 1 530 after, and 30 GraphQL points of 5 000 for the keeper's rounds".
- ADR-809 on the conflict watch: its rounds "add one point per tick, repository and key as well, about 60 together".
- ADR-809: the merge-base reads remain "because a merge base is not part of GitHub's GraphQL schema".
- [ADR-1051](../adr/1051-github-budget-shared-across-the-executors.md), measured hour: "6 750 counted requests in 35 minutes is about 11 550 an hour, some 8.6 per operation with the background work (the keeper, the conflict watch, the outcome reads) and the CI controller".
- ADR-1051, addendum of 2026-12-15: in 28 minutes the CI controller refused "1 088 reads of the definition, 248 of the migration series, 138 of the orders, 16 release compares".
- [ADR-1052](../adr/1052-one-read-token-per-installation-and-repository.md): "899 counted `core` requests in 20 minutes before, 372 after", for ten tasks through the App.
- [ADR-1937](../adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md), section 1: on 2026-12-21 one App installation "spent about 5 000 counted requests an hour in five hours in which one session operation used GitHub and no pull request of that organization changed".
- [github-events.md](../github-events.md): deliveries of seven days up to 2026-12-21, among them `push` 9 317, `pull_request` `synchronize` 7 616 and `issue_comment` `created` 5 424.
- [measurements/github-webhooks.md](../measurements/github-webhooks.md) holds hub-side latency and payload sizes only, no request counts per kind.

### Where the counts per kind live

- The runner daemon exports `agent_runner_github_requests_total{type,endpoint,outcome}`.
  - `type` is `keeper`, `outcomes`, `auto_merge`, `other` or an operation type.
  - `outcome` is `counted`, `not_modified`, `cached`, `fresh`, `coalesced` or `batched`.
- ADR-798's query is `topk(20, sum by (type, endpoint) (increase(agent_runner_github_requests_total{outcome="counted"}[1h])))`.
- The runner also exports `agent_runner_github_session_requests_total{session}`.
- Per `account` and `resource` it exports `agent_runner_github_rate_limit`, `agent_runner_github_rate_remaining` and `agent_runner_github_rate_reset_timestamp_seconds`.
- It exports `agent_runner_github_fallback_reads_total{endpoint}` and `agent_runner_github_webhook_total{what}`.
- The hub's `hub.github_budget_count` holds counts per identity, resource and minute by lane only: `counted_write`, `counted_read` and `counted_background`.
- The hub's `hub.github_budget_window` holds the sessions per window.
- The CI controller exports only `agent_ci_github_errors_total{call}`.
  Its requests are not in `agent_runner_github_requests_total`, because its client is built without the daemon's meter.
  Amended on 2026-12-22: S0 (#2065) gives all the controller's clients its one meter (`ci.github.AppGitHub.meter`, beside its one response cache `AppGitHub.cache`), which lasts as long as the controller, and its textfile writes `agent_ci_github_requests_total{type,endpoint,outcome}` with the runner's outcomes (`counted`, `not_modified`, `cached`, `fresh`, ...).
  The central builds count into the daemon's meter as `type="central_build"`, and every request of a `GitHubClient` GitHub answers but a `304` - tarball downloads and Git fetches included - also counts by whether its owner's webhooks are live (`agent_runner_github_owner_requests_total{type,hooked}`); the anonymous Git fetch of an external build rule, the installer and `web.request` stay outside.
  That split by the owner's hook is not F11, which counts by the anchor's scope (below): `hooked="yes"` also holds reads for repositories of hooked owners outside the scope, and `hooked="no"` also holds reads for listed repositories whose owner has no live hook; the split by the scope is measured on the hub with S11.

The hub's counts per lane, resource and identity for one hour:

```sql
SELECT identity, resource, date_trunc('hour', minute) AS hour,
       sum(counted_write) AS write, sum(counted_read) AS read, sum(counted_background) AS background
FROM hub.github_budget_count
WHERE minute >= now() - interval '24 hours'
GROUP BY identity, resource, date_trunc('hour', minute)
ORDER BY hour, identity, resource;
```

Needs a production figure:

- The split of `type="keeper"` by endpoint: `sum by (endpoint, outcome) (increase(agent_runner_github_requests_total{type="keeper"}[1h]))`.
- The same query for `type="outcomes"`, `type="auto_merge"` and `type="other"`.
- The CI controller's requests: the SQL above for `identity = 'installation:<id>'`, minus the daemons' share from the metric; there is no counter per call.
- The central builds have no counter at all: own client, no meter, and no budget report was found.
  Amended on 2026-12-22: after S0 both are queries of section 11 of the plan (F2 and the central builds).
- P, R, K, M and the number of ticks per hour cannot be derived from the code.

## 6. Packages of runner-coordination-inventory.md

The packages are those of [runner-coordination-inventory.md](../runner-coordination-inventory.md).

| Rows | Package | What the document says |
|---|---|---|
| B-001, B-002 (`pullbatch.py`) | P9 | listed with P9; the watch's reads of uncovered links and of due texts of covered ones use them |
| B-003, B-004 (`pulls.py`, `merge_base.py`) | none by module | counted as `execution:session`, reached through P3 |
| B-005 to B-018 (`keeper.py`, `keeper_migrations.py` and the session helpers they called) | P9a, done | the background use left with the keeper (#1965); the session commits (D-4) |
| the watch's callers of B-001 to B-004 in `watch.py` | P3 | the state comes from the hub's reader of ADR-1137 |
| B-019, B-020 (`pull_text.py`) | P7 | the text rule runs on the hub |
| B-021 (`moved_target.py`) | P9b, done | removed (#1970): the guest applies the rule the hub sends (D-5) and the hub decides |
| B-022, B-028 to B-031 (`automerge.py`) | P5 (module), P6 (route) | facts already on the hub, Ready and dispatch move with P6 |
| B-023 to B-027 (`automerge.py`) | none | removed from the code by WP-29a (RG-04) |
| B-032, B-033 (`outcomes.py`, `obligations.py`) | P8 | from the hub's state of merged pulls |
| B-034, B-036 to B-038, B-040, B-042 to B-048 (`approval_gate.py`) | P10 | a job in the hub, which waits for D-1 for check runs |
| B-035, B-039, B-041 (`review_rule.py`, `merge.py`) | none by module | session modules, and the gate's use goes with P10 |
| B-049 (`budgets.read_apps`) | P12 | leftovers |
| the event feed (`events.py`, no GitHub request) | P12 | leftovers |
| B-050, B-051 (`app.py`) | credential | moves with ADR-538, not with ADR-1316 |
| B-052 (`people.py`), B-053 (`revoke.py`) | none by module | the step `github_revoke` is `credential` |
| B-054 to B-071, B-075, B-077 to B-082 (`ci/github.py`) | P11a | to the hub, which waits for D-1 for statuses, check runs and dispatches |
| B-072 to B-074, B-076 (`migration_numbers.py` through the CI controller) | P11a | through `ci/migrations.py`, the status `agent/migrations` |
| B-083 (`ci/setup.py`) | P11a | listed |
| B-084 to B-089 (`central/*`) | credential | the step `central_builds`, not a GitHub caller in that document's table |
| B-090 to B-092 (`skills/fetch.py`) | `execution:session` | stays on the device |
| B-093 (`ci/build.py`) | `execution:CI` | the build command of a CI VM |
| B-094 (`ci/install.py`) | none by module | an operator command, not a GitHub caller in that document's table |
| B-095, B-096 (`images/provision/install.sh`) | none | the image build is outside that inventory |

The CI job queue is P11b and sends no GitHub request of its own in this part.
P1 and P2 are done and have no rows here.
P4 (notices) sends no GitHub request.
[github-events.md](../github-events.md), "What still asks GitHub on a timer", already maps the CI poll to P11a, the watch and the moved-target check to P9, and outcomes to P8.

## 7. Writes

| ID | Write | Who |
|---|---|---|
| B-015 | `POST {r}/git/trees`, `POST {r}/git/blobs` | the keeper's merge, removed with ADR-1316 P9a |
| B-016 | `POST {r}/git/commits`, the signed merge commit | the keeper's merge, removed with ADR-1316 P9a |
| B-017 | `PATCH {r}/git/refs/heads/{branch}` | the keeper's merge, removed with ADR-1316 P9a |
| B-029 | `POST {r}/actions/workflows/{w}/dispatches` | the device's auto-merge, gate dispatch |
| B-031 | GraphQL mutation `TO_READY` | the device's auto-merge, Ready; names no call site since WP-29b (#1939), the hub writes Ready |
| B-046 | `POST {r}/check-runs` (`agent/approval`) | the approval gate, while its switch is on |
| B-048 | `POST {r}/actions/runs/{id}/approve` | the approval gate, while its switch is on |
| B-050, B-082, B-084 | `POST /app/installations/{id}/access_tokens` | token mints with an App JWT |
| B-053 | `POST /credentials/revoke` | disconnect of a GitHub connection |
| B-066 | `POST {r}/actions/workflows/ci-after-review-1.yml/dispatches` | the CI controller, gate |
| B-071 | `POST {r}/actions/workflows/{w}/dispatches` | the CI controller, light checks |
| B-078 | `POST {r}/pulls` | the CI controller, release pull request |
| B-079 | `POST {r}/statuses/{sha}` | the CI controller, check results and `agent/migrations` |
| B-080 | `POST {r}/check-runs`, `PATCH {r}/check-runs/{id}` | the CI controller, check results |
| B-083 | `POST /app-manifests/{code}/conversions` | the operator's setup |

No label write exists in this part.
The label `ci` is set by `comments.label_first`, a session operation, which the coordination inventory assigns to P11a.

## 8. Verdict per row

The verdicts are those of [ADR-2032](../adr/2032-webhook-deliveries-replace-github-reads.md) section 3.3, and the events and payload fields are those of [webhook-facts.md](webhook-facts.md).
The packages are the work packages S0 to S12 of the ADR's section 9.

The verdict codes:

- `a`: replaced completely, the fact comes from stored deliveries and this call site's request is removed.
- `b`: replaced except for a read of the hub's synchronizer on a stated interval or at a stated trigger.
- `c-event`: computed by GitHub and carried by no delivery, read once by the hub after a delivery says its inputs changed.
- `c-key`: carried by no delivery and immutable per key, read once per key and kept.
- `c-content`: a content transfer, which stays.
- `c-token`: a token or identity exchange, which stays.
- `write`: a write at GitHub, which stays and is confirmed by its own delivery.
- `none`: no code reaches this call site at this commit.

A verdict never rests on the position of a switch: the rows of the approval gate carry the verdict they have while the gate sends requests.

| ID | Verdict | Fact comes from | Read that remains | Package |
|---|---|---|---|---|
| B-001 | `a + c-event` | `pull_request` every action for the pull, `push` for the branch tips | the hub's batched merge-state read per pair of head and base commit | S11 |
| B-002 | `c-event` | the hub's mirror of the merge state | one batched read per pair of head and base commit after a `push` | S11 |
| B-003 | `a + c-event` | `pull_request` every action | the hub's merge-state read per pair of head and base commit | S11 |
| B-004 | `a` | `push`, the only event that carries a branch head | none | S11 |
| B-005 | `a + c-key` | the commit lists of `push` to the base and to the head | the kept compare per pair of commits, by the rule of note V-1 | S11 |
| B-006 | `c-content` | no delivery, the commit object names the tree of the merge | the read, only for a pull the mirror shows as conflicting or behind | - |
| B-007 | `c-content` | no delivery, the tree lists the files of the merge | the read, only for a pull the mirror shows as conflicting or behind | - |
| B-008 | `c-content` | no delivery, file contents of the merge | the read, at most 20 blobs per merge before the archive | - |
| B-009 | `c-content` | no delivery, the archive of the base tip | one tarball per commit, kept on disk | - |
| B-010 | `a` | `push` to the head branch, the echo of the keeper's own ref update (the row was removed with the keeper, ADR-1316 P9a) | none | S11 |
| B-011 | `a` | `pull_request` every action (state and base ref) | none | S11 |
| B-012 | `c-key` | the hub's kept file list per head and base | one read per head and base, kept | S6 |
| B-013 | `c-content` | no delivery, the head's tree as base of the new tree | the read, once per merge | - |
| B-014 | `c-key` | the hub's kept compare per pair of commits | one compare per pair of commits, kept | S6 |
| B-015 | `write` | its effect shows in the commit and the `push` that follow | the write | - |
| B-016 | `write` | its effect shows in the `push` of the ref update | the write | - |
| B-017 | `write` | `push` to the head branch confirms it | the write | - |
| B-018 | `c-key` | the hub's kept commit per SHA | one read per commit, kept | S6 |
| B-019 | `c-event` | `push` to the base that names the path | one read per such `push`, the parsed rule kept | S6 |
| B-020 | `c-key` | the hub's kept file list per head and base | one read per head and base, kept | S6 |
| B-021 | `a + c-event` | `pull_request` every action (state and draft) | the hub's merge-state read per pair of head and base commit | S11 |
| B-022 | `a` | `pull_request` `closed` with `merged` and `merge_commit_sha` | none | S11 |
| B-023 | `none` | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | none | - |
| B-024 | `none` | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | none | - |
| B-025 | `none` | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | none | - |
| B-026 | `none` | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | none | - |
| B-027 | `none` | removed from the code by WP-29a (RG-04): the device sends no merge and reads nothing for one | none | - |
| B-028 | `a` | `pull_request` `synchronize` and `opened` (the head) | none | S11 |
| B-029 | `write` | `workflow_run` `requested` confirms it | the write | - |
| B-030 | `a + c-key` | `pull_request` actions with their sender, `issue_comment`, `repository` | kept files and compares; the import reads the timeline of every open pull request once | S11 |
| B-031 | `write` | `pull_request` `ready_for_review` confirms it | the write | - |
| B-032 | `a` | `pull_request` `closed` with `merged`, `merged_by`, `merge_commit_sha` | none | S11 |
| B-033 | `a` | `pull_request` `closed` with the head and the base | none | S11 |
| B-034 | `a + c-event` | `repository` for the default branch, `push` that names the override path | one read of the override per such `push`, the parsed rule kept | S11 |
| B-035 | `a + c-key + c-event` | `issue_comment`, `pull_request`, `push` that names `REVIEW.md` | kept files, commit, compares, parsed rules; the import parses the comments of every open pull request once | S11 |
| B-036 | `a` | `pull_request` every action | none | S11 |
| B-037 | `a` | `pull_request` (the head of each open pull) | none | S11 |
| B-038 | `a + c-event` | `pull_request` every action | the hub's merge-state read per pair of head and base commit | S11 |
| B-039 | `a (conditional)` | `check_run`, `check_suite`, `status` | stays until the comparison of S4 shows V1 of webhook-facts.md holds | S11 |
| B-040 | `c-event` | `repository_ruleset`, `branch_protection_rule`, `branch_protection_configuration` | one read of the hub after each such event, kept | S6 |
| B-041 | `a (conditional)` | `status` with its `sender` | stays until the comparison of S4 shows the sender equals the creator (F9) | S11 |
| B-042 | `c-key` | the hub's kept file list per head and base | one read per head and base, kept | S6 |
| B-043 | `a + c-key + c-event` | the facts of B-035, `pull_request_review`, `pull_request_review_thread` | the kept reads of B-035 | S11 |
| B-044 | `a + c-key + c-event` | the facts of B-035 and B-043 | the kept reads of B-035, and the kept trees and blobs per commit | S11 |
| B-045 | `c-event` | no delivery carries or announces an Actions variable | one read of the hub per judgment, kept at most 300 seconds | S6 |
| B-046 | `write` | `check_run` `created` confirms it | the write | - |
| B-047 | `a` | `workflow_run` `requested` with its status and `head_sha` | none | S11 |
| B-048 | `write` | `workflow_run` confirms it | the write | - |
| B-049 | `b` | `installation` carries the App's events and permissions of an installation | one read per hour stays with the hub | S5 |
| B-050 | `c-token` | no delivery, a token is issued | one exchange per token lifetime | - |
| B-051 | `b` | `installation`, `installation_repositories` | one reconciliation read of the hub per hour | S5 |
| B-052 | `c-token` | no delivery, the identity of a token | one read per daemon start | - |
| B-053 | `c-token` | no delivery, the revocation of a token | the call, once per disconnected token | - |
| B-054 | `a` | `pull_request` every action (state, head, base, draft, labels, title) | none | S10 |
| B-055 | `a` | `pull_request` every action | none | S10 |
| B-056 | `a` | `issue_comment` `created`, the command parsed at projection | the import parses the comments of every open pull request once | S10 |
| B-057 | `b` | `member`, `team`, `membership`, `organization` report direct grants only; the effective permission is read | one read at the command's `issue_comment` delivery, never a kept answer | S10 |
| B-058 | `c-event` | `push` to the base that names `.agent/ci.json` | one read per such `push`, the parsed definition kept | S10 |
| B-059 | `c-content` | no delivery, the code the checks run on | one tarball per accepted head, again for a check queued after all ended | - |
| B-060 | `a` | `issue_comment`, the A38 review record parsed at projection | the import parses the comments of every open pull request once | S10 |
| B-061 | `a` | `pull_request` `opened` with the author's ID | none | S10 |
| B-062 | `a + c-key` | `issue_comment`, `pull_request` | kept commit and compares; the import parses the comments of every open pull request once | S10 |
| B-063 | `a` | `workflow_run` with `head_sha` and the workflow's path | none | S10 |
| B-064 | `a` | `issue_comment`, `pull_request` `labeled` with its time | the import, once per open pull request, as notes V-3 and V-4 say | S10 |
| B-065 | `a` | `workflow_run` with its event, name, status and creation time | none | S10 |
| B-066 | `write` | `workflow_run` `requested` confirms it | the write | - |
| B-067 | `c-event` (until 2026-12-22 `a + c-event`, note 15) | `push` that names `pr-guard.json` | one read per such `push`, the parsed list kept | S10 |
| B-068 | `a` | `workflow_run` with `head_sha` and its creation time | none | S10 |
| B-069 | `c-key` | the hub's kept inputs per workflow file and commit | one read per workflow and head commit, the parsed inputs kept | S10 |
| B-070 | `a` | `pull_request` `synchronize` (the head) | none | S10 |
| B-071 | `write` | `workflow_run` `requested` confirms it | the write | - |
| B-072 | `c-event` | `push` to the base that names the declaration files | one read per such `push`, the parsed series kept | S10 |
| B-073 | `c-event` | `push` to the base that names a path below the series directory | one read per such `push`, the names kept | S10 |
| B-074 | `c-key` | the hub's kept file list per head and base | one read per head and base, kept | S10 |
| B-075 | `c-key` | the hub's kept requirement lines per blob | one read per new ID migration and blob, the parsed lines kept | S10 |
| B-076 | `c-event` | `push` to the base that names `released.txt` | one read per such `push`, the parsed list kept | S10 |
| B-077 | `a + c-key` | the commit lists of `push` to the release head and base | the kept compare per pair of commits, by the rule of note V-1 | S10 |
| B-078 | `write` | `pull_request` `opened` confirms it | the write | - |
| B-079 | `write` | `status` confirms it | the write | - |
| B-080 | `write` | `check_run` `created` and `completed` confirm it | the write | - |
| B-081 | `b` | `installation` carries the App's events and permissions of an installation | one read per hour stays with the hub | S5 |
| B-082 | `c-token` | no delivery, a token is issued | one exchange per token lifetime | - |
| B-083 | `c-token + b` | no delivery for the manifest exchange, `installation` for the installations | the operator's setup calls, once per setup | - |
| B-084 | `c-token` | no delivery, a token is issued | one exchange per build step | - |
| B-085 | `a` | `push` for the branch head | none | S8 |
| B-086 | `a + c-key` | the commit lists of `push` to the branch | the kept compare per pair of commits, by the rule of note V-1 | S8 |
| B-087 | `c-content` | no delivery, the recipe files of the build | the read, 2 files per fetch step | - |
| B-088 | `c-content` | no delivery, the head archive of the build | one tarball per build | - |
| B-089 | `c-content` | no delivery, the source of an external image | the git transfer, once per build | - |
| B-090 | `c-token` | no delivery proves that the owner's own token reads the commit | one read per session start with a skill source | - |
| B-091 | `c-content` | no delivery, the tree of the skill set | one read per commit not kept on disk | - |
| B-092 | `c-content` | no delivery, the skill files | one read per file of a commit not kept on disk | - |
| B-093 | `c-content` | no delivery, two pinned release archives | the download, 2 per external image build | - |
| B-094 | `c-content` | no delivery, the platform's own source at a commit | the git transfer, once per install | - |
| B-095 | `c-content` | no delivery, a pinned release archive | the download, once per golden image build | - |
| B-096 | `c-content` | no delivery, a pinned source archive | the download, once per golden image build | - |

Notes on the verdicts:

- V-1 (B-005, B-077, B-086): membership of the base tip in the head's known commits proves not behind; every other case, a count and each new branch's first decision use the kept compare.
- V-2 (B-001 to B-021): a pull request whose repository belongs to an owner without a hook, such as a person's fork, sends no delivery, so the watch's reads of it stay as they are (the keeper's too until ADR-1316 P9a).
  The same holds for a repository of a hooked owner that is outside the anchor's scope (the plan's section 5.4).
  The share of such reads is production figure F11, the background lane's requests by repository in the anchor's scope or not.
- V-3 (B-030, B-064): the import reads the timeline of every open pull request once.
- V-4 (B-035, B-056, B-060, B-062, B-064): the import parses the comments of every open pull request once.
- V-5 (B-036 to B-038, B-040, B-042 to B-048): the approval gate sends nothing while it is switched off (`src/agent_runner/github/approval-policy.json`, key `environments`, and the device setting `APPROVAL_GATE`).
- V-6: no row of this part is a tip read that guards a forced ref update, so none carries `c-guard`; the keeper's ref update B-017 sent `force: false` until it was removed with ADR-1316 P9a, and the fork sync is a session operation.

### Rows that needed judgement

- B-006 to B-009 and B-013: content, so they stayed and carried no package; their trigger would have changed with S11 from the tick to a pull the mirror shows as conflicting or behind, and they were removed with the keeper (ADR-1316 P9a).
- B-010: a compare by its endpoint, but it only asked whether the keeper's own ref update arrived, which the `push` echo of that write answers, so `a`; removed with the keeper (ADR-1316 P9a).
- B-018: the `push` payload carries commit messages, but a capped or missing `push` would lose the note, so the nearest rule was a commit read for a fact, `c-key`; removed with the keeper (ADR-1316 P9a).
- B-030, B-034 and B-067: `GET {r}` is read only for the default branch, which the `repository` event carries, so that part is `a`.
  2026-12-22: B-067 no longer reads `GET {r}` (note 15); its file read without `ref` stays `c-event`.
- B-036 to B-038, B-040 and B-042 to B-048: the approval gate sends nothing while it is switched off (note V-5), but each row carries the verdict it has while the gate sends requests.
- B-040 and B-042: their only change is a kept read by event or by key at the hub, so S6 like B-012 and B-019.
- B-044: the guard's assessment reads trees and blobs only for facts of the head, so `c-key` and not `c-content`.
- B-039: `checks_of` and `app_runs_of` read check runs and check suites that other Apps created, so `a (conditional)` on V1 of webhook-facts.md; the read stays until the comparison of S4 shows it holds.
- B-041: `statuses_of` keeps the `creator` of each status and the merge gate trusts it (`status.creator == login`), while the `status` payload has `sender` and no `creator`, so `a (conditional)` on F9.
- B-039 and B-041 are helpers of `github.merge` that the approval gate reuses; no auto-merge attempt of the device reaches them.
- B-045: an Actions variable is carried by no delivery and no event announces its change, so no rule fits; the nearest is `c-event` with a kept answer of at most 300 seconds.
- B-053: a `POST`, but it is a token revocation, so it follows the rule for token exchanges and identity and is `c-token`, not `write`.
- B-093 to B-096: downloads from GitHub's web and release hosts, anonymous and outside every API budget, so `c-content` and no package.
- B-062: the guard's check of a comment also reads the head commit and compares for covering heads, so `c-key` beside the facts from deliveries.
- B-069: contents at a commit, not at a branch head, so immutable per key and `c-key` instead of `c-event`.
- B-075: a blob, but read only for the fact of its requirement lines and immutable per blob, so `c-key` instead of `c-content`.
- B-083: an operator command with a manifest exchange and one installation read; it stays as it is and carries no package.
- B-085 and B-086: facts of the central builds, not transfers, so they take the mirror with the build heads of S8.
- B-090: the branch tip alone would be `a`, but the read also proves that the task owner's own connection reads the commit, so it stays as an identity read, `c-token`.

### Rows that end with the records

Amended on 2026-12-24 (#2403): with the switch `records_decide` of [pull-request-records.md](../pull-request-records.md) on, the rows below end; a row ends only where the code on develop proves it or that concept names its replacement, and every other row stays.
A row that ends gets no new work in any package; its verdict and package above stay as the record of what held.

- B-035: ends; `review_rule.facts` takes the hub's records first.
- B-028, B-029: end for a pull request in the records' scope; the hub orders no start of the CI gate there (`automerge.store`, `_facts`).
- B-060 to B-071: end; the CI controller returns before them on a Review 1 record (`BY_RECORD`), and the hub's job `ci_dispatch` starts the light checks.
- B-043, B-044: end in part; only the selection of the review comments and of the local CI report ends.
- B-056, B-057: continue in S10; the controller reads the comments and the permissions of their authors before it discards a command while `ci_start_action` is on (`ci/controller.py`, `_orders`).
  They end only on the condition that the controller stops reading the commands.

### Counts

- `a`: 21 rows.
- `a (conditional)`: 2 rows.
- `a + c-event`: 5 rows (until 2026-12-22 6, with B-067, note 15).
- `a + c-key`: 5 rows.
- `a + c-key + c-event`: 3 rows.
- `c-event`: 9 rows (until 2026-12-22 8, without B-067, note 15).
- `c-key`: 8 rows.
- `c-content`: 15 rows.
- `c-token`: 6 rows.
- `c-token + b`: 1 row.
- `b`: 4 rows.
- `write`: 12 rows.
- `none`: 5 rows.
- All: 96 rows.

### Rows per package

- S5: B-049, B-051, B-081 (3 rows).
- S6: B-012, B-014, B-018 to B-020, B-040, B-042, B-045 (8 rows).
- S8: B-085, B-086 (2 rows).
- S10: B-054 to B-058, B-060 to B-065, B-067 to B-070, B-072 to B-077 (21 rows).
- S11: B-001 to B-005, B-010, B-011, B-021, B-022, B-028, B-030, B-032 to B-039, B-041, B-043, B-044, B-047 (23 rows).
- `-`, rows that stay without a package: B-006 to B-009, B-013, B-015 to B-017, B-029, B-031, B-046, B-048, B-050, B-052, B-053, B-059, B-066, B-071, B-078 to B-080, B-082 to B-084, B-087 to B-096 (34 rows).
- `-`, rows with the verdict `none`: B-023 to B-027 (5 rows).

### Rows by kind for the saving

Every row is in exactly one group.

- (i) The watch's GraphQL batches (the keeper's too until ADR-1316 P9a): B-001, B-002 (2 rows).
- (ii) The other reads of the background rounds (watch, moved target, outcomes, obligations, auto-merge orders; the keeper until ADR-1316 P9a, whose rows B-005, B-010 to B-012, B-014 and B-018 name no call site of the background work since): B-003 to B-005, B-010 to B-012, B-014, B-018 to B-022, B-028, B-030, B-032 to B-035 (18 rows).
  `migration_numbers.read_changes` and `push.workflows_between` of those keeper rows still serve session operations.
- (iii) No call site at this commit, so no saving: B-023 to B-027 (5 rows).
- (iv) The approval gate: B-036 to B-045, B-047 (11 rows).
- (v) The CI controller's poll reads, B-054 to B-077 except content (B-059) and writes (B-066, B-071): B-054 to B-058, B-060 to B-065, B-067 to B-070, B-072 to B-077 (21 rows).
- (vi) Content and transfers: B-006 to B-009, B-013, B-059, B-093 to B-096 (10 rows).
- (vii) Tokens and identity: B-049 to B-053, B-081 to B-083 (8 rows).
- (viii) Writes: B-015 to B-017, B-029, B-031, B-046, B-048, B-066, B-071, B-078 to B-080 (12 rows).
- (ix) Central builds and skills: B-084 to B-092 (9 rows).

### Per loop after the plan

- Branch keeper: gone with ADR-1316 P9a (#1965), before this plan ended its tick; its GraphQL batch, its compare per moved base and pull (note V-1), its git reads and its 3 writes per merge ended with it.
  The plan had kept the compare per pair of commits and, per pull the mirror shows as conflicting or with a migration finding, up to 6 git reads plus blobs or one tarball.
- Conflict watch: every request of its round ends; the hub keeps one `contents` read per `push` that names `CONTRIBUTING.md` and one file list per head and base.
- Moved target: its REST reads end; the check reads the mirror's state, draft and merge state.
- Auto-merge orders: the reads of an unsettled attempt row, of a dispatch and of a Ready order end; the dispatch and the Ready mutation stay as writes.
- Approval gate: it sends nothing while it is switched off; switched on, it would read the mirror and keep 1 check-run write per changed verdict.
- Outcomes: the round and its up to 240 reads per hour end; `pull_request` `closed` books the outcome.
- Obligations: the reads per merged pull end; the hub keeps the files, commit and compares per head of the review facts.
- App events read: the device's hourly `GET /app` ends; the hub keeps 1 read per App per hour.
- CI poll, open pulls: 60 polls per hour per repository end; nothing remains.
- CI poll, orders: the poll ends; 1 permission read per command remains, sent at the command's delivery and never taken from a kept answer.
- CI poll, definition and archive: the definition is read once per `push` that names it; 1 tarball per accepted head remains.
- CI poll, Review 1 hold: the comment reads end; the kept commit and compares per head remain for the guard's count.
- CI poll, migrations: the reads per poll end; 1 read per `push` that names a series path and 1 file list per head and base remain.
- CI poll, release rules: the compare per poll ends; 1 kept compare per pair of commits remains where the `push` lists are capped.
- CI gate and light dispatch: the run, comment and event reads end; 1 read per workflow file and head commit and 1 dispatch per workflow and head remain.
- CI status and check-run writes: unchanged, 1 write per check state change.
- Central builds: the branch and compare reads take the mirror; the token exchange, the recipe files, the tarball and the git transfer stay.
- Skills fetch: unchanged, 1 pin per session start and the tree and blobs once per commit.
- Others: token mints stay at about 1 per token key per hour; the installation reads move to the hub's hourly read.
