# The read interface of a session's GitHub operations (ADR-2032 package S9)

This page settles the interface through which the session operations `github.*` read GitHub's facts from the hub's mirror instead of GitHub.
It is written once, before the routes are built, so every slice and every consumer is built against it.
It belongs to the plan [github-request-inventory.md](../github-request-inventory.md), section 8, package S9; the rows it serves are those [runner-operations.md](runner-operations.md) assigns to S9 in its "Verdict per row".
Where this page and the code differ, the code holds and the page is corrected.

Status: the routes of sections 2.1 (without the fields it does not name below), 2.2 (for a pull request), 2.3 (the open ones by their creation), 2.5 and 2.7 (the runs of a head), and a route for the checks of a commit, are built by #3054 as this amendment says; no other route of section 2 is built.

Amended on 2026-12-26 (#3054), by the owner's order of that day to build S9b to S9e now; where it differs from the sections below, it holds for the built routes:

- No switch per route: the owner's order excludes a new switch, so a route is on wherever its code runs.
  A route answers only while the mirror's own switch `github_mirror` keeps the mirror current, since a mirror that stands still is `not_current`.
- The access proof without S5: the session of the core organization on the asking device, an operation of exactly that session whose type the route serves, and a listed coordinated core repository, the scope `hub.core_pull` already serves.
  Since #3069 the operation has not finished and its registration named exactly what is asked for now, the repository with the number or the ref (`hub.operation.mirror_target`).
  That the operation's identity may read a fact is proved by GitHub alone, since an account that sees a repository may lack the right to its pull requests, checks or workflow runs.
  The proof is GitHub's own answer to the read the route replaces, to the same token in the same repository, at most 600 seconds ago; the device names its age (`right_age`), and without it the route answers `access`.
  So of each kind of read an account sends at least one to GitHub in ten minutes per repository, and one that was unchanged costs nothing of the quota (`304`).
  This stands on the device's word, as the hub holds no token; the last bullets of section 1 name the proof that S5 would give.
  S5 stays the prerequisite of every route for another repository.
- Completeness without S3c's import: the comments are complete when the mirror holds as many as the pull reader counted at GitHub, the reviews when the mirror holds the delivery that opened the pull request.
  A review has no second witness, so since #3069 the ledger is one: no delivery of the read's event may be missing, and the ledger must have compared GitHub's list after the pull request's newest delivery arrived.
- Currency by two witnesses: the pull reader, which compares the repository with GitHub every 60 seconds, and the mirror must name the same state, draft, head, base and (since #3069) title, and the newest delivery of the pull request must be no older than the last change the reader saw.
- `projecting` is a new reason: a delivery of the repository is stored and not projected yet, and the device asks again after 1 and 2 seconds.
  The answer names the last such delivery (`through`) and the next question repeats it, so a read waits only for what had arrived when it first asked.
- Texts are served from the stored delivery the mirror's row names (`text_seq`, for a review `seq`), read by its key and bounded by bytes; no table keeps a copy, so O-7 stays open for the texts no delivery holds.
- The pull request carries the fields its consumers read (`number`, `title`, `body`, `state`, `draft`, `html_url`, `changed_files`, `head`, `base`, `mergeable`, `ci`); the lists carry `total`, `version` and `next` in place of `projected_at`.
- The checks of a commit (`GET /v1/device/github-mirror/{owner}/{name}/checks`) serve `github.get_checks` and its wait, which section 2.7 left to S10; the wait itself stays the device's.
  The runs of a head are asked with `number` or `ref` instead of `head_sha`, so the device needs no read for the head; the route of one run (R-118) is not built, because nothing proves a single run current.
- What gates the use of S4's answers: the mirror's state and counts of the commit must equal those the pull reader stored; a difference that stays sends the device to GitHub.
  Both follow the same deliveries, so a lost one shows as a difference only once the reader compared with GitHub, up to 60 seconds later.
  Since #3069 a commit is therefore not answered while a workflow run of it runs again or runs without an unfinished check run held, nor while the ledger lists a lost delivery of checks since its first fact.
  What stays is a re-run whose first deliveries were lost less than one comparison ago: until the reader or the ledger finds them, up to 60 seconds, neither the hub nor the device knows of it.
- The commit is the head of an open pull request or the tip of a listed branch; a branch name of a fork is not served.
- The list of section 2.3 answers only `state` `open` in the order of creation, for which the reader's last complete reconciliation is the proof of completeness; the device asks GitHub for every other list.
  Both witnesses must name the same open pull requests, not only those of the page, since one more or less moves every later page.
- The jobs stay a read at GitHub (R-121), but only of the runs whose check runs name a failure.
- Since #3069 a known gap sends the read to GitHub: an edited review, whose submission time GitHub keeps so that nothing orders its texts, a delivery GitHub lists and the hub never stored, a head whose runs have no check run, and a move of the head the reader has not read ([ADR-2032](../adr/2032-webhook-deliveries-replace-github-reads.md), amendment of 2026-12-26).

## 1. The rule for every route

- The device decides nothing (E-76): it asks the hub's route and carries out the answer, exactly as `agent_runner.github.hubpull.brief` does today.
  With `kept` true the operation uses the answer.
  With `kept` false and a `reason` the operation reads GitHub as it does today.
- A hub without the route answers `404`, and the device reads GitHub as before.
  Any other refusal or an answer outside the contract fails the operation visibly, as `hubpull` does.
- Every answer carries `kept`; an answer with `kept` false carries a `reason`, no `as_of` and no fact.
  An answer with `kept` true carries `projected_at`, the arrival time of the newest stored delivery the projector had projected when the route answered (signal 2 of plan section 5.1).
  `projected_at` dates the projector's position only and is no proof that a given write has arrived.
  It carries `as_of` only when it returns an object or a page that is not empty: GitHub's time of that object's own row, or of the newest item of the page, which each route of section 2 names.
  A null object and an empty page carry no `as_of`, and a route whose section names no source of `as_of` carries none either.
  The facts a route joins to the object from other rows (`mergeable`, `ci`, the repository) are current by the rule below and are not dated by `as_of`.
- No route reads GitHub inside its request; every route reads by key or by a partial index, has its row in [hub-call-inventory.md](../hub-call-inventory.md) and its measurement at production-like volume before it is used, and every statement behind it stays within its maximum (E-87).
- A route answers an operation only when the hub itself holds all four proofs below, per operation, and none of them is taken from the device's word.
  The session: `session` is placed on the asking device, and `operation` is an operation whose recorded session is exactly `session`, not only a session of the same task, whose type the route serves and that writes nothing on GitHub.
  The identity: the operation runs under an App installation, never under a person's account (`account`, O-6), and that installation is one GitHub's own installation facts name (`gh_installation`, from S5), not a binding an admin chose.
  The repository: the path's `{owner}/{name}` resolves to exactly one repository ID in `gh_repo`, and that ID's current owner is mapped to the organization of the session's workgroup (`hub.gh_owner_map`, plan section 4.5).
  The installation holds that repository ID now (`gh_installation_repo`, from S5, plan section 4.5), the repository is in the anchor's scope (plan section 5.4), and every row answered is bound to that owner and that ID (S3b, plan section 4.1).
  The rights: the installation holds the permission GitHub asks for the direct read the route replaces, as GitHub's own installation facts name it (from S5).
  The plan's S5 names no column for an installation's permissions and its suspension yet, so until S5 keeps them this proof is missing and every route answers `access`.
  A proof that is missing, not current or contradicted answers `kept` false with `reason` `access`, or with the narrower reason of the table below, and returns no fact, so a stored row never shows a repository or a field the direct read would refuse.
  That holds after a revoked or suspended installation, a repository removed from it, a transfer, a rename, a change of visibility, a missing binding and an operation of another session of the same task, and the slice that builds a route tests each of these cases on the real route.
- S5 is a prerequisite of every read route: no route of section 2 serves a fact before S5's installation facts are on `develop` and complete, whatever the order in which the slices are built (section 4).
- The facts of one organization never reach a session of another.
- A fact that is missing, not current or in a table that is not complete for the repository is never answered: the route answers `kept` false with its reason, and the operation reads GitHub.
  Missing or outdated data never counts as a pass of any check.
- Only an operation that writes nothing on GitHub uses a route; a writing operation keeps every read of its pre-check and its execution at GitHub.
- No text is served: a title, a body, a message or a patch is a digest here (`text_digest`, the SHA-256 the projector keeps, `agent_hub.ghmirror.facts.digest`), until the owner decides O-7.
  An operation that must return a text keeps its read of today for it (`reason` `text`); the one exception is the title of a pull request of a core repository, which `hub.core_pull.title` keeps today and the brief read already serves.
- Each read route of section 2 has a switch of its own, named in its section, so each replacement is switched on and off alone.
  A route whose switch is off is not built into the hub (`feature=`, `agent_hub.http.routing.served_routes`), so it answers `404 not_found` like any unknown path, and the device reads GitHub as before; no answer of the route names a switch.

The common query of every read route: `session` (the device's session whose operation reads, required) and `operation` (the operation's ID, required, for the session proof above and the own-write rule of section 3).
The common answer: `{kept, reason?, projected_at?, as_of?, ...}`, where `reason` is one of the closed list below and the rest is the route's object.

| `reason` | Meaning | Ends when |
|---|---|---|
| `session` | the session is not placed on the asking device | never for this call |
| `owner_unbound` | the repository's owner is not mapped to the session's organization, or no row of that owner holds it | a mapping is confirmed (S3b) |
| `account` | the operation reads under a person's account (O-6) | the owner decides O-6 |
| `access` | a proof of section 1 is missing: the operation, its installation, the repository or the permission | GitHub's installation facts show it (S5); never for an operation the route does not serve |
| `scope` | the repository is outside the anchor's scope (plan section 5.4) | the anchor is widened |
| `not_current` | the owner is not healthy, or the object has an open reason (plan section 5.1) | the signals hold again |
| `incomplete` | the table is not complete for the repository (`gh_table_scope`, S3c) | S3c's import ended |
| `written` | a write of the session's task is not proven to be in the mirror yet (section 3) | the mirror holds the written version; open for an answer without `as_of` (section 3) |
| `text` | the operation needs a text no table holds (O-7) | the owner decides O-7 |

A miss in a complete table is an answer, not a reason: `kept` true with the object null ("does not exist", plan section 4.6).

## 2. The read routes (planned; each built by the slice its package allows)

Each route answers `{kept, reason?, projected_at?, as_of?, <object>}` (section 1); the fields name their source, `table.column` of the hub's database, and the package that builds the table where it is not on `develop` ("from S6").
The operations each route serves are those of [runner-operations.md](runner-operations.md) assigned to S9, by row, that write nothing on GitHub; the rows of writing operations are named under each route as reads that stay at GitHub.

### 2.1 A pull request: `GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}`

Serves `github.get_pull_request` (R-026, R-027), `github.list_reviews` (R-106) and the head of `github.get_job_logs` (R-119).
Switch: `github_mirror_read_pull`.
It replaces `GET /v1/device/core-pulls/{owner}/{name}/{number}` (#1948) for every repository once it serves; that route stays while a runner that asks it is admitted.
Stay reads at GitHub, as reads of writing operations: the pre-checks of `github.update_pull_request` (R-037, R-062), `github.merge` (R-039, R-106), `github.comment` (R-040, R-043, R-050), the label `ci` (R-054), `github.merge_base` (R-099) and `github.rerun` (R-123).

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
| `pull.ci` (`success`, `failure`, `pending`, `none`) | `agent_hub.ghmirror.ci.head_checks` for the head (S4) |
| `pull.repository` `{id, full_name, default_ref, private, fork, archived}` | `gh_repo` (S3a) |
| `as_of` | `gh_pull.as_of` (S3a) |

`head_checks` answers `unknown` while a head's checks are missing or not current; the route then answers `kept` false with `reason` `not_current`, never a CI state.
The merge state word is the hub's own, as `hubpull.merge_state` derives it today (plan section 4.1); GitHub's `blocked` and `behind` are not reproduced.

### 2.2 The comments of an issue or a pull request: `GET /v1/device/github-mirror/{owner}/{name}/issues/{number}/comments`

Serves the comments of `github.get_pull_request` (R-029) and `github.get_issue` (R-070) for their facts; their texts stay a read of GitHub until O-7 (`reason` `text`).
Switch: `github_mirror_read_comments`.
Stay reads at GitHub: the guard's reads (R-041, R-048, R-055), which belong to writing operations and need the texts.
Query `page` (100 per page).

| Field | Source |
|---|---|
| `comments[].id`, `created_at`, `deleted` | `gh_comment.id`, `created_at`, `deleted` (S3a) |
| `comments[].author` `{id, login}` | `gh_comment.author_id`, `author_login` (S3a) |
| `comments[].text_digest`, `updated_at` | `gh_comment.text_digest`, `as_of` (S3a) |
| `complete` | `gh_table_scope` of `gh_comment` for the repository (from S3c) |
| `as_of` | the newest `gh_comment.as_of` of the page; none for an empty page |

The route serves no review state: no field of it reads `hub.gh_a38_review`.
For a repository where the switch `records_decide` holds, the review state of a pull request comes only from its records (`agent_hub.pulls.store.recorded_runs`, `src/agent_hub/pulls/store.py:393`).
This page adds no evaluation of A38 comments.

### 2.3 A list of pull requests: `GET /v1/device/github-mirror/{owner}/{name}/pulls`

Serves `github.list_pull_requests` (R-074).
Switch: `github_mirror_read_pulls`.
Stay reads at GitHub: the open pull requests of a head in `github.create_pull_request` (R-033) and `github.workflow_dispatch` (R-125).
Query `state`, `base`, `head`, `sort`, `direction`, `page`, `per_page` as GitHub takes them; each item the fields of section 2.1 without `mergeable` and `ci`; answered only while `gh_pull` is complete for the repository (`incomplete`, from S3c).

### 2.4 An issue and a list of issues: `GET /v1/device/github-mirror/{owner}/{name}/issues/{number}` and `.../issues`

Serve `github.get_issue` (R-069) and `github.list_issues` (R-068).
Switches: `github_mirror_read_issue` for the issue (R-069) and `github_mirror_read_issues` for the list (R-068).
Stays a read at GitHub: the pre-check of `github.update_issue` (R-072).
Fields from `gh_issue` (from S3b-2): `id`, `number`, `state`, `state_reason`, `is_pull`, `labels`, `author`, `comments`, `created_at`, `closed_at`, `text_digest`, `as_of`; the list only while complete (from S3c).

### 2.5 The reviews of a pull request: `GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}/reviews`

Serves `github.list_reviews` (R-107).
Switch: `github_mirror_read_reviews`.
Stays a read at GitHub: the merge criterion `github_approvals` of `github.merge` (R-107).
Fields from `gh_review` (from S3b-2): `id`, `author`, `state`, `commit_id`, `submitted_at`, `text_digest`.

### 2.6 A commit: `GET /v1/device/github-mirror/{owner}/{name}/commits/{ref}`

Serves the resolved commits of `github.checkout` and `github.bundle` (R-079, R-081).
Switch: `github_mirror_read_commit`.
Fields from `gh_ref` (`sha`, `deleted`), `gh_commit` (`sha`, `tree_sha`, `parents`, `verification`) and `gh_installation_repo` (from S5), the repository from `gh_repo` (S3a).
Stay reads at GitHub: the tips of `github.create_branch`, `github.commit`, `github.push`, `github.merge_base` and `github.workflow_dispatch` (R-075, R-083, R-089, R-100, R-126) and the repository's facts of writing operations (R-014, R-058, R-059, R-077).
Stay direct reads (O-8): a tag without a held delivery (R-079, R-081), a ref of a fork whose owner has no hook, and what the identity itself may do (R-008, R-010, R-011).

### 2.7 Runs: `GET /v1/device/github-mirror/{owner}/{name}/actions/runs/{id}` and `.../actions/runs?head_sha=`

Serves the runs of `github.get_job_logs` (R-118, R-120); the logs themselves stay a transfer.
Switches: `github_mirror_read_run` for one run (R-118) and `github_mirror_read_runs` for the runs of a head (R-120).
Fields from `gh_workflow_run`, `gh_check_run` and `gh_status` (S4).
The jobs of a run (R-121) stay a read at GitHub, since S4 builds no table of jobs.
R-118 and R-120 are served only once the plan settles what gates the use of S4's answers (plan section 8, S4); until then they stay reads at GitHub.
Stay reads at GitHub: the merge pre-check's statuses and check runs (R-109, R-110) and the runs of `github.rerun` (R-118).
`github.get_checks` and its wait are S10's, not this route's.

The comparisons of a pull request and the guard's file and commit facts at the call sites R-061, R-090 and R-102 are read only by writing operations; they stay reads at GitHub, and no route is planned for them.
The files and patches of the full `github.get_pull_request` (R-028) are a content read without a package and stay a read at GitHub.
The commit list of `github.list_commits` (R-093) is a fact read of a reading operation that this page defers: it stays a read at GitHub until an amendment of this page plans its route and switch on the list S6 keeps per head and base.
The route of section 2.6 serves one commit, not that list.

## 3. Read your own write

A session's write and its parameters travel sealed, so the hub does not know its object by itself (plan section 8, S1b).
The rule for every route of section 2:

- A read route answers an object the session's task wrote only once the mirror holds at least the version that write's answer named (`updated_at`, the head, the comment's ID); until then `kept` false with `reason` `written`.
- After 60 seconds without that version the object gets a reason in `gh_sync_reason` and the synchronizer reads it once (plan section 5.1).
- A write whose version the hub does not know falls back to the rule of `agent_hub.pulls.device_pull`: any write of the task running or finished after `as_of` less 5 seconds answers `written`.
  For an answer without `as_of` (a null object, an empty page or a route that names no source of it) no time the route holds proves that the mirror has seen such a write, so any such write of the task, running or finished, answers `written` and the operation reads GitHub.
  Signal 3 does not count `push`, and signal 4 does not measure a session's write (plan section 5.1), so neither bounds the delivery of a session's ref update, which is the case of the commit route of section 2.6.
  What ends `written` there is an open prerequisite of the slice that builds the route: a version the write registered, or a confirming read of the synchronizer for the object.

## 4. The slices and what each waits for

| Slice | Builds | Switches, one per route | Waits for |
|---|---|---|---|
| S9a | this page | none | nothing |
| S9b | the routes of sections 2.1 to 2.3 with the own-write rule | `github_mirror_read_pull`, `github_mirror_read_comments`, `github_mirror_read_pulls` | S5 (section 1), S3c (complete tables, the import) and S6 (`mergeable`) |
| S9c | the routes of sections 2.4 and 2.5 | `github_mirror_read_issue`, `github_mirror_read_issues`, `github_mirror_read_reviews` | S5 (section 1), S3b-2 (issues and reviews bound to their owner) and S3c |
| S9d | the route of section 2.6 | `github_mirror_read_commit` | S5 |
| S9e | the routes of section 2.7 | `github_mirror_read_run`, `github_mirror_read_runs` | S5 (section 1) and what gates the use of S4's answers (plan section 8, S4) |

A slice bundles its routes for building only; each route keeps its own switch, and no switch serves two routes.
Each slice changes the device once, to ask its routes instead of GitHub, as `hubpull.brief` does, and none raises the hub's minimum runner version (ADR-1932): a runner that still reads GitHub stays correct.
