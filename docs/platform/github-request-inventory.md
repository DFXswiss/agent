# Every request to GitHub, and which of them the stored webhook deliveries replace

This is the plan of [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md): the inventory of every request the platform sends to GitHub, the verdict for each read, the model that replaces the reads, and the work packages.
It was read from the code at `develop` `a3896471` on 2026-12-22 and changes no behaviour.
Where this page and the code differ, the code holds, and the page is corrected.

The parts with one line per call site:

- [hub.md](github-request-inventory/hub.md): the hub, the platform's CLI and the legacy hub (rows H-01 to H-96).
- [runner-operations.md](github-request-inventory/runner-operations.md): the runner's client and the session operations `github.*` (rows R-001 to R-136).
- [runner-background.md](github-request-inventory/runner-background.md): the runner's background rounds, the CI controller and the central builds (rows B-001 to B-092).
- [other-components.md](github-request-inventory/other-components.md): the legacy CLI, the scripts, the workflows, the web client and the guest (rows X-001 to X-232).
- [webhook-facts.md](github-request-inventory/webhook-facts.md): which delivery carries which fact, checked against GitHub's documentation and schemas, with every cap and omission.

## 0. The baseline

Measured on the production hub on 2026-12-22, read-only.

| Figure | Value | Source |
|---|---|---|
| Deliveries stored since the release of W1 | 17 489 rows, the relay at the newest row | `hub.github_delivery_raw`, `hub.github_delivery_relay` |
| Deliveries in one hour, 11:43 to 12:43 UTC | 6 417 in eight events | `hub.github_delivery_raw` by event |
| Largest events of that hour | `check_run` 2 654, `workflow_run` 2 134, `check_suite` 927, `pull_request` 365, `push` 203 | the same |
| Time of the webhook route | 55 to 70 ms with 10 statements | the hub's request log |
| Owners with an active hook | one, since 2026-12-15 | `hub.github_hook` |
| Events routed to a reader | 11 of 78 | `deliveries.EVENTS` |

Requests the devices counted in the hour 11:00 to 12:00 UTC (`hub.github_budget_count`):

| Identity and resource | Write | Read | Background | Sum |
|---|---|---|---|---|
| App installation, `core` | 1 641 | 2 262 | 4 249 | 8 152 |
| App installation, `graphql` | 11 | 172 | 3 185 | 3 368 |
| Account, `core` | 132 | 86 | 250 | 468 |
| Account, `graphql` | 0 | 14 | 1 934 | 1 948 |
| Both, `core` | 1 773 | 2 348 | 4 499 | 8 620 |
| Both, `graphql` | 11 | 186 | 5 119 | 5 316 |

- The installation's `core` window held 2 683 requests back in that hour, and its lowest remaining was 959 of 8 050.
- The hours 07:00 to 13:00 UTC look alike: 5 800 to 8 400 counted `core` requests of the installation, lowest remaining 361 to 1 579.
- These figures hold only what the central executors and the CI controller report.
- The hub counts none of its own requests: `store.record` of `agent_hub.github_budgets` is called only by the device route, so the reader, the merge facts, the release facts and the merge executor are in no figure ([hub.md](github-request-inventory/hub.md), first finding).
- The session operations of the measured hour in the platform's main workgroup were 614 succeeded GitHub operations.
- By type: `get_pull_request` 158, `bundle` 71, `commit` 64, `checkout` 63, `push` 60, `update_pull_request` 37, `get_checks` 29, `comment` 28, `get_job_logs` 21, `list_pull_requests` 16, `merge_base` 16, `get_issue` 15, `create_pull_request` 14, `create_branch` 10, others 12.

## 1. Completeness: the functions through which every request leaves

Every request to GitHub leaves through one of these functions, and each part lists every caller of each of them with the search patterns that found them.

| Component | Exit function | What leaves through it |
|---|---|---|
| Hub reader | `pulls/github_app.py` `GitHubApp._send` | GraphQL, conditional REST and the token exchange of the reader App |
| Hub, one App | `dfx_app/provider.py` `DfxAppProvider._exchange` | every request under the App "DFX Agent" |
| Hub scope | `github_access.py` `_AppHttp._mint`, `InstalledRepositories.__call__` | token and installed repositories of the reader App |
| Hub merge executor | `merging/github_writer.py` `AppWriter._call` | the merge, the merge queue and the looks before a repeated write |
| Hub release facts | `release/facts.py` `Reader.read_one` | one GraphQL query per open release pull request |
| Hub live writes | `prflow/live.py` `GitHubWriter._call` | nothing at this commit: no function is bound to it |
| Legacy hub | `agent_core/github.py` `RealGitHub` | sign-in, search and issues with a person's token |
| Platform CLI | `agent_platform/githubapp.py` `_get`, `prwho.py` `github_author` | a person's command, outside every budget |
| Runner client | `agent_runner/github/client.py` `GitHubClient.request` | every REST and GraphQL request of the session operations and the rounds |
| Runner client | `GitHubClient.download`, `upload_pack`, `web_form` | tarballs and logs, the Git fetch of a bundle, the device flow |
| Runner App tokens | `agent_runner/github/app.py` `mint`, `AppTokens.installation` | token exchanges with the App's JWT |
| CI controller | `agent_runner/ci/github.py` `AppGitHub._client` | every poll step and every status and check-run write |
| CI setup | `agent_runner/ci/setup.py` `AppApi._request` | an operator's command |
| Central builds | `agent_runner/central/buildrun.py` `AppReads._client`, `central/external.py` `Git.run` | a build's reads and its Git fetch |
| Other components | listed in [other-components.md](github-request-inventory/other-components.md) | the legacy CLI's guard reads and the workflows' own calls |

- The web client calls no address of GitHub; [other-components.md](github-request-inventory/other-components.md) holds the proof by search.
- The modules that mention GitHub and send nothing are named in each part, so a reviewer can tell a missing row from a module without a request.
- Three clients send requests that no counter sees: the hub's (all of them), the CI controller's per kind, and the central builds'.

## 2. The verdict for every read

Each part ends with the section "Verdict per row": one line per ID with the verdict, the events that carry the fact, the read that remains and the work package.
The rules those lines follow, by kind of fact:

| Fact | Verdict | Carried by | What remains |
|---|---|---|---|
| Pull request facts: state, draft, title, text, labels, base, head, merge | (a) | `pull_request`, every action | nothing |
| Merge state of a pull request | (c) by event | no delivery | one batched read per pair of head and base commit |
| GitHub's review decision | (b) | no delivery | a field of the anchor reconciliation, display only |
| Comments and the A38 review records in them | (a) | `issue_comment` | nothing |
| Reviews and review threads | (a) | `pull_request_review`, `pull_request_review_thread` | nothing |
| Check runs, suites, statuses, workflow runs, jobs and steps | (a) | `check_run`, `check_suite`, `status`, `workflow_run`, `workflow_job` | nothing |
| Draft hold, reopening, base change with their actor | (a) | the `pull_request` actions with `sender` | nothing |
| Branch heads, default branch, repository facts | (a) | `push`, `create`, `delete`, `repository` | nothing |
| Whether a head is behind or ahead of a base | (a), else (c) by key | the commit lists of `push` | a kept compare where the lists cannot decide |
| Issues and the count of open issues | (a) | `issues` | nothing |
| Outcome of a pull request | (a) | `pull_request` `closed` with `merged`, `merged_by` | nothing |
| Installations and their repositories, the App's events | (b) | `installation`, `installation_repositories`, `repository` | one read per hour |
| Permission of a collaborator | (b) | `member`, `team`, `membership`, `organization` | one read after such an event, at most hourly |
| Files of a pull request | (c) by key | no delivery | one read per head and base |
| A comparison of two commits, a commit's parents and verification | (c) by key | no delivery | one read per key, kept |
| Annotations of a finished check run | (c) by key | no delivery | one read per run |
| A rule file at a branch's head | (c) by event | `push` names the path | one read per push that names it |
| Evaluated rules of a branch | (c) by event | `repository_ruleset`, `branch_protection_rule` | one read per rule event |
| Contents, trees, blobs, tarballs, packs, logs | (c) content | never in a delivery | the transfer |
| Tokens and identity checks | (c) token | never in a delivery | the exchange |
| The reconciliation of the hub's reader | (b) | every delivery | the anchor reconciliation of section 5.4 |
| A poll or a re-read loop | (a) | the mirror's change wakes the waiter | nothing |
| Every write | stays | its own delivery confirms it | the write |

How the rules apply to the largest readers:

- The keeper and the conflict watch read every open pull request of every live task every 120 seconds in GraphQL batches; every field of the batch except the merge state is in `pull_request` and `push`.
- The CI controller's poll asks every 60 seconds for open pull requests, new comments, the Review 1 comment of a head, the gate's run, `.agent/ci.json`, the migration series and the release compare; each is an event of section 2's table.
- The hub's reader reads the whole pull request again after a comment, a review or a completed check suite, although the stored delivery holds the comment, the review and the check.
- The hub's merge facts repeat about 40 REST reads per due pull request at least every 300 seconds; all but the files, the comparisons, the rule files and the permissions are in deliveries.
- A writing session operation reads the pull request three to five times before its write; those reads are pull request facts.

## 3. What a payload omits, and what covers it

The numbers are those of "Caps and omissions" in [webhook-facts.md](github-request-inventory/webhook-facts.md).

| Cap | What is missing | What covers it |
|---|---|---|
| 1, 2 | commits beyond 2 048 of a `push`, files beyond 3 000 of a commit, without a flag | a list at the cap counts as unknown: kept compare and file reads decide |
| 3 to 6 | no `push`, `create` or `delete` for mass pushes of branches or tags | the anchor reconciliation reads the heads of the listed branches |
| 7 | no delivery above 25 MB | GitHub's list names it; the repository is read instead |
| the hub's limit | a delivery above 1 MiB is refused `413` | GitHub's list shows the refusal; the repository is read instead |
| 8 | check events of a fork push name no pull request | the mirror joins a check to its pull requests by head commit |
| 9, 10 | an organization webhook brings fewer check actions | the App's webhook brings them; the rank of a check's state never goes back |
| 11 | annotations are a count and a link | one read per finished run, kept |
| 12 | `status.branches` lists at most 10 | not used: a status is joined by commit |
| 13, 14 | the pull request inside review and thread events is reduced | only the review or thread is taken from such a delivery |
| 15 | `synchronize` has no `forced` | `push.forced` of the head's ref |
| 16 | the merge state is null at delivery | the read by event of section 4.3 |
| 17 | App-only events never reach an organization webhook | both hook kinds per owner (section 7) |
| 19 | the removed repositories are missing when the selection changes | one read of the installation's repositories at that event |
| 21 | redelivery only for 3 days | the list is compared every 30 seconds, so a gap is hours from that bound |
| 22 | `sender` can be the ghost user | no rule decides by `sender` alone; the actor of a pull event is kept as GitHub sent it |
| 24, 25 | `repository` `deleted` reaches only an organization webhook, `transferred` only the new owner | both hook kinds per owner; the hourly read of the installation's repositories |
| 27 | `workflow_job` names no pull request | a job is joined by its run and head commit |
| none | no parents and no verification in `push` commits | one read per commit, kept; a `status` payload carries both for its commit |

## 4. The state the platform keeps instead of asking

### 4.1 The mirror's tables

All tables live in the hub's database, are written only by the projector and the synchronizer, and keep every overwritten row in `hub.row_history` ([E-66](KONZEPT.md#e-66)).
Every row carries `seq` (the delivery that wrote it, or null for a read), `as_of` (GitHub's time of the fact), `written_at` and `source` (`delivery`, `import`, `read`).

| Table | Key | Source events | Order rule |
|---|---|---|---|
| `gh_owner` | GitHub owner ID | `organization`, `installation`, any payload's owner | `updated_at` |
| `gh_installation`, `gh_installation_repo` | installation ID, repository ID | `installation`, `installation_repositories`, `installation_target` | arrival, confirmed hourly |
| `gh_repo` | repository ID | `repository`, the repository object of every payload | `updated_at` |
| `gh_ref` | repository, ref name | `push`, `create`, `delete` | the chain of `before` and `after` |
| `gh_commit` | repository, commit ID | `push` commits, `status`, the kept reads | immutable |
| `gh_ref_commit` | repository, ref, commit ID | `push` commits | immutable |
| `gh_pull` | repository, number | `pull_request` | `updated_at`, then `seq` |
| `gh_pull_event` | delivery, appended | the `pull_request` actions with `sender` | appended only |
| `gh_pull_merge` | repository, number, head, base commit | the read by event | one row per pair |
| `gh_pull_files` | repository, number, head, base commit | the read by key | immutable |
| `gh_comment` | comment ID | `issue_comment` | `updated_at`; `deleted` is final |
| `gh_review`, `gh_review_comment`, `gh_review_thread` | their IDs | the three review events | `updated_at` or `submitted_at` |
| `gh_a38_review` | comment ID | derived from `gh_comment` at projection | follows its comment |
| `gh_check_suite`, `gh_check_run` | their IDs | `check_suite`, `check_run` | rank of the status, then `completed_at` |
| `gh_status` | commit ID, context | `status` | GitHub's status ID |
| `gh_workflow_run`, `gh_workflow_job` | run ID and attempt, job ID | `workflow_run`, `workflow_job` | attempt, rank of the status, `updated_at` |
| `gh_issue`, `gh_label`, `gh_release`, `gh_deployment` | their IDs | `issues`, `label`, `release`, `deployment`, `deployment_status` | `updated_at` |
| `gh_rule`, `gh_permission` | repository and branch, repository and login | rule and membership events, the kept reads | arrival, confirmed by the read |
| `gh_compare`, `gh_file_fact` | pair of commits; commit and path | the kept reads | immutable |
| `gh_hook_health` | hook | the comparison of the list of deliveries, `ping`, `meta` | time |
| `gh_sync_reason` | object, appended and closed | the projector and the synchronizer | appended only |
| `gh_projection` | one row | the projector's position | `seq` |

- A text is not a column: `gh_pull`, `gh_comment`, `gh_review` and `gh_issue` keep `text_seq`, the delivery that holds the newest text, and the text's digest.
- `gh_commit` keeps the commit ID, the tree ID, the times and the verification, and no message; `gh_ref_commit` says which ref a commit reached and whether the `push` called it distinct.
- `gh_pull_files` and `gh_compare` keep paths, statuses and counts, never a patch; `gh_file_fact` keeps the parsed values of a rule file and its digest, never the file ([E-67](KONZEPT.md#e-67)).
- `gh_pull_merge` keeps GitHub's answer for exactly one head and base commit, so an answer is never shown for a newer head or base.
- The CI state of a head, the class of a pull request, `merge_ready`, "behind its base" and the open counts are derived columns, computed when a row they depend on is written, as `hub.core_pull` does today.
- The task link of a pull request (`hub.core_pull_task`) and the one stored decision per pull request of E-93 point 6 stay where they are and read the mirror.

### 4.2 The projector

- One job reads `hub.github_delivery_raw` after its own position, one delivery per transaction, like the relay.
- A delivery it cannot apply does not stop it: the failure is written to `gh_sync_reason` for the object the delivery names, counted, and the position moves on.
- The synchronizer then reads that object, so a faulty delivery costs one read and never a stale fact.
- Two deliveries of one change over two hooks reach the same row by GitHub's identifier, and the order rule makes the second one change nothing.
- An event the projector does not know is counted by name and skipped; its body stays stored, and a later version projects it from the stored rows.
- A new version of the projector that reads more fields can project every stored delivery again from position 0 into new columns, because the bodies are kept whole.
- The projector is woken by the relay's poll of one second today; it needs no request to GitHub and no device.

### 4.3 The synchronizer's reads

- The read by event: after a `push` to a head or to a base, one batched GraphQL query asks the merge state of the pull requests concerned, 100 per query, and asks again after 2, 4, 8, 16 and 30 seconds while GitHub answers unknown.
- The read by key: files of a pull request, a comparison, a commit's parents and verification and the annotations of a run are asked once when a consumer of the mirror first needs them for a key, and kept.
- A read by key is ordered by the mirror's own derivations, never inside an Agent API request: a consumer that finds the key missing gets the reason "being read" and is woken by the write.
- The rule files of a branch are read when a `push` to it names their path, when its commit list is at the cap, when the push is forced and when the ref is created.
- The anchor reconciliation of section 5.4 and the import of a repository are the only reads on a timer or at a start.

### 4.4 Who reads the mirror, through which route

| Consumer | Route | State |
|---|---|---|
| Web client, CLI, hosted orchestrator | `GET /v1/orgs/{org}/pulls`, `/pulls/summary`, `/pulls/{owner}/{name}/{number}`, `/pulls/changes` | exist, read `hub.core_*`; read the mirror from S12 |
| A session's read operations | `GET /v1/device/core-pulls/{owner}/{name}/{number}` | exists (#1948) for a brief read; S9 widens it |
| A session's lists, issues, reviews, checks, commits | new device routes beside it, one per operation type | S9 |
| Waiting for checks | the wait is held at the hub and ended by the mirror's write | S10 |
| The hub's merge facts, release facts, stages, build heads | in process, no route | S8 |
| The CI controller's inputs | in process once it runs on the hub (P11a), a device route until then | S10 |
| Operators | `GET /v1/platform/github-mirror`: health per hook, lag, reasons, comparison results | S1, S3 |

- Every new route gets its row in [hub-call-inventory.md](hub-call-inventory.md) and its measurement at production-like volume before it is used (ADR-1191 section 6).
- Every answer carries `as_of` and, when the fact is not current, its reason; no route reads GitHub inside its request.

### 4.5 Clear and sealed

- The stored deliveries are in the clear for every repository since ADR-1937 section 4.4, so the facts the mirror takes from them reveal nothing the hub does not already hold.
- The mirror keeps facts in the clear and no text and no code, which is less than the stored bodies hold.
- The readers of a fact are the members of the platform organization that the GitHub owner is mapped to, the rule of ADR-1137 section 8.
- The mapping of a GitHub owner to a platform organization is a row an administrator of that organization creates when the organization connects the owner; a delivery of an unmapped owner is projected and readable by nobody but the operator's counts.
- A session reads a repository's facts only under an identity that is an App installation holding that repository, which the mirror knows from `gh_installation_repo`; under a person's account the session's reads stay direct reads, because no delivery says what an account may see.
- The device feed keeps its sealed fields while it exists (ADR-798 A1.3a) and ends with package S11.
- `04-crypto.md` section 7 and `02-data-model.md` get their rows with the package that creates each table, not with this plan.

## 5. Correctness

### 5.1 How a fact knows that it is current

- An owner is healthy when all four signals hold: the list of deliveries of each of its hooks was compared within the last 90 seconds and every listed delivery is stored;
  the projector's position is at most 10 seconds behind the newest stored row;
  the lag between GitHub's time and the receipt of the newest 100 deliveries is below 60 seconds;
  and no own write of the last 5 minutes misses its echo for more than 60 seconds.
- A fact is current when its owner is healthy and the row has no open reason in `gh_sync_reason`.
- The echo: every write of the platform (a comment, a push, a label, a merge, a status) comes back as a delivery, so about 1 600 writes an hour test the whole path at no cost.
- Read your own write: a write registers the object and the version GitHub answered, and a read of that object is answered from the mirror only once the mirror holds that version.
- How old a current fact may be: the delivery lag, which the hub measures per delivery (`agent_hub_github_delivery_lag_seconds`), bounded by the 60 seconds of the third signal.
- What happens when a fact is not current: its reason is stored and shown, the synchronizer reads the object or, for an owner that is not healthy, the owner's repositories at today's intervals, and gates that need the fact wait for it.

### 5.2 Every way a delivery goes wrong

- **Never comes (GitHub tried and failed, or the hub refused it).**
  Mechanism: the comparison of the list of deliveries every 30 seconds per hook finds the missing delivery ID and asks for a redelivery; until it is stored the repository it names carries a reason.
  Test: the double drops a delivery, the list names it, the redelivery arrives and the reason closes, all within the 90 seconds of the first signal.
- **Comes late.**
  Mechanism: the lag of each delivery is measured against the time its payload names; above 60 seconds the owner is not healthy and is read at today's intervals.
  Test: the double delays deliveries by 120 seconds; the owner turns unhealthy, the reads start, and they stop when the lag is back below the bound.
- **Comes twice by redelivery.**
  Mechanism: the delivery ID is unique in `hub.github_delivery_raw`; the route answers `409` and stores nothing.
  Test: exists for the route; the projector's test sends the same ID twice and expects one application.
- **Comes twice over two hooks.**
  Mechanism: two rows with two IDs are projected onto the same object by GitHub's identifier, and the order rule lets the second change nothing.
  Whether the two hooks use two IDs or one is not documented (V2 of [webhook-facts.md](github-request-inventory/webhook-facts.md)); with one ID the route refuses the second copy as a replay, and the comparison counts a delivery GitHub lists with the answer `409` as held.
  Test: every projector test runs each delivery once through an organization hook and once through an App hook and expects the same rows.
- **Comes out of order.**
  Mechanism: the order rule of each table of section 4.1; a `push` whose `before` is not the stored head waits up to 30 seconds for the missing link and then makes the ref a reason that one read settles.
  Test: every sequence of the projector's fixtures is applied in every order of its deliveries and must end in the same rows.
- **Comes for a deleted ref.**
  Mechanism: `push` with `deleted` closes the ref's row and keeps its last commit; pull requests of that head keep their head commit, as GitHub does.
  Test: delete and recreate a branch with the same name and expect two lives of the ref.
- **Comes for a force-pushed ref.**
  Mechanism: `forced` breaks the chain on purpose, the commits that left the ref are marked as left in `gh_ref_commit`, and "behind its base" is derived again from the lists after the force.
  Test: force a head back and forward and expect the merge state and the files to be asked for the new pair only.
- **The hook is silent.**
  Mechanism: the list of deliveries shows whether GitHub has nothing to send or sends and fails; the missing echo of an own write shows silence within 60 seconds while the platform works on that owner.
  Test: stop the double's hook, write through the platform, and expect the owner unhealthy after 60 seconds.
- **The hook is disabled or deleted.**
  Mechanism: `meta` `deleted` arrives over the other hook; the hourly read of the hook's `active` flag covers a deactivation, for which GitHub has no event; either makes the owner unhealthy and raises the alarm.
  Test: deactivate in the double and expect the alarm at the next hourly read, and at once for `meta`.
- **The hook has a wrong secret.**
  Mechanism: the route refuses with `401` and counts the reason `signature`; GitHub's list shows the refused deliveries, so the comparison finds deliveries the hub does not hold and cannot get, which is the alarm.
  Test: sign with another secret and expect the owner unhealthy within 90 seconds and the alarm naming the reason.
- **An owner has no hook.**
  Mechanism: nothing of that owner is ever marked current; its repositories are read as today, and the operator's page lists the owner as unhooked.
  Test: an owner without a hook row never yields a current fact.
- **The hub was down.**
  Mechanism: at its start the comparison walks GitHub's list back to the last stored delivery of each hook and asks for everything between; no fact of an owner is current before that walk ended.
  Test: stop the hub in the end-to-end suite while the double delivers, start it, and expect the same rows as without the stop.
- **The hub was down for more than 3 days.**
  Mechanism: the walk cannot reach the last stored delivery inside GitHub's window, so every repository of the owner is imported again.
  Test: the double's list ends before the stored row; expect an import and no current fact before it.
- **The first start with an empty model.**
  Mechanism: a repository is imported with the reads of today (the reconciliation and the full read of every open pull request) before any of its facts is current, and the projector starts at the position taken before the import.
  Test: import while deliveries arrive and expect the order rules to keep the newer fact.
- **GitHub adds or changes an event.**
  Mechanism: the body is stored whole; the projector counts unknown events and unknown actions by name and alarms on a known event whose payload lacks a field it projects.
  Test: the double sends an unknown event, an unknown action and a known event without a field; expect a count, a count and a reason.
- **GitHub never creates the delivery.**
  Mechanism: the anchor reconciliation of section 5.4, and for the documented cases of section 3 the reads named there.
  Test: change the double's state without a delivery and expect the difference found, counted by cause and alarmed.

### 5.3 The same quality, use by use

| Use | Today | With the plan |
|---|---|---|
| A session reads a pull request | a read at call time, held up to minutes when the budget is low | the mirror, as old as the delivery lag, never held by a budget |
| A session waits for checks | woken by an event, then a read; fallback poll after 10 minutes | woken by the mirror's write, no read; a lost delivery found within 90 seconds |
| The merge executor checks the head | reads GitHub before a repeated write | the mirror; the merge names the expected head, so GitHub refuses a moved one |
| Merge facts of a pull request | rebuilt on a change, at the latest after 300 seconds | recomputed on every write of a row they depend on |
| A conflict is told to its sessions | the watch's round of 120 seconds | the read by event after the `push`, seconds |
| The keeper merges a moved base | a round of 120 seconds, 15 seconds after an event | "behind" derived at the `push`, seconds |
| The CI controller starts checks | a poll of 60 seconds | the Review 1 comment's delivery, seconds |
| The Pull Requests page | deliveries, bounded by the reconciliation of 60 seconds | the same tables, bounded by section 5.1 and the anchor |
| Release facts before an approval | a read every 30 seconds, valid 180 seconds | the mirror and the read by event for the test merge commit |
| Outcome of a merged pull request | a round of 300 seconds, each pull every 15 minutes | the `closed` delivery, seconds |
| The guard reads before a review comment | three to five reads at call time | the mirror, with the own-write rule of section 5.1 |
| The App's events and installations | a read per hour | the `installation` delivery, seconds, confirmed hourly |

- In a healthy state every use is as fast or faster than today, and none is held by GitHub's budget.
- In every state the hub detects, the owner is read at today's intervals, so the quality is today's.
- The one case that can be later than today is a fault no signal shows; the anchor bounds it, and its interval is open decision O-1.

### 5.4 The anchor reconciliation

- Per repository one GraphQL query per 100 open pull requests: number, head and base commit, state, draft, time of change, merge state, review decision and the rollup state of the head; and the heads of the listed branches.
- It compares with the mirror, counts each difference by cause (`delivery_missing`, `delivery_late`, `projection`, `unexplained`) and settles it with one read of the object.
- Interval: 60 seconds while any package is in comparison and for an owner that is not healthy; 900 seconds for a healthy owner afterwards; back to 60 seconds for 24 hours after an unexplained difference.
- Why 900 seconds can be justified: section 5.1 turns every fault the hub can observe into today's reads within 90 seconds, so the anchor only bounds what leaves no trace, and the comparison period measures how often that happens before the interval is stretched.

## 6. The saving

### 6.1 Per item

Today's figures are the measured lanes of section 0 where a lane is one item, and the formula of the part's section 5 otherwise.
A figure marked F is missing from production; section 11 gives the query that yields it.
M is the pushes to base branches per hour, H the pushes to heads per hour, P the open pull requests, R the repositories.

| Item | Rows | Today per hour | After per hour |
|---|---|---|---|
| Keeper and watch batches, both identities | B-001 and following | 5 119 `graphql`, background (measured lane) | 0 |
| Keeper, watch, moved target, outcomes, auto-merge facts in REST | B-003 to B-035 | 4 499 `core`, background (measured lane) | F1: the merge preparation of a keeper merge only |
| CI controller poll | B-054 to B-078 | about 1 700 `core`, read (derived, F2) | about 5 per push that names a rule file |
| Reads inside writing operations | R-033 to R-105 | about 1 120 of 1 773 `core`, write, of them about 870 fact reads (derived, F3) | about 250 content reads |
| Session reads of facts | R-026 to R-032, R-068 to R-074, R-106 to R-124 | about 350 `core` and 186 `graphql`, read (derived, F3) | fallback reads only, below 5 % |
| Session content reads: checkout, bundle, logs | R-079 to R-082, R-118 to R-124 | about 300 `core`, read (derived, F3) | unchanged |
| Write methods of sessions and of the CI controller | the `write` rows | about 650 `core`, write (derived, F3) | unchanged |
| Hub reader: reconciliation | H-10 | 60 x R x pages, about 1 800 points (ADR-1137, F4) | 4 x R x pages, about 120 points |
| Hub reader: reads after deliveries | H-11 | about 1 560 points at a busy hour (ADR-1137, F4) | the merge state by event: about 3 queries per M and 2 per H |
| Hub merge facts | H-14 to H-56 | builds x about 40, mostly not modified (F5) | one files read per head, one compare per pair |
| Hub release facts | H-61 | 120 x open release pull requests, `graphql` (F6) | the test merge commit by event |
| Hub stages, build heads | H-12, H-13 | at most 600 points; 60 x rules, mostly not modified | 0 |
| Merge executor looks | H-62, H-63 | 60 x enqueued requests | 0 |
| Installations, App checks | H-03 to H-09, B-049 | about 100 `core` and App requests | about 15 |
| New: the list of deliveries | S1 | 0 | 120 per hook, under the App's own identity for the App hook |
| New: redeliveries | S1 | 0 | one per lost delivery |

### 6.2 Totals

The device-counted lanes of the measured hour, both identities together, and what the plan leaves of them:

| Resource and class | Today | After | Change |
|---|---|---|---|
| `core`, write | 1 773 | about 900 | about -50 % |
| `core`, read | 2 348 | about 500 | about -80 % |
| `core`, background | 4 499 | F1, the keeper's merge preparation | about -90 % at the design value |
| `core`, all | 8 620 | about 1 400 + F1 | about -80 % |
| `graphql`, write | 11 | 11 | 0 |
| `graphql`, read | 186 | about 10 | about -95 % |
| `graphql`, background | 5 119 | 0 | -100 % |
| `graphql`, all | 5 316 | about 20 | about -99 % |

The hub's own requests, which no counter holds today:

| Resource | Today | After |
|---|---|---|
| `graphql` of the hub's reader, in points | about 3 360 at a busy hour (ADR-1137 section 3, an estimate) plus the release facts | about 120 for the anchor plus about 3 x M + 2 x H for the merge state |
| `core` of the hub's reads | F5: the merge facts, the build heads, the scopes | one files read per pushed head, one compare per new pair, about 15 scope reads |
| App identity (JWT) | about 40 | about 40, plus 120 per App hook for the list of deliveries |

- The `after` figures of the derived items stand on the per-operation counts of [runner-operations.md](github-request-inventory/runner-operations.md) section 5 and the operation mix of section 0; they are replaced by measured figures in package S0.
- The firm figures are the two background lanes: every `graphql` request of the background lane is a batch of the keeper or the watch, and both end.

### 6.3 The largest savings first

1. The keeper's and the watch's batches: 5 119 `graphql` requests an hour end.
2. The background rounds in REST: 4 499 `core` requests an hour fall to the merge preparation of real merges.
3. The CI controller's poll: about 1 700 `core` requests an hour end.
4. The hub's reconciliation and its reads after deliveries: about 3 000 points an hour fall to a few hundred.
5. The fact reads inside writing operations: about 870 `core` requests an hour end, and with them the waits of comments and Ready steps for a budget.

## 7. What must arrive that does not arrive today

| Missing | Why it matters | Package |
|---|---|---|
| Hook kinds `owner` and `app` (W2 of ADR-1937) | an App delivery for an owner without its own hook is refused with the reason `owner` | S2 |
| The App's subscription to every event | `workflow_job`, `installation`, `repository`, `member`, `repository_ruleset`, `label` and more feed the mirror | S2, owner |
| An organization webhook with every event beside the App's | the six organization-only events, and a second path for every other | S2, owner |
| The list and redelivery of deliveries (W3 of ADR-1937) | section 5.2 stands on it | S1 |
| The body limit above 1 MiB | a large `push` is refused today and read instead | after S1, as ADR-1937 section 4.6 says |
| The disk measurement and its alarm (W4 of ADR-1937) | the table only grows | S0 |
| Owners without a hook | none of their facts is ever current | S2, owner |
| The mapping of a GitHub owner to a platform organization | nobody may read an unmapped owner's facts | S3 |
| The double's payloads for the events the mirror reads | DEV and STG have only the double | each package |

Permissions the App "DFX Agent" needs for the events, read level unless named:

- Repository: Metadata, Pull requests, Issues, Contents, Checks, Commit statuses, Actions, Deployments, Administration (for `repository`, `branch_protection_rule`, `repository_ruleset`, `member`).
- Organization: Members (for `organization`, `team`, `membership`), Administration (for organization rulesets), and Webhooks at write for the list and the redelivery of an organization webhook (open decision O-3).
- The list and the redelivery of the App's own webhook need no permission: they use the App's JWT, a use the operation catalogue of ADR-1759 gains with S1.

The steps only the owner can take at GitHub, each with its check:

1. In the settings of the App "DFX Agent", set the permissions above and subscribe to every event offered.
   Check: `GET /v1/platform/github-mirror` lists the App with no missing event.
2. In every organization that installed the App, accept the new permissions.
   Check: a delivery `installation` `new_permissions_accepted` is stored for that installation.
3. In every organization, create the webhook with all events, the hub's endpoint and the secret of `agent-platform github webhook create --owner <login>`.
   Check: a `ping` of that hook is stored, and the owner shows two healthy hooks.
4. Decide O-3; if yes, it is part of step 1.
   Check: the list of the organization hook's deliveries is compared, shown as `compared_through` of that hook.
5. Decide O-5; if yes, deactivate the webhook of the reader App.
   Check: no delivery with that hook's target arrives for an hour.

## 8. Work packages

Each package is one pull request; the order keeps production working after each, and each can be released and rolled back alone.
A new capability stands behind the feature switch named with it (`src/agent_hub/features.json`); a fix of a defect stands behind none.
"Compared" means section 3.7 of the ADR: the old read still goes out, its answer is compared with the mirror's, and the differences are counted by cause.

### S0: measure the baseline per call site

- Changes: the hub counts its own requests per exit function, endpoint class and outcome, on the instrument of #1914; the CI controller and the central builds report per kind; the bytes of the stored deliveries per day and their alarm (W4).
- Tests: every exit function of section 1 is counted, checked by a test that fails on an exit without a count.
- Measurement after the release: the figures F1 to F6 of section 11 replace the derived figures of section 6.
- Removes: nothing.
- Switch: none; a measurement is no capability.

### S1: the list of deliveries, redelivery and hook health

- Changes: a hub job compares GitHub's list of deliveries per hook every 30 seconds with the stored rows, asks for a redelivery of each missing one, and writes `gh_hook_health`; the echo of own writes; `GET /v1/platform/github-mirror`; the alarms of section 5.2.
- Tests: the cases "never comes", "the hook is silent", "wrong secret", "the hub was down" of section 5.2 against the double, which gains the list and the redelivery endpoints.
- Measurement after the release: deliveries found missing per day and the time to their redelivery; 0 unexplained after a deliberate drop in production's off-hours is not asked for, the double proves it.
- Removes: nothing yet; it is the ground of every removal.
- Switch: `github_delivery_ledger`.

### S2: hook kinds and every event

- Changes: W2 of ADR-1937 (`owner` and `app` hooks, the owner check replaced by the App's installations for an `app` hook) and the runbook of the steps of section 7.
- Tests: a delivery of an App hook for an owner without an own hook is stored; a delivery signed with an `owner` hook for another owner stays refused.
- Measurement after the release: `hub.github_delivery_count` shows no refusal with the reason `owner` for an installed owner.
- Removes: nothing.
- Switch: `github_hook_kinds`.

### S3: the projector and the pull request part of the mirror

- Changes: the projector, `gh_projection`, `gh_sync_reason`, the owner mapping, and the tables for repositories, pull requests, pull events, comments, reviews, threads, labels, issues and A38 review records; the import of a repository.
- Tests: the fixtures in every order and over both hook kinds; the import during deliveries; the timing of the projector's statements at production-like volume.
- Compared: against `hub.core_pull`, `hub.core_review` and the anchor's query for every listed repository; shown on the operator's page.
- Measurement after the release: differences per day by cause; the projector's lag.
- Removes: nothing; the mirror is used for nothing yet.
- Switch: `github_mirror`.

### S4: checks, statuses, workflow runs and jobs

- Changes: `gh_check_suite`, `gh_check_run`, `gh_status`, `gh_workflow_run`, `gh_workflow_job`, and the derived CI state of a head.
- Tests: the rank rules, a re-run with a new attempt, a fork's check without a pull request, the two hook kinds with their different actions.
- Compared: against `hub.core_check`, the rollup of the anchor's query and the check lists the merge facts read.
- Removes: nothing.
- Switch: `github_mirror`.

### S5: refs, commits, installations

- Changes: `gh_ref`, `gh_commit`, `gh_ref_commit`, `gh_installation`, `gh_installation_repo`, `gh_owner`, and the derivation of "behind" and "ahead" from the commit lists.
- Tests: the chain with a missing link, a forced push, a deleted and recreated ref, a list at the cap, the empty array of cap 19.
- Compared: branch heads against the anchor; "behind" against the keeper's compare; the installation's repositories against the hourly read.
- Removes after its comparison: the 300-second reads of the installed repositories and of the App (H-03 to H-09, B-049) fall to one an hour.
- Switch: `github_mirror`.

### S6: the reads by key and by event

- Changes: `gh_pull_merge`, `gh_pull_files`, `gh_compare`, `gh_file_fact`, `gh_rule`, `gh_permission`; the synchronizer's reads of section 4.3 with their own budget kind.
- Tests: one read per pair and per key under repeated consumers; the retries of an unknown merge state; a rule file read only when a push names it; no patch and no file content in any row.
- Compared: the merge state against the reader's, the files and comparisons against the merge facts' reads.
- Removes: nothing by itself.
- Switch: `github_mirror`.

### S7: the hub's pull reader stops reading after a delivery

- Changes: `hub.core_*` is written from the mirror; the queued reads after `pull_request`, `issue_comment`, the review events, `check_suite` and `issues` end; the reconciliation becomes the anchor of section 5.4 at 60 seconds.
- Tests: the reader's existing tests against the mirror as source; the routes' timing tests unchanged.
- Measurement after the release: the reader's GraphQL points per hour from S0's counter, expected to fall by the reads after deliveries.
- Removes: the follow-up reads of H-11 and the full reconciliation of H-10 after an `issues` delivery and after a push to a listed branch.
- Switch: `github_mirror_reader`; removal one release after seven clean days.

### S8: the hub's own consumers read the mirror

- Changes: the merge facts, the coordinator's reads, the release facts, the stages, the build heads and the merge executor's looks take their facts from the mirror and the kept reads.
- Tests: each rule module's tests with the mirror as source; the merge executor confirms a merge only by the `closed` delivery (E-93 point 8).
- Compared: each fact of a build against the read it replaces, per rule module.
- Measurement after the release: the hub's `core` requests per endpoint class from S0's counter.
- Removes: H-12 to H-63 except the rows with a verdict (c).
- Switch: one per consumer, `github_mirror_facts`, `github_mirror_release`, `github_mirror_merge`.

### S9: session operations read the mirror

- Changes: the device routes of section 4.4 for pull requests in full, lists, issues, reviews, commits and the guard's facts; the own-write rule; the fact reads inside writing operations use them.
- Tests: each operation's result is equal from the mirror and from the double's API, field by field; a read right after an own write returns the written state.
- Compared: the device sends both and reports differences; the operation answers from GitHub until the comparison passed.
- Measurement after the release: `agent_runner_github_requests_total` by type, expected to lose the fact endpoints.
- Removes: the fact reads of R-026 to R-124 with a verdict (a); the fallback read stays until O-4 is decided.
- Switch: `github_mirror_sessions`.

### S10: waiting for checks and the CI controller

- Changes: `github.get_checks` with `wait_seconds` is answered and ended by the mirror; the CI controller's inputs (open heads, Review 1 comments, commands, gate runs, rule files, migration series, release heads) come from the mirror.
- Tests: the load figure of ADR-798 A1.8 with zero counted requests; every poll step's decision equal from the mirror and from the poll.
- Compared: the controller decides from its poll and logs the mirror's decision beside it.
- Measurement after the release: the installation's read lane, expected to lose about 1 700 requests an hour.
- Removes: B-054 to B-078 with a verdict (a), and the fallback poll of the wait.
- Switch: `github_mirror_checks`, `github_mirror_ci`; this reverses the decision "no webhook" of 2026-11-30 for the controller.

### S11: the device's rounds end

- Changes: the keeper, the conflict watch, the moved-target check, the outcomes and the obligations take their state from the hub, as P3, P8 and P9 plan; this package removes what those leave: the batches, the device's cache events and the device feed.
- Tests: the allow-lists of `tests/platform/runner_coordination/` shrink; a conflict and a moved base reach their sessions within seconds in the end-to-end suite.
- Measurement after the release: the background lanes of section 0, expected at F1 for `core` and 0 for `graphql`.
- Removes: B-001 to B-035 with a verdict (a), `GET /v1/device/github-events` and the hint `github_events`.
- Switch: none of its own; it follows the switches of P3, P8 and P9.

### S12: one model

- Changes: `hub.core_*` becomes a set of views of the mirror; the anchor goes to 900 seconds for a healthy owner if O-1 is decided so; the comparison code of the earlier packages is removed.
- Tests: the read routes' timing tests on the views at production-like volume.
- Measurement after the release: the hub's GraphQL points per hour, expected at the anchor's and the merge state's alone.
- Removes: the second copy of the pull request state and the comparisons.
- Switch: none; it removes switches.

### Order and dependencies

- S0 first: without it no saving can be confirmed.
- S1 and S2 before any use of the mirror: they are the proof of completeness and the arrival of every event.
- S3 to S6 build the mirror in comparison and remove nothing.
- S7 to S11 each switch one group of consumers and can go in any order after S6; the order above takes the largest savings that need no device release first (S7, S8), then the sessions, then the rounds.
- S9 to S11 change the runner; none raises the hub's minimum runner version, because a runner that still reads GitHub itself stays correct (ADR-1932).

## 9. Limits kept

- The webhook route keeps its 10 statements and its 55 to 70 ms; no package adds work to it.
- The projector applies one delivery in one transaction of at most 12 indexed statements; a `push` of 2 048 commits is applied in batches of 200 commit rows per statement.
- At the measured peak of 6 417 deliveries an hour the projector applies 1.8 deliveries a second; the relay already walks the same rows at that pace.
- Every statement of the projector and of the synchronizer is timed as a job's statement and alarmed above 100 ms (`hub.statement`), and each package shows its timing at production-like volume.
- No derived column is computed by a scan: each has an index on the key it is recomputed for, as `hub.core_pull (head_sha)` today.
- The Agent API routes of the mirror read by key or by a partial index over open rows, and each is measured with 50 repositories and 50 000 pull requests before it is used.
- The frontend reads only these routes; no page and no live view calls GitHub.
- Growth of the stored deliveries: the measured hour stored 6 417 rows; the bytes per day are figure F7, and with every event and two hooks per owner the rows roughly double.
- Growth of the mirror: a row holds no text, so a check run or a comment is a few hundred bytes, and the history of overwritten rows grows with the deliveries at about a twentieth of their bytes.
- Bound: the alarm of W4 fires before the disk fills, and the operator sizes the disk from seven days of measured bytes, as ADR-1937 section 4.8 decided; the hub deletes nothing.

## 10. Open decisions of the owner

- **O-1, the anchor's interval.**
  Recommended: 900 seconds for a healthy owner after seven clean days of comparison, 60 seconds otherwise.
  Reason: every fault the hub can observe returns the owner to today's reads within 90 seconds, and the stretch saves about 1 700 points an hour.
  The other choice: 60 seconds for good keeps today's bound for a fault no signal shows and costs those points.
- **O-2, facts of every hooked repository in the clear.**
  Recommended: yes, for every repository whose deliveries the hub stores.
  Reason: the stored bodies hold more than the facts, in the clear, since the decision of 2026-12-21.
  The other choice: the mirror covers only the core and overview repositories, and every session read of another repository stays a request to GitHub.
- **O-3, the permission "Webhooks" for the App.**
  Recommended: yes, at write, so the hub lists and redelivers the deliveries of an organization webhook.
  Reason: without it only the App's own webhook is proven complete, and the six organization-only events have no proof.
  The other choice: the organization webhook stays a second path without a proof, and its six events are never current.
- **O-4, the direct read of a session as the fallback.**
  Recommended: keep it until the comparison of S9 passed, then end it, as E-93 point 3 asks.
  Reason: with the fallback a session never waits for the mirror; without it a fact that is not current makes the session wait with a reason.
  The other choice: keep the fallback for good, which leaves a read path beside the synchronizer.
- **O-5, the webhook of the reader App.**
  Recommended: deactivate it once the App "DFX Agent" delivers every event.
  Reason: it sends a third copy of every delivery, which costs disk and proves nothing more.
  The other choice: keep it as a third path.

Decided by this plan, with the reason:

- The model lives only on the hub and is written only by the projector and the synchronizer, because every other place would be a second reader (E-93 point 1, E-88).
- Texts stay in the stored delivery and the mirror points at them, because E-94 changed E-67 for the deliveries only.
- The comparison of the list of deliveries runs every 30 seconds, not once a day, because it is the cheapest proof of completeness and bounds a lost delivery better than any poll of today.
- The merge state is read for every open pull request after a push, not only on demand, because every session on a pull request must learn of its conflict (ADR-608).
- The projector skips a delivery it cannot apply and records a reason, because a blocked projector would make every fact stale for one faulty payload.
- A session under a person's account keeps its direct reads, because no delivery says what an account may see.
- The inventory lives under `docs/platform/github-request-inventory/`, clear of the file name #1869 plans.

## 11. Figures still missing from production

Each is a read-only query; none was guessed.

- **F1, the keeper's requests by endpoint.**
  `sum by (endpoint, outcome) (increase(agent_runner_github_requests_total{type="keeper"}[1h]))` over all platform devices.
  It splits the background lane into batches, compares and merge preparation.
- **F2, the CI controller's requests.**
  The installation's read lane of `hub.github_budget_count` minus `sum(increase(agent_runner_github_requests_total{outcome="counted"}[1h]))` of the operation types; the controller has no counter per call until S0.
- **F3, requests per operation type.**
  `sum by (type, endpoint) (increase(agent_runner_github_requests_total{outcome="counted"}[1h]))`.
- **F4, the hub reader's points.**
  No counter exists; S0 adds it, and until then `hub.core_pull_change` by cause per hour gives the reads after deliveries.
- **F5, the merge facts' builds per hour.**
  No counter exists, because the row is overwritten; S0 adds it.
- **F6, open release pull requests.**
  `SELECT count(*) FROM hub.release_fact WHERE read_at > now() - interval '1 minute'`.
- **F7, bytes of the stored deliveries per day and per event.**
  `SELECT date_trunc('day', received_at) AS day, event, count(*), sum(size) FROM hub.github_delivery_raw GROUP BY 1, 2 ORDER BY 1, 3 DESC`.
- **F8, the delivery lag.**
  `agent_hub_github_delivery_lag_seconds_max` and `_sum / _count` per hour; it is the staleness bound of section 5.1.
- **F9, which hook delivered which action.**
  `SELECT hook_id, event, action, count(*) FROM hub.github_delivery_raw GROUP BY 1, 2, 3`; it settles the open points of [webhook-facts.md](github-request-inventory/webhook-facts.md).
- **F10, pushes to bases and to heads per hour, and open pull requests per repository.**
  `SELECT repository, count(*) FROM hub.github_delivery_raw WHERE event = 'push' AND received_at > now() - interval '1 hour' GROUP BY 1`, and `hub.core_pull` by repository where `state = 'open'`.

The operation `loki.query` answered without rows for every label tried on 2026-12-22, so no figure of this page comes from the hub's logs.

## 12. Parallel work this plan builds on

- #1914 (use per credential, breakdown by endpoint and caller): the instrument of S0; no second counter is built.
- #1968 (P3), #1965 (P9a), #1970 (P9b): they move the watch, the keeper and the moved-target check to the hub's state; S11 removes what they leave and S5 gives them "behind" without a compare.
- #1948 (a brief pull request read from the hub): the precedent S9 widens.
- #1939 (Ready on the hub), #1950 (the hub posts review comments): writes whose own deliveries are their confirmation.
- #2021 and #1958: more readers of the stored pull request state; they read the mirror through the same routes after S12.
- #2020 (only a minimal VM launcher on a runner's macOS): this plan puts no logic on a device.
- #1869 (E-93 as a whole): an empty branch today; this plan's inventory is the one E-93's status line asks for, and its packages cover the reads a delivery can replace.
- #1987 edits the E-94 entry of KONZEPT part D; this plan leaves that entry alone.
- W2, W3 and W4 of ADR-1937 have no pull request; they are S2, S1 and a part of S0 here.

## 13. Sentences of other documents this plan amends

Each carries a dated line "Amended on 2026-12-22" at its place; the proposal changes no behaviour, so each line names what the packages will change.

- [ADR-1937](adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md): its status, section 4.7 (the comparison once a day), section 4.9 (who reads a body) and section 7 (step 2 has no decision).
- [ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md): section 3 (the reads after a delivery, the name of the job, the bound of a lost delivery) and the rejected alternative on payloads.
- [ADR-798](adr/798-github-limit-never-holds-up-work.md): A1.5 (an event only says that something changed).
- [ADR-1051](adr/1051-github-budget-shared-across-the-executors.md): section 6 (the CI controller's poll, and what the view does not hold).
- [ADR-1661](adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md): the sentence that an event only tells the hub to read again.
- [github-events.md](github-events.md): the decision "no webhook" of the CI controller.
- [KONZEPT.md](KONZEPT.md): the lines "Umsetzung" of E-93 and E-94.
- The specifications (`02-data-model.md`, `03-api.md`, `04-crypto.md` section 7), the runbook `hub-operation.md` and `hub-call-inventory.md` describe the built state and change with the package that builds each table and route.
