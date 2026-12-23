# The mirror's interface: its tables and the read boundary its consumers code against

This file is part of [ADR-2032](../adr/2032-webhook-deliveries-replace-github-reads.md) and the plan [github-request-inventory.md](../github-request-inventory.md), added on 2026-12-23.
It settles once what a consumer package (S4 to S12, P8) builds against, so that each can be built and compared in parallel before S3b and S3c are live.
Section 1 is the state of `develop` after S3a (#2110), read from the code; section 2 is the settled target shape of the later packages; section 3 is the read boundary; section 4 names what is not settled.
A decision this file takes where the plan left a point open is marked "Decided here" with its reason.

## 1. The tables on develop after S3a

The migration is `src/agent_hub/db/migrations/20261222201947_github_mirror.sql`; the writer is `agent_hub.ghmirror.store.apply`, the only code that writes a fact row.

Every fact row is keyed by GitHub's own identifier and carries `seq` (the stored delivery that wrote it, null for a row of the import or a read), `as_of` (GitHub's time of the fact), `written_at` (its delivery's `received_at`) and `source` (`delivery`, `import`, `read`; migration lines 11-15).
`fact_digest` is the SHA-256 of the projected facts without these four: the same fact over a second hook writes nothing, and two facts of one object with the same `as_of` and different digests are a tie (migration lines 13-15).
No text is a column: `text_seq` names the delivery that holds the newest text and `text_digest` its SHA-256 (migration lines 16-18).

| Table | Key | What a row means | Order rule | Lines |
|---|---|---|---|---|
| `gh_repo` | `id` | a repository: owner, full name, private, fork, archived, default branch, deleted | newer `as_of`; a newer fact reopens a deleted one | 32-50 |
| `gh_pull` | `id`; unique `(repository_id, number)` | a pull request: state, merged, draft, head and base ref and commit, labels, auto-merge, declared class | newer `as_of`; a tie keeps the larger digest | 52-88 |
| `gh_pull_event` | `id`; unique `(pull_id, action, at, actor_id, detail)` | one action of a pull request with its actor and what it names | appended only, never changed | 90-108 |
| `gh_label` | `id` | a label of a repository with its name and color | the order of the deliveries; `deleted` is final | 110-122 |
| `gh_comment` | `id`; index `(repository_id, number)` | a comment of an issue or pull request: author, time, deleted, its text's delivery | newer `as_of`; `deleted` is final | 124-143 |
| `gh_a38_review` | `id` (the comment's) | the A38 review record a comment holds: run, head, outcome, defects, model | follows its comment; `ended` when it no longer holds one | 145-167 |
| `gh_sync_reason` | `id`; open ones by `(kind, object_id)` | why an object is not current: `tie`, `field_missing`, `unreadable`, `failed`, `future` | appended, closed once by a newer fact | 169-188 |
| `gh_count` | `(day, outcome, name)` | the projector's and the comparison's counts per day | only adds | 190-197 |
| `gh_position` | `name` | the positions of `projector`, `compare_pull`, `compare_review`, and the rebuild's state | moves forward | 199-216 |
| `gh_compare` | `id`; differing ones by `(subject, cause)` | the current result of the comparison with `hub.core_pull` and `hub.core_review` | the latest comparison | 218-226 |
| `gh_total` | `(figure, label, name)` | the running totals the figures read, moved in the statement that moves their rows | moved with its rows | 235-241 |

- The order rules in full are the module docstring of `agent_hub/ghmirror/store.py` (lines 26-39): the newest fact by GitHub's time wins, whatever hook brought it.
- The causes of a difference are those of `agent_hub/ghmirror/compare.py` and the plan's section 8, S3: `equal`, `repository_unknown`, `not_projected`, `mirror_behind`, `core_behind`, `projection`, `ended`, `tie` (migration lines 221-222).
- Beside the mirror, S1a's tables give the freshness of a hook: `gh_hook_health` (`compared_through`, `compared_at`, the open gaps per reason) and `gh_delivery_gap` (`src/agent_hub/db/migrations/20261222182000_github_delivery_ledger.sql` lines 29-66 and 71-87).
- The limit of the plan's section 4.1 holds for every table above: nothing is served from them before S3b binds each row to the owner whose hook may speak for it (`agent_hub/ghmirror/store.py` lines 41-46).

## 2. The settled target shape of the later packages

Each table keeps the four columns of section 1 (`seq`, `as_of`, `written_at`, `source`) and `fact_digest` where its facts can arrive twice, and no text and no code.
"On develop" names what section 1 lists; every other row is planned by the package named, which writes its migration in this shape or changes this file with a dated line in the same pull request.

| Table | Key | Facts kept | Order rule | State |
|---|---|---|---|---|
| `gh_owner_map` | GitHub owner ID | the platform organization the owner is mapped to, who created it, when, ended | appended, ended once | planned by S3b |
| binding columns | each fact table | `bound_owner_id`: the GitHub owner whose hook may speak for the row, null while not bound | set by the projector at the write | planned by S3b |
| `gh_review` | review ID | pull request, reviewer, state, commit ID, `submitted_at`, its text's delivery | `submitted_at`, then `as_of` | planned by S3b |
| `gh_review_comment` | comment ID | pull request, review, author, path, commit ID, line facts, deleted | newer `as_of`; `deleted` is final | planned by S3b |
| `gh_review_thread` | thread ID | pull request, resolved, outdated, the comments' IDs | newer `as_of` | planned by S3b |
| `gh_issue` | issue ID | repository, number, state, author, labels, its text's delivery | newer `as_of` | planned by S3b |
| `gh_table_scope` | repository, table | the import's state: complete or the page it reached | one row, marked complete once | planned by S3c |
| `gh_check_suite` | suite ID | head commit, App, status, conclusion, times | rank of the status, then `completed_at` | planned by S4 |
| `gh_check_run` | run ID | suite, head commit, App, name, status, conclusion, times, annotation count | rank of the status, then `completed_at` | planned by S4 |
| `gh_status` | commit ID, context | state, creator, GitHub's status ID | GitHub's status ID | planned by S4 |
| `gh_workflow_run` | run ID, attempt | workflow, event, head commit and branch, status, conclusion | attempt, rank, `updated_at` | planned by S4 |
| `gh_workflow_job` | job ID | run and attempt, name, status, conclusion, times | rank of the status, `updated_at` | planned by S4 |
| `gh_owner` | GitHub owner ID | login, type | `updated_at` | planned by S5 |
| `gh_installation`, `gh_installation_repo` | installation ID; installation and repository | account, suspended, permissions; the repositories selected | the event's time, confirmed hourly | planned by S5 |
| `gh_ref` | repository, ref name | the commit, deleted, forced | the chain of `before` and `after` | planned by S5 |
| `gh_commit` | repository, commit ID | tree, parents, times, verification; no message | immutable | planned by S5 |
| `gh_ref_commit` | repository, ref, commit ID | that the ref reached the commit, distinct, left by a force | immutable | planned by S5 |
| `gh_pull_merge` | pull request, head commit, base commit | whether GitHub can merge exactly this pair | one row per pair | planned by S6 |
| `gh_pull_files`, `gh_pull_commits` | pull request, head commit, merge base | paths, statuses, counts; the commit IDs in order | immutable | planned by S6 |
| `gh_commit_compare` | base commit, head commit | ahead, behind, merge base, the paths' statuses | immutable | planned by S6 |
| `gh_file_fact` | repository, commit, path | the parsed values of a rule file and its digest | immutable | planned by S6 |
| `gh_rule`, `gh_permission` | repository and branch; repository and login | the evaluated rules; a login's permission and the time it was read | the read's time | planned by S6 |
| `gh_command` | comment ID | the platform command a comment holds, the head it names | follows its comment | planned by S10 |

- Decided here: the plan's section 4.1 names the table of kept comparisons of two commits `gh_compare`, which S3a already uses for the results of its comparison; the commit comparison is `gh_commit_compare`, because a table's name is never reused.
- Decided here: the owner binding of S3b is a column of each fact table (`bound_owner_id`) beside a mapping table, not a table of bindings, because then every read of section 3 checks it in the statement that reads the row, with no join and no second statement.
  A row written through an `owner` hook is bound to that hook's owner when the row's repository belongs to it; a row written only through an `app` hook stays unbound until S5's `gh_installation` names the installation's account, because before that the hub knows no account an `app` hook may speak for.
- Decided here: a platform command in a comment (the CI controller's `/agent-ci`) is derived at projection like an A38 review record, into `gh_command` of S10, because a text is no column and S10 must not parse a stored body inside its poll.
- `gh_release`, `gh_deployment` and `gh_workflow_job` beyond S4's use are named by the plan's section 4.1 without a consumer in sections 8 or 9; they are built only with the first package that reads them.

## 3. The read interface

Decided here: every consumer reads the mirror through one module of the hub, `agent_hub.ghmirror.read`, and nothing else reads the mirror's tables; it is built with S3b, which makes the first row servable, and each later package adds the functions for its tables in the same module.
A route of the Agent API that answers a fact (S9, S12) calls these functions; a device never reads them directly (E-88).

### 3.1 The result of every read

Every function returns a `Read[T]`, never a bare value and never a silent default:

| `status` | Meaning | `value` |
|---|---|---|
| `current` | held, and every signal of the plan's section 5.1 holds for it | the fact |
| `stale` | held, but a signal does not hold; `reasons` names which | the fact, for comparison and display only |
| `absent` | not held, and the table is complete for the repository (`gh_table_scope`): the object does not exist | none |
| `not_held` | not held, and the table is not complete for the repository: unknown | none |
| `unbound` | held, but its row is not bound to an owner whose hook may speak for it (section 2) | none, or the fact with `for_compare` |

- `Read` also carries `as_of` (GitHub's time of the fact), `seq` (its delivery) and `reasons` (a tuple of the open causes of `gh_sync_reason` and of the failed signals: `owner_unhealthy`, `projector_behind`, `out_of_scope`, `table_incomplete`).
- A consumer that serves a fact uses only `current`; for every other status it keeps its read of today, as the plan's section 5.1 says for the degraded mode.
- A consumer in comparison calls with `for_compare=True`: it then gets the value also for `stale` and `unbound`, and may only count it against its own read, never act on it.
- Decided here: `unbound` is a status of its own and not a reason of `stale`, because the limit of the plan's section 4.1 forbids serving such a row at all, while a `stale` fact may be shown with its reason.

### 3.2 Freshness a caller may rely on

- `freshness(connection, repository_id) -> Freshness`: the projector's position and lag (`gh_position` `projector`: `seq`, `moved_at`, against the newest `hub.github_delivery_raw.seq`), the health of every hook of the repository's owner (`gh_hook_health`: `compared_through`, `compared_at`, open gaps), and whether the repository is in the anchor's scope.
- A fact is `current` only while the owner's hooks were compared within the last 90 seconds with no open gap, the projector is at most 10 seconds behind, the row has no open reason, its table is complete and the repository is in scope (the plan's section 5.1, signals 1 to 3; signal 4 joins when S1b's echo feeds health).
- Every function reads by key, through a primary key or a unique or partial index, in at most a fixed small number of statements, and returns within 100 ms on every call (E-87, ADR-1191); a list is paged by key, at most 100 rows a page, and never counts or scans a table.
- No function sends a request to GitHub, starts a read or waits; a missing key read by S6 returns `not_held` with the reason `being_read` (the plan's section 4.3).

### 3.3 The functions

| Function | Returns | Tables | State | Consumers |
|---|---|---|---|---|
| `repository(c, repository_id)` | owner, full name, private, archived, default branch | `gh_repo` | S3b | S7, S8, S9, S12 |
| `repository_by_name(c, full_name)` | the same, by its current name | `gh_repo` | S3b | S8, S9, S10, S11 |
| `pull(c, repository_id, number)` | state, merged, draft, head and base ref and commit, labels, author, auto-merge, declared class | `gh_pull` | S3b | S7, S8, S9, S11, S12, P8 |
| `pulls_of_head(c, repository_id, head_sha)` | the pull requests whose head is the commit | `gh_pull` | S3b | S4, S8, S10 |
| `open_pulls(c, repository_id, base_ref=None, after=None)` | a page of open pull requests with the facts of `pull` | `gh_pull` | S3c | S7, S10, S11, S12 |
| `pull_events(c, pull_id, actions, after=None)` | a page of the pull request's actions with actor and detail | `gh_pull_event` | S3b | S8, S9 |
| `a38_reviews(c, repository_id, number, head_sha=None)` | the A38 review records, at one head when named | `gh_a38_review` | S3b | S8, S9, S10 |
| `comments(c, repository_id, number, after=None)` | a page of comment facts: author, time, deleted, text's delivery | `gh_comment` | S3b | S9 |
| `reviews_at(c, repository_id, number, head_sha)` | each reviewer's latest review state at the head | `gh_review` | S3b | S8, S9 |
| `threads(c, repository_id, number)` | the review threads: resolved, outdated | `gh_review_thread` | S3b | S8, S9 |
| `issue(c, repository_id, number)` | an issue's state, author, labels | `gh_issue` | S3b | S9 |
| `head_checks(c, repository_id, head_sha)` | the latest check run per App and name, the statuses per context, the derived CI state | `gh_check_run`, `gh_status` | S4 | S8, S9, S10, S11 |
| `workflow_runs(c, repository_id, head_sha)` | the runs of the head with attempt, status, conclusion | `gh_workflow_run` | S4 | S10 |
| `ref(c, repository_id, ref)` | the commit a branch or tag points to | `gh_ref` | S5 | S8, S10, S11 |
| `contains(c, repository_id, head_sha, base_sha)` | whether the head contains the base commit, from the commit lists or a kept compare | `gh_ref_commit`, `gh_commit_compare` | S5, S6 | S8, S11 |
| `installation_of(c, repository_id)` | the App installation that holds the repository | `gh_installation_repo` | S5 | S9 |
| `merge_facts(c, repository_id, number)` | for exactly the current head and base: mergeable, behind, the hub's merge word | `gh_pull_merge` | S6 | S8, S9, S11 |
| `pull_commits(c, repository_id, number, head_sha)` | the commits at the head and merge base, with verification | `gh_pull_commits`, `gh_commit` | S6 | S8, S9 |
| `pull_files(c, repository_id, number, head_sha)` | the paths and statuses at the head and merge base | `gh_pull_files` | S6 | S8, S9 |
| `file_fact(c, repository_id, commit_sha, path)` | the parsed values of a rule file | `gh_file_fact` | S6 | S8, S10 |
| `commands(c, repository_id, number, after=None)` | a page of the platform commands of its comments | `gh_command` | S10 | S10 |
| `freshness(c, repository_id)` | section 3.2 | `gh_position`, `gh_hook_health` | S3b | every consumer |

- `c` is the caller's connection; every function is synchronous, runs in the caller's transaction and returns `Read[...]` (section 3.1), a page as `Read[Page[...]]` with its `next` key.
- "State" names the package that builds the function with its tables; a consumer built earlier codes against the signature and gets `not_held` with the reason `table_missing` until that package is merged.
- Decided here: S4 needs `pulls_of_head` because a check names a commit, not a pull request, and the index `gh_pull_head_sha` already serves it (migration line 88).

## 4. What is not settled, and who settles it

- The exact column names of the planned tables of section 2: the package that builds each, in its migration, with a dated line here when it differs from section 2.
  S3b (#2243) and S6 (#2250) were opened on 2026-12-23 beside this file; where their merged code differs from section 2, the code holds and this file is corrected.
- The rule "the latest check run of a name" after a re-run: S4, by its comparison with `filter=latest` and `filter=all` (the plan's section 4.1).
- The hub's own merge word in `merge_facts`: S6 with S8, from `agent_runner.github.hubpull` as the plan's section 4.1 says.
- Whether a session under a person's account reads any function: open decision O-6 of the owner; until then such a session keeps its reads.
- The texts (a body, a comment's text): no function returns one; open decision O-7 of the owner and the text route of the plan's section 4.4.
- The anchor's scope behind the reason `out_of_scope`: the anchor of S7.
- When `stale` facts may be served after a person's choice (O-4): the owner; until then only `current` is served.
