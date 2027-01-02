# GitHub request inventory: the runner's client and its session operations

This document is part of [ADR-2032](../adr/2032-webhook-deliveries-replace-github-reads.md) and the plan [github-request-inventory.md](../github-request-inventory.md).
It was read from the code at commit `a3896471`.

It covers the client core and the session operations (`github.*`) in `src/agent_runner/github/` and `src/agent_runner/operations/`.
The runner's background work (the conflict watch, the branch keeper until ADR-1316 P9a, auto-merge, the approval gate, the CI controller, central builds, skills) is inventoried in its own part; here only the shared exit functions and helpers name it.
Paths written `/repos/{r}/...` mean `/repos/{owner}/{repo}/...`.

Three limits of this inventory:

- The A38 guard library (`src/agent_cli/a38_guard.py`, `a38_review.py`, `a38_visual.py`, `readme_only.py`) was traced only along the functions the runner calls (note 9).
- `commit._marked` (lines 658 to 684) and the body of the class `GateApi` (`approval_gate.py`, lines 250 to 285) were read only at their call lines.
- No production figure was read: the share of `304` answers and of fresh hits comes from the meter, not from the code.

## 1. Exit functions

### 1.1 The exits

All exits are methods of `GitHubClient` in `src/agent_runner/github/client.py`.
The one `httpx.AsyncClient` is built in `GitHubClient.__init__` with `follow_redirects=False` and the request hook `_bound`.

| Exit | Function | What it sends |
|---|---|---|
| E1 | `request`, `_ask`, `_send` | Every REST call and every GraphQL `POST`. |
| E2 | `download` | `GET` of a tarball or a job log with the token, then one redirect without the token. |
| E3 | `upload_pack`, `receive_pack_refs`, `receive_pack` | Git smart HTTP with HTTP Basic: fetches of version 2 and pushes (note 24). |
| E4 | `web_form` | A form `POST` to the web host without a token (device flow). |

- `graphql`, `graphql_read`, `graphql_try` and `items` all end in `request`.
- The redirect of `download` goes to the codeload host of the configured web URL (`codeload_allowed`) or, for a job log, to the storage URL GitHub names (`log_allowed`).

`GitHubClient` objects are constructed in three places only (`grep -rn "GitHubClient(" src/agent_runner`):

- `github/client.py:400` (`GitHubSettings.client`): every session operation and the background work in `github/`.
- `ci/github.py:650` (`AppGitHub._client`): the CI controller, part of the background inventory.
- `central/buildrun.py:90` (`AppReads`): central builds, part of the background inventory.

Exits to GitHub that do not go through `GitHubClient`, all outside this part:

- `ci/setup.py:203` (`AppApi._request`): its own `httpx.AsyncClient` to the API for the App manifest conversion, organisation IDs and installations.
- `central/external.py:613` (`run_git`): the subprocess `git ls-remote` and `git fetch`, anonymous over https.
- `ci/publish.py:334`: an `httpx.Client` to a container registry.
- `install/system.py:57` (`fetch_url`): `urllib.request.urlopen` of a pinned HTTPS address without a token (exit E5 below).
  `install/build.py:261` (`fetch_input`) and `install/hosttools.py:100` (`_install`) download through it, for some pins from `github.com` (R-137, R-138).
  `install/update.py` calls it too, for the hub's release feed only.
- `install/build.py:189` to `204`: `git` on a local checkout, which itself reaches no network.
- `vaultuse/web.py:483` (`send`): the one HTTPS request of `web.request` to the address a vault item names, which may be a GitHub host (exit E6 below, R-139).

Exits outside `GitHubClient` that this document inventories since the adversarial check:

| Exit | Function | What it sends |
|---|---|---|
| E5 | `install/system.py:fetch_url` | An unauthenticated `GET` of a pinned address, checked against its digest. |
| E6 | `vaultuse/web.py:send` | One HTTPS request of a session with a released vault credential. |
- `src/agent_guest`: no GitHub HTTP at all; its `http.client` uses are `gateway.py`, `relay_gateway.py` and `api_routes/orchestrator_mcp.py`.

### 1.2 Grep patterns

Every pattern ran over all of `src/agent_runner` and `src/agent_guest`.

1. `^\s*(import|from)\s+(httpx|aiohttp|urllib|requests|http\.client|http|socket|ssl|pycurl|websockets)\b`: no `aiohttp`, `requests` or `pycurl` import anywhere, and `urllib.request` only in `install/system.py`.
2. `api\.github\.com|codeload|githubusercontent|github\.com|ghcr\.io`, per file: the hits outside the client are `central/buildrun.py:60`, `ci/setup.py:83` and `github/hubpull.py:40` (a URL string only).
3. `("|')(git|gh)("|')\s*[,\]]|\bgit (clone|fetch|push|ls-remote|pull)\b` and `"git"|'git'|\["gh"`: a subprocess `git` only in `install/build.py` and `central/external.py`, and no `gh`.
4. An AST scan of every call whose attribute is `request`, `items`, `graphql`, `graphql_read`, `graphql_try`, `download`, `upload_pack` or `web_form` in `github/` and `operations/`: 296 hits, each classified, with dictionary `.items()` calls and calls of the hub client left out.
5. `GitHubClient\(` and `settings(_for\(...\))?\.client\(|ops\.(client_of|actor_client|identity_client|data_client|jwt_client|app_client|widened_client)\(`: who opens clients.
6. `grep -l "import httpx" | xargs grep -li github`: `ci/github.py`, `ci/setup.py`, `doctor/checks.py`, `central/buildseams.py`, `central/buildrun.py`, `vaultuse/web.py`, `github/client.py` and `github/pages.py` (which only types `httpx.Headers`).
7. `\.(request|paginate|get_json|get_optional|graphql)\(` over `src/agent_cli`: the guard library's call sites, which reach GitHub through `a38.GuardApi` and `approval_gate.GateApi`.
8. `CALLER\.set\(|NOTE\.set\(`: who sets the type of work (`operations/pipeline.py:658` and `:1257` set `(op.type, op.session_id)`).

9. `urlopen|urllib\.request|tools\.fetch\(|system\.fetch\(|def fetch\b`, run after the adversarial check: `urlopen` only in `install/system.py`, called from `install/build.py:261`, `install/hosttools.py:100` and `install/update.py:58`, `:59` and `:205` (the hub's feed, no GitHub host).
   Every other `fetch` it finds is a function of that name that reads the hub, a work VM or another service, and `src/agent_guest` has no hit.

`operations/pipeline.py` and `operations/settings.py` send no GitHub request themselves (patterns 4 and 5 have no hit there).
The pipeline only runs pre-checks and executors, holds them and checks them again.

### 1.3 Direct callers of each exit, by module

Callers of E1 (`request`, `items`, `graphql`, `graphql_read`, `graphql_try`) in this part:

- `a38.py` (`GuardApi.request`, `GuardApi.paginate`, `poster_id`), `access.py`, `actions.py`, `app.py`, `branches.py`, `bundle.py`, `checkout.py`, `comments.py`, `commit.py`.
- `device_flow.py`, `dispatch.py`, `fork.py`, `identity.py`, `issues.py`, `label_ci.py`, `merge.py`, `merge_base.py`, `migration_numbers.py`, `ops.py` (`app_installation_lists`).
- `checks_rule.py` holds two more call sites of E1 that no code reaches (R-115, R-117).
  Removed by #2106 (2026-12-22): `checks_rule.py` is gone from the runner, and with it R-115 and R-117.
- `people.py`, `precheck.py`, `pull_list.py`, `pull_text.py`, `pull_update.py`, `pullbatch.py`, `pullquery.py`, `pulls.py`, `push.py`, `reach.py`, `ready_rule.py`, `rebase.py`, `repos.py`, `review_once.py`, `revoke.py`, `text_gate.py`.
  `ready_rule.py` (R-057) and the Ready write of `pull_update.py` (R-066) name no call site since WP-29b (#1939): the hub decides and writes Ready.

Callers of E1 in the background modules:

- `automerge.py` (8, one of them the unreached R-116), `approval_gate.py` (12), `budgets.py` (`GET /app`).
- `contexts/outcomes.py` (1), `skills/fetch.py` (1), `ci/github.py` (23), `central/buildrun.py` (3).

Callers of the other exits:

- E2 `download`: `archives.plain` (tarballs) and `actions._log` (job logs); in the background `central/buildrun.py:149`.
- E3 `upload_pack`: `bundle.bundle` only.
- E4 `web_form`: `device_flow.start` and `device_flow.poll` only.

Shared helpers of this part that background modules call:

| Helper | Background callers |
|---|---|
| `pulls.read_pull` | `watch` (`moved_target` until ADR-1316 P9b) |
| `merge_base._tip` (through `pullbatch.ref`, REST only as fallback) | `watch` |
| `merge_base.blob` | `ci/github` |
| `pull_text.*` | `watch` |
| `review_rule.*` | `contexts/obligations` |
| `merge.app_runs_of`, `migration_numbers.read_*`, `app.mint` | `ci/github`, `ci/migrations`, `central/buildrun` |
| `ops.identity_client` | `watch`, `automerge`, `contexts/outcomes` (`moved_target` until ADR-1316 P9b) |

Hub calls in the same files are no GitHub requests: `events.pull`, `hubpull.brief`, `connect_store.identity_record`, the reports of `watch`, `autofix` and `budgets.exchange`.

### 1.4 The caches in front of the exit

- **Objects named by a SHA** (`quota.immutable`): `git/blobs/<sha>`, `git/trees/<sha>`, `git/commits/<sha>`, `commits/<sha>`, `contents/<path>?ref=<sha>` and `compare/<sha>...<sha>`.
  They are stored without an `ETag` and answered from `ResponseCache` for good (meter `cached`, no request).
  Since 2026-12-26 (#3032, note 23) they have a bound of their own, 256 MiB per daemon as compressed (`OBJECT_BYTES`), beside the 256 MiB of the answers with an `ETag` (`CACHE_BYTES`); both least recently used out first, at most 32 MiB per entry.
- **ETag**: every other `GET` with a token and an `ETag` is asked again with `If-None-Match`.
  A `304` is metered `not_modified` and `budget.spend` is not called, so the code does not count it against the limit.
  The request is still sent, and it passes `_admit` and `_gate_wait` first, so the scheduler can hold a read that would have been a free `304`.
- **Fresh windows** (`quota.fresh_for`, ADR-798 section 4 and A1): only two shapes are served without any request.
  `GET /repos/{r}` is fresh for 300 s, or 600 s while the owner's webhooks are live.
  `GET /repos/{r}/commits/<full sha>/check-runs` and `.../status` are fresh for 60 s, or 600 s while live.
  Nothing else has a window: a pull request never has one, and a read of the checks by a branch name does not match the pattern.
  A window ends early on any write of this daemon to the repository (`ResponseCache.written`, at both ends of the write), on a `push` event (the whole repository) and on a check event of that SHA (`ResponseCache.touch`).
  Amended on 2026-12-23 (measured: 1 672 counted `GET /repos/{r}` in three hours, 11 % of the installation's `core` reads): the answer of `GET /repos/{r}` itself (`quota.REPO_SCOPE`) no longer ends on a `push` event or on a write of content.
  The writes of content are those below `quota.CONTENT_WRITES`: `git`, `pulls`, `issues`, `merges`, `merge-upstream`, `statuses`, `check-runs`, `check-suites`, `actions`, `contents`.
  Its readers (R-008, R-010, R-011, R-013, R-015, R-058, R-059, R-077 and the pre-checks behind R-011) take only `permissions`, `default_branch`, `private`, `fork`, `parent.full_name`, `allow_forking`, `html_url`, `full_name` and `owner.login`, which neither changes.
  Every other write to the repository and an event about its settings (`events.SETTINGS_EVENTS`, which the hub's feed does not bring today) still end it, and the answers about checks end as before.
  The one exception is an empty repository: GitHub makes the first branch pushed its `default_branch` (by the task's own `POST .../git/refs` or by a person's push), on which the push pre-check under the merge rules decides (`merge.guarded_push`).
  So the answer of an empty repository is never fresh (`quota.keeps`: `size` no int above 0, for an App as well); a `size` that lags at 0 after the first push only costs a read.
  The type of `UNFRESH_KINDS` (`github.merge`) never uses a window.
  The answer of `GET /repos/{r}` to a personal token is fresh only while it grants `push` (`quota.keeps`); an App's is eligible whatever its `push`.
- **Flights**: an identical `GET` already on its way for the same key, write generation and event generation is joined (meter `coalesced`).
- **Key of the kept answers** (ADR-809, ADR-1052): the token's digest, or for an App `installation_key(app, installation, repository, permission set)`.
  Every App client reads with one read token per installation and repository (`read_with`), so all operation types share one key, one `ETag` and one window.
  The first conditional read of a renewed token is a counted `200`, because GitHub's `ETag` follows the token.
- **Archives** (`archives.plain`): none is kept since 2026-12-26 (rule E-96); each read of a commit fetches its files with one Git fetch, else its tarball (note 24).
- **Never cached, always counted**: `download`.
- **Never admitted and never counted on a budget**: `upload_pack` (meter label `POST git-upload-pack`), `receive_pack_refs`, `receive_pack` (`POST git-receive-pack`) and `web_form`.
- **No request to GitHub**: a read of whole commits from the Git mirror of the local network (ADR-4717) stands in the same meter under `POST git-upload-pack mirror` with its outcome.
  A hit replaces the fetch of R-082 or of `archives.plain`; after a failure that fetch follows.
- **Scheduler** (`Budget.hold`): writes always go.
  Reads wait below 15 % of the limit (or the hub's floor), background work below 40 %.
  Below 50 % a session over its fair share waits while the budget is behind its window.
  A closed gate is waited for up to 60 s; otherwise the request fails `rate_limited` and the pipeline holds the operation.

## 2. Inventory table

The column Class names the lane, the kind and the resource.
`write` means the type is in `WRITE_KINDS`: every request of it, its reads included, is in the write lane.
`read` means the read lane of that type.
"caller's lane" marks a shared helper that takes the lane of the calling type.
The kind string is the operation type (`pipeline.py:658`).
A write is marked **WRITE** in the endpoint column.

| ID | File | Function | API | Endpoint or query | Trigger | Frequency rule | Class | Answer used for | Freshness needed |
|---|---|---|---|---|---|---|---|---|---|
| R-001 | src/agent_runner/github/identity.py | check_account | REST | `GET /user` | Pre-check of every `github.*` type (`identity.resolved`), note 1 | Once per record version and daemon (`CHECKED`). | caller's lane, core | The token's account equals the record's `user_id`. | None after the first check of a record version. |
| R-002 | src/agent_runner/github/identity.py | check_account | REST | `GET /app` (App JWT) | Same, for a company record in the App form | Once per record version and daemon. | caller's lane, core, gate `app:<id>` | The JWT names the record's App ID. | None after the first check. |
| R-003 | src/agent_runner/github/app.py | installation | REST | `GET /repos/{r}/installation` (JWT) | Opening an App client for an owner the record does not list | Kept `INSTALLATION_TTL_S`; again after a refused mint or a `404` of the repository. | caller's lane, core, gate `app:<id>` | Installation ID and granted permissions. | An hour is accepted; a refusal forces a new read. |
| R-004 | src/agent_runner/github/app.py | _granted | REST | `GET /app/installations/{id}` (JWT) | Opening an App client for a listed installation | Kept `INSTALLATION_TTL_S`. | caller's lane, core, gate `app:<id>` | Permissions the installation grants. | An hour is accepted. |
| R-005 | src/agent_runner/github/app.py | first | REST | `GET /app/installations?per_page=1` (JWT) | App client without a repository and no listed installation | Once per such grant. | caller's lane, core, gate `app:<id>` | Installation for a scope without repository. | Low; installations change rarely. |
| R-006 | src/agent_runner/github/app.py | every | REST | `GET /app/installations` (JWT, paginated) | `github.list_repositories` of an App | Once per operation, per page of 100. | read, `github.list_repositories`, core | Every installation of the App. | Current at the time of the listing. |
| R-007 | src/agent_runner/github/app.py | mint | REST | **WRITE** `POST /app/installations/{id}/access_tokens` | Opening an App client: operation token and read token | Once per token key until `TOKEN_MARGIN_S` before expiry; note 2. | write method, core, gate `app:<id>` | Installation token. | A token exchange, not replaceable. |
| R-008 | src/agent_runner/github/identity.py | may_write | REST | `GET /repos/{r}` | Signing-first scan (`keyed_writer`) of the `PREFERRING` types, note 3 | Once per candidate record; the fresh window or the ETag avoids it. | caller's lane, core | `permissions.push` of a candidate signing record. | Minutes; a new grant must show soon. |
| R-009 | src/agent_runner/github/precheck.py | verified_connection | REST | `GET /user` | Pre-check of `github.request_connection` | Once per pre-check run. | read, `github.request_connection`, core | The token is still valid and names the same account. | Now; a revoked token must be seen. |
| R-010 | src/agent_runner/github/precheck.py | repo_access | REST | `GET /repos/{r}` | Pre-check of every type with `repo`, note 4 | Once per pre-check run; none while fresh (300 s or 600 s). | caller's lane, core | Access, `permissions`, `allow_forking`. | Minutes. |
| R-011 | src/agent_runner/github/access.py | repository | REST | `GET /repos/{r}` | Pre-checks of checkout, commit, push, bundle, merge_base, rebase, rerun; before R-098 (`_set`) | Once per pre-check; none while fresh. | caller's lane, core | Access, default branch, `html_url`, `private`, `fork`, `parent`, `node_id`. | Minutes. |
| R-012 | src/agent_runner/github/fork.py | login | REST | `GET /user` | `fork.route` and `pull_route` when the identity may not push | Once per pre-check of a write type; the ETag is kept. | write, calling type, core | The login that owns the fork. | Low; stable per token. |
| R-013 | src/agent_runner/github/fork.py | _same_name | REST | `GET /repos/{login}/{name}` | Fork search, the shortcut | Once per search; the fresh window applies. | write, calling type, core | Whether the repository of the same name is the fork. | Minutes. |
| R-014 | src/agent_runner/github/fork.py | find | REST | `GET /repos/{r}/forks` (paginated) | Fork search when the shortcut fails | Per page of 100 until found. | write, calling type, core | The identity's fork of the repository. | Minutes. |
| R-015 | src/agent_runner/github/fork.py | find | REST | `GET /repos/{fork}` | A fork found in the list | Once per search. | write, calling type, core | The fork's `permissions` and `html_url`. | Minutes. |
| R-016 | src/agent_runner/github/fork.py | pull_route | REST | `GET /repos/{fork}/git/ref/heads/{head}` | Pre-check of `github.create_pull_request` from a fork | Once per pre-check; fallback (note 24). | write, `github.create_pull_request`, core | Whether the fork holds the head branch. | Now; the branch was just pushed. |
| R-017 | src/agent_runner/github/reach.py | _installed | REST | `GET /user/installations` (paginated) | `check_write` of a push type with a GitHub App user token | Once per pre-check of such a token. | write, calling type, core | Whether an installation covers the repository. | Minutes. |
| R-018 | src/agent_runner/github/reach.py | _installed | REST | `GET /user/installations/{id}/repositories` (paginated) | Same | Per installation until the repository is found. | write, calling type, core | The same decision. | Minutes. |
| R-019 | src/agent_runner/github/fork.py | ensure | REST | **WRITE** `POST /repos/{r}/forks` | Executor of create_branch, commit, push when no fork exists | Once per operation that must create the fork. | write, calling type, core | The fork's name and URL. | A write. |
| R-020 | src/agent_runner/github/fork.py | _ready | REST | `GET /repos/{fork}/git/ref/heads/{default}` | After R-019 | Up to 5 reads spaced by `READY_DELAYS`; fallback (note 24). | write, calling type, core | The new fork has its default branch. | Polls a fork that was just created. |
| R-021 | src/agent_runner/github/fork.py | sync | REST | **WRITE** `POST /repos/{fork}/merge-upstream` | `github.create_branch` through a fork from a branch name | Once per such operation. | write, `github.create_branch`, core | The fork's branch brought to the upstream. | A write. |
| R-022 | src/agent_runner/github/repos.py | _lists | REST | `GET /user/installations` (paginated) | `github.list_repositories` executor | Once per operation, per page of 100. | read, `github.list_repositories`, core | Installations the token reaches. | The current listing. |
| R-023 | src/agent_runner/github/repos.py | _lists | REST | `GET /user/installations/{id}/repositories` (paginated) | Same | Per installation and page of 100. | read, `github.list_repositories`, core | Repositories listed to the session. | The current listing. |
| R-024 | src/agent_runner/github/repos.py | _lists | REST | `GET /user/repos` (paginated) | Same, when the App endpoints refuse the token | Per page of 100. | read, `github.list_repositories`, core | Repositories of a token that is no App token. | The current listing. |
| R-025 | src/agent_runner/github/ops.py | app_installation_lists | REST | `GET /installation/repositories` (paginated) | `github.list_repositories` of a company App | Per installation and page of 100. | read, `github.list_repositories`, core, gate `installation:<id>` | Repositories of each installation. | The current listing. |
| R-026 | src/agent_runner/github/pullquery.py | _ask | GraphQL | Query `BriefPull`, note 5 | Brief `github.get_pull_request` the hub did not answer | Once per operation (ADR-2032). | read, `github.get_pull_request`, graphql | Result header, `mergeable`, `checks.state`. | Seconds; sessions decide on head and checks. |
| R-027 | src/agent_runner/github/pulls.py | read_pull | REST | `GET /repos/{r}/pulls/{n}` | Full `github.get_pull_request` or REST fallback; background helper | Once per operation; the watch 1 to 3 (`REREAD_DELAYS`); ETag only. | caller's lane, core | Title, body, state, draft, head, base, `mergeable`. | Seconds. |
| R-028 | src/agent_runner/github/pulls.py | get_pull_request | REST | `GET /repos/{r}/pulls/{n}/files` (paginated) | Full `github.get_pull_request` | Per page of 100; ETag only. | read, `github.get_pull_request`, core | File list and patches of the answer. | The current head's diff. |
| R-029 | src/agent_runner/github/pulls.py | get_pull_request | REST | `GET /repos/{r}/issues/{n}/comments` (paginated) | Full `github.get_pull_request` | Per page of 100; ETag only. | read, `github.get_pull_request`, core | Comments of the answer. | Seconds; reviews are read right after posting. |
| R-030 | src/agent_runner/github/merge.py | checks_of | REST | `GET /repos/{r}/commits/{ref}/check-runs` (paginated) | get_checks, brief get_pull_request fallback, merge pre-check | Per page of 100, up to 10; fresh for a full SHA. | caller's lane, core | The one `state` and the list of check runs. | Never older than the last check event. |
| R-031 | src/agent_runner/github/merge.py | checks_of | REST | `GET /repos/{r}/commits/{ref}/status?per_page=100` | Same | Once per read; fresh for a full SHA. | caller's lane, core | Status contexts and the resolved `sha`. | The same as R-030. |
| R-032 | src/agent_runner/github/pullbatch.py | _ask | GraphQL | Batch of up to `MAX_PULLS` pull requests with their branch tips | Background rounds only (the watch); none in a session operation | One per round, repository and key, plus the settle queries. | background, `keeper`, graphql | Replaces `read_pull` and `_tip` inside a round. | Part of the background inventory. |
| R-033 | src/agent_runner/github/pulls.py | _open_pull | REST | `GET /repos/{r}/pulls?head=&base=&state=open` | `github.create_pull_request` executor | Once before the `POST`, once more after a `422`. | write, `github.create_pull_request`, core | An open pull request of the same head and base. | Now; guards against a double creation. |
| R-034 | src/agent_runner/github/pulls.py | create_pull_request | REST | **WRITE** `POST /repos/{r}/pulls` | `github.create_pull_request` executor | Once per operation. | write, `github.create_pull_request`, core | Number, URL, ID and draft of the result. | A write. |
| R-035 | src/agent_runner/github/pull_text.py | contributing | REST | `GET /repos/{r}/contents/{.github, then CONTRIBUTING path}?ref={base}` | Text gate of create and update_pull_request; merge text rule | The listing, then up to 3 paths; `.github/CONTRIBUTING.md` only if listed; ETag only. | write, calling type, core | The repository's text rule. | The base branch's current file. |
| R-036 | src/agent_runner/github/pull_text.py | compared | REST | `GET /repos/{r}/compare/{base}...{head}` | Text gate of a new pull request with a body | Once when the rule requires sections. | write, `github.create_pull_request`, core | Whether the new pull request is Markdown-only. | Now; the head was just pushed. |
| R-037 | src/agent_runner/github/text_gate.py | _pull_of | REST | `GET /repos/{r}/pulls/{n}` | Pre-check of `github.update_pull_request` | Up to twice per pre-check (text facts, Ready check). | write, `github.update_pull_request`, core | Base ref, release flag, `changed_files`, draft. | Now. |
| R-038 | src/agent_runner/github/pull_text.py | markdown_only | REST | `GET /repos/{r}/pulls/{n}/files` (paginated) | Text gate of an update; merge text rule | Per page of 100, up to `FILE_PAGES`. | write, calling type, core | Whether the pull request is Markdown-only. | The current head's file list. |
| R-039 | src/agent_runner/github/pull_text.py | broken_of | REST | `GET /repos/{r}/pulls/{n}` | `github.merge` pre-check (`merge.text_refusal`) | Once per pre-check; always asked. | write, `github.merge`, core | The current title and text against the rule. | Now; a text edited on GitHub counts. |
| R-040 | src/agent_runner/github/review_once.py | read_facts | REST | `GET /repos/{r}/pulls/{n}` | Pre-check of `github.comment` with a review record | Once per pre-check run. | write, `github.comment`, core | Head and author for the hub's duplicate rule. | Now; the head a review names. |
| R-041 | src/agent_runner/github/review_once.py | read_facts | REST | `GET /repos/{r}/issues/{n}/comments` (at most 10 pages) | Same | Per page of 100, at most `COMMENT_PAGES`. | write, `github.comment`, core | Review comments already posted for that head. | Now; a duplicate 30 s earlier must show. |
| R-042 | src/agent_runner/github/a38.py | poster_id | REST | `GET /user` | `github.comment` executor with a review or report body | Once; none for an App (`bot_id`). | write, `github.comment`, core | The posting account for the guard's author rule. | Low; stable per token. |
| R-043 | src/agent_runner/github/a38.py | request | REST | `GET /repos/{r}/pulls/{n}` (guard `_pull_facts`, `fetch_pull`) | Guard check of a review or report comment | Once per check. | write, `github.comment`, core | Head, base SHA and author the guard judges on. | Now. |
| R-044 | src/agent_runner/github/a38.py | request | REST | `GET /repos/{r}/contents/REVIEW.md?ref={base sha}` | Same (`review_rules_bound`) | Once per base SHA and key, then cached. | write, `github.comment`, core | Whether review rules bind at the base. | None; immutable. |
| R-045 | src/agent_runner/github/a38.py | request | REST | `GET /repos/{r}/commits/{sha}` (the head, and the base on a `404`) | Same (`review_rules_bound`, `_head_committed_at`) | Once per SHA and key, then cached. | write, `github.comment`, core | The head's commit time; the base exists. | None; immutable. |
| R-046 | src/agent_runner/github/a38.py | paginate | REST | `GET /repos/{r}/pulls/{n}/files` (at most 30 pages) | Same (`pull_is_markdown_only`, `list_pull_files`) | Per page of 100. | write, `github.comment`, core | The guard's Markdown-only fact. | The current head's file list. |
| R-047 | src/agent_runner/github/a38.py | request | REST | `GET /repos/{r}/compare/{sha}...{sha}` | Same, when a review names another head (`_history_relation`) | Once per pair of SHAs and key, then cached. | write, `github.comment`, core | Whether the named head is an ancestor with only `.md` after it. | None; immutable. |
| R-048 | src/agent_runner/github/a38.py | paginate | REST | `GET /repos/{r}/issues/{n}/comments` (guard `collect_comments`) | Report comment in enforce mode; Ready rule; review facts of a merged pull request | Per page of 100, up to 30. | write, calling type, core | The first Review 1 time; the review comments of a head. | Now; a review posted a moment ago must count. |
| R-049 | src/agent_runner/github/a38.py | request | REST | `GET /repos/{r}/contents/.github/a38.json?ref={sha}`, `compare/{base}...{head}?per_page=1` | Report comment (`_active_policy`), note 9 | Once per check; contents at a SHA are cached. | write, `github.comment`, core | The job set a report is verified against. | The base SHA of the pull request. |
| R-050 | src/agent_runner/github/comments.py | label_first | REST | `GET /repos/{r}/pulls/{n}` | `github.comment` with a defect-free Review 1 | Once per such comment. | write, `github.comment`, core | Draft, labels and head before the label `ci` is added. | Now. |
| R-051 | src/agent_runner/github/comments.py | label_first | REST | **WRITE** `POST /repos/{r}/issues/{n}/labels` | Same, on a draft without `ci` at the named head | At most once per operation. | write, `github.comment`, core | The label `ci` before the comment. | A write. |
| R-052 | src/agent_runner/github/comments.py | label_back | REST | **WRITE** `DELETE /repos/{r}/issues/{n}/labels/ci` | The comment failed after R-051 | At most once per operation. | write, `github.comment`, core | Removes the label again. | A write. |
| R-053 | src/agent_runner/github/comments.py | comment | REST | **WRITE** `POST /repos/{r}/issues/{n}/comments` | `github.comment` executor | Once per operation. | write, `github.comment`, core | `comment_id` and `url`. | A write. |
| R-054 | src/agent_runner/github/label_ci.py | read_facts | REST | `GET /repos/{r}/pulls/{n}` or `GET /repos/{r}/issues/{n}` | Pre-check of update_pull_request or update_issue whose labels name `ci` | Once per pre-check. | write, calling type, core | The labels now and the head, for the hub. | Now. |
| R-055 | src/agent_runner/github/label_ci.py | _reviews | REST | `GET /repos/{r}/issues/{n}/comments` (at most 10 pages) | Same, pull requests only | Per page of 100. | write, `github.update_pull_request`, core | Whether a defect-free Review 1 names the head. | Now. |
| R-056 | src/agent_runner/github/automerge.py | may_write | REST | `GET /repos/{r}/collaborators/{login}/permission` | `label_ci._reviews` for a person's Review 1 comment | Once per matching comment. | write, `github.update_pull_request`, core | The poster may write the repository. | Minutes. |
| R-057 | src/agent_runner/github/ready_rule.py | none | - | names no call site since WP-29b (#1939); was the Ready rule's `GET /repos/{r}/issues/{n}/timeline` | - | - | - | - | - |
| R-058 | src/agent_runner/github/automerge.py | _branches | REST | `GET /repos/{r}` | The hub's `dispatch` order (B-028) without a default branch; the Ready rule's use: none since WP-29b (#1939) | Rarely; the fresh window applies. | write, calling type, core | The default branch. | Minutes. |
| R-059 | src/agent_runner/github/approval_gate.py | rule_of | REST | `GET /repos/{r}` | Review rule requirement (review facts of a merged pull request; no Ready rule since WP-29b, #1939) | Once per check; the fresh window applies. | write, calling type, core | The default branch for the policy override. | Minutes. |
| R-060 | src/agent_runner/github/approval_gate.py | rule_of | REST | `GET /repos/{r}/contents/{override path}?ref={default}` | Same | Once per check; ETag only. | write, calling type, core | The repository's override of the approval policy. | The default branch's current file. |
| R-061 | src/agent_runner/github/approval_gate.py | request | REST | The guard reads of `review_rule.read_sync`, notes 6 and 7 | Review facts of a merged pull request (`review_rule.facts`); no Ready rule since #1939 | Once per check, plus the cached reads named by a SHA. | write, calling type, core | Review 1 and Review 2 of exactly the head. | Now; the newest review comment and head must show. |
| R-062 | src/agent_runner/github/pull_update.py | update_pull_request | REST | `GET /repos/{r}/pulls/{n}` (before and after) | `github.update_pull_request` executor | Twice per operation; the second follows the writes. | write, `github.update_pull_request`, core | Node ID and draft before; the result after. | Now. |
| R-063 | src/agent_runner/github/pull_update.py | update_pull_request | REST | **WRITE** `PATCH /repos/{r}/pulls/{n}` | Title or body given | At most once. | write, `github.update_pull_request`, core | Changes the title and the text. | A write. |
| R-064 | src/agent_runner/github/pull_update.py | update_pull_request | REST | **WRITE** `PATCH /repos/{r}/issues/{n}` with `labels` | Labels given | At most once. | write, `github.update_pull_request`, core | Replaces the labels. | A write. |
| R-065 | src/agent_runner/github/pull_update.py | update_pull_request | GraphQL | **WRITE** mutation `convertPullRequestToDraft` | `draft: true` on a pull request that is no draft | At most once. | write, `github.update_pull_request`, graphql | Sets the draft state. | A write. |
| R-066 | src/agent_runner/github/pull_update.py | none | - | names no call site since WP-29b (#1939); was the **WRITE** `markPullRequestReadyForReview`, now hub H-73 | - | - | - | - | - |
| R-067 | src/agent_runner/github/pull_update.py | start_gate | REST | **WRITE** `POST /repos/{r}/actions/workflows/ci-after-review-1.yml/dispatches` | The labels added `ci` to an open draft | At most once. | write, `github.update_pull_request`, core | Starts the gate of the light checks. | A write. |
| R-068 | src/agent_runner/github/issues.py | list_issues | REST | `GET /repos/{r}/issues?state&sort&direction&labels&per_page=100&page` | `github.list_issues` executor | Up to `SCAN_PAGES` pages. | read, `github.list_issues`, core | The page of issues. | The current listing. |
| R-069 | src/agent_runner/github/issues.py | get_issue | REST | `GET /repos/{r}/issues/{n}` | `github.get_issue` executor | Once; ETag only. | read, `github.get_issue`, core | Issue fields, body, comment count. | Seconds. |
| R-070 | src/agent_runner/github/issues.py | get_issue | REST | `GET /repos/{r}/issues/{n}/comments?per_page&page` | Same, unless `body_offset` is above 0 | One page. | read, `github.get_issue`, core | The page of comments. | Seconds. |
| R-071 | src/agent_runner/github/issues.py | create_issue | REST | **WRITE** `POST /repos/{r}/issues` | `github.create_issue` executor | Once. | write, `github.create_issue`, core | Number, URL and ID. | A write. |
| R-072 | src/agent_runner/github/issues.py | update_issue | REST | `GET /repos/{r}/issues/{n}` | `github.update_issue` executor | Once before the `PATCH`. | write, `github.update_issue`, core | Whether the number is a pull request. | Now. |
| R-073 | src/agent_runner/github/issues.py | update_issue | REST | **WRITE** `PATCH /repos/{r}/issues/{n}` | Same | Once. | write, `github.update_issue`, core | Changes the issue, or closes or reopens a pull request. | A write. |
| R-074 | src/agent_runner/github/pull_list.py | list_pull_requests | REST | `GET /repos/{r}/pulls?state&sort&direction&per_page&page[&base]` | `github.list_pull_requests` executor | One page. | read, `github.list_pull_requests`, core | The page of pull requests. | The current listing. |
| R-075 | src/agent_runner/github/branches.py | resolve | REST | `GET /repos/{r}/git/ref/heads/{from}` or `GET /repos/{r}/commits/{short sha}` | `github.create_branch` executor | Once, none for a full SHA; fallback (note 24). | write, `github.create_branch`, core | The commit the branch starts at. | Now; the tip of the base. |
| R-076 | src/agent_runner/github/branches.py | _create | REST | **WRITE** `POST /repos/{r}/git/refs` | Same (two call sites: the widened App token or the own one) | Once; fallback (note 24). | write, `github.create_branch`, core | Creates the branch. | A write. |
| R-077 | src/agent_runner/github/push.py | app_widens | REST | `GET /repos/{r}` | create_branch and rebase of a company App | Once; the fresh window applies. | write, `github.create_branch`, core | The default branch to compare with. | Minutes. |
| R-078 | src/agent_runner/github/push.py | workflows_between | REST | `GET /repos/{r}/compare/{base}...{target}`, [`GET /repos/{r}/contents/.github/workflows?ref=`] | An App's writes of a ref | Once per move; fallback (note 24). | write, calling type, core | Whether `.github/workflows/` changes or differs from the default branch. | Now; the base may be a branch name. |
| R-079 | src/agent_runner/github/checkout.py | check | REST | `GET /repos/{r}/commits/{ref}` | Pre-check of `github.checkout` | Once; none for a full SHA GitHub named before (note 23); fallback (note 24). | read, `github.checkout`, core | The resolved commit SHA. | Now for a branch, none for a SHA. |
| R-080 | src/agent_runner/github/archives.py | plain | REST | `GET /repos/{r}/tarball/{sha}` and its codeload redirect | Executors of checkout and merge_base | Once per read of a commit; not kept; fallback (note 24). | caller's lane, core | The commit's files. | None; immutable content. |
| R-081 | src/agent_runner/github/bundle.py | _resolve | REST | `GET /repos/{r}/commits/{ref}` | Pre-check of `github.bundle` (the head, and the base) | Once or twice; none for a full SHA GitHub named before (note 23); fallback (note 24). | read, `github.bundle`, core | The resolved head and base SHAs. | Now for a branch. |
| R-082 | src/agent_runner/github/bundle.py | bundle | git | `POST <web>/{r}.git/git-upload-pack` (a fetch of protocol version 2) | `github.bundle` executor | Once per operation; never cached. | no lane, no budget | The pack of the head and the base. | Content of fixed SHAs. |
| R-083 | src/agent_runner/github/commit.py | _parent | REST | `GET /repos/{src}/git/ref/heads/{branch}` | Pre-check of `github.commit` | Once; ETag only; fallback (note 24). | write, `github.commit`, core | The parent commit, which is the branch head. | Now; a stale head makes a wrong parent. |
| R-084 | src/agent_runner/github/commit.py | _parent_files | REST | `GET /repos/{r}/git/commits/{sha}` | Commit pre-check, also for the merge parent | Not sent since #2313 (note 22). | write, `github.commit`, core | The parent's tree SHA. | None; immutable. |
| R-085 | src/agent_runner/github/commit.py | _parent_files | REST | `GET /repos/{r}/git/trees/{parent}?recursive=1` | Same | Once per commit and key, then cached (note 22); none on an own commit, whose listing is kept; fallback (note 24). | write, `github.commit`, core | The parent's file list and its tree, the one the listed entries make. | None; immutable. |
| R-086 | src/agent_runner/github/commit.py | _blob | REST | **WRITE** `POST /repos/{r}/git/blobs` | Commit executor, rebase (the keeper until ADR-1316 P9a) | One per binary or oversized file; texts go inline; fallback (note 24). | write, calling type, core | Stores a blob. | A write. |
| R-087 | src/agent_runner/github/commit.py | _tree | REST | **WRITE** `POST /repos/{r}/git/trees` | Same (`upload_tree`) | One, or two when the inline tree is refused; fallback (note 24). | write, calling type, core | The new tree. | A write. |
| R-088 | src/agent_runner/github/commit.py | _commit | REST | **WRITE** `POST /repos/{r}/git/commits` | `github.commit` executor | Once. | write, `github.commit`, core | `commit_sha`. | A write. |
| R-089 | src/agent_runner/github/gitdata.py | tip | REST | `GET /repos/{r}/git/ref/heads/{branch}` | Push, rebase (fork and upstream), settle, retry of create_branch | Once per use; ETag only; fallback (note 24). | write, calling type, core | The current tip of a branch. | Now; it decides fast-forward and lease. |
| R-090 | src/agent_runner/github/push.py | _compared, _between | REST | `GET /repos/{r}/compare/{current}...{sha}` | `github.push` when the branch is at another commit | Once; kept for good; none for own commits (note 23); rest: note 24. | write, `github.push`, core | `ahead`, `identical` or not fast-forward; the listed commits for `brought` (note 19). | None once the tip is known. |
| R-091 | src/agent_runner/github/push.py | _set | REST | **WRITE** `POST /repos/{r}/git/refs` or `PATCH /repos/{r}/git/refs/heads/{b}` | `github.push` executor | One of the two, once; fallback (note 24). | write, `github.push`, core | Creates or moves the branch. | A write. |
| R-092 | src/agent_runner/github/push.py | _commit | REST | `GET /repos/{r}/commits/{sha}` | Push (`brought`) of a commit its compare R-090 did not list (a new branch), rebase (`verified`) | One per such brought commit, up to `MAX_BROUGHT`; cached (note 19); rest: note 24. | write, calling type, core | GitHub's `verification` and the first parent. | Right after the write; then immutable. |
| R-093 | src/agent_runner/github/push.py | list_commits | REST | `GET /repos/{r}/pulls/{n}/commits` (paginated) | `github.list_commits` executor | Per page of 100. | read, `github.list_commits`, core | SHAs and verification of the commits. | Seconds after a push. |
| R-094 | src/agent_runner/github/rebase.py | _compared | REST | `GET /repos/{r}/compare/{tip}...{head}` | `github.rebase` executor | Once; cached (two SHAs); fallback (note 24). | write, `github.rebase`, core | Merge base, `behind_by`, the line of commits. | None; the pre-check fixed both ends. |
| R-095 | src/agent_runner/github/rebase.py | _commit_tree | REST | `GET /repos/{r}/git/commits/{sha}` | Same | Not sent since #2313 (note 22). | write, `github.rebase`, core | The tip's tree. | None; immutable. |
| R-096 | src/agent_runner/github/rebase.py | written_before | REST | `GET /repos/{r}/git/commits/{sha}` | Same, for an App identity on a repeated attempt | Up to `MAX_COMMITS`, cached; fallback (note 24). | write, `github.rebase`, core | The commits an earlier attempt wrote. | None; immutable. |
| R-097 | src/agent_runner/github/rebase.py | _made | REST | **WRITE** `POST /repos/{r}/git/commits` (two call sites) | Same, per replayed commit | One per commit, up to `MAX_COMMITS`. | write, `github.rebase`, core | The replayed commit. | A write. |
| R-098 | src/agent_runner/github/rebase.py | _set | GraphQL | **WRITE** mutation `updateRefs` with `beforeOid` (`MOVE`, two call sites) | Same, when commits were written | Once; fallback (note 24). | write, `github.rebase`, graphql | Moves the branch with a lease. | A write. |
| R-099 | src/agent_runner/github/merge_base.py | _pull | REST | `GET /repos/{r}/pulls/{n}` | Pre-check of `github.merge_base` | Once. | write, `github.merge_base`, core | Open, head ref and SHA, base ref, head repository. | Now. |
| R-100 | src/agent_runner/github/merge_base.py | _tip | REST | `GET /repos/{r}/git/ref/heads/{base}` | Same; background helper | Once; from the round's batch in the background; fallback (note 24). | caller's lane, core | The base's real tip. | Now; the pull request's `base.sha` lags. |
| R-101 | src/agent_runner/github/merge_base.py | _compared | REST | `GET /repos/{r}/compare/{tip}...{head}` | Same | Once; cached (two SHAs); fallback (note 24). | caller's lane, core | The merge base commit. | None once the tips are known. |
| R-102 | src/agent_runner/github/merge_base.py | _contains | REST | `GET /repos/{r}/compare/{commit}...{head or branch}` | Same, the workspace protection | Up to twice per pre-check; fallback (note 24). | write, `github.merge_base`, core | Whether a committed snapshot was pushed. | Now for the form with a branch name. |
| R-103 | src/agent_runner/github/merge_base.py | tree_files | REST | `GET /repos/{r}/git/trees/{sha}?recursive=1` | merge_base, rebase | One per commit and key, then cached (note 22); fallback (note 24). | caller's lane, core | A commit's file list. | None; immutable. |
| R-104 | src/agent_runner/github/merge_base.py | blob | REST | `GET /repos/{r}/git/blobs/{sha}` | merge_base, rebase, migration `requires`; background helper | Only a blob the Git fetch of note 23 did not bring, up to `MAX_BLOB_READS`, 8 at once; fallback (note 24). | caller's lane, core | File contents for the three-way merge. | None; immutable. |
| R-105 | src/agent_runner/github/merge_base.py | _upload_hidden | REST | **WRITE** `POST /repos/{r}/git/blobs` | `github.merge_base` executor, merged protected texts | One per such blob; fallback (note 24). | write, `github.merge_base`, core | Stores a merged protected file. | A write. |
| R-106 | src/agent_runner/github/merge.py | _pull | REST | `GET /repos/{r}/pulls/{n}` | `github.list_reviews`; `github.merge` pre-check | Once; always asked for a merge. | caller's lane, core | Open, draft, head SHA, base ref, branches. | Now; `merge_outdated` depends on it. |
| R-107 | src/agent_runner/github/merge.py | _reviews | REST | `GET /repos/{r}/pulls/{n}/reviews` (paginated) | `github.list_reviews`; merge criterion `github_approvals` | Per page of 100. | caller's lane, core | GitHub's reviews and the approvals of the head. | Now for a merge. |
| R-108 | src/agent_runner/github/merge.py | _decide | REST | `GET /repos/{r}/pulls/{n}/commits` (paginated) | Merge pre-check with separate duties or verdicts | Per page of 100. | write, `github.merge`, core | The commit SHAs for the committer rule. | Now. |
| R-109 | src/agent_runner/github/merge.py | statuses_of | REST | `GET /repos/{r}/commits/{sha}/statuses` (paginated) | Merge pre-check in a gated repository | Per page of 100; no fresh window. | write, `github.merge`, core | Statuses with their creator for agent CI's gate. | Now. |
| R-110 | src/agent_runner/github/merge.py | app_runs_of | REST | `GET /repos/{r}/commits/{sha}/check-runs?filter=all` (paginated) | Merge pre-check in a gated repository | Per page of 100, up to 10; always asked for a merge. | write, `github.merge`, core | Every check run with its app and `external_id`. | Now. |
| R-111 | src/agent_runner/ci/github.py | read_file | REST | `GET /repos/{r}/contents/.agent/ci.json?ref={base}` | Merge pre-check in a gated repository (`required_checks`) | Once; ETag only. | write, `github.merge`, core | The checks the base defines. | The base's current file. |
| R-112 | src/agent_runner/github/migration_numbers.py | _file | REST | `GET /repos/{r}/contents/{path}?ref={base}` | Merge pre-check (`migration_refusal`); background | One per declaration file and per `released.txt`. | caller's lane, core | The series the base declares. | The base's current tip. |
| R-113 | src/agent_runner/github/migration_numbers.py | read_listing | REST | `GET /repos/{r}/contents/{dir}?ref={base}` | Same, when the base declares series | One per series directory. | caller's lane, core | The migration file names on the base. | The base's current tip. |
| R-114 | src/agent_runner/github/migration_numbers.py | read_changes | REST | `GET /repos/{r}/pulls/{n}/files` (at most 30 pages) | Same | Per page of 100. | caller's lane, core | The pull request's new and changed migrations. | The current head. |
| R-115 | src/agent_runner/github/checks_rule.py | light_for | REST | `GET /repos/{r}/pulls/{n}` | No runner code reaches this call site (the light-check rule left the device with WP-29c). | Never. | none | Nothing. | None. |
| R-116 | src/agent_runner/github/automerge.py | trusted_config | REST | `GET /repos/{r}/contents/.github/pr-guard.json?ref={default}` | No runner code reaches this call site (the light-check rule left the device with WP-29c). | Never. | none | Nothing. | None. |
| R-117 | src/agent_runner/github/checks_rule.py | workflow_runs | REST | `GET /repos/{r}/actions/runs?head_sha={sha}` (at most 10 pages) | No runner code reaches this call site (the light-check rule left the device with WP-29c). | Never. | none | Nothing. | None. |
| R-118 | src/agent_runner/github/actions.py | read_run | REST | `GET /repos/{r}/actions/runs/{id}` | get_job_logs, rerun (pre-check and executor), the run guard of a dispatch | Once per use. | caller's lane, core | Run status, attempt, head SHA, head branch. | Now; a run changes its state. |
| R-119 | src/agent_runner/github/actions.py | _head | REST | `GET /repos/{r}/pulls/{n}` or `GET /repos/{r}/commits/{ref}` | `github.get_job_logs` by number or by ref | Once. | read, `github.get_job_logs`, core | The head commit whose runs are read. | Now. |
| R-120 | src/agent_runner/github/actions.py | _runs | REST | `GET /repos/{r}/actions/runs?head_sha=&per_page=100` | Same | One page. | read, `github.get_job_logs`, core | The runs of the head. | Now. |
| R-121 | src/agent_runner/github/actions.py | get_job_logs | REST | `GET /repos/{r}/actions/runs/{id}/jobs` (paginated) | Same, per run (at most `RUNS_SHOWN`) | Per run and page of 100. | read, `github.get_job_logs`, core | The failed jobs and their steps. | Now. |
| R-122 | src/agent_runner/github/actions.py | _log | REST | `GET /repos/{r}/actions/jobs/{id}/logs` and its storage redirect | Same, per failed job (at most `JOBS_SHOWN`) | One per job; never cached. | read, `github.get_job_logs`, core | Log excerpts. | Content of a finished job. |
| R-123 | src/agent_runner/github/actions.py | _own_pull | REST | `GET /repos/{r}/pulls/{n}` | Pre-check of `github.rerun` | One per pull request of the task in the repository. | write, `github.rerun`, core | Head repository, branch and SHA against the run. | Now. |
| R-124 | src/agent_runner/github/actions.py | rerun | REST | **WRITE** `POST /repos/{r}/actions/runs/{id}/rerun-failed-jobs` or `.../rerun` | `github.rerun` executor | Once. | write, `github.rerun`, core | Starts the re-run. | A write. |
| R-125 | src/agent_runner/github/dispatch.py | _open_heads | REST | `GET /repos/{r}/pulls?head={o}:{ref}&state=open&per_page=20` | Pre-check of `github.workflow_dispatch` | Once. | write, `github.workflow_dispatch`, core | Open pull requests of the branch, their head, the default branch. | Now. |
| R-126 | src/agent_runner/github/dispatch.py | _tip | REST | `GET /repos/{r}/git/ref/heads/{ref}` | Pre-check without a pull request; executor always | Once each; fallback (note 24). | write, `github.workflow_dispatch`, core | The branch still points at the checked head. | Now; a push after the check must refuse. |
| R-127 | src/agent_runner/github/dispatch.py | _workflow_file | REST | `GET /repos/{r}/contents/.github/workflows/{w}?ref={head sha}` | Pre-check | Once per SHA and key, then cached. | write, `github.workflow_dispatch`, core | The workflow exists and declares the trigger. | None; immutable. |
| R-128 | src/agent_runner/github/dispatch.py | _compare | REST | `GET /repos/{r}/compare/{basehead}?per_page=` | Pre-check (`_own_change`, `_held`) | Once or twice; ETag only. | write, `github.workflow_dispatch`, core | Whether the branch changed the workflow file. | Now; the default branch moves. |
| R-129 | src/agent_runner/github/dispatch.py | dispatch | REST | **WRITE** `POST /repos/{r}/actions/workflows/{w}/dispatches` | `github.workflow_dispatch` executor | Once. | write, `github.workflow_dispatch`, core | `run_id` and `html_url`. | A write. |
| R-130 | src/agent_runner/github/dispatch.py | _cancelled | REST | **WRITE** `POST /repos/{r}/actions/runs/{id}/cancel` | A run started on another head | At most once. | write, `github.workflow_dispatch`, core | Cancels the wrong run. | A write. |
| R-131 | src/agent_runner/github/people.py | operator_account_id | REST | `GET /user` (the operator's token) | Co-author lookups on a platform device (commit, list_identities) | Once per daemon. | caller's lane, core, no shared gate | Whether an identity is a copy of the operator's account. | None after the first read. |
| R-132 | src/agent_runner/github/device_flow.py | start | web | `POST <web>/login/device/code` | Device request `github.connect` | Up to 3 attempts (`DEVICE_CODE_DELAYS`). | no lane, no budget | Device code and user code. | A token exchange. |
| R-133 | src/agent_runner/github/device_flow.py | poll | web | `POST <web>/login/oauth/access_token` | Same | Every `interval` (5 s by default) until approval or expiry. | no lane, no budget | The user's token. | A token exchange; nothing else tells the device. |
| R-134 | src/agent_runner/github/device_flow.py | _user | REST | `GET /user` | Same, after the token arrives or for a pasted token | Once per connect. | read, `other`, core | Login, account ID and the scopes header. | Now. |
| R-135 | src/agent_runner/github/device_flow.py | _signing | REST | **WRITE** `POST /user/ssh_signing_keys` | Same, with `signing_key: true` | Once per connect. | write method, `other`, core | Registers the signing key. | A write. |
| R-136 | src/agent_runner/github/revoke.py | revoke | REST | **WRITE** `POST /credentials/revoke` (no token) | Purge of a disconnected record this device minted | Once per disconnect. | write method, `other`, core, unauthenticated | Revokes the token at GitHub. | A write. |
| R-137 | src/agent_runner/install/build.py | fetch_input | web | `GET` of a pinned input's address, for some inputs a release download on `github.com` | Build of the device package | Once per input and digest; kept in the build cache. | no lane, no budget, unauthenticated | A pinned build input, checked against its SHA-256. | None; pinned by digest. |
| R-138 | src/agent_runner/install/hosttools.py | _install | web | `GET` of a pinned tool's address, a release download on `github.com` for one tool | Host tool installation on a device | Once per tool and digest; none while the tool is installed. | no lane, no budget, unauthenticated | A pinned program archive, checked against its SHA-256. | None; pinned by digest. |
| R-139 | src/agent_runner/vaultuse/web.py | send | web | One HTTPS request to the address the vault item names, possibly a GitHub host | Operation `web.request` of a session | Once per operation; never cached. | no lane, no budget of the platform | The answer handed to the session, note 17. | The session's own business. |
| R-140 | src/agent_runner/github/push.py | _compare | REST | `GET /repos/{r}/compare/{default}...{sha}` | Push not to a fork: the head proof's boundary walk (ADR-695) | Once per push; fallback (note 24). | write, `github.push`, core | The commits ahead of the default branch, their parents and its head. | Now; the default branch moves. |

Removed by #2106 (2026-12-22): R-115 and R-117 are gone with `checks_rule.py`, and R-116 `automerge.trusted_config` has no caller in `src` any more; its removal is a follow-up.

Added by #2486 (2026-12-24, after this inventory and outside its counts): the device request `github.release_review` (ADR-1821 section 7, `src/agent_runner/github/release_review.py`), sent by the central executor only.

- `_write` is the **WRITE** `POST /repos/{r}/pulls/{n}/reviews` with the event `APPROVE` and the released commit, since 2026-12-28 with the App `dfx-agent` in place of the person's account.
  It is the only request about the pull request; beside it is one `POST /app/installations/{id}/access_tokens` per write, for the installation the App's record names; nothing is read.
  It happens once per approved release, and at most three times when the hub's facts, read after an unclear write, show no review.
- It reads nothing at GitHub: whether the release is unmoved and whether the review stands comes from the hub's database (`POST /v1/device/requests/{id}/release-review`), which H-61 of [hub.md](hub.md) fills.

Added by #3726 (2026-12-28, after this inventory and outside its counts): the device request `github.person_act` ([ADR-3726](../adr/3726-what-a-person-may-do-on-github-works-on-the-platform.md), `src/agent_runner/github/person_act.py`), sent by the central executor only, with the person's own account.

- Every row is a **WRITE** of one act the person confirmed, sent once per request; the hub gives no second permission, so an unclear answer is never followed by a repeat.
- `_ready` is the GraphQL mutation `markPullRequestReadyForReview`: for the act `ready`, and before the merge of a draft.
- `_merge` is `PUT /repos/{r}/pulls/{n}/merge` with the pinned head and the method.
- `_write` is `POST /repos/{r}/pulls/{n}/reviews` with the event `APPROVE` and the pinned commit, `PATCH /repos/{r}/pulls/{n}` with the state `closed` or `open`, `POST /repos/{r}/actions/runs/{id}/rerun` or `…/rerun-failed-jobs`, or `POST /repos/{r}/actions/workflows/{file}/dispatches`.
- It reads nothing of a repository at GitHub: the state, the conditions and the right come from the hub's database (`POST /v1/device/requests/{id}/person-act`), and what came of the act the hub's own reader keeps.
- When the hub knows no proven account for the record it opened, it sends the one `GET /user` of `account_check` below before the write.

Added by #3819 (2026-12-28, after this inventory and outside its counts): the device request `credential.check` with the kind `github` ([ADR-3819](../adr/3819-a-person-acts-on-github-in-every-repository-and-from-the-command-line.md), `src/agent_runner/github/account_check.py`), sent by the central executor only, with the person's own account.

- `_account` is `GET /user`, once per check: the page or the command line asks for one while the hub knows no proven account of the person, at most once per visit or command.
- No delivery names the account of a token, so it cannot be replaced (`c-token`, as R-009).

Added by #5610 (2027-01-02, after this inventory and outside its counts): the operation `github.delete_branch` (`src/agent_runner/github/branches.py`), a write of the lane and the budget of `github.push`.

- Pre-check: P, as for `github.push` (the identity and R-011); no fork route, the operation deletes the branch of the repository it names.
- `gitdata.tip` reads the branch's head over the Git protocol, with R-089 as its fallback: once before the deletion, and once more only when the deletion did not answer or was refused, to name the outcome.
- `_open_from` is `GET /repos/{r}/pulls?state=open&head={owner}:{branch}&per_page=100` and `GET /repos/{r}/pulls?state=open&base={branch}&per_page=100`, once each: the repository's open pull requests from the branch and into it, which the result names.
- A later attempt of an operation whose deletion went out without an answer reads the head alone when the branch is gone: it ends as deleted without another request.
- `gitsend.remove` is the **WRITE** of the Git protocol (`git-receive-pack` with the expected commit as the old value), once: GitHub deletes the branch only while it stands at that commit.
- No other request deletes a branch: a push that fails ends the operation, and what GitHub refuses there is passed on with GitHub's own reason.

Notes:

1. `identity.resolved` wraps every `github.*` pre-check except `github.request_connection` and `github.list_identities`; `listing.execute`, `commit._person` and `identity.signs_for` call `check_account` as well, each once per record version.
2. `mint` is a `POST`, so it is in the write lane and always admitted, but it does not mark the step as writing, because its path names no repository and it carries no absolute URL (`client.request`).
3. The scan runs only when the task owner's primary record does not sign and no explicit choice or default applies; `SCANS` keeps one result per pre-check.
4. `precheck.repo_access` is the pre-check of get_pull_request, create_branch, list_issues, get_issue, list_pull_requests, list_reviews, get_checks, list_commits and get_job_logs, and the first step of `text_gate.checked` and `text_gate.issue_checked`.
5. `BriefPull` asks for `number title state isDraft url mergeable mergeStateStatus headRefName headRefOid headRepository { databaseId } baseRefName baseRefOid` and, of the last commit, `oid`, the newest check runs of its check suites (`status conclusion`) and its status contexts (`context state`).
6. `review_rule.read_sync` reads through `approval_gate.GateApi`: `pulls/{n}` (`fetch_pull`), `issues/{n}/comments`, `pulls/{n}/files`, `contents/REVIEW.md?ref=<base sha>`, `commits/<head>` and `compare/<sha>...<sha>` per declared ancestor.
7. For a carry of visual baselines (`a38_visual.cover`) the reads of note 6 gain `commits/<head>`, `git/trees/<sha>`, `collaborators/<login>/permission` and `git/blobs/<sha>`.
8. `GateApi.request` routes a `POST /graphql` of the guard to `client.graphql_read`; the review thread query `_load_threads` (`agent_cli/a38_review.py:1907`) is not on the path of `check_comment` or `read_sync`.
9. `_active_policy`, `_report_body_outcome` and `pull_markdown_and_guard_docs` were traced to `fetch_file_at_ref`, `fetch_merge_base` and `list_pull_files` only; the guard's full list of call sites is the output of grep pattern 7.
10. Before R-026 a brief read of a core repository asks the hub (`hubpull.brief`, `GET /v1/device/core-pulls/{owner}/{name}/{number}`); when the hub keeps the pull request, no GitHub request is sent at all.
11. `commit._marked` reads the head's and the base's versions of the suspect files of a merge commit through the helpers of `merge_base` (R-104); its body was not read line by line.
12. `commit._record` calls `_parent_files` again after the commit; its one answer (R-085, note 22) is named by a SHA and cached, so it sends nothing in the normal case.
13. The executor of `github.merge` (`merge_answer.execute`) sends nothing to GitHub; the hub's merge executor merges (ADR-1905).
14. The executor of `github.request_connection` (`connection.execute`) and the pre-check `listing.check` send nothing.
15. `tasks.py` only registers daemon tasks (`github_events` with `events.run`, and the tick of `github_pr_watch` with `events.keeper_pause` and `events.TICK_S`); it sends no request.
16. R-056, R-058, R-059, R-060, R-061 and R-111 live in files of the background part but are reached from session operations; they are listed here so the counts per operation are complete.
    R-116 lives in such a file too and is reached by no code.
17. R-137 to R-139 leave through `install/system.py:fetch_url` and `vaultuse/web.py:send`, not through `GitHubClient`; R-139 is a session's own request with a released credential and lies outside the plan.
18. The pre-check of `github.merge` (`merge.merge_check`) calls `_decide`, `migration_refusal` and `text_refusal` only; since WP-29c it runs neither the review rule nor the light-check rule, which the hub judges.
    `review_rule` is called by `contexts/obligations` (the review facts of a merged pull request, background work); `ready_rule` names no call site of it since WP-29b (#1939); `checks_rule` is named by no other module.
19. 2026-12-22 (ADR-2032): R-090 answers the commits between both ends with their `verification` and `parents`, which `brought` takes instead of R-092, so R-092 is sent only for a brought commit the compare did not list.
    A listed commit is not read by the push, so the first later read of a pushed head by SHA on the same daemon and cache key (R-045, R-079, R-081) is the counted one instead.
20. 2026-12-23 (ADR-2032, pull request B), always: the pre-check of `github.update_pull_request` reads the pull request once for the text rule, the Ready target and the facts of the label `ci` (R-037 twice and R-054's pull read become one read per pre-check).
    Its executor reads it once (R-062 before the write); R-062 after the write ends where GitHub's answers to the writes give the result (a title or text `PATCH`, a label replacement, both, either with `draft` true) and stays for `draft` alone, the company App's label steps without a text and an added `ci` without a named default branch.
    A Review 1 comment's guard reads the pull request once per check (R-043); R-050 stays, at most one read per defect-free Review 1 comment, at the instant of the label decision.
    Measured on the App installation's `core` budget on 2026-12-23, 10:00-12:59 UTC: 263 `PATCH /repos/{r}/pulls/{n}` in about 3 hours, about 88 an hour.
    With the switch `hub_pull_facts`: before R-037 (the text rule's read, not the Ready target's) and the first read of R-062 the device asks `GET /v1/device/core-pulls/{owner}/{name}/{number}?session=&operation=` (`hubpull.facts`); while the hub keeps the facts fresh R-037 is not sent.
    Both reads of R-062 are not sent for the first attempt of an update without `draft` whose labels, if any, are one replacement (`pull_update.hub_may_answer`; the second read is replaced by the writes' own answers); every other update and R-050 keep their reads.
22. 2026-12-23 (ADR-2032, #2313), always: a commit's tree and its file list come from one request, `GET /repos/{r}/git/trees/{commit}?recursive=1` (`merge_base.commit_tree`).
    Asked with a commit, GitHub's trees API lists its root tree and names the commit in the answer's `sha` (seen on 2026-12-24); the double answers the same way.
    The tree is the one the listed entries make (`gitobj.listing_root`); a listing GitHub cut (`truncated`) is `size_exceeded`, without another request.
    R-084 and R-095 are no longer sent; R-085 and R-103 take the commit's SHA in place of the tree's.
    So `commit._parent_files`, `merge_base.tree_files` and the tip of `github.rebase` send one request per commit and cache key where they sent two.
    The answer is kept like every answer of an object named by its SHA (`quota.immutable`), so a second read of the same commit on the same daemon and key sends nothing, as before.
    An answer whose `sha` has another object format is `upstream_error`; nothing is written on it.
    One whose `sha` is neither the commit nor the tree the listed entries make, every subtree as listed, is `upstream_error` as well, so an empty commit keeps exactly the parent's tree (#2342).
21. 2026-12-23 (ADR-2032, #2299), always: `github.get_pull_request` asks GitHub for the pull request once per operation (R-026 or R-027), also while GitHub computes `mergeable`.
    A `mergeable` still unknown is answered `null` and is never read again in the same operation; the waits of 1 s and 2 s end for this operation, and the conflict watch keeps them (B-003 of the background part).
23. 2026-12-26 (ADR-370 addendum of that day, #3032), always: an object GitHub gave the daemon once is not asked for again, and missing contents come with one request GitHub does not count.
    R-104: the missing blobs of a merge, a rebase, a merge commit's marker check and the migration check come with one Git fetch, `POST <web>/{r}.git/git-upload-pack` with one `want` per blob (`objects.fetch`), as `github.bundle` fetches its pack (R-082).
    The contents are checked against their SHA and kept as GitHub's REST answers; `GET /git/blobs/{sha}` is sent only for a blob the fetch did not bring.
    R-080: a merge reads a tarball only while more than `BLOB_READS_CHEAP` contents are missing after that fetch, or more than `MAX_BLOB_READS` before it.
    R-079, R-081 and the commit read of R-119's `ref` form: a full SHA that an earlier answer named as a commit of the repository (`objects.commits_named`) is resolved without a request.
    R-078: the workflow files of the pushed commit come from its kept listing when there is one (`push._workflow_files`), as after every `github.commit` of the same daemon, instead of one counted read of the directory per push.
    R-090, and the comparison of R-078: when the daemon made every commit from the branch's tip to the pushed one, GitHub's answers to their creation name the parents and the verification, so nothing is compared (`push._made`, `commit.keep_made`).
    A commit GitHub did not call verified when it was made is compared as before.
    R-085, R-101 and R-103 keep their reads; their kept answers are compressed and no longer drive out the answers with an `ETag`.
24. 2026-12-26 (ADR-370 addendum of that day, "Git data travels over the Git protocol", #3055), always: refs, commits, trees and contents come and go over Git's smart HTTP protocol, whose requests GitHub does not count.
    A row this note names is the way back: it is sent only when the Git protocol does not answer, with the same meaning and the same refusals as before.
    Refs (`gitdata.tip`, `gitdata.resolve`, `ls-refs`): R-020, R-075 for a branch, R-079, R-081, R-083, R-089, R-100 and the branch reads of R-016 and R-126.
    A short SHA is still completed by GitHub (R-075, R-079, R-081): the Git protocol has no such question.
    The commit graph (`gitdata.merge_base`, `gitdata.contains`, `gitdata.line`): R-090, R-094, R-096, R-101, R-102 and the comparison of R-078.
    Trees (`gitdata.listings`): R-085, R-103 and the directory of R-078.
    Contents (`objects.fetch`, `archives.plain`): R-080 and R-104.
    Since #3066 also single files and directories by path (`gitfiles.contents`, through `absent.contents`): R-035, R-044, R-060, R-111, R-112, R-113, R-127 and the file of R-049.
    Since #3066 also the paths a new pull request changes (`gitfiles.changed`): R-036.
    A link or a submodule on the path, a file above 1 MiB and, for R-036, 300 paths or more are asked over REST.
    New blobs and trees (`gitsend.held`): R-086, R-087 and R-105 of a commit or a rebase come with one push of a temporary ref that is deleted again.
    Moves of a branch (`gitsend.move`): R-076, R-091 and R-098.
    What stays counted: R-088 and R-097, one per commit, since GitHub signs a commit or takes its signature only there.
    R-090 and R-092 stay for the `verification` of commits this daemon did not make, one comparison for all of them.
25. 2026-12-26 (ADR-2032 S9b and S9c, #3054), always: a full `github.get_pull_request` and `github.list_reviews` ask the hub's mirror first (`mirror.pull`, `mirror.comments`, `mirror.reviews`).
    R-027 of the full read, R-029, R-106 and R-107 of `github.list_reviews` are sent only for a part the hub does not answer; R-027 of the watch and R-106 and R-107 of `github.merge` stay.
    R-028 becomes one comparison of the base and head commit named by their SHA, kept for good, so it is sent once per head and daemon; the paginated list stays for more than 300 files, a comparison of another length and a pull request the hub did not answer.
26. 2026-12-26 (ADR-2032 S9e, #3054), always: `github.get_checks` with its wait and `github.get_job_logs` by number or ref ask the hub's mirror first (`mirror.checks`, `mirror.runs`).
    R-030 and R-031 of `github.get_checks`, R-119 and R-120 are sent only for a commit the hub does not answer; R-030 and R-031 of a brief read's fallback and of `github.merge` stay.
    R-121 is sent only for the runs the hub names `failed`; without the hub's answer for every run, as before.
27. 2026-12-26 (ADR-2032 S9b, #3054), always: R-074 is sent only for a list the hub does not answer (`mirror.pulls`): ended pull requests, the order `updated`, and a repository whose two witnesses differ.

## 3. Timers and constants

| Name | File | Value | What it paces |
|---|---|---|---|
| `TIMEOUT_S` | github/client.py | 30 s | One HTTP exchange. |
| `UPLOAD_PACK_TIMEOUT_S` | github/client.py | 300 s | One Git fetch or push. |
| `RATE_WAIT_MAX_S` | github/client.py | 60 s | The longest wait inside a request for a closed gate or a reset. |
| `DEFAULT_RETRY_AFTER_S`, `quota.DEFAULT_WAIT_S` | github/client.py, github/quota.py | 60 s | The wait when GitHub names no reset and no `Retry-After`. |
| `RETRY_AFTER_MAX_S` | github/client.py | 3600 s | The cap of a `Retry-After`. |
| `PER_PAGE` | github/client.py | 100 | The page size of `items`. |
| `FRESH_REPO_S` | github/quota.py | 300 s | Fresh window of `GET /repos/{r}` without a live hook. |
| `FRESH_CHECKS_S` | github/quota.py | 60 s | Fresh window of the checks of a SHA without a live hook; the get_checks fallback. |
| `FRESH_LIVE_S` | github/quota.py | 600 s | Both windows and the get_checks fallback while the owner's webhooks are live. |
| `WINDOW_S` | github/quota.py | 3600 s | GitHub's rate window. |
| `RESERVE_SHARE`, `FLOOR_READ`, `FAIR_FROM` | github/quota.py | 0.4, 0.15, 0.5 | Floors of the background and read lanes; the start of the fair share. |
| `CACHE_BYTES`, `CACHE_ENTRY_BYTES` | github/quota.py | 256 MiB, 32 MiB | The size of the response cache. |
| `EVENT_KEYS` | github/quota.py | 100 000 | The event scopes the cache tracks. |
| `PULL_S` | github/events.py | 60 s | The longest gap between two reads of the hub's event feed. |
| `LIVE_S` | github/events.py | 180 s | How long an owner counts as live after an answer of the feed. |
| `REFUSED_S` | github/events.py | 3600 s | The pause after the hub refuses the feed with `403`. |
| `KEEPER_MIN_S` | github/events.py | 15 s | The gap before an early tick of `github_pr_watch` an event asked for. |
| `DRAIN_CHECK_S` | github/events.py | 30 s | The longest single wait step of get_checks. |
| `MAX_PAGES` | github/events.py | 20 | Feed pages per pull. |
| `REREAD_DELAYS` | github/pulls.py | 1 s, 2 s | The watch's repeated reads of a pull request while `mergeable` is null. |
| `CHECKS_SHOWN`, `REVIEWS_SHOWN` | github/merge.py | 1000, 100 | Up to 10 pages of check runs per read. |
| `LOCK_WAIT_S`, `LOCK_POLL_S` | github/merge.py | 120 s, 0.5 s | The merge lock (the store only, no GitHub request). |
| `TOKEN_MARGIN_S` | github/app.py | 300 s | Renewal of an installation token before its expiry. |
| `INSTALLATION_TTL_S` | github/app.py | 3600 s | The kept installation ID and permissions. |
| `READY_DELAYS` | github/fork.py | 1, 2, 4, 8 s | The polls for a new fork's default branch. |
| `DEVICE_CODE_DELAYS` | github/device_flow.py | 2 s, 8 s | The retries of the device code request. |
| `DEFAULT_INTERVAL`, `MAX_INTERVAL` | github/device_flow.py | 5 s, 120 s | The interval of the device flow's token poll. |
| `UNREACHABLE_LIMIT`, `MAX_EXPIRES` | github/device_flow.py | 5, 3600 s | Failed polls in a row; the longest flow. |
| `CALL_TIMEOUT_S`, `MAX_PAGES` | github/a38.py | 120 s, 30 | One guard request; the guard's pagination. |
| `COMMENT_PAGES` | github/review_once.py, github/label_ci.py | 10 | Comment pages read for the review facts. |
| `WORKFLOW_PAGES` | github/checks_rule.py | 10 | Workflow run pages of the light-check rule, which no code reaches; removed by #2106 (2026-12-22). |
| `FILE_PAGES` | github/pull_text.py | `readme_only.MAX_FILES // 100` | File pages of the Markdown-only read. |
| `MAX_FILE_PAGES` | github/migration_numbers.py | 30 | File pages of the migration check. |
| `SCAN_PER_PAGE`, `SCAN_PAGES` | github/issues.py | 100, 10 | The pages one `list_issues` reads. |
| `MAX_PULLS` | github/dispatch.py, github/pullbatch.py | 20, 50 | Pull requests per dispatch read; per GraphQL batch. |
| `MAX_COMMITS` | github/dispatch.py, github/rebase.py | 100 | Commits per compare page; commits a rebase replays. |
| `MAX_BROUGHT`, `MAX_PULL_COMMITS`, `MAX_COMPARE_FILES`, `MAX_DIRECTORY_FILES` | github/push.py | 100, 250, 300, 1000 | Verification reads after a push; the bounds of the lists. |
| `MAX_BLOB_READS`, `BLOB_READS_CHEAP`, `BLOB_PARALLEL` | github/merge_base.py | 1000, 20, 8 | The blob reads of a merge after the Git fetch. |
| `PACK_LIMIT`, `CONTENT_LIMIT`, `WANTS_MAX` | github/objects.py | 64 MiB, 256 MiB, 1000 | The bounds of one Git fetch of blobs. |
| `OBJECT_BYTES`, `CACHE_BYTES`, `COMMITS_KEPT` | github/quota.py | 256 MiB, 256 MiB, 100 000 | The bounds of the kept objects, answers and commit names. |
| `LIMIT_S` | github/merge_base.py | 600 s | The time limit of a merge before its import. |
| `INLINE_BYTES` | github/commit.py | 2 MiB | Texts sent inline in one tree write. |
| `RUNS_SHOWN`, `JOBS_SHOWN`, `LOG_BYTES` | github/actions.py | 20, 20, 64 MiB | Runs, jobs and log size of `get_job_logs`. |
| `RETRY_DELAYS`, `RETRY_AFTER_MAX_S` | operations/pipeline.py | 2, 8, 30 s and 60 s | An executor's retries of a retryable failure. |
| `HOLD_S` | operations/pipeline.py | 900 s | The hold for a connection or for access. |
| `ACCESS_RECHECK_S` | operations/pipeline.py | 30 s | The next check of an access hold, which repeats the pre-check's reads. |
| `QUOTA_HOLD_S`, `QUOTA_MARGIN_S`, `QUOTA_MIN_WAIT_S` | operations/pipeline.py | 7200 s, 2 s, 10 s | The hold for the quota. |
| `UNAVAILABLE_RECHECK_S` | operations/pipeline.py | 30 s | The next check after GitHub failed. |
| `PERIOD_S` | operations/pipeline.py | 5 s | The pipeline's scan of held operations. |

## 4. What already uses deliveries

The device reads `GET /v1/device/github-events?after=<seq>` (`events.pull`) on every hint `github_events` (`events.hint`, registered in `hints.py`) and at least every `PULL_S` (`events.run`).
The routed fields (repository, head SHA, number, state) arrive sealed for the platform key and are opened in `events.opened`.
`events.apply` routes each event: it ends kept answers with `ResponseCache.touch` and wakes waits with `Waiters.wake`.

| Event | Ends which kept answers | Wakes |
|---|---|---|
| `push` | Everything of the repository: the fresh `GET /repos/{r}` and every fresh check answer of it. | The next tick of `github_pr_watch` (`Feed.keeper`, `keeper_pause`). |
| `check_suite`, `workflow_run`, `status` (every action) | The check runs and the status of that SHA (`sha:<sha>`). | `events.wait` of that commit, which is `merge.get_checks`. |
| `check_run` `created` or `rerequested` | The same. | The same. |
| `check_run` `completed` with a conclusion that is no success | The same. | The same. |
| `check_run` otherwise (`in_progress`, completed and good) | Nothing. | Nothing. |
| `pull_request` | Nothing. | The next tick of `github_pr_watch` only. |
| `pull_request_review`, `issue_comment` | Nothing. | Nothing. |

Since 2026-12-23 (#2272) a `push` ends every fresh check answer of the repository but no longer the fresh `GET /repos/{r}`, which an event about the repository's settings (`events.SETTINGS_EVENTS`) ends.

- Every routed event is also handed to `approval_gate.wake` (`events.route`), which is background work.
- A good conclusion is `success`, `neutral` or `skipped` (`events.GOOD_CONCLUSIONS`).

Liveness: `events.route` marks the owners of hooks with `delivered_at` live for `LIVE_S`, and only while the device can open what the hub seals.
`fresh_for` and `events.fallback_s` then use 600 s instead of 300 s and 60 s.

What still polls GitHub after this:

- `merge.get_checks` reads R-030 and R-031 again after each event of its commit, and without one after `fallback_s`: every 60 s without a live hook, every 600 s with one.
- Every read of a pull request asks GitHub each time: R-027, R-037, R-039, R-040, R-043, R-050, R-054, R-062, R-099, R-106, R-119 and R-123.
  A `pull_request` event ends nothing, because no answer of a pull request is kept fresh; only the `ETag` can make such a read a free `304`.
- The comments, reviews, timeline, files and commits of a pull request are asked each time (R-029, R-041, R-048, R-055, R-057, R-107, R-108, R-114); no event is routed to them.
- Branch tips are asked each time (R-083, R-089, R-100, R-126); a `push` event ends the repository's check answers, but no tip is kept fresh.
- `mergeable` costs up to two timed repeated reads (1 s, 2 s) per read of a pull request.
  Since 2026-12-23 (#2299) only the conflict watch's read does (`read_pull` with `settled`); `github.get_pull_request` reads once (note 21).
- Workflow runs and jobs are asked each time (R-118, R-120, R-121).
- The brief `github.get_pull_request` of a core repository is the one read already answered from the hub's state (`hubpull.brief`, note 10).

## 5. Requests per operation

The common prelude, written P below:

- Identity: R-001 (or R-002) once per record version and daemon.
- App token: for an App, R-003 or R-004 once an hour and R-007 once per token key an hour.
- Repository: R-010 or R-011, none while fresh.

Fact reads are candidates for an answer from a model kept from deliveries; content reads are not.
An ID in square brackets is sent only under the condition its row of section 2 names.
Counts that depend on data are per page or per item, as the code says.

Since 2026-12-26 (note 24) the rows marked "Fallback" are sent only when the Git protocol does not answer.
Beyond the prelude, GitHub then counts per operation:

| Operation | Counted requests |
|---|---|
| `github.checkout`, `github.bundle` | 0; 1 for a short SHA (R-079, R-081) |
| `github.merge_base` | 1, the pull request itself (R-099) |
| `github.commit` | 1, the commit (R-088) |
| `github.push`, `github.create_branch` | 0; 1 for the signatures of commits this daemon did not make (R-090) |
| `github.rebase` | 1 per replayed commit (R-097) |

- `github.list_repositories`
  - Pre-check: the identity only.
  - Executor: R-022 and R-023 per installation, or R-024, or R-006 and R-025.
  - Fact reads: none (installation lists).
  - Content reads: none.
  - Identity and token: R-001 or R-002, and R-007 per installation.
- `github.get_pull_request`, brief
  - Pre-check: P.
  - Executor: none when the hub answers; else R-026 once; as the REST fallback R-027 once, R-030 and R-031.
  - Fact reads: all of them.
  - Content reads: none.
- `github.get_pull_request`, full
  - Pre-check: P.
  - Executor: R-027 once, R-028 per 100 files, R-029 per 100 comments.
  - Fact reads: R-027, R-029.
  - Content reads: R-028 (patches).
- `github.list_pull_requests`
  - Pre-check: P.
  - Executor: R-074 once, a fact read.
- `github.list_issues`
  - Pre-check: P.
  - Executor: R-068 one to ten times, a fact read.
- `github.get_issue`
  - Pre-check: P.
  - Executor: R-069 and R-070, both fact reads.
- `github.create_issue`
  - Pre-check: P.
  - Executor: R-071, a write.
- `github.update_issue`
  - Pre-check: P, and R-054 when the labels name `ci`.
  - Executor: R-072, then R-073, a write.
  - Fact reads: R-054, R-072.
- `github.comment`, a plain comment
  - Pre-check: P.
  - Executor: R-053, a write.
- `github.comment`, a review record
  - Pre-check: P, R-040, R-041 per page.
  - Executor: R-042, R-043, R-044, R-045 once or twice, R-046 per page, [R-047], R-050, [R-051], R-053.
  - Fact reads: R-040, R-041, R-043, R-046, R-050.
  - Content reads: R-044, R-045, R-047, all named by a SHA and cached.
  - Identity and token: P, R-042.
- `github.comment`, a local CI report
  - Pre-check: P.
  - Executor: R-042, R-043, R-049, R-046, R-044, R-045, R-048, R-053.
  - Fact reads: R-043, R-046, R-048.
  - Content reads: R-049, R-044, R-045.
- `github.create_pull_request`
  - Pre-check: P, the fork route (R-012 to R-016) when the identity may not push, R-035 one to four times, [R-036].
    - R-035 reads the listing of `.github`, then up to 3 paths of `CONTRIBUTING.md`.
  - Executor: R-033, R-034 (a write), [R-033 again].
  - Fact reads: R-033.
  - Content reads: R-035, R-036.
- `github.update_pull_request`, text or labels
  - Pre-check: P, R-037, R-035 one to four times, [R-038], [R-054, R-055, R-056].
    - R-035 reads the listing of `.github`, then up to 3 paths of `CONTRIBUTING.md`.
  - Executor: R-062, [R-063], [R-064], R-062, [R-067].
  - Fact reads: R-037, R-038, R-054, R-055, R-062.
  - Content reads: R-035.
- `github.update_pull_request`, `draft: false`
  - Pre-check: as above, and R-037; the Ready rule (R-057, [R-058], R-059, R-060, R-061) names no call site since WP-29b (#1939): the device names the head in `ready_target` and the hub decides (H3e).
  - Executor: R-062, [R-064], R-062; no Ready write: R-066 names no call site since WP-29b (#1939), the hub's job `prflow.ready` writes Ready (hub.md).
  - Fact reads: R-037, R-062.
  - Content reads: as for text or labels.
- `github.create_branch`
  - Pre-check: P, and the fork route when the identity may not push.
  - Executor: R-075, [R-019, R-020, R-021], [R-077, R-078], R-076 (a write).
  - Fact reads: R-075 (a tip).
  - Content reads: R-078.
- `github.checkout`
  - Pre-check: R-011, R-079.
  - Executor: R-080, none for a commit already kept.
  - Fact reads: R-079 for a branch.
  - Content reads: R-080.
- `github.bundle`
  - Pre-check: R-011, R-081 once or twice.
  - Executor: R-082 once (Git transport).
  - Fact reads: R-081 for a branch.
  - Content reads: R-082.
- `github.commit`
  - Pre-check: [R-001 per author and committer record], R-011, the fork route, R-083, R-085; for a merge commit R-085 and R-104 again.
  - Executor: [R-019, R-020], R-086 per binary file, R-087 once or twice, R-088.
  - Fact reads: R-083 (a tip).
  - Content reads: R-085, R-104, all cached.
  - Identity and token: P, [R-131].
- `github.push`
  - Pre-check: R-011 and the fork route; for an App R-089 and R-078; with merge rules of the workgroup R-011 again.
    - R-078 lists the workflow files of the commit and of the default branch when its compare names no workflow; the second list only when the first has files.
  - Executor: R-089, [R-090], R-091 (a write), [R-089 to settle], R-092 per brought commit that R-090 did not list (none for a fast-forward of up to 250 commits: the compare lists them with their verification).
  - Fact reads: R-089 (a tip).
  - Content reads: R-090, R-078, and R-092 (the verification, cached).
- `github.list_commits`
  - Pre-check: P.
  - Executor: R-093 per 100, a fact read.
- `github.rebase`
  - Pre-check: the identity, R-011, the fork route, R-089 twice.
  - Executor: R-094, R-103 once per commit, R-104 as needed, [R-086] and R-087 per commit, R-097 per commit, R-089, [R-077, R-078], R-098, R-092 per commit.
    - R-103 lists the tip, the merge base and each replayed commit, each once.
    - For an App, R-089 and [R-096] recover an earlier attempt first, and R-097 skips a commit that recovery found written.
    - [R-086] writes a merged content that is no inline text, and, after a refused or different inline tree, each distinct inline content not already posted, which a second R-087 follows.
  - Fact reads: R-089 (tips).
    - For an App, R-089 also reads the branch for the recovery, and [R-096] is the recovery's read.
  - Content reads: R-094, R-103, R-104, all cached.
- `github.merge_base`
  - Pre-check: R-011, the fork route, R-099, R-100, R-101, [R-103, R-102 once or twice].
  - Executor: none when up to date; else R-103 three times, one Git fetch (note 23), [R-080 up to twice, R-104 up to 1000 times, R-105].
  - Fact reads: R-099, R-100, R-102.
  - Content reads: R-101, R-103, R-080, R-104.
- `github.list_reviews`
  - Pre-check: P.
  - Executor: R-106, R-107 per 100, both fact reads.
- `github.get_checks`
  - Pre-check: P.
  - Executor: R-030 per 100 and R-031, per read; both fact reads.
- `github.get_checks` with `wait_seconds`
  - Pre-check: P.
  - Executor: the first read, then one read per event of the commit or per fallback time (60 s or 600 s) until the checks are no longer pending.
- `github.merge`
  - Pre-check, the pull request and the criteria: R-106, [R-108], [R-030, R-031], [R-111, R-109, R-110], [R-107].
  - Pre-check, the migration check: R-112 once or twice, then R-113, R-114 and R-104 when the base declares series.
  - Pre-check, the text rule: R-039, R-035, [R-038].
  - Pre-check, the review rule and the light-check rule: none (note 18).
  - Executor: none (note 13).
  - Fact reads: R-106, R-107, R-108, R-030, R-031, R-109, R-110, R-114, R-039, R-038.
  - Content reads: R-111, R-112, R-113, R-104, R-035.
- `github.get_job_logs`
  - Pre-check: P.
  - Executor: R-118, or R-119 and R-120; R-121 per run; R-122 per failed job.
  - Fact reads: R-118, R-119, R-120, R-121.
  - Content reads: R-122.
- `github.rerun`
  - Pre-check: R-011, R-118, R-123 per pull request of the task.
  - Executor: R-118, R-124 (a write).
  - Fact reads: R-118, R-123.
- `github.workflow_dispatch`
  - Pre-check: R-125, [R-126], R-127, R-128 once or twice; no `GET /repos/{r}`.
  - Executor: R-126, R-129 (a write), R-118, [R-130].
  - Fact reads: R-125, R-126, R-118.
  - Content reads: R-127, R-128.
- `github.list_identities`
  - Pre-check: none.
  - Executor: R-001 per keyed record not checked yet, [R-131]; all identity reads.
- `github.request_connection`
  - Pre-check: R-009, an identity read.
  - Executor: none.
- `github.connect` (a device request, no session operation)
  - R-132 one to three times, R-133 every interval, R-134, [R-135]; all identity and token requests.

The share of `304` answers and of fresh hits cannot be derived from the code.
Needs production figure: `sum by (type, endpoint, outcome) (increase(agent_runner_github_requests_total[1h]))`.
ADR-798 names this query as its first check after the release and says that a session cannot read the monitoring.

Measured figures in the repository's documents:

- ADR-1051, "Measured load of the hour 14:07-15:07" (2026-12-12): 1 343 operations in the hour.
  By type: `get_pull_request` 302, `bundle` 146, `commit` 135, `push` 122, `checkout` 110, `comment` 111, `get_checks` 75, `update_pull_request` 75, `get_issue` 61, `list_commits` 35, `merge_base` 45, others about 126.
- The same section: the installation's limit of 6 750 was used up 35 minutes in, "about 11 550 an hour extrapolated", "some 8.6 per operation with the background work" and the CI controller.
  "About 600 of them were write methods in the busiest hour."
- The same section says that only the operations per type and that total are measured.
  The split "6 996 requests of operations (5.2 per operation; write lane 3 103, read lane 3 893), 4 310 of background work" is calibrated to the total, and its parts are estimates from the code paths.
- ADR-1051, the options: the change of ADR-1052 gives "59 % fewer counted requests on a test load: about 2.1 instead of 5.2 per operation".
  Live webhooks for the App are estimated at "about 350-450 fewer" an hour.
- ADR-798, "Measured consumers", the hour before each exhaustion (2026-12-08 08:00-09:00, then 2026-12-07 20:00-21:00).
  `get_pull_request` 377 and 277, `bundle` 219 and 90, `get_checks` 172 and 141, `commit` 167 and 147, `push` 149 and 110, `checkout` 160 and 157, `update_pull_request` 99 and 77.
  `comment` 97 and 79, `get_issue` 71 and 98, `create_pull_request` 38 and 32, `list_commits` 34 and 37, `get_job_logs` 28 and 0, `list_pull_requests` 22 and 30, all `github.*` 1 669 and 1 352.
- ADR-798, the estimate for 2026-12-08 08:00-09:00 (an estimate, no measurement): commits about 1 800, pull request reads about 1 300, pushes about 450, check reads about 350, comments about 400, bundles and checkouts about 600, the rest and the keeper about 500.
  Together "some 5 400 counted requests".
- ADR-809, the table of its test load: per hour "about 2 220 `core` requests before, 1 530 after"; of the 230 saved, 210 are the keeper's reads.
- `docs/platform/measurements/github-webhooks.md` measures the timing of the hub's webhook route only (4 320 requests, the slowest 96.7 ms); it holds no request counts of the runner.

## 6. Writes

Every write of this part, with the reads it does before and after itself:

- R-007, mint a token: before R-003 or R-004 (kept an hour); after none.
- R-019, create a fork: before the fork search R-012 to R-015 in the pre-check; after R-020 one to five times.
- R-021, merge-upstream: before R-075; after none.
- R-034, open a pull request: before P, R-035, [R-036], R-033; after R-033 again only on a `422`.
- R-051, add the label `ci`: before R-050; after none.
- R-052, remove the label `ci`: only after a failed R-053; no read.
- R-053, post a comment: before, for a review, R-040, R-041, R-042, R-043 to R-047 and R-050; before, for a report, R-042, R-043, R-046, R-048 and R-049; after none.
- R-063, patch the title or the text: before R-037, R-035, [R-038], R-062; after R-062.
- R-064, patch the labels: before [R-054, R-055, R-056], R-062; after R-062.
- R-065, convert to draft: before R-062; after R-062.
- R-066, mark ready: names no call site since WP-29b (#1939); before it were R-037, R-057, [R-058], R-059, R-060, R-061, the whole Ready rule again and R-062, after it R-062.
- R-067, dispatch the gate: before the second R-062; after none.
- R-071, create an issue: before P; after none.
- R-073, patch an issue: before [R-054], R-072; after none.
- R-076, create a branch: before R-075, [R-077, R-078]; after R-089 only on a retry that finds the branch.
- R-086, R-087, R-088, the blobs, the tree and the commit: before R-083, R-085; after none that is counted (note 12).
- R-091, create or move a ref: before R-089, [R-090]; after [R-089 to settle] and R-092 per brought commit that R-090 did not list (none after a move of up to 250 commits).
- R-097 and R-098, the replayed commits and the move: before R-089 twice, R-094, R-103, R-104, [R-096], R-089, [R-077, R-078]; after [R-089 to settle] and R-092 per commit.
  - Before them also [R-086] and R-087 per commit, and for an App the recovery's R-089 before [R-096].
- R-105, a hidden blob: before R-099 to R-104; after none.
- R-124, re-run: before R-011, R-118, R-123, R-118; after none.
- R-129, dispatch a workflow: before R-125, R-127, R-128, R-126; after R-118.
- R-130, cancel a run: before R-118; after none.
- R-135, register a signing key: before R-134; after none.
- R-136, revoke a token: no read.

Any write to a repository ends the fresh answers of that repository on the daemon and puts the rest of its step into the write lane.
Since 2026-12-23 a write of content leaves one of them fresh, the answer of `GET /repos/{r}` itself (section 2, "Fresh windows").
`github.merge` itself is no write of the device (note 13).

## 7. Verdict per row

The verdict codes are those of ADR-2032 section 3.3, split as the plan splits them.

- `a`: replaced completely; the fact comes from stored deliveries and this call site's request is removed.
- `b`: replaced except for a read of the hub's synchronizer on a stated interval or at a stated trigger.
- `c-event`: no delivery carries the fact; the hub reads it once after a delivery says its inputs changed, and this call site reads the mirror.
- `c-key`: no delivery carries the fact, and it is immutable per key; it is read once per key and kept, and this call site reads the kept answer.
- `c-content`: a transfer of content; it stays.
- `c-token`: a token or identity exchange; it stays.
- `c-direct`: a read that stays with its operation because no delivery can carry the fact in time or at all; an exception to E-93 point 3 that only the owner decides (O-8).
- `a (conditional)`: `a` once the named open point of `webhook-facts.md` or of the plan is confirmed by the comparison; until then the read stays.
- `write`: a write at GitHub; it stays, and its own delivery confirms its effect.
- `none`: no code reaches this call site at this commit.

The column Package names the work package of ADR-2032 section 9; `-` marks a row that stays unchanged.

| ID | Verdict | Fact comes from | Read that remains | Package |
|---|---|---|---|---|
| R-001 | `c-token` | No delivery names the account of a token. | `GET /user` once per record version and daemon. | - |
| R-002 | `c-token` | No delivery proves an App's key. | `GET /app` once per record version and daemon. | - |
| R-003 | `b` | `installation`, `installation_repositories`. | The hub's hourly reconciliation of the installation. | S5 |
| R-004 | `b` | `installation` (its `permissions`). | The hub's hourly reconciliation of the installation. | S5 |
| R-005 | `b` | `installation`. | The hub's hourly reconciliation of the App's installations. | S5 |
| R-006 | `b` | `installation`. | The hub's hourly reconciliation of the App's installations. | S5 |
| R-007 | `c-token` | A token is issued, not announced. | One exchange per token key and lifetime. | - |
| R-008 | `a + c-direct` | `repository` and the repository object of every payload. | The identity's own permission, read by the operation (open decision O-8). | S9 |
| R-009 | `c-token` | No delivery tells whether a token is still valid. | `GET /user` once per pre-check. | - |
| R-010 | `a + c-direct` | `repository` and the repository object of every payload. | The identity's own permission, read by the operation (open decision O-8). | S9 |
| R-011 | `a + c-direct` | `repository` and the repository object of every payload. | The identity's own permission, read by the operation (open decision O-8). | S9 |
| R-012 | `c-token` | No delivery names the login of a token. | `GET /user` once per pre-check of a write through a fork. | - |
| R-013 | `c-direct` | No delivery: the fork belongs to an owner without a hook. | This read, open decision O-8. | - |
| R-014 | `a` | `fork` of the parent (the forkee and its owner), after the first import. | None. | S9 |
| R-015 | `c-direct` | No delivery: the fork belongs to an owner without a hook. | This read, open decision O-8. | - |
| R-016 | `c-direct` | No delivery: the fork belongs to an owner without a hook. | This read, open decision O-8. | - |
| R-017 | `c-token` | No delivery tells what a person's token may see. | The installation list of the token, as today. | - |
| R-018 | `c-token` | No delivery tells what a person's token may see. | The repository list of the token's installations, as today. | - |
| R-019 | `write` | `fork` confirms it. | The write. | - |
| R-020 | `c-direct` | No delivery: the fork belongs to an owner without a hook. | This read, open decision O-8. | - |
| R-021 | `write` | A fork outside the hooked owner confirms nothing. | The write. | - |
| R-022 | `c-token` | No delivery tells what a person's account may see. | The installation list of the token, as today. | - |
| R-023 | `c-token` | No delivery tells what a person's account may see. | The repository list per installation, as today. | - |
| R-024 | `c-token` | No delivery tells what a person's account may see. | The repository list of the account, as today. | - |
| R-025 | `b` | `installation_repositories`, `repository`. | The hub's hourly reconciliation of the installation's repositories. | S5 |
| R-026 | `a (conditional) + c-event` | `pull_request`, `check_run`, `check_suite`, `status`. | The hub's merge state per head and base; the check runs stay until V1 holds; note N1. | S9 |
| R-027 | `a + c-event` | `pull_request` (every action). | The hub's batched merge state per pair of head and base commit; notes N1, N2, N3. | S9 |
| R-028 | `c-content` | No payload carries the patches. | The files with their patches, per page. | - |
| R-029 | `a` | `issue_comment`. | None beyond notes N2 and N3. | S9 |
| R-030 | `a (conditional)` | `check_run`, `check_suite`. | Stays until the comparison of S4 shows the check runs of other Apps arrive (V1). | S10 |
| R-031 | `a` | `status`. | None. | S10 |
| R-032 | `a + c-event` | `pull_request`, `push`. | The hub's batched merge state per pair of head and base commit; note N1. | S11 |
| R-033 | `a` | `pull_request` (head, base, state, author, creation time). | None. | S9 |
| R-034 | `write` | `pull_request` `opened` confirms it. | The write. | - |
| R-035 | `c-event` | `push` to the base branch that names the path. | One read of the hub per such push; the parsed rule is kept. | S6 |
| R-036 | `c-key` | `push` gives both tips; no payload lists the files between them. | One comparison per pair of commits, kept. | S6 |
| R-037 | `a` | `pull_request` (base, draft, `changed_files`, author type). | None. | S9 |
| R-038 | `c-key` | No payload lists the files of a pull request. | One read of the file names per head and base, kept. | S6 |
| R-039 | `a` | `pull_request` `edited` (title and text). | None beyond note N2. | S9 |
| R-040 | `a` | `pull_request` (head, author). | None. | S9 |
| R-041 | `a` | `issue_comment`, with the review record parsed at projection. | None. | S9 |
| R-042 | `c-token` | No delivery names the account of a token. | `GET /user` once per review or report comment of a person's token. | - |
| R-043 | `a` | `pull_request` (head, base commit, author). | None. | S9 |
| R-044 | `c-key` | No payload carries whether a file exists at a commit. | One read per base commit, kept. | S6 |
| R-045 | `c-key` | `push` omits a commit's committer time for commits it does not list. | One read per commit, kept. | S6 |
| R-046 | `c-key` | No payload lists the files of a pull request. | One read of the file names per head and base, kept. | S6 |
| R-047 | `c-key` | No payload carries a comparison. | One comparison per pair of commits, kept. | S6 |
| R-048 | `a` | `issue_comment`, with the review record parsed at projection. | None. | S9 |
| R-049 | `c-key` | No payload carries a file at a commit or a merge base. | One read per commit and one comparison per pair, kept. | S6 |
| R-050 | `a` | `pull_request` (draft, labels, head). | None. | S9 |
| R-051 | `write` | `pull_request` `labeled` confirms it. | The write. | - |
| R-052 | `write` | `pull_request` `unlabeled` confirms it. | The write. | - |
| R-053 | `write` | `issue_comment` `created` confirms it. | The write. | - |
| R-054 | `a` | `pull_request`, `issues` (labels, head). | None. | S9 |
| R-055 | `a` | `issue_comment`, with the review record parsed at projection. | None. | S9 |
| R-056 | `b` | The poster's Review 1 comment (`issue_comment`); `member`, `team`, `membership`, `organization`. | The hub's read at that delivery, every 300 seconds while the approval counts, and at a membership event. | S6 |
| R-057 | `a` | `pull_request` `converted_to_draft` and `ready_for_review` with their sender. | None. | S9 |
| R-058 | `a` | The repository object of the `pull_request` payload. | None. | S9 |
| R-059 | `a` | `repository` and the repository object of every payload. | None. | S9 |
| R-060 | `c-event` | `push` to the default branch that names the path. | One read of the hub per such push; the parsed override is kept. | S6 |
| R-061 | `a + c-key` | `pull_request`, `issue_comment`. | File names per head and base, commit times and comparisons, each kept by key. | S9 |
| R-062 | `a` | `pull_request`; the read after the writes is confirmed by their own deliveries. | None. | S9 |
| R-063 | `write` | `pull_request` `edited` confirms it. | The write. | - |
| R-064 | `write` | `pull_request` `labeled` and `unlabeled` confirm it. | The write. | - |
| R-065 | `write` | `pull_request` `converted_to_draft` confirms it. | The write. | - |
| R-066 | `write` | `pull_request` `ready_for_review` confirms it. | The write. | - |
| R-067 | `write` | `workflow_run` `requested` confirms it. | The write. | - |
| R-068 | `a` | `issues`. | None beyond note N3. | S9 |
| R-069 | `a` | `issues`, `issue_comment` (the count). | None beyond notes N2 and N3. | S9 |
| R-070 | `a` | `issue_comment`. | None beyond notes N2 and N3. | S9 |
| R-071 | `write` | `issues` `opened` confirms it. | The write. | - |
| R-072 | `a` | `issues`, `pull_request` (whether the number is a pull request). | None. | S9 |
| R-073 | `write` | `issues` or `pull_request` (`closed`, `reopened`, `edited`, `labeled`) confirms it. | The write. | - |
| R-074 | `a` | `pull_request`. | None beyond note N3. | S9 |
| R-075 | `a + c-key` | `push` (the tip of a branch). | A short commit ID is resolved once per ID, kept. | S9 |
| R-076 | `write` | `create` confirms it. | The write. | - |
| R-077 | `a` | The repository object of every payload (default branch). | None. | S9 |
| R-078 | `c-key` | `push` gives the tips; no payload lists the files between two commits or those of a directory. | One comparison per pair of commits and one list per commit, kept. | S6 |
| R-079 | `a + c-direct` | `push` (a branch or tag to its commit). | The direct read of a tag without a held delivery, open decision O-8. | S9 |
| R-080 | `c-content` | Content. | One uncounted Git fetch per read of a commit (note 24); nothing is kept on the device (E-96). | - |
| R-081 | `a + c-direct` | `push` (a branch or tag to its commit). | The direct read of a tag without a held delivery, open decision O-8. | S9 |
| R-082 | `c-content` | Content. | The pack fetch. | - |
| R-083 | `a` | `push` (the branch's tip). | None in the hooked owner; a fork outside it keeps its read. | S9 |
| R-084 | `c-content` | Content: the tree the commit is built on. | Not sent (note 22). | - |
| R-085 | `c-content` | Content: the file list the commit is built on. | One read per commit, kept; none after an own commit. | - |
| R-086 | `write` | No delivery; the commit that names it does. | The write. | - |
| R-087 | `write` | No delivery; the commit that names it does. | The write. | - |
| R-088 | `write` | `push` confirms it once the branch moves. | The write. | - |
| R-089 | `a + c-direct` | `push` (the branch's tip); no delivery for the read before a forced update. | The tip read immediately before a forced update, open decision O-8. | S9 |
| R-090 | `a + c-key` | `push` (its chain of `before` and `after` names an ancestor). | One comparison per pair of commits where the chain does not tell, kept. | S9 |
| R-091 | `write` | `push` or `create` confirms it. | The write. | - |
| R-092 | `c-key` | `push` omits the parents and the verification of a commit. | One read per commit, kept. | S6 |
| R-093 | `c-key` | One read of the hub's synchronizer when the head moves (`pull_request` `opened`, `synchronize`), kept. | The commit list per head and base, and the verification once per commit. | S6 |
| R-094 | `c-key` | No payload carries a comparison. | One comparison per pair of commits, kept. | S6 |
| R-095 | `c-content` | Content: the tree the rebase builds on. | Not sent (note 22). | - |
| R-096 | `c-key` | `push` omits the parents and the tree of a commit. | One read per commit, kept. | S6 |
| R-097 | `write` | `push` confirms it once the branch moves. | The write. | - |
| R-098 | `write` | `push` (forced) confirms it. | The write. | - |
| R-099 | `a` | `pull_request` (state, head, base, head repository). | None. | S9 |
| R-100 | `a` | `push` (the base branch's tip). | None. | S9 |
| R-101 | `c-key` | No payload carries a merge base. | One comparison per pair of commits, kept. | S6 |
| R-102 | `a + c-key` | `push` (its chain of `before` and `after`). | One comparison per pair of commits where the chain does not tell, kept. | S9 |
| R-103 | `c-content` | Content: the trees of a merge or a rebase. | One read per commit, kept. | - |
| R-104 | `c-content` | Content: the file versions of a merge. | One uncounted Git fetch of the missing blobs, kept (note 23). | - |
| R-105 | `write` | No delivery; the commit that names it does. | The write. | - |
| R-106 | `a` | `pull_request` (state, draft, head, base, branches). | None. | S9 |
| R-107 | `a` | `pull_request_review`. | None beyond note N3. | S9 |
| R-108 | `c-key` | One read of the hub's synchronizer when the head moves (`pull_request` `opened`, `synchronize`), kept. | The commit list per head and base. | S6 |
| R-109 | `a (conditional)` | `status` (its `sender`; the payload names no creator). | Stays until the comparison of S4 shows the sender equals the creator (F9). | S9 |
| R-110 | `a (conditional)` | `check_run` (with its app and `external_id`). | Stays until the comparison of S4 shows the check runs of other Apps arrive (V1). | S9 |
| R-111 | `c-event` | `push` to the base branch that names the path. | One read of the hub per such push; the parsed definition is kept. | S6 |
| R-112 | `c-event` | `push` to the base branch that names the path. | One read of the hub per such push; the parsed declaration is kept. | S6 |
| R-113 | `c-event` | `push` to the base branch that names a path in the directory. | One listing of the hub per such push; the names are kept. | S6 |
| R-114 | `c-key` | No payload lists the files of a pull request. | One read of the file names per head and base, kept. | S6 |
| R-115 | `none` | No runner code reaches this call site. | None. | - |
| R-116 | `none` | No runner code reaches this call site. | None. | - |
| R-117 | `none` | No runner code reaches this call site. | None. | - |
| R-118 | `a (conditional)` | `workflow_run`. | Stays until the comparison of S4 shows a re-run sends new events (V4). | S9 |
| R-119 | `a + c-direct` | `pull_request` (the head), `push` (a ref to its commit). | The direct read of a tag without a held delivery, open decision O-8. | S9 |
| R-120 | `a (conditional)` | `workflow_run`. | Stays until the comparison of S4 shows a re-run sends new events (V4). | S9 |
| R-121 | `a (conditional)` | `workflow_job` (with its steps). | Stays until `workflow_job` deliveries arrive and the comparison of S4 holds (V4, V5). | S9 |
| R-122 | `c-content` | Payloads carry a link to a log, not the log. | One log per failed job on request. | - |
| R-123 | `a` | `pull_request` (head repository, branch, commit). | None. | S9 |
| R-124 | `write` | `workflow_run` `requested` confirms it. | The write. | - |
| R-125 | `a` | `pull_request` (the open pull requests of a head branch). | None. | S9 |
| R-126 | `a` | `push` (the branch's tip). | None. | S9 |
| R-127 | `c-key` | No payload carries a file at a commit. | One read per commit and path; the parsed trigger is kept. | S6 |
| R-128 | `c-key` | `push` gives both tips; no payload carries a comparison. | One comparison per pair of commits, kept. | S6 |
| R-129 | `write` | `workflow_run` `requested` confirms it and names its head. | The write. | - |
| R-130 | `write` | `workflow_run` `completed` confirms it. | The write. | - |
| R-131 | `c-token` | No delivery names the account of a token. | `GET /user` once per daemon. | - |
| R-132 | `c-token` | A device code is issued, not announced. | The exchange. | - |
| R-133 | `c-token` | No delivery tells the device that the person approved. | The poll of the device flow at its interval. | - |
| R-134 | `c-token` | No delivery names the account of a token. | `GET /user` once per connect. | - |
| R-135 | `c-token` | A signing key belongs to the connect of an account. | The registration once per connect. | - |
| R-136 | `c-token` | A revocation belongs to the end of a token. | The revocation once per disconnect. | - |
| R-137 | `c-content` | Content: a pinned build input. | The download once per input and digest. | - |
| R-138 | `c-content` | Content: a pinned program archive. | The download once per tool and digest. | - |
| R-139 | `c-content` | A session's own request with a released credential: outside the plan. | The request of the session. | - |
| R-140 | `c-content` | Content: the commit graph ahead of the default branch, which the Git protocol carries without a counted request. | The compare once per push, only when the Git protocol does not answer. | - |

### Notes on the verdicts

- N1: the hub reads `mergeable` once per pair of head and base commit, and the session gets the word the hub derives from the mirror.
  `agent_runner/github/hubpull.py` (`merge_state`) does that today for a brief read: `dirty` for a conflict, `draft`, `unstable` while the head's checks fail or run, else `clean`, and `unknown` for a pull request that is not open.
  GitHub's own `blocked` and `behind` (`mergeable_state`, GraphQL `mergeStateStatus`) depend on checks, reviews, the draft state and the rules, and are not reproduced.
- N2: a text no stored delivery holds (an object from before the hook, or one settled by a read) is read directly until open decision O-7 is taken.
- N3: a list or an object from before the hook is served from the mirror only once the import marked the table complete for the repository; until then the direct read stays.
- N5: `create` and `delete` carry no commit ID (cap 28 of `webhook-facts.md`), so the head of a branch and the commit of a tag come from `push` only.
  A short commit ID is still resolved once per ID and kept (R-079, R-081, R-119).
- N4: a tip read before a write that is not forced stays `a`, because GitHub itself refuses an update that is no fast-forward.
  Only the tip read of `github.rebase` right before it moves the branch by force (`rebase.rebase`, then `rebase._set`) is `c-direct`.
  Since #3066 both ways of that move name the commit they expect: the push of the ref (`gitsend.move`) and the GraphQL mutation `updateRefs` with `beforeOid` (R-098).
  So a foreign push is never overwritten, also when that read is old; GitHub refuses the move.
  The read stays direct because it tells whether an earlier attempt moved the branch already, which a mirror one delivery lag old would not know.

### Rows that needed judgement

- R-007, R-135, R-136: each is a `POST`, which the rule for writes calls a write, but each is a token or identity exchange, so `c-token` by the rule for token exchanges.
- R-008, R-010, R-011: the repository facts are `a` by the rule for repository facts, but `permissions` is what the acting identity itself may do, which no payload carries.
  The read happens inside a session operation, and no delivery starts it, so the rule for an approver's permission does not fit; that part is `c-direct`.
  For a person's token only the token's own `GET /repos/{r}` answers it (`fork.may_push`, `fork.route`).
  An App identity does not need that part: its write permission is the grant of its installation (`identity.app_writes`), which R-003 and R-004 cover.
- R-056: an approver's permission is read by the hub at the delivery of that person's review or comment, again every 300 seconds while that approval counts for an open pull request, and at a membership event.
  This call site reads the kept answer.
- R-013, R-015, R-016, R-020: `c-direct`; they are reads of the operation in a person's fork, whose owner has no hook, so no delivery and no read of the hub after a delivery can carry them.
- R-014: the fork list is `a` from `fork` events only after the import of the repository's existing forks, which the ADR's rule for an empty model covers.
- R-021: a write whose effect lies in a fork outside the hooked owner; no delivery confirms it.
- R-032: it sends nothing in a session operation; its verdict is the one of the pull request facts, and its package is the device rounds (S11), not S9.
- R-045: a commit's time is in a `push` payload only for the commits that push lists, so it is `c-key` and not `a`.
- R-061: one adapter function carries several reads of the guard; the pull request and the comments are `a`, the rest is kept by key.
- R-062: one row for the read before and the read after the writes; both are `a`, the second because the writes' own deliveries confirm it.
- R-083, R-089: the `a` part holds inside the hooked owner; for a branch of a fork outside it the read stays, as for R-016.
- R-086, R-087, R-105: writes of git objects that no delivery announces; only the later `push` of the commit that names them does.
- R-090, R-102: the question is only ahead, behind or contained, which a ref's chain of `before` and `after` answers; the comparison stays for a pair the chain does not hold.
- R-096: the reads serve an App's repeated attempt and take the parent, tree and message of a commit; that is a fact by key, not content for the merge.
- R-127: the file's text is read, but only the fact whether it declares the trigger is used, so `c-key` and the parsed fact is kept.
- R-026, R-030, R-110: `a (conditional)` on V1, because their check runs are created by other Apps and an App hook may not get them.
- R-109: `a (conditional)` on F9, because the `status` payload carries a `sender` and no `creator`, and agent CI's gate counts statuses by their creator.
- R-118, R-120: `a (conditional)` on V4, because they must see the newest run and attempt after a re-run.
- R-121: `a (conditional)` on V4 and V5, because the jobs and steps come only from `workflow_job`, of which no delivery has been received yet.
- R-079, R-081, R-119: `a + c-direct`, because GitHub sends no `push` when more than three tags are pushed at once, so a tag without a held delivery keeps its direct read.
- R-089: one row for every tip read of `push.head`; it is `a` for `github.push` and the settle reads and `c-direct` for the read that guards the forced move of `github.rebase` (note N4).
- R-083, R-126: they stay `a`; R-083 names the parent of a commit that moves no ref, and R-126 guards a dispatch that is no forced write and whose run is checked against the head afterwards (R-118, R-130).
- R-093, R-108: `c-key` and not `a`, because the commit list of a pull request cannot be built from `push` payloads: a push that merges the base lists the base's commits, a branch made from existing commits lists none, a fork's head sends no `push`, and `push` names no parents.
- R-137, R-138: downloads of pinned content outside the client and outside every budget; they were missing before the adversarial check.
- R-139: `c-content` as the nearest code; it is a session's own request with a released credential and lies outside the plan.
- R-115, R-116, R-117: `none`; nothing outside `github/checks_rule.py` names that module, and `automerge.trusted_config` is called only from it.
  Removed by #2106 (2026-12-22): `checks_rule.py` is gone, so R-115 and R-117 are gone and `automerge.trusted_config` (R-116) has no caller in `src`; its removal is a follow-up.
  The pre-check of `github.merge` left the light-check rule to the hub with WP-29c (note 18), and the device carries out no auto-merge attempt any more.
- A scan of the syntax trees of `src/` for functions that only unreached code names found no other row without a caller.

### Rows that end with the records

Amended on 2026-12-24 (#2403): with the switch `records_decide` of [pull-request-records.md](../pull-request-records.md) on, the rows below end; a row ends only where the code on develop proves it or that concept names its replacement, and every other row stays.
A row that ends gets no new work in any package; its verdict and package above stay as the record of what held.

- R-040, R-041: end; replaced by the uniqueness of the record (`review_once`).
- R-042 to R-049: end; the reads of review and report comments and of their checks, replaced by the records of `review.verdict` and `local_ci`.
- R-050 to R-052: end; the label `ci` around a Review 1 comment, replaced by nothing.
- R-055, R-056: end; replaced by the Review 1 record (`label_ci`).
- R-061: ends; `review_rule.facts` takes the hub's records first.
- R-058: ends for a pull request in the records' scope; it serves only the start of the CI gate the hub no longer orders there (B-028).
- R-067: ends for a pull request in the records' scope; `pull_update.start_gate` sends nothing while the records decide.
- R-053: ends in part; only the post of a review or report comment ends.

### Counts

| Verdict | Rows |
|---|---|
| `a` | 31 |
| `a (conditional)` | 6 |
| `a (conditional) + c-event` | 1 |
| `a + b` | 0 |
| `a + c-direct` | 7 |
| `a + c-event` | 2 |
| `a + c-key` | 4 |
| `b` | 6 |
| `c-direct` | 4 |
| `c-event` | 5 |
| `c-key` | 17 |
| `c-content` | 12 |
| `c-token` | 17 |
| `write` | 24 |
| `none` | 3 |
| all | 139 |

### Rows by kind for the saving

Every row is in exactly one group.

- (i) identity, tokens and repository access (unchanged), 25 rows: R-001 to R-012, R-017 to R-018, R-022 to R-025, R-042, R-131 to R-136.
- (ii) fact reads of reading operations, 19 rows: R-026 to R-027, R-029 to R-032, R-068 to R-070, R-074, R-079, R-081, R-093, R-106 to R-107, R-118 to R-121.
- (iii) fact reads inside writing operations, 52 rows: R-014, R-033, R-035 to R-041, R-043 to R-050, R-054 to R-062, R-072, R-075, R-077 to R-078, R-083, R-089 to R-090, R-092, R-094, R-096, R-099 to R-102, R-108 to R-114, R-123, R-125 to R-128.
- (iv) content reads, 12 rows: R-028, R-080, R-082, R-084 to R-085, R-095, R-103 to R-104, R-122, R-137 to R-139.
- (v) writes, 24 rows: R-019, R-021, R-034, R-051 to R-053, R-063 to R-067, R-071, R-073, R-076, R-086 to R-088, R-091, R-097 to R-098, R-105, R-124, R-129 to R-130.
- (vi) reads that stay direct (`c-direct`), 4 rows: R-013, R-015 to R-016, R-020.
- (vii) no call site (`none`), 3 rows: R-115 to R-117.

- Group (i) is unchanged except for R-003 to R-006 and R-025 (an App's installations, package S5) and R-008, R-010 and R-011 (package S9).
  Of those three the repository facts come from the mirror, and the read of the identity's own permission stays with the operation until O-8 is decided.
- A row that serves both kinds of operation is counted with its first trigger: R-030, R-031, R-106, R-107 and R-118 are in group (ii), although the merge pre-check, `github.rerun` and `github.workflow_dispatch` read them too.
- R-032 is in group (ii) as a read of the background rounds.
- The rows with the verdict `a + c-direct` stay in their group: R-008, R-010 and R-011 in (i), R-079, R-081 and R-119 in (ii), R-089 in (iii).

Rows by package:

- S5, 5 rows: R-003 to R-006, R-025.
- S6, 23 rows: R-035 to R-036, R-038, R-044 to R-047, R-049, R-056, R-060, R-078, R-092 to R-094, R-096, R-101, R-108, R-111 to R-114, R-127 to R-128.
- S9, 48 rows: R-008, R-010 to R-011, R-014, R-026 to R-027, R-029, R-033, R-037, R-039 to R-041, R-043, R-048, R-050, R-054 to R-055, R-057 to R-059, R-061 to R-062, R-068 to R-070, R-072, R-074 to R-075, R-077, R-079, R-081, R-083, R-089 to R-090, R-099 to R-100, R-102, R-106 to R-107, R-109 to R-110, R-118 to R-121, R-123, R-125 to R-126.
- S10, 2 rows: R-030 to R-031.
- S11, 1 row: R-032.
- no package, 60 rows: R-001 to R-002, R-007, R-009, R-012 to R-013, R-015 to R-024, R-028, R-034, R-042, R-051 to R-053, R-063 to R-067, R-071, R-073, R-076, R-080, R-082, R-084 to R-088, R-091, R-095, R-097 to R-098, R-103 to R-105, R-115 to R-117, R-122, R-124, R-129 to R-139.

### Per operation after the plan

The prelude of every operation changes the same way: the account check (R-001 or R-002) and an App's token exchanges (R-007) remain.
The repository read (R-010, R-011) ends for an App identity; for a person's token it stays as the read of the identity's own permission until O-8 is decided.
The lines below count the requests beyond that prelude.
The reads the hub keeps by key or by event are the hub's, once per key or event for every session together, and are not counted per execution below.

- `github.list_repositories`: an App's lists end (R-006, R-025); a person's token keeps its 1 read and 1 per installation.
- `github.get_pull_request`, brief: no request remains; the query ends (R-026, R-027, R-030, R-031).
- `github.get_pull_request`, full: the pages of files with patches remain (R-028); R-027 and R-029 end.
- `github.list_pull_requests`: no request remains; R-074 ends.
- `github.list_issues`: no request remains; R-068 ends.
- `github.get_issue`: no request remains; R-069 and R-070 end.
- `github.create_issue`: 1 write remains (R-071).
- `github.update_issue`: 1 write remains (R-073); R-054 and R-072 end.
- `github.comment`, a plain comment: 1 write remains (R-053).
- `github.comment`, a review record: 1 or 2 writes (R-051, R-053) and for a person's token `GET /user` (R-042) remain; R-040, R-041, R-043 to R-047 and R-050 end.
- `github.comment`, a local CI report: 1 write and for a person's token `GET /user` remain; R-043, R-044, R-045, R-046, R-048 and R-049 end.
- `github.create_pull_request`: 1 write remains (R-034); R-033, R-035 and R-036 end, and a head in a fork keeps R-012 to R-016.
- `github.update_pull_request`, text or labels: 1 to 3 writes remain (R-063, R-064, R-067); R-035, R-037, R-038, R-054, R-055, R-056 and both R-062 end.
- `github.update_pull_request`, `draft: false`: no write remains on the device since WP-29b (#1939) (R-066 and both runs of the Ready rule, R-057, R-058, R-059, R-060, R-061, name no call site; the hub writes Ready); R-037 and R-062 end.
- `github.create_branch`: 1 write remains (R-076), with R-019 to R-021 for a new fork; R-075, R-077 and R-078 end.
- `github.checkout`: one uncounted Git fetch remains (R-080); R-079 ends, except for a tag without a held delivery.
- `github.bundle`: 1 pack fetch remains (R-082); R-081 ends, except for a tag without a held delivery.
- `github.commit`: 1 kept content read (R-085) and 2 writes plus 1 per binary file remain (R-086 to R-088); R-083 ends.
- `github.push`: 1 write remains (R-091); R-089, R-090, R-078 and the verification reads R-092 end.
- `github.list_commits`: no request of the session remains; R-093 becomes the hub's kept read per head and base.
- `github.rebase`: the trees and blobs (R-103, R-104), the tip read before the forced move (R-089) and 2 or 3 writes per commit plus the move remain; R-094, R-096, R-078 and R-092 end.
- `github.merge_base`: the trees, tarballs and blobs (R-103, R-080, R-104) and the blob writes (R-105) remain; R-099 to R-102 end.
- `github.list_reviews`: no request remains; R-106 and R-107 end.
- `github.get_checks`: no request remains once V1 holds; R-030 and R-031 end.
- `github.get_checks` with `wait_seconds`: no request remains; the mirror's change wakes the wait, and the fallback read of 60 s or 600 s ends.
- `github.merge`: only the kept blobs of the migration check remain (R-104) once V1 and F9 hold; R-106 to R-114, R-030, R-031, R-035, R-038 and R-039 end, and R-108 becomes the hub's kept read.
- `github.get_job_logs`: 1 log per failed job remains (R-122); R-118 to R-121 end once V4 holds and `workflow_job` deliveries arrive.
- `github.rerun`: 1 write remains (R-124); R-118 and R-123 end.
- `github.workflow_dispatch`: 1 write remains (R-129), and R-130 for a run of another head; R-125 to R-128 and R-118 end.
- `github.list_identities`: unchanged; `GET /user` once per record version (R-001, R-131).
- `github.request_connection`: unchanged; 1 `GET /user` (R-009).
- `github.connect`: unchanged (R-132 to R-135).
- `web.request`, the build of the device package and the host tool installation: unchanged (R-137 to R-139).
