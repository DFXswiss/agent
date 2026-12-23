# The read interface of a session's GitHub operations (ADR-2032 package S9)

This page settles the interface through which the session operations `github.*` read GitHub's facts from the hub's mirror instead of GitHub, and the comparison that comes first.
It is written once, before the routes are built, so every slice and every consumer is built against it (the owner's rule of 2026-12-23: settle the read interface first).
It belongs to the plan [github-request-inventory.md](../github-request-inventory.md), section 8, package S9; the rows it serves are those [runner-operations.md](runner-operations.md) assigns to S9 in its "Verdict per row".
Where this page and the code differ, the code holds and the page is corrected.

Status on 2026-12-23: slice S9a builds the report of section 2 and its comparison (section 5), behind the switch `github_mirror_sessions`.
No route of section 3 is built yet, and nothing is answered from the mirror.

## 1. The rule for every route

- The device decides nothing (E-76): it asks the hub's route and carries out the answer, exactly as `agent_runner.github.hubpull.brief` does today.
  `kept` true: the operation uses the answer. `kept` false with a `reason`: the operation reads GitHub as it does today.
- A hub without the route answers `404`: the device reads GitHub as before. Any other refusal or an answer outside the contract fails the operation visibly, as `hubpull` does.
- Every answer carries `as_of` (GitHub's time of the newest fact in it) and, when it is not answered (`kept` false), a `reason`.
- No route reads GitHub inside its request; every route reads by key or by a partial index, has its row in [hub-call-inventory.md](../hub-call-inventory.md) and its measurement at production-like volume before it is used, and every statement behind it stays within 100 ms (E-87).
- A route answers only for a session placed on the asking device (`session`), only for a repository whose owner a hook may speak for (S3b's binding, section 4.1 of the plan), only under an App installation that holds the repository (plan section 4.5) and only for a repository in the anchor's scope (plan section 5.4).
- No text is served: a title, a body, a message or a patch is a digest here (`text_digest`, the SHA-256 the projector keeps, `agent_hub.ghmirror.facts.digest`), until the owner decides O-7.
  An operation that must return a text keeps its read of today for it (`reason` `text`); the one exception is the title of a pull request of a core repository, which `hub.core_pull.title` keeps today and the brief read already serves.
- A route answers from the mirror only after its read kind passed its comparison (section 5); until then it answers `kept` false with `reason` `comparing`.

The common query of every read route: `session` (the device's session whose operation reads, required) and `operation` (the operation's ID, for the own-write rule of section 4).
The common answer: `{kept, reason?, as_of?, ...}`, where `reason` is one of the closed list below and the rest is the route's object.

| `reason` | Meaning | Ends when |
|---|---|---|
| `off` | the switch `github_mirror_sessions` is off, or this route's slice is not built | a person switches it on |
| `comparing` | the read kind has not passed its comparison yet (section 5) | the comparison passed and the slice serves it |
| `session` | the session is not placed on the asking device | never for this call |
| `owner_unbound` | the repository's rows are bound to no owner whose hook may speak for them (before S3b) | S3b |
| `account` | the operation reads under a person's account (O-6) | the owner decides O-6 |
| `scope` | the repository is outside the anchor's scope (plan section 5.4) | the anchor is widened |
| `not_current` | the owner is not healthy, or the object has an open reason (plan section 5.1) | the signals hold again |
| `incomplete` | the table is not complete for the repository (`gh_table_scope`, S3c) | S3c's import ended |
| `written` | the session's own write of the object is not in the mirror yet (section 4) | its delivery is projected |
| `text` | the operation needs a text no table holds (O-7) | the owner decides O-7 |

A miss in a complete table is an answer, not a reason: `kept` true with the object null ("does not exist", plan section 4.6).

## 2. The report of what a session read at GitHub (built in S9a)

`POST /v1/device/github-mirror/reads`, device authentication, right `device:wg`; contract `contracts/api/device-github-mirror-reads.request.json` and `.response.json`; `agent_hub.ghmirror.session_reads` on the hub and `agent_runner.github.observed` on the device.

The device keeps, per operation and phase (the pre-check and the execution), what each answer of GitHub to a `GET` said, reduced to facts and digests (below), and sends it once the phase ended, outside the operation's path: the operation never waits for the report, and a report that fails is dropped and counted, never retried.
It collects only the kinds the hub's last answer named (`report.kinds`), and only until `report.until`; with no answer yet, or after `until`, it sends one empty report at the end of the next GitHub operation and collects nothing for it, so a device whose hub has the switch off asks at most once every `until`.

The request: `{session, operation, type, phase, truncated, reads[]}`, each read `{kind, repo, key, write, query?, page?, last?, read_at, items[]}`:

- `kind`: one of the kinds below, by the path of the request; `repo`: `owner/name` in lower case; `key`: what the path names (a number, a ref, a commit, a run's ID; empty for a list).
- `write`: true for the answer GitHub gave to a write of the operation (`POST`, `PATCH`, `PUT`) on a path of a kind below (section 4), false for a `GET`.
- `query`: the list's query parameters (at most 10, each value at most 255 bytes); `page` and `last`: the page of a list and whether it was the last one (no `Link` to a next page).
- `items`: the object read, or the page's objects, at most 100; every object reduced by the rule below.
- At most 64 reads and 300 items per report, at most 512 KiB; the device stops collecting beyond and sets `truncated` true.

| `kind` | The path read | Compared since |
|---|---|---|
| `pull` | `GET /repos/{r}/pulls/{n}` | S9a |
| `pulls` | `GET /repos/{r}/pulls` | S9a (each item as a `pull`) |
| `comments` | `GET /repos/{r}/issues/{n}/comments` | S9a |
| `issue` | `GET /repos/{r}/issues/{n}` | S9b, after S3b |
| `issues` | `GET /repos/{r}/issues` | S9b, after S3b and S3c |
| `reviews` | `GET /repos/{r}/pulls/{n}/reviews` | S9b, after S3b |
| `ref` | `GET /repos/{r}/git/ref/heads/{b}` | S9c, after S5 |
| `commit` | `GET /repos/{r}/commits/{ref}` | S9c, after S5 |
| `repository` | `GET /repos/{r}` | S9c, after S5 |
| `check_runs`, `statuses` | `GET /repos/{r}/commits/{sha}/check-runs`, `/statuses` | S9d, after S4 |
| `run`, `runs`, `jobs` | `GET /repos/{r}/actions/runs/{id}`, `/actions/runs`, `/actions/runs/{id}/jobs` | S9d, after S4 |
| `compare`, `pull_files`, `pull_commits` | `GET /repos/{r}/compare/{a}...{b}`, `/pulls/{n}/files`, `/pulls/{n}/commits` | S9e, after S6 |

The kinds the hub names grow on the hub alone: the device collects every kind of this table once the hub names it, so S9b to S9e need no further device rollout for their comparison.

The reduction of an object (the same for every kind, so the hub can compare more fields later without a device change):

- A key `url`, a key ending in `_url` and the key `_links` are dropped.
- The text keys `title`, `body`, `message`, `description`, `summary`, `text`, `content` and `patch` are never sent; the object gets one key `text_digest` instead, `sha256:` and the hex SHA-256 of the compact JSON array of its text fields as the projector forms it (`agent_hub.ghmirror.facts.digest`): `[title, body]` for `pull`, `pulls`, `issue` and `issues`, `[body]` for `comments` and `reviews`, none for the other kinds.
- A boolean, an integer and null stay; a string stays when it is at most 255 bytes, else it is sent as `sha256:<hex>` of its UTF-8 bytes.
- An object inside the object (`head`, `base`, `user`) gives its values the same way under `<key>.<name>`; an object inside that gives only its `id`, `login`, `full_name`, `name`, `ref` and `sha` (`head.repo.id`, `head.user.login`); a key whose value is null keeps the null.
- A list of objects gives the list of their `name` (labels) or else their `login` (assignees, reviewers), at most 100; a list of strings stays, at most 100; any other list is dropped.
- At most 120 keys per object, the first 120 in the order of their names; a key names at most three parts of at most 64 characters (`^[a-z_][a-z0-9_]{0,63}(\.[a-z_][a-z0-9_]{0,63}){0,2}$`, after `-` became `_`).
- No text, no patch and no file content ever leaves the device (E-67); what the hub could not hold anyway it cannot receive.

The answer: `{recorded, reason?, report: {kinds, until}}`.
`recorded` false with `reason` `off` while the switch is off (nothing is compared or kept; `kinds` empty), `session` for a session not placed on the asking device; `report` always.
The hub answers nothing about the mirror: no cause and no fact goes back to the device.

## 3. The read routes (planned; each built by the slice its package allows)

Each route answers `{kept, reason?, as_of?, <object>}` (section 1); the fields name their source, `table.column` of the hub's database, and the package that builds the table where it is not on `develop` ("from S4").
The operations each route serves are those of [runner-operations.md](runner-operations.md) assigned to S9, by row.

### 3.1 A pull request: `GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}`

Serves `github.get_pull_request` (R-026, R-027), the pre-checks of `github.update_pull_request` (R-037, R-062), `github.merge` (R-039, R-106), `github.comment` (R-040, R-043, R-050), the label `ci` (R-054), `github.merge_base` (R-099), `github.rerun` (R-123) and the head of `github.get_job_logs` (R-119).
It replaces `GET /v1/device/core-pulls/{owner}/{name}/{number}` (#1948) for every repository once it serves; that route stays while a runner that asks it is admitted.

| Field | Source |
|---|---|
| `pull.id`, `number`, `state` (`open`, `closed`), `merged`, `draft` | `gh_pull.id`, `number`, `state`, `merged`, `draft` (S3a) |
| `pull.author` `{id, login}` | `gh_pull.author_id`, `author_login` (S3a) |
| `pull.head` `{ref, sha, repository_id}` | `gh_pull.head_ref`, `head_sha`, `head_repository_id` (S3a) |
| `pull.base` `{ref, sha}` | `gh_pull.base_ref`, `base_sha` (S3a) |
| `pull.labels` | `gh_pull.labels` (S3a) |
| `pull.created_at`, `closed_at`, `merged_at`, `merged_by`, `merge_sha`, `auto_merge` | the same columns of `gh_pull` (S3a) |
| `pull.declared_class`, `declared_switches` | `gh_pull.declared_class`, `declared_switches` (S3a) |
| `pull.text_digest` | `gh_pull.text_digest` (S3a); the title of a core repository's pull request from `core_pull.title` |
| `pull.mergeable` `{value, head_sha, base_sha}` | `gh_pull_merge` for exactly the head and base (from S6) |
| `pull.ci` (`success`, `failure`, `pending`, `none`) | the derived CI state of the head from `gh_check_run`, `gh_check_suite`, `gh_status` (from S4) |
| `pull.repository` `{id, full_name, default_ref, private, fork, archived}` | `gh_repo` (S3a) |
| `as_of` | `gh_pull.as_of` (S3a) |

The merge state word is the hub's own, as `hubpull.merge_state` derives it today (plan section 4.1); GitHub's `blocked` and `behind` are not reproduced.

### 3.2 The comments of an issue or a pull request: `GET /v1/device/github-mirror/{owner}/{name}/issues/{number}/comments`

Serves the guard's reads (R-041, R-048, R-055), and the comments of `github.get_pull_request` (R-029) and `github.get_issue` (R-070) for their facts; their texts stay a read of GitHub until O-7 (`reason` `text`).
Query `page` (100 per page).

| Field | Source |
|---|---|
| `comments[].id`, `created_at`, `deleted` | `gh_comment.id`, `created_at`, `deleted` (S3a) |
| `comments[].author` `{id, login}` | `gh_comment.author_id`, `author_login` (S3a) |
| `comments[].text_digest`, `updated_at` | `gh_comment.text_digest`, `as_of` (S3a) |
| `comments[].review` `{run, head_sha, outcome, defects, model, blocks_merge, ended}` | `gh_a38_review` by the comment's ID (S3a) |
| `complete` | `gh_table_scope` of `gh_comment` for the repository (from S3c) |
| `as_of` | the newest `gh_comment.as_of` of the page |

### 3.3 A list of pull requests: `GET /v1/device/github-mirror/{owner}/{name}/pulls`

Serves `github.list_pull_requests` (R-074) and the open pull requests of a head in `github.create_pull_request` (R-033) and `github.workflow_dispatch` (R-125).
Query `state`, `base`, `head`, `sort`, `direction`, `page`, `per_page` as GitHub takes them; each item the fields of section 3.1 without `mergeable` and `ci`; answered only while `gh_pull` is complete for the repository (`incomplete`, from S3c).

### 3.4 An issue and a list of issues: `GET /v1/device/github-mirror/{owner}/{name}/issues/{number}` and `.../issues`

Serve `github.get_issue` (R-069), `github.update_issue` (R-072) and `github.list_issues` (R-068).
Fields from `gh_issue` (from S3b): `id`, `number`, `state`, `state_reason`, `is_pull`, `labels`, `author`, `comments`, `created_at`, `closed_at`, `text_digest`, `as_of`; the list only while complete (from S3c).

### 3.5 The reviews of a pull request: `GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}/reviews`

Serves `github.list_reviews` and the merge criterion `github_approvals` (R-107).
Fields from `gh_review` (from S3b): `id`, `author`, `state`, `commit_id`, `submitted_at`, `text_digest`; the permission of an approver from `gh_permission` (from S6).

### 3.6 Refs, commits and the repository: `GET /v1/device/github-mirror/{owner}/{name}/refs/heads/{branch}`, `.../commits/{ref}`, `.../repository`

Serve the tips of `github.create_branch`, `github.commit`, `github.push`, `github.merge_base`, `github.workflow_dispatch` (R-075, R-083, R-089, R-100, R-126), the resolved commits of `github.checkout` and `github.bundle` (R-079, R-081) and the repository's facts (R-014, R-058, R-059, R-077).
Fields from `gh_ref` (`sha`, `deleted`), `gh_commit` (`sha`, `tree_sha`, `parents`, `verification`) and `gh_installation_repo` (from S5), the repository from `gh_repo` (S3a).
Stay direct reads (O-8): the tip immediately before a forced update (R-089), a tag without a held delivery (R-079, R-081), a ref of a fork whose owner has no hook, and what the identity itself may do (R-008, R-010, R-011).

### 3.7 Checks and runs: `GET /v1/device/github-mirror/{owner}/{name}/commits/{sha}/checks`, `.../actions/runs/{id}`, `.../actions/runs?head_sha=`

Serve the merge pre-check's statuses and check runs (R-109, R-110) and the runs and jobs of `github.get_job_logs` and `github.rerun` (R-118, R-120, R-121); the logs themselves stay a transfer.
Fields from `gh_check_suite`, `gh_check_run`, `gh_status`, `gh_workflow_run`, `gh_workflow_job` (from S4); R-109, R-110 and R-118 to R-121 only once S4's comparison holds their conditions (F9, V1, V4, V5).
`github.get_checks` and its wait are S10's, not this route's.

### 3.8 Comparisons, files and commits of a pull request: `GET /v1/device/github-mirror/{owner}/{name}/compare/{base}...{head}`, `.../pulls/{number}/files`, `.../pulls/{number}/commits`

Serve the review facts of a merged pull request (R-061) and the ancestry checks of `github.push` and `github.merge_base` (R-090, R-102).
Fields from `gh_compare`, `gh_pull_files`, `gh_pull_commits` (from S6): paths, statuses, counts and commit IDs, never a patch; a key no delivery can create is registered by the operation for the synchronizer (O-9), else it stays a direct read.

## 4. Read your own write

A session's write and its parameters travel sealed, so the hub does not know its object by itself (plan section 8, S1b).
The rule for every route of section 3, from S9b on:

- The device reports, with the report of section 2, the answer GitHub gave to each write the operation sent, as a read of its kind (the reduction of section 2 applies); for S9a these entries are collected and sent, and the hub counts them (`own_write`) without comparing them.
- A read route answers an object the session's task wrote only once the mirror holds at least the version that write's answer named (`updated_at`, the head, the comment's ID); until then `kept` false with `reason` `written`.
- After 60 seconds without that version the object gets a reason in `gh_sync_reason` and the synchronizer reads it once (plan section 5.1).
- A write the device did not report (an older runner) falls back to the rule of `agent_hub.pulls.device_pull`: any write of the task running or finished after `as_of` less 5 seconds answers `written`.

## 5. The comparison (built in S9a for `pull`, `pulls` and `comments`)

The hub compares each reported object with the mirror in the report's own request, by key, and counts the result on the mirror's instrument of S3a: `hub.gh_count` on the UTC day of the report, outcome `session_pull` (the kinds `pull` and `pulls`) or `session_comment`, the name the cause, and once per differing field the name `field.<field>`; `hub.gh_total` moves with it in the same statement (`agent_hub.ghmirror.totals`).
The hub's textfile shows `agent_hub_github_mirror_session_reads_total{subject,cause}` from those totals while the switch `github_mirror` is on.

| Cause | When |
|---|---|
| `equal` | every compared field agrees |
| `repository_unknown` | the mirror holds no repository of that name |
| `not_projected` | the mirror holds the repository but not the object (no delivery of it since the hook; S3c's import brings it) |
| `tie` | a field differs while the object has an open reason `tie` |
| `lag` | a field differs, the mirror's fact is older than GitHub's, and GitHub's fact is younger than 60 seconds at the comparison (a delivery on its way) |
| `mirror_behind` | a field differs and the mirror's fact is older than GitHub's by more than that |
| `device_behind` | a field differs and the mirror's fact is newer than what the device read (a change after the read, or an answer the device kept) |
| `projection` | a field differs at the same time (a defect of the projection or of the reduction) |
| `mirror_extra` | the device read every page of an issue's comments and the mirror holds a comment that is not among them and not deleted |
| `unreadable` | the reported object lacks a key field (`number`, `id`, `updated_at`) or holds one out of form |
| `own_write` | the object is the answer to the operation's own write (section 4): counted, not compared |

The fields compared, the device's key against the mirror's column:

| Subject | Field | Device | Mirror |
|---|---|---|---|
| `session_pull` | `state` | `state`, with `merged` (or `merged_at` not null) as `merged` | `gh_pull.state`, `merged` |
| | `draft` | `draft` | `gh_pull.draft` |
| | `head_sha`, `head_ref` | `head.sha`, `head.ref` | `gh_pull.head_sha`, `head_ref` |
| | `base_ref`, `base_sha` | `base.ref`, `base.sha` | `gh_pull.base_ref`, `base_sha` |
| | `labels` | `labels` (sorted) | `gh_pull.labels` (sorted) |
| | `author` | `user.login` | `gh_pull.author_login` |
| | `auto_merge` | `auto_merge` is an object | `gh_pull.auto_merge` |
| | `text` | `text_digest` | `gh_pull.text_digest` |
| `session_comment` | `author` | `user.login` | `gh_comment.author_login` |
| | `created_at` | `created_at` | `gh_comment.created_at` |
| | `deleted` | listed by GitHub, so not deleted | `gh_comment.deleted` |
| | `text` | `text_digest` | `gh_comment.text_digest` |

The time a cause is decided by: `updated_at` of GitHub's object against `as_of` of the mirror's row.
The A38 review record of a comment is derived from its text by the hub's own parser at projection (`agent_hub.ghmirror.facts._review`), so an equal `text` proves an equal record; the record itself is compared with the reader's `hub.core_review` by S3a's job.
A field the device did not report (an older answer without it) is not compared; an object without the key fields (`number`, `id`, `updated_at`) is counted `unreadable`.

When the comparison of a kind has passed, which the slice that serves it records with its figures: seven consecutive days in production in which every report of the kind was `equal`, `lag` or `device_behind`, or a difference of another cause is explained in this page by a dated line and its fix released.
Until then every operation answers from GitHub; that is all S9a changes for a session.

## 6. The slices and what each waits for

| Slice | Builds | Waits for |
|---|---|---|
| S9a | this page; the report of section 2 on the device and the hub; the comparison of `pull`, `pulls`, `comments`; the switch `github_mirror_sessions` | S3a (merged) |
| S9b | the routes of sections 3.1 to 3.5 answering from the mirror, with the own-write rule; the comparison of `issue`, `issues`, `reviews` | S3b (owner binding, reviews, issues: nothing may be served before it), S3c (complete tables, the import), S4 for `ci` and S6 for `mergeable` of section 3.1 |
| S9c | the routes of section 3.6; the comparison of `ref`, `commit`, `repository` | S5 |
| S9d | the routes of section 3.7; the comparison of `check_runs`, `statuses`, `run`, `runs`, `jobs` | S4 and its conditions F9, V1, V4, V5 |
| S9e | the routes of section 3.8; the comparison of `compare`, `pull_files`, `pull_commits`; the registration of a key no delivery can create | S6 and O-9 |

The device rollout of S9a carries everything the device needs for the comparisons of S9b to S9e (the kinds of section 2 and the writes of section 4); each later slice changes the device once more only to ask its route instead of GitHub, as `hubpull.brief` does, and none raises the hub's minimum runner version (ADR-1932): a runner that still reads GitHub stays correct.
