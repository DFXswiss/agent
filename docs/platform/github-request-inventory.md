# Every request to GitHub, and which of them the stored webhook deliveries replace

This is the plan of [ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md): the inventory of every request the platform sends to GitHub, the verdict for each read, the model that replaces the reads, and the work packages.
It was read from the code at `develop` `a3896471` on 2026-12-22 and changes no behaviour.
Where this page and the code differ, the code holds, and the page is corrected.

The parts with one line per call site:

- [hub.md](github-request-inventory/hub.md): the hub, the platform's CLI and the legacy hub (rows H-01 to H-100).
- [runner-operations.md](github-request-inventory/runner-operations.md): the runner's client and the session operations `github.*` (rows R-001 to R-139).
- [runner-background.md](github-request-inventory/runner-background.md): the runner's background rounds, the CI controller and the central builds (rows B-001 to B-096).
- [other-components.md](github-request-inventory/other-components.md): the legacy CLI, the scripts, the workflows, the web client and the guest (rows X-001 to X-250).
- [webhook-facts.md](github-request-inventory/webhook-facts.md): which delivery carries which fact, checked against GitHub's documentation and schemas, with every cap and omission.

## 0. The baseline

Measured on the production hub on 2026-12-22, read-only.

| Figure | Value | Source |
|---|---|---|
| Deliveries stored since the release of W1 | 17 489 rows, the relay at the newest row | `hub.github_delivery_raw`, `hub.github_delivery_relay` |
| Deliveries in one hour, 11:43 to 12:43 UTC | 6 417 in eight events | `hub.github_delivery_raw` by event |
| Largest events of that hour | `check_run` 2 654, `workflow_run` 2 134, `check_suite` 927, `pull_request` 365, `push` 203 | the same |
| The other events of that hour | `issue_comment` 65, `status` 57, `pull_request_review` 12 | the same |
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
  Amended on 2026-12-22: package S0 (#2065) counts every request of the hub in memory, per exit, credential (`identity`, since ADR-1914), caller, resource (`core`, `graphql`, `app`), endpoint, outcome (`counted`, `not_modified`, `refused`, `no_answer`) and status (`agent_hub_github_requests_total`, `agent_hub.github_calls`).
  The figures of this section come from production once it is released (section 11).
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
| Hub release facts | `release/facts.py` `Reader.read_one`, `Reader.read_head` | one GraphQL query per open release pull request, and one per organization with a waiting canary (`release_canary`) |
| Hub live writes | `prflow/live.py` `GitHubWriter._call` | nothing at this commit: no function is bound to it |
| Legacy hub | `agent_core/github.py` `RealGitHub` | sign-in, search and issues with a person's token |
| Platform CLI | `agent_platform/githubapp.py` `_get`, `prwho.py` `github_author` | a person's command, outside every budget |
| Runner client | `agent_runner/github/client.py` `GitHubClient.request` | every REST and GraphQL request of the session operations and the rounds |
| Runner client | `GitHubClient.download`, `upload_pack`, `web_form` | tarballs and logs, the Git fetch of a bundle, the device flow |
| Runner App tokens | `agent_runner/github/app.py` `mint`, `AppTokens.installation` | token exchanges with the App's JWT |
| Runner installer | `agent_runner/install/system.py` `fetch_url` | pinned build inputs and host tools, some from release addresses of GitHub |
| Image and tool builds | `agent_runner/ci/build.py` `_tool`, `ci/install.py` `_build`, `images/provision/install.sh` `fetch` | pinned downloads from release addresses of GitHub at build time |
| A session's own request | `agent_runner/vaultuse/web.py` `send` | one request of `web.request` to the address a vault item names; outside the plan |
| CI controller | `agent_runner/ci/github.py` `AppGitHub._client` | every poll step and every status and check-run write |
| CI setup | `agent_runner/ci/setup.py` `AppApi._request` | an operator's command |
| Central builds | `agent_runner/central/buildrun.py` `AppReads._client`, `central/external.py` `Git.run` | a build's reads and its Git fetch |
| Other components | listed in [other-components.md](github-request-inventory/other-components.md) | the legacy CLI's guard reads and the workflows' own calls |
| Git mirror | `agent_gitmirror/store.py` `Store._fetch` | the Git fetch of a covered repository's objects and refs (ADR-4717, added on 2027-01-01) |
| Git mirror | `agent_gitmirror/apptoken.py` `AppTokens._mint` | one installation token per covered repository, when an App is configured |

- The web client calls no address of GitHub; [other-components.md](github-request-inventory/other-components.md) holds the proof by search.
- The modules that mention GitHub and send nothing are named in each part, so a reviewer can tell a missing row from a module without a request.
- Three clients send requests that no counter sees: the hub's (all of them), the CI controller's per kind, and the central builds'.
  Amended on 2026-12-22: S0 (#2065) counts all three.
  The hub's clients of E1 to E5 of [hub.md](github-request-inventory/hub.md) are counted on their own `send` (`github_calls.counted`), so a request counts where it leaves, answered or not, and httpx routes it as before; E6 has no client of its own and counts under the client its call is built on;
  E7 to E9 run outside the hub and spend no budget of the platform (section 6.1), so they are not counted.
  The CI controller's clients count into one meter of the controller (`agent_ci_github_requests_total`), where before each client counted into a meter of its own that nobody read; the central builds count into the daemon's meter as the type of work `central_build`.
  The Git fetch of an external build rule's source remotes (`central/external.py` `Git.run`, anonymous) is no request of GitHub's API and stays uncounted.
  `tests/platform/hub/test_github_calls_exits.py` fails on an `httpx` client of the hub that is not counted and on a file of E1 to E5 that differs from the table of [hub.md](github-request-inventory/hub.md); `tests/platform/runner/github/test_adr2032_counts.py` fails on a `GitHubClient` of the runner without a read meter.

## 2. The verdict for every read

Each part ends with the section "Verdict per row": one line per ID with the verdict, the events that carry the fact, the read that remains and the work package.
The rules those lines follow, by kind of fact:

| Fact | Verdict | Carried by | What remains |
|---|---|---|---|
| Pull request facts: state, draft, title, text, labels, base, head, merge | (a) | `pull_request`, every action | nothing |
| Whether a pull request can be merged | (c) by event | no delivery | one batched read per pair of head and base commit |
| GitHub's word for the merge state | derived | checks, reviews, draft and the fact above | nothing: the hub's own word, as for a brief read today |
| GitHub's review decision | (b) | no delivery | a field of the anchor reconciliation, display only |
| The repository's merge settings | (b) | the repository object of every payload | a field of the anchor reconciliation |
| Comments and the A38 review records in them | (a) | `issue_comment` | nothing |
| Reviews and review threads | (a) | `pull_request_review`, `pull_request_review_thread` | nothing |
| Check runs, suites, statuses, workflow runs, jobs and steps | (a) | `check_run`, `check_suite`, `status`, `workflow_run`, `workflow_job` | nothing |
| Draft hold, reopening, base change with their actor | (a) | the `pull_request` actions with `sender` | nothing |
| Branch heads | (a) | `push` (`create` and `delete` name a ref without its commit) | nothing |
| Default branch, repository facts | (a) | `repository`, the repository object of every payload | nothing |
| A tag's commit | (a), else (c) direct | `push` of the tag | the direct read for a tag without a held delivery (O-8) |
| The tip of a branch before a forced update | (c) direct | a delivery is as old as its lag | the direct read of the operation (O-8) |
| A ref of a fork whose owner has no hook | (c) direct | no delivery arrives | the direct read of the operation (O-8) |
| What a person's token may do in a repository | (c) direct | only the token's own request answers it | the direct read of the operation (O-8) |
| Whether a head contains its base's tip | (a), else (c) by key | the commit lists of `push` | a kept compare where the lists cannot prove it |
| How far a head is behind or ahead | (c) by key | no delivery | a kept compare per pair of commits |
| Issues and the count of open issues | (a) | `issues` | the count is also a field of the anchor |
| Outcome of a pull request | (a) | `pull_request` `closed` with `merged`, `merged_by` | nothing |
| Installations and their repositories, the App's events | (b) | `installation`, `installation_repositories`, `repository` | one read per hour |
| Permission of a collaborator | (b) | `member`, `team`, `membership`, `organization` end a kept answer | one read at the delivery of the review or the command; an approver's again every 300 seconds while it counts |
| Files and commits of a pull request | (c) by key | no delivery | one read each per head and merge base |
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

- The conflict watch reads every open pull request of every live task every 120 seconds in GraphQL batches (at `a3896471` the branch keeper read them as well; it left the runner with ADR-1316 P9a, #1965); every field of the batch except the merge state is in `pull_request` and `push`.
- The CI controller's poll asks every 60 seconds for open pull requests, new comments, the Review 1 comment of a head, the gate's run, `.agent/ci.json`, the migration series and the release compare; each is an event of section 2's table.
- The hub's reader reads the whole pull request again after a comment, a review or a completed check suite, although the stored delivery holds the comment, the review and the check.
- The hub's merge facts repeat about 40 REST reads per due pull request at least every 300 seconds; all but the files, the comparisons, the rule files and the permissions are in deliveries.
- A writing session operation reads the pull request three to five times before its write; those reads are pull request facts.

The rule for "contains its base's tip", stated exactly:

- A head contains a commit when that commit is in the commit list of a `push` to the head's ref since the ref was created, the chain of `before` and `after` is unbroken and no list was at the cap.
- That proves "not behind" for the base's tip and nothing else.
- Every other question is a kept compare: a head whose ref was created from existing commits, a count of commits behind or ahead, a changed merge base, a fork's head.

Verdicts that hold only once a query on the stored deliveries confirms them; until then their reads stay:

- The creator of a commit status (H-21, R-109, B-041): the `status` payload names a `sender`, not a creator; package S4 compares both (F9).
- Check runs and suites of other Apps over the App's webhook (H-22, H-30, R-110): V1 of [webhook-facts.md](github-request-inventory/webhook-facts.md).
- Runs and jobs of a re-run, and jobs at all (R-118 to R-121): V4 and V5; production has stored no `workflow_job` delivery yet.

Readers outside the plan whose facts deliveries carry ([other-components.md](github-request-inventory/other-components.md) section 7):

- The release gate workflow, on the events of the release pull request into `main`, reads runs, jobs, comments and statuses with the workflow's own token.
- The Review 1 gate workflow, the release pull request automation and the monitoring host's exporter of the Actions queue.
- A workflow cannot read the hub's stored deliveries, so these stay until the platform takes such a job over; they spend no budget of the platform.

## 3. What a payload omits, and what covers it

The numbers are those of "Caps and omissions" in [webhook-facts.md](github-request-inventory/webhook-facts.md).

| Cap | What is missing | What covers it |
|---|---|---|
| 1, 2 | commits beyond 2 048 of a `push`, files beyond 3 000 of a commit, without a flag | a list at the cap counts as unknown: kept compare and file reads decide |
| 3 | no `push` for more than 5 000 branches at once | the anchor reads the heads of the listed branches and of every open pull request |
| 4 to 6 | no `push`, `create` or `delete` for more than three tags at once | a tag without a held delivery is read directly |
| 7 | no delivery above 25 MB | recorded as a gap; the repository is read instead |
| the hub's limit | a delivery above 1 MiB is refused `413` | fetched from GitHub's record if O-10 is decided so, else a gap and one read of the repository |
| 8 | check events of a fork push name no pull request | the mirror joins a check to its pull requests by head commit |
| 9, 10 | an organization webhook brings fewer check actions | the App's webhook brings them; the rank of a check's state never goes back |
| 11 | annotations are a count and a link | one read per finished run, kept |
| 12 | `status.branches` lists at most 10 | not used: a status is joined by commit |
| 13, 14 | the pull request inside review and thread events is reduced | only the review or thread is taken from such a delivery |
| 15 | `synchronize` has no `forced` | `push.forced` of the head's ref |
| 16 | the merge state is null at delivery | the read by event of section 4.3 |
| 17 | App-only events never reach an organization webhook | both hook kinds per owner (section 7) |
| 18 | no `deployment_status` for the state `inactive` | `gh_deployment` shows the last delivered state; no consumer of the plan decides on it |
| 19 | the removed repositories are missing when the selection changes | one read of the installation's repositories at that event |
| 20 | `issue_relates_to` across repositories omits the related issue | not used by the mirror |
| 21, 31 | redelivery and the delivery log reach back 3 days | the list is compared every 30 seconds; beyond 3 days the owner is imported again |
| 22 | `sender` can be the ghost user | no rule decides by `sender` alone; the actor of a pull event is kept as GitHub sent it |
| 23 | the organization hook object has no last response | the list of deliveries gives each answer |
| 26 | `rerequested` and `requested_action` reach only the addressed App | not used by the mirror: a re-run shows as a new run |
| 28 | `create` and `delete` carry no commit | a head comes from `push` only; `delete` closes the ref's row |
| 29 | `issue_comment` names of a pull request only its marker | the comment is joined to its pull request by repository and number |
| 30 | a delivery can be minutes late and out of order, without a sequence number | the order rules of section 4.1 and the signals of section 5.1 |
| 32 | no signature header without a secret | the route refuses a delivery without a valid signature |
| 33 | three documented events or actions are missing in the schema | the projector refuses no unknown event or action; it counts them |
| 34 | `installation` events cannot be subscribed to and reach only the App | they arrive without a subscription; an owner needs the App's hook for them |
| 35 | `branch_protection_configuration` carries no rule | it only starts the read of the branch's rules |
| 36 | `merge_group` does not name its pull requests | the queue entry of a pull request comes from `pull_request` `enqueued` and `dequeued` |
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
| `gh_installation`, `gh_installation_repo` | installation ID, repository ID | `installation`, `installation_repositories`, `installation_target` | the event's time, confirmed hourly |
| `gh_repo` | repository ID | `repository`, the repository object of every payload | `updated_at` |
| `gh_ref` | repository, ref name | `push`, `create`, `delete` | the chain of `before` and `after` |
| `gh_commit` | repository, commit ID | `push` commits, `status`, the kept reads | immutable |
| `gh_ref_commit` | repository, ref, commit ID | `push` commits | immutable |
| `gh_pull` | repository, number | `pull_request` | `updated_at`; a tie is settled by one read |
| `gh_pull_event` | repository, number, action, time, actor | the `pull_request` actions with `sender`, the imported timeline | appended only |
| `gh_pull_merge` | repository, number, head, base commit | the read by event | one row per pair |
| `gh_pull_files`, `gh_pull_commits` | repository, number, head, merge base | the read by key | immutable |
| `gh_comment` | comment ID | `issue_comment` | `updated_at`; `deleted` is final |
| `gh_review`, `gh_review_comment`, `gh_review_thread` | their IDs | the three review events | `updated_at` or `submitted_at` |
| `gh_a38_review` | comment ID | derived from `gh_comment` at projection | follows its comment |
| `gh_check_suite`, `gh_check_run` | their IDs | `check_suite`, `check_run` | rank of the status, then `completed_at` |
| `gh_status` | commit ID, context | `status` | GitHub's status ID |
| `gh_workflow_run`, `gh_workflow_job` | run ID and attempt, job ID | `workflow_run`, `workflow_job` | attempt, rank of the status, `updated_at` |
| `gh_issue`, `gh_label`, `gh_release`, `gh_deployment` | their IDs | `issues`, `label`, `release`, `deployment`, `deployment_status` | `updated_at` |
| `gh_rule`, `gh_permission` | repository and branch, repository and login | rule and membership events, the kept reads | the read's time |
| `gh_compare`, `gh_file_fact` | pair of commits; commit and path | the kept reads | immutable |
| `gh_hook_health` | hook | the comparison of the list of deliveries, `ping` | time |
| `gh_delivery_gap` | hook, delivery ID | the comparison of the list of deliveries | appended, closed once |
| `gh_table_scope` | repository, table | the import | one row, marked complete once |
| `gh_sync_reason` | object, appended and closed | the projector and the synchronizer | appended only |
| `gh_projection` | one row | the projector's position | `seq` |

- A text is not a column: `gh_pull`, `gh_comment`, `gh_review` and `gh_issue` keep `text_seq`, the delivery that holds the newest text, and the text's digest.
- `gh_commit` keeps the commit ID, the tree ID, the times and the verification, and no message; `gh_ref_commit` says which ref a commit reached and whether the `push` called it distinct.
- `gh_pull_files` and `gh_compare` keep paths, statuses and counts, never a patch; `gh_file_fact` keeps the parsed values of a rule file and its digest, never the file ([E-67](KONZEPT.md#e-67)).
- `gh_pull_merge` keeps for exactly one head and base commit whether GitHub can merge them, so an answer is never shown for a newer head or base.
- GitHub's word for the merge state (`mergeable_state`, `mergeStateStatus`) is not kept: it also changes with checks, reviews and rules.
  The hub derives its own word from the mirror (conflicting, draft, unstable, clean), as `agent_runner.github.hubpull` does today for a brief read answered from the hub; GitHub's `blocked` and `behind` are not reproduced, and the facts behind them are in the answer.
- `gh_pull_files` and `gh_pull_commits` are keyed by the head and the merge base; the merge base comes from the kept compare of the head and the base's tip.
  A push to the base that is not forced, whose list is below the cap and whose commits are all new to the repository (`distinct`) cannot change the merge base of a head in the same repository, so it costs no read.
  A forced push, a list at the cap, a push that brings commits already known, such as a merged stacked parent, and every base push for a pull request from a fork start that compare again.
- A derivation that touches more than 50 rows, such as "behind its base" for every pull request of a pushed base, is not written in the delivery's transaction: the rows get a reason, and the derivation is applied per pull request in transactions of its own.
- Which run is "the latest check run of a name" after a re-run is not documented by GitHub; the mirror takes the newest run of one App and one name on a commit, and package S4 fixes the rule by comparing with both `filter=latest` and `filter=all` before any consumer uses it.
- The CI state of a head, the class of a pull request, `merge_ready`, "behind its base" and the open counts are derived columns, computed when a row they depend on is written, as `hub.core_pull` does today.
- The task link of a pull request (`hub.core_pull_task`) and the one stored decision per pull request of E-93 point 6 stay where they are and read the mirror.
- Amended on 2026-12-22, because the code is the fact (S3a, #2110): the tables written only from deliveries keep no row of `hub.row_history`; they are of the class `projection` of `agent_hub.storage.history`, rebuilt from the append-only `hub.github_delivery_raw`, and each row names the delivery that wrote it in `seq`.
  A trigger of `hub.keep_row()` selects a row of no organization as `hub`, and every organization's export carries such rows (`agent_hub.backup.tables`), so it would put one owner's facts into every organization's export; it would also cost every overwrite a second insert.
  Rows the import or the synchronizer write (`source` `import` or `read`) are in no delivery; S3c decides how they are kept when it writes the first of them.
- Amended on 2026-12-22 (S3a, #2110): a label object carries no time, so `gh_label` follows the order of the deliveries: `created` keeps a label only when none of that ID is held, `edited` replaces it, `deleted` is final.
  Of two renames of one label delivered out of order the later delivery wins; the import of S3c and the anchor of S7 correct it.
- Amended on 2026-12-22 (S3a, #2110): two facts of one object with the same order key and different content keep the larger digest of the facts (`fact_digest`), so every order of the deliveries ends in the same row, and the object gets the reason `tie`.
- Amended on 2026-12-22 (S3a, #2110): the position of the projector is the table `gh_position`, not `gh_projection`, because no name of the hub's schema may hold the word `project` (`tests/platform/hub/test_schema.py`); it also holds the positions of the comparison.
- Amended on 2026-12-22 (S3a, #2110): a pull request's title is a text like its body, so neither is a column of `gh_pull`; `text_seq` and `text_digest` stand for both.
- Amended on 2026-12-23 (S3a, #2110): GitHub restores a deleted repository under the same ID, so `deleted` is not final in `gh_repo`: a newer fact that is no deletion opens the repository again, and at the same time a deletion wins; `deleted` stays final for `gh_comment` and `gh_label`.
- Amended on 2026-12-23 (S3a, #2110): a tie opens its reason once; while the object has an open reason `tie`, a further copy of either fact opens none and counts none, so every order of the deliveries over both hooks ends in one reason and one count.
- Amended on 2026-12-23 (S3a, #2110): `gh_pull_event` keeps one row per pull request, action, time, actor and detail, so an identical action of the same actor in the same second is one row; GitHub's times are whole seconds, and the second action is lost to the mirror until the import of S3c reads the timeline.
- Amended on 2026-12-23 (S3a, #2110): the newest fact by GitHub's time wins whatever hook brought it, so every order of the deliveries ends in the same rows, a transfer, a rename, a deletion through an `app` hook alone and a restore among them.
  A fact whose time lies more than five minutes after its delivery's arrival writes no row and gets the reason `future` instead, since such a time would block the row against every true fact; at exactly five minutes it is taken.
- Amended on 2026-12-23 (S3a, #2110), the limit of the mirror until S3b: a delivery is authenticated by its hook's secret alone, so an owner who holds a hook's secret can send facts that name objects of another owner, and the mirror takes them like any other.
  Therefore nothing may be served from the mirror before S3b binds each row to the owner whose hook may speak for it, or a read verifies it; until then the mirror is only compared, and the comparison shows such rows as differences.
  A check by the hook was built and removed again: it could not tell a forged takeover from a real transfer or rename without asking GitHub, and it froze rows that a lost or late delivery never freed.
- Amended on 2026-12-23 (S3b, #2243), the binding: every row of the mirror and every reason is bound to the GitHub owner whose hook spoke for the delivery that wrote it, and that owner is part of every key.
  That owner is the one the webhook route stored with the delivery after it checked it against the hook: an `owner` hook speaks only for its own owner, and an `app` hook's deliveries are signed by GitHub with the App's secret, which no owner holds.
  A fact one owner's hook sends about another owner's object so lands in a row of its own owner and never changes or ends the other's; it marks the other's older repository row only with the reason `moved` (next line), and no row is frozen: each owner's rows follow the order rules above by themselves.
  By GitHub's time only the newest row of a repository ID is current: a repository fact written as new or newer marks every other owner's older row of the same ID - or its own row, when another's is as new or newer - with the reason `moved`, which a newer fact of the row's own owner closes; a transfer and a forged takeover look the same until a read (S3c) decides.
  The other owners' rows are read newest first, so whether the written row is current follows from the newest of them all; where more than eight other owners hold the ID, one step marks the eight newest and opens the reason `moved` without an owner, which holds for every owner's row of the ID until a read decides.
  The readers of an owner's rows are the members of the organization a confirmed mapping names (section 4.5); nothing is served from the mirror before the packages that serve it.
  The rows of S4's tables (`gh_check_run`, `gh_status`, `gh_workflow_run`) are bound the same way, and a consumer reads the checks of a commit for one owner (`agent_hub.ghmirror.ci.head_checks` with its `owner`): another owner's rows and reasons never change that owner's answer.
  A reason without an owner (of a delivery that names none) still keeps the commit it names `unknown` for every owner.
  A rebuild's replay marks the rows `moved` as the first projection did, and a repository fact it writes as new or newer closes its own row's `moved` reason up to its delivery, so the rebuild the binding's migration requests opens the `moved` reasons of the deliveries stored before it, and two rebuilds end in the same open reasons.
  The rebuild's clearing goes forward by each table's whole primary key (`id` and `owner`, and `attempt` of `gh_workflow_run`), so a batch deletes at most its bound of rows however many owners or attempts hold one ID.
  The check of the running totals reads the open reasons in pages by their ID, so a page moves on however many owners hold open reasons of one object.
- Amended on 2026-12-23 (S3a, #2110): a reason for a delivery whose object cannot be read (kind `delivery`) names the repository where the payload does and is a recorded event, closed as it is recorded and counted with the delivery's outcome; the reasons of objects stay open until a newer fact closes them, one per object and cause.
- Amended on 2026-12-23 (S3a, #2110): the tables of the class `projection` are rebuilt by their own projector on an operator's request (`agent-hub ghmirror rebuild`, `agent_hub.ghmirror.rebuild`), not by `agent-hub rebuild-projections`, whose one transaction would hold every hub write for the whole replay (ADR-2032 section 3.10, amendment of the same day).
  The projector empties the tables in batches, each a transaction of its own, then replays the stored deliveries from the start in its normal steps up to the position it had, and the comparison pauses until then.
  Each row's `written_at` is its delivery's `received_at`, so the replay writes the rows the projector wrote.
  Amended on 2026-12-23 (S3a, #2110, after the second review): the replay also writes each pull request's event, and a second copy is nothing (the unique index `gh_pull_event_once`), so a delivery whose first projection failed gets its event now and a second rebuild writes none.
  The replay opens no reason of any kind, also none of kind `delivery` (amended below the same day: a delivery that fails again keeps or opens its object's reason); when it writes an object's fact it closes the object's open `failed` and `field_missing` reasons of that delivery and earlier ones, never a `tie` reason, which stays open through a rebuild.
  `gh_count` keeps each delivery's count as its first projection counted it, also as `failed`; a rebuild is idempotent.
  The clearing goes forward by the primary key from the last cleared ID, which the projector's row of `gh_position` keeps, so no batch passes over the rows deleted before, also while another transaction's snapshot keeps them.
  A page of the comparison share-locks the projector's row, so a rebuild's start waits for the page in flight and no page reads tables being cleared.
  Amended on 2026-12-23 (S3a, #2110, after the second review's fourth pass): a reason of a failed delivery names the newest failing delivery of its object and cause - a later failure supersedes the open one, which is closed and replaced by one at the later delivery -, so a replay's repair of an earlier delivery never closes it.
  A delivery that fails again in the replay keeps its object's reason open or opens one when the object has none of that cause; only a reason of kind `delivery` is not recorded again.
  A replayed delivery that applies without error repairs its object's reasons up to its own `seq` when its fact is new or newer, and a `label` `created` repairs its label's; a tie repairs nothing.
  Corrected on 2026-12-24 (follow-up of the second review of #2256): a replayed fact that changes nothing repairs only the reasons of its own delivery (`store.REPAIR_OWN`), so a stale fact that arrived later never closes the reason of another delivery that still fails.
  Corrected on 2026-12-24 (second review of #2432): a `label` `created` whose label is held already changes nothing and repairs only the reasons of its own delivery as well.
  A delivery that fails again in the replay while the open reason of its object and cause names a later delivery, which the replay has not reached, gets a reason of its own beside that one (`store.SUPERSEDE`: one at the replayed delivery opened unless it has one, the later one's kept).
  The later delivery's repair of itself so leaves the earlier failure its reason, and a later delivery whose replay ends in a tie or a refused time keeps its own.
  The object then has two open reasons of the cause until a newer fact closes the earlier one or the later delivery fails again and supersedes it.

### 4.2 The projector

- One job reads `hub.github_delivery_raw` after its own position, one delivery per transaction, like the relay.
- A delivery it cannot apply does not stop it: the failure is written to `gh_sync_reason` for the object the delivery names, counted, and the position moves on.
- The synchronizer then reads that object, so a faulty delivery costs one read and never a stale fact.
- Two deliveries of one change over two hooks reach the same row by GitHub's identifier, and the order rule makes the second one change nothing.
- An event the projector does not know is counted by name and skipped; its body stays stored, and a later version projects it from the stored rows.
- A new version of the projector that reads more fields projects the stored deliveries again into shadow tables with a position of their own, beside the live projection, and the shadow replaces the live table once it caught up; the live position never goes back.
- A second hub process is kept out by a try lock, as the relay does (`webhooks/store.py` `RELAY_LOCK`).
- The projector polls its position every second, like the relay; it needs no request to GitHub and no device.

### 4.3 The synchronizer's reads

- The read by event: after a `push` to a head or to a base, one batched GraphQL query asks whether the pull requests concerned can be merged, 100 per query, and asks again after 2, 4, 8, 16 and 30 seconds for those GitHub still answers unknown.
- Its pacing: at most 5 such queries in 10 seconds per installation, well below GitHub's secondary limit, so a push to a base with 300 open pull requests is settled in three queries and their repeats.
- The read by key is started by the delivery that creates the key: the files and the commits of a pull request at `opened`, `synchronize` and a changed base; a commit's parents and verification at the `push` that brings it; the annotations at a `check_run` `completed` that counts any.
- A comparison of two commits is started by the mirror's own rows, when a rule's input first names the pair: an older review's head against the new head, a release head against its base, a conflicting pull request's two sides.
- No read is started by a consumer's call, except those of O-8 and O-9: a consumer that finds a key missing gets the reason "being read" and is woken by the write (E-93 points 3 and 4).
- A key no delivery can create: a comparison against a commit a session has just written and not yet pushed (the rows of a rebase, a base merge, a push pre-check), and the files of a closed pull request from before the hook.
  For these the operation registers the key as a row and the synchronizer reads it once; that is a read an operation starts and part of O-9, and without O-9 these reads stay direct reads of the operation.
- A read by key that GitHub refuses is tried again after 2, 8 and 30 seconds and then closes with a failure reason on the key, which its consumers get instead of waiting.
- The rule files of a branch are read when a `push` to it names their path, when its commit list is at the cap, when the push is forced and when the ref is created.
- The confirming read of ADR section 3.11: one query for one pull request each time its derived decision would turn to allowed, before it is stored as allowed, and again before the merge executor sends a merge whose last confirmation is older than 60 seconds (O-9).
  It asks every per-pull field of the anchor (section 5.4), so a comment, a review, a label or a draft change the mirror missed stops the act as well.
- The waited heads: one query per 100 heads every 60 seconds for the commits whose checks a session waits for (O-9).
- The permission of an approver whose approval counts for an open pull request is read again every 300 seconds and at a membership event.
- The anchor reconciliation of section 5.4, the waited heads, the approvers' permissions, the hourly confirmations of section 2 and the import of a repository are the only reads on a timer or at a start.
- Four reads cannot be the synchronizer's: the tip of a branch immediately before an operation's forced update, a tag without a held delivery, a ref of a fork whose owner has no hook, and what a person's token itself may do in a repository; whether they stay direct reads of their operation is open decision O-8.

### 4.4 Who reads the mirror, through which route

| Consumer | Route | State |
|---|---|---|
| Web client, CLI, hosted orchestrator | `GET /v1/orgs/{org}/pulls`, `/pulls/summary`, `/pulls/{owner}/{name}/{number}`, `/pulls/changes` | exist, read `hub.core_*`; read the mirror from S12 |
| The same, open pull requests | `GET /v1/orgs/{org}/pulls/open-counts`, `/open-list`, `/open-history`, `/pull-overview` | exist, read `hub.core_*`; read the mirror from S12 |
| A session's read operations | `GET /v1/device/core-pulls/{owner}/{name}/{number}` | exists (#1948) for a brief read; S9 widens it |
| A session's lists, issues, reviews, checks, commits | new device routes beside it, one per operation type | S9 |
| Waiting for checks | a registered wait, ended by the mirror's write with the notice the operation already has | S10 |
| The hub's merge facts, release facts, stages, build heads | in process, no route | S8 |
| The CI controller's inputs | in process once it runs on the hub (P11a), a device route until then | S10 |
| Operators | `GET /v1/platform/github-mirror`: health per hook, lag, reasons, comparison results | S1, S3 |

- Every new route gets its row in [hub-call-inventory.md](hub-call-inventory.md) and its measurement at production-like volume before it is used (ADR-1191 section 6).
- Every answer carries `as_of` and, when the fact is not current, its reason; no route reads GitHub inside its request.
- A wait is a row, not an open request: the session's operation waits on its device as today, and the hub ends it with the content-free notice it sends for every finished operation.
- A text is served by a route of its own, in pages bounded by bytes, because one stored body can be 1 MiB and must be parsed to take a text out of it.
  That route is measured at production-like volume before it is used; if it cannot hold its maximum, texts need the table of open decision O-7, and until then a read that returns texts stays a read at GitHub.

### 4.5 Clear and sealed

- The stored deliveries are in the clear for every repository since ADR-1937 section 4.4, so the facts the mirror takes from them reveal nothing the hub does not already hold.
- The mirror keeps facts in the clear and no text and no code, which is less than the stored bodies hold.
- The readers of a fact are the members of the platform organization that the GitHub owner is mapped to, the rule of ADR-1137 section 8.
- That is wider than GitHub in one case: a member of the platform organization reads facts of a repository that GitHub itself would not show that person, and of repositories the App is not installed on but the organization webhook reports; decision O-2 asks exactly this.
  Amended on 2026-12-23: decision O-2 is yes (section 10).
- The mapping of a GitHub owner to a platform organization is a row an administrator of that organization creates when the organization connects the owner; a delivery of an unmapped owner is projected and readable by nobody but the operator's counts.
  Amended on 2026-12-23 (S3b, #2243): the admin's row is a request, and a platform operator confirms it (`hub.gh_owner_map`, `agent_hub.ghmirror.owners`), since the hub holds no fact before S5 that the GitHub owner is the organization's.
  The binding of an `app` hook's installation is an unverified choice of the same admins as well (S2, Review 1 of #2092), and the operator creates the owner's hooks already.
  One open request or mapping per owner; either side ends it.
- A session reads a repository's facts only under an identity that is an App installation holding that repository, which the mirror knows from `gh_installation_repo`.
- Under a person's account no delivery says what the account may see; what such a session reads is open decision O-6, and until it is taken its reads stay as they are.
- The device feed keeps its sealed fields while it exists (ADR-798 A1.3a).
- `04-crypto.md` section 7 and `02-data-model.md` get their rows with the package that creates each table, not with this plan.
- Rules [E-67](KONZEPT.md#e-67) and [E-83](KONZEPT.md#e-83) are touched by O-2 and O-7 only; their text changes when the owner decides those, not with this proposal.
  Amended on 2026-12-23: decision O-2 is yes, and E-83 carries a dated line of it; E-67 waits for O-7, which stays open.

### 4.6 What the import brings, and what a miss means

- Deliveries exist only since the hook does, so every table starts with an import by the synchronizer, per repository, paced in the background.
- At once, before any fact of the repository is current: every open pull request with its comments, reviews, labels, timeline events, files, commits and the checks of its head, the listed branches, the repository and its installation.
- The timeline is part of it because a person's draft hold from before the hook exists nowhere else, and the Ready rule refuses on it.
- Afterwards, page by page: every closed pull request and every issue with their comments and reviews, and the runs of the last 30 days.
- `gh_table_scope` marks a table complete for a repository when its import ended; an import that a restart interrupts continues from its last page.
- A miss in a complete table means "does not exist"; a miss in an incomplete table means "unknown", and the consumer's read of today stays for it until the table is complete.
- A list is served from the mirror only when its table is complete for the asked filter.
- The review records in imported comments are parsed during the import; the texts themselves are kept only if the owner decides O-7.

## 5. Correctness

### 5.1 How a fact knows that it is current

- An owner is healthy when all four signals hold.
- Signal 1, the list: the list of deliveries of each hook the hub may list was compared within the last 90 seconds, and every listed delivery is stored or recorded in `gh_delivery_gap`.
  A listed delivery the route refused for its owner, its headers or its body is recorded there as settled with that reason and is never asked for again, so the refusals of today keep no owner unhealthy.
  Amended on 2026-12-22: S1a (#2090) builds signal 1 for the App webhooks (`hub.gh_hook_health.compared_at`, the reasons of `GET /v1/platform/github-mirror`); the redelivery of a gap is S1c's.
- Signal 2, the projector: its position is at most 10 seconds behind the newest stored row.
- Signal 3, the lag: the newest deliveries that carry a true event time arrived less than 60 seconds after it.
  Counted are only actions whose payload time is the time of the event itself: `pull_request` `opened` and `synchronize`, `issue_comment` `created`, `pull_request_review` `submitted`, `status`, and `workflow_run` and `check_run` `completed` of GitHub Actions.
  Not counted are `push`, whose only time is the commit's, an action that carries an older time (`deleted`, `dismissed`, `edited`), a check an App completed with a time of its own, and every delivery ID the list marks as a redelivery.
- Signal 4, the echo: no own write of the last 5 minutes misses its delivery for more than 60 seconds, per family of events.
- The echo in detail: a comment must return as `issue_comment`, a label or a text change as `pull_request`, a ref update as `push`, a status as `status`, a check run as `check_run`, a dispatch as `workflow_run`, a merge as `pull_request` `closed`.
  A write of a Git object, a write in a fork outside the hooked owner and a write that changes nothing expect no echo.
  That is about 650 write methods an hour in the measured hour, each family tested many times a minute at no cost.
  Amended on 2026-12-23: S1b (#2177) measures signal 4 for the hub's own writes, in comparison only (section 8, S1); a session's write is not measured, since the hub cannot know its object.
- An owner on which the platform writes nothing has no echo, and a hook kind whose list the hub may not read has no signal 1 (decision O-3); the anchor at 60 seconds is the bound for both.
  Amended on 2026-12-23: decision O-3 is yes for the permissions of the App; an owner's webhook has no signal 1 while the exception from E-62 and KM-36 for its access stays open, until KONZEPT E-62 names it and S1c lists it.
- A fact is current when its owner is healthy, its table is complete for its repository, its repository is in the anchor's scope (section 5.4) and the row has no open reason in `gh_sync_reason`.
- A fact that is not current only because its repository is outside the anchor's scope carries that as a standing reason and starts no read of the synchronizer; its consumers, the sessions and the device's rounds, keep the reads of today.
- Read your own write: a write registers the object and the version GitHub answered, and a read of that object is answered from the mirror only once the mirror holds that version; after 60 seconds without it the object gets a reason and is read once by the synchronizer.
- How old a current fact may be: the delivery lag, which the hub measures per delivery (`agent_hub_github_delivery_lag_seconds`, figure F8), bounded by the 60 seconds of signal 3 for the families it counts.
- What the signals cannot see in time: one family of events held back at GitHub while the others arrive on time, because GitHub's list shows a delivery only once it is sent.
  The confirming read before an act (ADR section 3.11), the waited heads and the anchor are the mechanisms for that case.
- What happens when a fact is not current: its reason is stored and shown, the synchronizer reads the object, and gates that need the fact wait for it.
- The degraded mode of an owner that is not healthy, per consumer: the hub's own consumers get the synchronizer's reads of that owner's listed repositories every 60 seconds with the full read of every changed pull request, which is today's reader;
  a session's read is a direct read, as today, until open decision O-4 ends that path;
  a wait for checks is read with the waited heads every 60 seconds.

### 5.2 Every way a delivery goes wrong

- **Never comes (GitHub tried and failed, or the hub refused it).**
  Mechanism: the comparison of the list of deliveries every 30 seconds per hook finds the missing delivery ID and asks for a redelivery; until it is stored the repository it names carries a reason.
  The bound is 30 seconds from the moment GitHub lists the delivery; GitHub says a delivery can take minutes to appear there, and that time is the case "comes late".
  Test: the double drops a delivery, the list names it, the redelivery arrives and the reason closes, all within 90 seconds of the listing.
- **Is refused for its size.**
  Mechanism: the list shows the answer `413`; the delivery gets a row in `gh_delivery_gap`, counts as settled for signal 1, and its repository is read once.
  If O-10 is decided so, the job instead fetches the body from GitHub's record of that delivery and stores it in bounded parts outside any request, marked as fetched and not signature-verified, and the projector applies it like every other.
  Two premises of that are not confirmed by any source and are verified in S1 before it is used: that the record returns a whole payload above 1 MiB, and that it is the payload as sent.
  An event above 25 MB is not delivered, and no source says that it is listed; if it is not, only the anchor finds its change.
  Test: the double sends 2 MiB; the route refuses, the gap is recorded and the repository read; with the fetch on, the projector's rows equal those of a small delivery.
- **Comes late.**
  Mechanism: signal 3 measures each delivery against its true event time; above 60 seconds the owner is not healthy and falls back to its degraded mode.
  A family held back entirely leaves no late delivery to measure: the echo of an own write of that family, the confirming read before an act and the waited heads cover it, and the anchor bounds the rest.
  Test: the double delays every `check_run` by 120 seconds while comments arrive on time; a wait for those checks ends by the waited-heads read, a merge is not stored as allowed before the confirming read, and the owner turns unhealthy with the first late delivery.
- **Comes twice by redelivery.**
  Mechanism: the delivery ID is unique in `hub.github_delivery_raw`; the route answers `409` and stores nothing.
  Test: exists for the route; the projector's test sends the same ID twice and expects one application.
- **Comes twice over two hooks.**
  Mechanism: two rows with two IDs are projected onto the same object by GitHub's identifier, and the order rule lets the second change nothing.
  Whether the two hooks use two IDs or one is not documented (V2 of [webhook-facts.md](github-request-inventory/webhook-facts.md)); with one ID the route refuses the second copy as a replay, and the comparison counts a delivery GitHub lists with the answer `409` as held.
  Test: every projector test runs each delivery once through an organization hook and once through an App hook and expects the same rows.
- **Comes out of order.**
  Mechanism: the order rule of each table of section 4.1; a `push` whose `before` is not the stored head makes the ref a reason at once, and the reason closes when the missing link arrives within 30 seconds or else by one read of the ref.
  Two deliveries of one object with the same `updated_at` and different content cannot be ordered: the object gets a reason and is read once.
  Test: every sequence of the projector's fixtures is applied in every order of its deliveries and must end in the same rows; a tie must end in the row of the read.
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
  Mechanism: a deleted hook is reported by `meta` `deleted`, which the hub takes as the end of that hook when it arrives; a deactivated hook sends nothing and lists nothing, and GitHub has no event for a deactivation.
  An organization hook's `active` flag is read hourly, and the App hook has no such flag in GitHub's interface.
  That a deactivated hook lists nothing is an assumption no source states; S1 verifies it with the double and on the production hooks' lists.
  Where the hub may read both lists (O-3), the two hooks check each other: a delivery of an event and action both kinds bring that one hook's list holds and the other's does not, for more than 5 minutes, makes the owner unhealthy and raises the alarm.
  Amended on 2026-12-23: decision O-3 is yes for the permissions of the App; the hub reads the lists of the owners' webhooks only once KONZEPT E-62 names the exception from E-62 and KM-36 for that access and S1c lists them.
  The echo of signal 4 does the same within 60 seconds and needs no list.
  Test: deactivate one hook in the double and expect the alarm from the other hook's list and from the first missing echo.
- **The hook has a wrong secret.**
  Mechanism: the route refuses with `401` and counts the reason `signature`; GitHub's list shows the refused deliveries, so the comparison finds deliveries the hub does not hold and cannot get, which is the alarm.
  Test: sign with another secret and expect the owner unhealthy within 90 seconds and the alarm naming the reason.
- **An owner has no hook.**
  Mechanism: nothing of that owner is ever marked current; its repositories are read as today, and the operator's page lists the owner as unhooked.
  Test: an owner without a hook row never yields a current fact.
- **The hub was down.**
  Mechanism: at its start the comparison walks GitHub's list back to the last stored delivery of each hook and asks for everything between; no fact of an owner is current before that walk ended.
  The walk costs one request per 100 listed deliveries and one per redelivery; above 2 000 missing deliveries of a hook the owner's open state is imported again instead, which costs less than the redeliveries.
  Test: stop the hub in the end-to-end suite while the double delivers, start it, and expect the same rows as without the stop; with 2 001 missing, expect an import.
- **The hub was down for more than 3 days.**
  Mechanism: the walk cannot reach the last stored delivery inside GitHub's window, so every repository of the owner is imported again.
  Test: the double's list ends before the stored row; expect an import and no current fact before it.
- **A base branch is renamed, a repository is renamed or transferred, an installation is suspended or removed.**
  Mechanism: rows are keyed by GitHub's identifiers, never by a name; a changed base arrives as `pull_request` `edited`, and whether a renamed branch is reported so for its pull requests is not documented, so the anchor's base field covers it until S3 has verified it;
  a suspended or removed installation ends the currency of every fact of its repositories at the `installation` delivery, and the hourly read of the installation's repositories confirms it.
  Test: rename a base and a repository in the double and expect the same rows under the new names; suspend the installation and expect no current fact.
- **The hub restarts in the middle of an import.**
  Mechanism: the import records its last page per repository and table and continues there; `gh_table_scope` is marked complete only at its end.
  Test: stop the hub after one page and expect the import to end with the same rows.
- **The first start with an empty model.**
  Mechanism: a repository is imported as section 4.6 says before any of its facts is current, and the projector starts at the position taken before the import.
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
| A session reads a pull request | a read at call time, held up to minutes when the budget is low | the mirror, as old as the delivery lag; no request, so no budget holds it |
| A session lists pull requests or issues | a read at call time | the mirror once its table is complete, else the read of today |
| A session reads the tip before a forced update | a read at call time | the same read |
| A session waits for checks | woken by an event, then a read; fallback poll after 10 minutes, 60 seconds without a live hook | woken by the mirror's write; fallback read of the waited heads every 60 seconds (O-9) |
| The merge executor checks the head | reads GitHub before a repeated write | the mirror; the merge names the expected head, so GitHub refuses a moved one |
| A merge or Ready is allowed | facts rebuilt at the latest every 300 seconds, valid up to 600 | the mirror; a merge confirmed by a read at most 60 seconds old, a Ready by the read at its decision (O-9) |
| The merge is confirmed | a look every 60 seconds | the `closed` delivery; the anchor at 60 seconds bounds a lost one |
| Merge facts of a pull request | rebuilt on a change, at the latest after 300 seconds | recomputed on every write of a row they depend on |
| A conflict is told to its sessions | the watch's round of 120 seconds | the read by event after the `push`, seconds |
| A moved base reaches a task branch | the session's own merge since P9a (#1965); at `a3896471` the keeper's round of 120 s | "behind" derived at the `push`, seconds |
| The CI controller starts checks | a poll of 60 seconds | the Review 1 comment's delivery, seconds |
| The Pull Requests page | deliveries, bounded by the reconciliation of 60 seconds | the same tables, bounded by section 5.1 and the anchor |
| Release facts before an approval | a read every 30 seconds, valid 180 seconds | the mirror and the read by event for the test merge commit |
| Outcome of a merged pull request | a round of 300 seconds, each pull every 15 minutes | the `closed` delivery, seconds |
| The guard reads before a review comment | three to five reads at call time | the mirror, with the own-write rule of section 5.1 |
| The App's events and installations | a read per hour | the `installation` delivery, seconds, confirmed hourly |
| The repositories an installation holds | a read every 300 seconds | the `installation_repositories` delivery, seconds, confirmed hourly |
| The permission of an approver | a read per build, at the latest every 300 seconds | read at the review's delivery, then every 300 seconds and at a membership event |
| The permission of a command's author | a read when the poll sees the command | a read at the command's delivery, not a kept answer |
| The head of a build rule's branch | a read every 60 seconds | the `push` delivery, seconds |
| Jobs and steps of a run | a read at call time | `workflow_job` once the App delivers it (section 7), else the read of today |
| The stages of a merged pull request | a pass every 150 seconds | the `push` to each branch and the `closed` delivery, seconds; a kept compare for a count |
| A review carried to a new head, the scope of a later review | reads per judged head, at most every 30 seconds | kept reads per pair of commits, started when the head moves |
| The notice of a pull request text that breaks the rule | the watch's round of 120 seconds | the `edited` delivery, seconds; the rule file by event |
| The migration status of a pull request | the CI poll of 60 seconds | the `push` that names a series path, and the files per head, seconds |
| The release pull request is opened | the CI poll of 60 seconds with one compare per rule | the `push` to the release head, seconds; a kept compare where the lists cannot prove it |
| The head check of a central build step | a read at the step | the mirror's head of the branch |

- In a healthy state every use is as fast or faster than today, and an answer from the mirror waits for no budget.
- The periodic complete reassessment of every open pull request that E-93 point 5 asks for stays beside the recomputation on a write; it reads only the database.
- In every state the hub detects, each consumer falls back to its degraded mode of section 5.1, which is what it does today.
- A use is not faster where its fact stays a read: the tip before a forced update, a text no delivery holds, a list from an incomplete table.
- With the anchor at 60 seconds no use is later than today; the one case that can become later is a fault no signal shows once the anchor is stretched, which is open decision O-1.

### 5.4 The anchor reconciliation

- Per repository one GraphQL query per 100 open pull requests, with every field today's reconciliation compares and more.
- Its scope is the repositories the hub's reader lists today: the core repositories and those of the overview setting.
  A fact of any other repository is never current for a gate, and a session's read of such a repository stays the read of today, because for it nothing bounds a change GitHub never delivered.
  Widening the anchor to further repositories costs its query per repository and is a setting, not a new mechanism.
- Per pull request: number, head and base commit, state, draft, time of change, labels, the counts of comments and of reviews, whether it can be merged, the review decision and the rollup state of the head.
- Per repository: the heads of the listed branches with their rollup, the count of open issues, the default branch and the merge settings.
- Today's reconciliation compares the time of change, the head, the CI state, the count of comments and the merge state once GitHub knows it (`_differs` in `pulls/reader.py`); the anchor keeps all of them, so a lost comment shows even when a later event moved the time of change.
- Like today's, it reads by number every pull request the mirror holds open and GitHub no longer lists.
- It compares with the mirror, counts each difference by cause (`delivery_missing`, `delivery_late`, `projection`, `unexplained`) and settles it with one full read of the object.
- Interval: 60 seconds, today's value, until the owner decides O-1.
- If O-1 is decided so: 900 seconds for a healthy owner after seven clean days of comparison, 60 seconds for an owner that is not healthy, and back to 60 seconds for 24 hours after an unexplained difference.
- What would justify 900 seconds is a measurement, not an assumption: the count of differences the anchor found in the comparison period that no signal and no confirming read had shown.
- The cost at 60 seconds is today's: the query has more scalar fields and no more nodes than the reconciliation's, so about 1 800 points an hour by ADR-1137's own estimate.

## 6. The saving

### 6.1 Per item

Today's figures are the measured lanes of section 0 where a lane is one item, and the formula of the part's section 5 otherwise.
A figure marked F is missing from production; section 11 gives the query that yields it.
The measured hour had 203 `push` deliveries; M = 40 pushes to bases and H = 163 pushes to heads is the split used in every row below, and figure F10 replaces it.
P is the open pull requests, R the repositories.
The rows of each item are named by the groups "Rows by kind for the saving" of the parts, which put every row into exactly one group.

| Item | Rows | Today per hour | After per hour |
|---|---|---|---|
| Watch batches, both identities (at `a3896471` also the keeper's) | background group (i) | 5 119 `graphql`, background (measured lane, at `a3896471`, keeper and watch together) | 0 for repositories in the anchor's scope; the rest is F11 |
| Other reads of the background rounds | background group (ii) | 4 499 `core`, background (measured lane, at `a3896471`, the keeper's reads included) | F1 and F11; the keeper's share, the content of its merges, ended with ADR-1316 P9a (#1965) |
| The approval gate | background group (iv) | about 10 reads and the guard's reads per judged pull request when it runs | its writes only |
| CI controller poll | background group (v) | about 1 700 `core`, read (derived, F2) | about 5 per push that names a rule file |
| Fact reads inside writing operations | operations group (iii) | about 870 `core`, write (derived, F3) | 0 |
| Fact reads of reading operations | operations group (ii) | about 300 `core` and 186 `graphql`, read (derived, F3) | fallback reads only, below 5 % |
| Content reads of sessions | operations group (iv), background group (vi) | about 590 `core`, read and write (derived, F3) | unchanged |
| Reads that stay direct | operations group (vi) | part of the lanes above (F3) | unchanged (O-8) |
| Identity, tokens, repository access | operations group (i), background group (vii) without B-049 | part of the lanes above (F3) | unchanged, less the access pre-checks the mirror answers |
| Write methods of sessions and of the CI controller | the groups of writes | about 650 `core`, write (derived, F3) | unchanged |
| Central builds and skills | background group (ix) | uncounted (F2) | unchanged, less the head and compare reads |
| Hub reader: reconciliation | H-10 | 60 x R x pages, about 1 800 points (ADR-1137, F4) | the same as the anchor; about 120 points if O-1 is decided so |
| Hub reader: reads after deliveries | H-11 | about 3 100 points at the measured pushes and comments (ADR-1137's rates, F4) | about 9 queries per M (3 pages, 3 tries) and 2 per H: about 690 |
| Hub merge facts, coordinator reads | H-14 to H-60 | builds x about 40, mostly not modified (F5) | about 3 reads per H (files, commits), one compare per new pair |
| Hub release facts | H-61 | 120 x open release pull requests, `graphql` (F6) | the test merge commit by event |
| Hub stages, build heads | H-12, H-13 | at most 600 points; 60 x rules, mostly not modified | 0 |
| Merge executor looks | H-62, H-63 | 60 x enqueued requests | 0 |
| Installed repositories, the App's events | H-03, H-08, H-09, B-049 | about 75 `core` and App requests | about 10 |
| The App's identity proof, tokens | H-01, H-02, H-04 to H-07 | about 30 App requests | unchanged |
| Writes of the hub | H-64 to H-66 | one per merge | unchanged |
| New: the confirming read | S6 | 0 | one query per pull request that becomes ready to merge or to be made ready |
| New: the waited heads | S10 | 0 | 60 queries per 100 heads waited for |
| New: the list of deliveries | S1 | 0 | 120 to 240 per hook: one or two pages of 100 per 30 seconds at the measured peak |
| New: redeliveries | S1 | 0 | one per lost delivery |

- The hub reader's figure of today applies ADR-1137's own rates to the measured hour: about 16 points per push to a head, about 10 per push to a base and about 1.5 per comment or review delivery, with 163, 40 and 77 of them: 2 608 + 400 + 116.
- The 77 are the 65 `issue_comment` and 12 `pull_request_review` deliveries of the measured hour (section 0).
- The split of the 203 pushes into 40 and 163 is an assumption for the example, not a measurement; F10 gives the real split.
- The rows of the legacy hub, the platform's CLI and the other components spend no budget of the platform and are in no item.

How the derived figures of the device lanes follow, from the operation mix of section 0 and the requests per execution of [runner-operations.md](github-request-inventory/runner-operations.md) section 5:

- The mix is that of the platform's main workgroup; the lanes are those of every workgroup, so the products explain the lanes only in part, and F3 replaces them.
- Write lane, 1 773: `commit` 64 x 5, `push` 60 x 3.5, `update_pull_request` 37 x 9, `comment` 28 x 6, `merge_base` 16 x 12, `create_pull_request` 14 x 5 and `create_branch` 10 x 3 give about 1 320; the rest, about 450, is taken as the CI controller's writes and other workgroups.
- Of those, write methods: 64 x 2 + 60 + 37 x 2 + 28 x 1.5 + 14 + 10 give about 330 of these sessions; about 320 of the unexplained rest are taken as write methods too, together about 650.
- Of those, content reads: `commit` 64 x 2 and `merge_base` 16 x 8 give about 250; the remaining 1 773 - 650 - 250, about 870, are fact reads.
- Read lane, 2 348: `checkout` 63 x 1.5, `bundle` 71 x 2 and `get_job_logs` 21 x 5 give about 340 content reads; `get_checks` 29 x 3, `list_pull_requests` 16 and `get_issue` 15 x 2 give about 135 fact reads of these sessions.
  The rest, about 1 870, is the CI controller's poll and the fact reads of other workgroups; the table takes about 1 700 for the poll, and its about 300 fact reads are the about 135 of these sessions and about 170 of the rest; F2 and F3 replace both.
- Read lane of `graphql`, 186: the 158 `get_pull_request` and the CI controller's open pull requests query.
- After: the content reads stay, about 340 of the read lane and about 250 of the write lane, with the write methods, about 650.

### 6.2 Totals

The device-counted lanes of the measured hour, both identities together, and what the plan leaves of them:

| Resource and class | Today | After | Change |
|---|---|---|---|
| `core`, write | 1 773 | about 900 | about -50 % |
| `core`, read | 2 348 | about 400: the content reads, the fallback reads and the rule files by event | about -83 % |
| `core`, background | 4 499 | F1 + F11 | not known before F1 and F11 |
| `core`, all | 8 620 | about 1 300 + F1 + F11 | at most -85 % |
| `graphql`, write | 11 | 11 | 0 |
| `graphql`, read | 186 | about 10 | about -95 % |
| `graphql`, background | 5 119 | F11 | up to -100 % |
| `graphql`, all | 5 316 | about 20 + F11 | at most -99 % |

The hub's own requests, which no counter holds today, at the same 40 and 163 pushes:

| Resource | Today | After, anchor at 60 seconds | After, if O-1 is decided so |
|---|---|---|---|
| `graphql` of the hub's reader | about 1 800 + 3 100 = about 4 900 points (an estimate, F4) | about 1 800 + 690 = about 2 500 | about 120 + 690 = about 800 |
| `graphql`, confirming reads and waited heads (O-9) | 0 | one per allowed decision and 60 per 100 waited heads: taken as 60 + 60 | the same |
| `graphql` of the release facts | 120 x open release pull requests (F6) | the test merge commit by event, a few an hour | the same |
| `core` of the hub's reads | F5: merge facts, build heads, scopes | about 3 x H = about 490, one compare per new pair, about 10 scope reads | the same |
| App identity (JWT) | about 40 | about 40 + 120 to 240 per App hook for the list | the same |

One total per bucket, because the hub's reader, the sessions and the CI controller draw on the same installation once the reader runs under the one App:

| Bucket | Today | After, anchor at 60 seconds | After, if O-1 is decided so |
|---|---|---|---|
| Installation, `core` | 8 152 counted + F5 | about 1 250 + F1 + F11 + about 500 of the hub | the same |
| Installation, `graphql` | 3 368 counted + about 4 900 points of the reader | about 20 + F11 + about 2 600 | about 20 + F11 + about 900 |
| Account, `core` and `graphql` | 468 and 1 948 | the writes and content reads of account sessions, and F11 | the same |

- The `after` figures of the derived items stand on the per-operation counts of [runner-operations.md](github-request-inventory/runner-operations.md) section 5 and the operation mix of section 0; they are replaced by measured figures in package S0.
- The firm figure is the background lane of `graphql`: every request of it is a batch of the watch (`agent_runner/github/pullbatch.py`; measured at `a3896471`, when the keeper's batches were in it too, before ADR-1316 P9a, #1965, removed the keeper), and those rounds end for the repositories in the anchor's scope.
- A watch round for a pull request in a repository outside the anchor's scope, such as a person's fork or a repository the reader does not list, keeps its reads; their share of today's lanes is F11.
- The saving on the hub's side depends on O-1: without the stretch the anchor costs what the reconciliation costs today, and the hub saves only the reads after deliveries.

### 6.3 The largest savings first

1. The watch's batches: 5 119 `graphql` requests an hour (measured at `a3896471`, keeper and watch together; the keeper's share ended with ADR-1316 P9a, #1965) end for repositories in the anchor's scope.
2. The background rounds in REST: 4 499 `core` requests an hour (measured at `a3896471`, the keeper's merges included) fall to F1 and the rounds for repositories outside the anchor's scope (F11).
3. The hub's reader: its reads after deliveries fall from about 3 100 points an hour to about 690, and its reconciliation from about 1 800 to about 120 if O-1 is decided so.
4. The CI controller's poll: about 1 700 `core` requests an hour end.
5. The fact reads inside writing operations: about 870 `core` requests an hour end, and with them the waits of comments and Ready steps for a budget.

## 7. What must arrive that does not arrive today

| Missing | Why it matters | Package |
|---|---|---|
| Hook kinds `owner` and `app` (W2 of ADR-1937) | an App delivery for an owner without its own hook is refused with the reason `owner` | S2 |
| The App's subscription to every event | `workflow_job`, `repository`, `member`, `repository_ruleset`, `label` and more feed the mirror | S2, owner |
| An organization webhook with every event beside the App's | the six organization-only events, and a second path for every other | S2, owner |
| The list and redelivery of deliveries (W3 of ADR-1937) | section 5.2 stands on it | S1 |
| The body limit above 1 MiB | a large `push` is refused today and read instead | after S1, as ADR-1937 section 4.6 says |
| The disk measurement and its alarm (W4 of ADR-1937) | the table only grows | S0 |
| Owners without a hook | none of their facts is ever current | S2, owner |
| The mapping of a GitHub owner to a platform organization | nobody may read an unmapped owner's facts | S3 |
| The double's payloads for the events the mirror reads | DEV and STG have only the double | each package |

Permissions the App "DFX Agent" needs for the events, read level unless named:

- Repository: Metadata (for `repository`, `label`, `public`), Pull requests, Issues, Contents, Commit statuses, Actions, Deployments, and Administration (for `branch_protection_rule` and `repository_ruleset`).
- Repository, at write: Checks, which the App already holds (ADR-1759), because `check_suite` `requested` and `rerequested` reach only an App with write access to Checks.
- Organization: Members (for `member`, `organization`, `team`, `membership`), Administration (for organization rulesets), and Webhooks at write for the list and the redelivery of an organization webhook (decision O-3).
  Amended on 2026-12-23: decision O-3 is yes; the organization permissions are Members and Administration at read and Webhooks at write.
  "Webhooks" at write is the credential of the exception from E-62 and KM-36, which stays open until KONZEPT E-62 names it; it is not set before then.
- `installation` and `installation_repositories` need no permission and no subscription: they reach the App's webhook by themselves.
- The exact permission per event is the one GitHub's page "Webhook events and payloads" names for it; the runbook of S2 lists them event by event and is checked against that page when it is written.
- The list and the redelivery of the App's own webhook need no permission: they use the App's JWT, a use the operation catalogue of ADR-1759 gains with S1.

The steps only the owner can take at GitHub, each with its check:

1. In the settings of the App "DFX Agent", set the permissions above and subscribe to every event offered.
   Check: `GET /v1/platform/github-mirror` lists the App with no missing event.
2. In every organization that installed the App, accept the new permissions.
   Check: a delivery `installation` `new_permissions_accepted` is stored for that installation.
   Amended on 2026-12-23: while the App's webhook is signed with an `owner` hook, the hub refuses that delivery with the reason `owner` and GitHub sends it once, so the check is at GitHub until the App's webhook moves to an `app` hook (runbook hub-operation.md section 2.4, steps 8 and 5 of the order from 2026-12-23).
3. In every organization, create the webhook with all events, the hub's endpoint and the secret of `agent-platform github webhook create --owner <login>`.
   Check: a `ping` of that hook is stored, and the owner shows two healthy hooks.
4. O-3 is decided yes, so it is part of step 1.
   Its organization permissions are Members and Administration at read, which the App's owner sets in the App's settings (step 1) and each organization's owner accepts (step 2); Webhooks at write is the credential of the exception from E-62 and KM-36 and is set the same way only once KONZEPT E-62 names that exception.
   Check: the list of the organization hook's deliveries is compared, shown as `compared_through` of that hook.
5. Decide O-5; if yes, deactivate the webhook of the reader App.
   Check: no delivery with that hook's target arrives for an hour.

## 8. Work packages

Each package is one pull request; the order keeps production working after each, and each can be released and rolled back alone.
A new capability stands behind the feature switch named with it (`src/agent_hub/features.json`); a fix of a defect stands behind none.
"Compared" means section 3.7 of the ADR: the old read still goes out, its answer is compared with the mirror's, and the differences are counted by cause.
Amended on 2026-12-24 (#2403): the packages follow [pull-request-records.md](pull-request-records.md) and are planned for the switch `records_decide` on; while it is off, everything works as today.
No package has a comparison phase: a package replaces a read directly behind its own switch, or it is deferred, and the lines "Compared" and every "after seven clean days" below bind no package (ADR section 3.7).
No package adds a mirror, a comparison, a cache or batching for A38 review comments, local CI reports, visual reviews, closing comments or notices; in S7 to S12 the review facts come only from the records.
A row of the parts ends only where the code on develop proves it or the concept names its replacement; such rows stand in the part's section "Rows that end with the records", and every other row stays.
The comparison drafts #2250, #2251, #2253 and #2254 are deferred as they are; S3b-2 (#2258) is finished as it is and not extended.

### S0: measure the baseline per call site

- Changes: the hub counts its own requests per exit function, endpoint class and outcome, on the instrument of #1914; the CI controller and the central builds report per kind; the bytes of the stored deliveries per day and their alarm (W4).
  Amended on 2026-12-22: S0 did not build on #1914's instrument, which is not merged: it built a counter per call site in the hub process (`agent_hub.github_calls`, `agent_hub_github_requests_total`) beside the runner's `agent_runner_github_requests_total`, and gave the CI controller and the central builds a meter a textfile shows;
  #1914 measures each credential's use per hour against its limit and the executors' breakdown, stored on the hub, and composes with S0 without a common line: S0 answers which call site of the hub spends, #1914 how much of which credential is spent.
- Tests: every exit function of section 1 is counted, checked by a test that fails on an exit without a count.
- Measurement after the release: the figures F1 to F6 of section 11 replace the derived figures of section 6.
  Amended on 2026-12-22: not all of them - F4 measures the reader's GraphQL requests, while their points stay the estimate of section 6 until S7 asks `rateLimit { cost }`, and F5 measures the merge facts' REST requests, not the number of builds; the other figures replace their derived values once released (section 11).
- Removes: nothing.
- Switch: none; a measurement is no capability.
- Built on 2026-12-22 by #2065, on develop's own instruments, because #1914 is not merged: the hub's counter is a Prometheus counter of the hub process beside `agent_runner_github_requests_total` (no table, no statement), and the bytes of the stored deliveries per event are counted in memory after the webhook route's commit, with the alarm `agent-hub-github-deliveries-fill-disk`.
  #1914 measures per credential and lane, S0 per call site; neither counts the other's dimension, and the two change no common line.
  The label "hooked owner or not" of F11 is a counter of its own, `agent_runner_github_owner_requests_total{type,hooked}`, so the label set of `agent_runner_github_requests_total` stays as #1914's breakdown reads it.
  Amended on 2026-12-22: S0 splits by the owner's live hook, which is what a device knows (`agent_runner_github_owner_requests_total{type,hooked}`), not by the anchor's scope that F11 now names (section 11), so the two splits differ both ways: `hooked="yes"` also holds the requests for repositories of hooked owners outside the scope, which F11 counts,
  and `hooked="no"` also holds those for listed repositories whose owner has no live hook, which F11 does not count;
  the split by the anchor's scope can be measured only on the hub, where the scope is known, and comes with S11, when the watch, the moved-target check, the outcomes and the obligations take their state from the hub (P3, P8 and P9b; the keeper is gone since P9a, #1965); the owner's rule of 2026-12-22 keeps the scope off the device.

### S1: the list of deliveries, redelivery and hook health

- Changes: a hub job compares GitHub's list of deliveries per hook every 30 seconds with the stored rows, asks for a redelivery of each missing one, and writes `gh_hook_health`; the echo of own writes; `GET /v1/platform/github-mirror`; the alarms of section 5.2.
- Tests: the cases "never comes", "is refused for its size", "the hook is silent", "wrong secret", "the hub was down" of section 5.2 against the double, which gains the list and the redelivery endpoints.
  A listed delivery the route refused for its owner is settled with its reason and not redelivered, so S1 works before S2.
- Measurement after the release: deliveries found missing per day, the time from GitHub's listing to the stored redelivery, and the list's requests per hour per hook.
- Removes: nothing yet; it is the ground of every removal.
- Switch: `github_delivery_ledger`.
- Amended on 2026-12-23 (Review 1 of #2090, second pass): S1 is delivered in three parts.
  S1a (#2090) is the comparison and the hook health: the job `deliveryledger.compare`, the tables `gh_hook_health` and `gh_delivery_gap`, `GET /v1/platform/github-mirror` and the alarms `agent-hub-github-hook-unhealthy` and `agent-hub-github-deliveries-lost` (`agent_hub.deliveryledger`).
  S1b is the echo of own writes (signal 4).
  S1c is the redelivery, with O-3's path of the owners' webhooks behind a switch of its own; its code of #2090's first round is kept on the branch `adr-2032-s1c-redelivery`.
  Its open points are a refused redelivery asked every pass (a `tried_at` with a backoff and a bound of its own) and the bound of a burst against section 5.2's 90 seconds (a dated line here, or more asks per pass while the budget allows).
  After S1a alone, the cases of section 5.2 are covered so: "never comes" is FOUND and shown within the comparison's bound (an open gap, the reason `missing`, the alarm) but not yet repaired by a redelivery.
  GitHub sends a delivery once and does not deliver a failed one again by itself, so the gap closes `stored` only when a person redelivers it from GitHub's list, and `expired` after GitHub's three days.
  Amended on 2026-12-23 (third pass of Review 1 of #2090): what running S1a costs decides where it runs - the activation of the switch `github_delivery_ledger` beyond the development hub follows S1c, because without the redelivery every failed delivery keeps its hook unhealthy until a person redelivers it or three days pass.
  Amended on 2026-12-23 (#2187): the activation of the switch `github_delivery_ledger` goes together with the switch `github_delivery_redelivery` of S1c.
  A listed answer `2XX` the hub does not hold, sent more than 60 seconds before the walk, is an open gap of its own reason `unstored` (the route answers `2XX` only after the delivery is stored, so the hub lost it or another receiver answered), with the hook's reason `unstored`; a younger one is held until a later walk compares it again.
  Amended on 2026-12-23 (delta review of #2090): an `unstored` gap is a missing delivery like a `failed` one - it counts toward the 2 000 of section 5.2 and an import closes it.
  "Is refused for its size" and for its owner are settled gaps; "the hook has a wrong secret" is an open `signature` gap and the reason `signature`; "the hub was down" is found by the walk back, every missed delivery an open gap; down for more than three days asks for an import; more than 2 000 missing in one walk asks for an import.
  In every case the reader's reconciliation of ADR-1137 keeps the listed repositories current as today.
- The echo of own writes (S1b): the hub records the object and the family of an own write only for some of its own writers, and an echo of every write would add a statement to the write path of a session's operation, which the owner's limits keep out.
  Until S1b these cases of section 5.2 stay open, each bounded by the reader's reconciliation of ADR-1137 (every listed repository every 60 seconds, 300 while GraphQL is low), not by the anchor, which is not built before S7: a hook that sends nothing at all (deactivated, its URL changed, GitHub not sending) and shows no failed attempt, and a delivery GitHub never lists.
  The writer that already keeps a record of the object of its own writes is the hub's merge executor (`hub.merge_request` with its `merge_sha`).
  S1b does not start with it: its echo covers one family of one writer, while the writes of session operations, most of the platform's writes, keep no such record, and an echo of some writes only would show a hook healthy whose silence for every other family goes unseen.
- Hooks listed until O-3 is decided: only the webhook of a GitHub App the hub holds the key of, `app:<App ID>`, with that App's JWT (the reader App's through `github_access.AppHookDeliveries`, exit E3; "DFX Agent"'s through `DfxAppProvider.hook_page`, exit E2, under its rate guard).
  O-3 blocks the list of the owners' webhooks and the check of section 5.2 that two hooks of one owner make of each other; the one place a "yes" changes is `deliveryledger.sources.organization_hooks`, which holds none today, and the tables and the route take an `owner:` hook as they take an `app:` hook.
  The kinds are `app` and `owner` everywhere; the key's prefix is the kind, stated in one place, the docstring of `agent_hub.deliveryledger.sources`.
  Amended on 2026-12-23: decision O-3 is yes for the permissions of the App (section 10), but the list and the redelivery of the owners' webhooks need the exception from E-62 and KM-36 for the access to the organization webhook, which stays open until KONZEPT E-62 names it.
  Until then nothing that needs it is built, and the two lines above describe the built state; after it they come with S1c, behind a switch of its own, once the permission "Webhooks" is set in the App's settings, accepted by the organization and verified.
  An App the hub is configured for whose hook is not compared (a refused or unverified provider, an incomplete installation setting) is shown `not_compared` while the switch is on.
- The late margin: a delivery GitHub lists up to `LATE_SECONDS` = 600 seconds after it sent it is compared - an assumption, not verified before the release.
  Each pass compares 60 seconds below the newest delivery of the last complete walk; the first walk of each 300 seconds of the hub's clock (a sweep) compares 930 seconds below it and at least 600 seconds below the newest delivery the last complete sweep covered (`swept_through`), so a walk that spans many passes leaves no late delivery behind.
  The measurement of the assumption: on a sweep's last page, which it fetched anyway, the attempts below its floor are compared too, and one the hub does not hold and had no gap for was listed later than the margin allowed; its gap counts in `agent_hub_github_delivery_gaps_beyond_margin_total`.
  Only a sweep counts: its floor lies at least 600 seconds below what the last sweep covered, while the floor of any other walk lies only 60 seconds back, and a delivery listed later than that is compared by the next sweep, inside the margin.
- A hook's first walk starts at the hub's newest stored delivery, or with none at its first pass, less the margin: what GitHub lists below that is not compared, so the first walk reads at most the margin's pages and not GitHub's three days (about 7.7 hours at the measured peak of 6 417 deliveries an hour).
  The first walk's floor stays on the hook (`first_floor`): no later walk, a sweep included, compares or counts as beyond the margin anything GitHub lists below it.
- The requests, derived from the code (`ledger` module docstring): one list request per page of 100 attempts; for a hook listing `r` attempts an hour, a pass reads `ceil(r x 90 / 360 000)` pages and a sweep `ceil(r x 960 / 360 000)`, twelve sweeps an hour among the 120 passes.
  So 120 an hour up to 375 attempts an hour, 108 + 12 x 11 = 240 an hour at 4 000, 216 + 12 x 18 = 432 an hour at the measured peak of 6 417; at most 12 pages a pass while a walk catches up after a stop, and one more after a cursor GitHub refused (13, 1 560 an hour).
  All carry the App's JWT, which GitHub counts against the App's own limit, not the installation's `core`; S0's counter shows them (`agent_hub_github_requests_total{caller="job deliveryledger.compare"}`, endpoint `GET /app/hook/deliveries`).
- The App's budget: the ledger is the lowest-priority user of the App's own JWT limit.
  Before each request it reads its own reading of that limit, taken from its own answers only, and sends nothing while fewer than `BUDGET_FLOOR` = 1 000 are left.
  The ledger's answers never feed the provider's guard; the guard does hold the ledger: through "DFX Agent"'s provider the ledger reads 0 while the guard admits no request (`hook_budget`), and its request goes through the provider's `_send`, which asks the guard first, so a low window of the provider's own answers stops the ledger as well.
  The other users of the App's JWT are the token mints - one per kept token key, about once an hour - and the providers' verification.
  The guard of the App's clients pauses every request below 200 (`PAUSE_BELOW`), and the floor is five times that, 800 points above the pause, which carries 800 mints in the hour of one reading; S0's counter measures the mints (`POST /app/installations/*/access_tokens`).
  Without a reading (an answer without GitHub's rate headers) no floor applies, so the ledger reads one page a pass and no more and the hook shows `budget_unknown` while the pass's last reading is missing.
  One page a pass covers about 4 000 listed attempts an hour (100 in the 90 seconds a pass compares); a hook listing more falls behind and shows `not_compared` as well, until a reading comes.
  Amended on 2026-12-26 (#2887): a missing reading slows nothing any more, and the two lines above no longer hold.
  One page a pass let the walks of a busy hook hardly ever end, and only a pass whose walk ended asks for a redelivery, so missing deliveries stayed open for hours.
  Without a reading the hub's own bound takes the place of the floor: the ledger counts its own requests per identity in the hub process (list pages, reads of the address, redeliveries) and sends at most `OWN_PER_HOUR` = 2 040 in any 60 minutes.
  The bound is the most the ledger's own design sends: 120 passes an hour, each with at most 13 pages and 4 redeliveries, which are 1 560 pages and 480 redeliveries.
  Of the 5 000 requests an hour assumed for the App's JWT, it leaves 2 960 to the token mints and the providers' verification; no answer of GitHub confirmed the 5 000 so far.
  At the bound the ledger stops as below the floor (`throttled`, the reason `list_failed`) and goes on as the hour rolls; the count begins anew with the hub process.
  Amended on 2026-12-31 (ADR-4716): the mirror process and the hub may take the job from each other, each with a count of its own, so the job begins a pass of a hook only 29 seconds after the end of the last one, whichever process ran it (`REST_SECONDS`, read from the hook's row).
  Any 60 minutes therefore meet at most 125 passes, `HANDED_PER_HOUR` = 2 125 requests, 85 more than the bound of one process and 2 875 below the assumed 5 000, however often the job changes hands.
  With a reading nothing changes, and `budget_unknown` is only recorded on the hook's row: it is no reason of an unhealthy hook.
  A rate limit answer to the ledger's own request holds only the ledger.
- The import until S3: above 2 000 missing deliveries of one walk (`failed` and `unstored` gaps), above 2 000 open `signature` gaps once a delivery is accepted again, or after three days without a complete walk, the job records the import and closes those gaps `import`.
  What the pass's deadline leaves open stays recorded on the hook (`import_since`, `import_until`, `import_before`), and the next passes close it first; an import closes only the `failed` gaps its own walk listed.
  Until S3's import exists, the deliveries of that window stay incomplete in `hub.github_delivery_raw`, and the reader's reconciliation keeps the listed repositories current; the hook shows the reason `import` for 600 seconds (twice the reader's slowest period), and the walk that ends after them clears the record, so no alarm stays raised.
- The lease: each pass claims its hook with its own ID for 200 seconds and checks in every transaction that it still holds it.
  It sends no request after 60 seconds, its last request lasts at most 100 seconds, and its last statements fit in the remaining 40.
  The provider's client waits up to its timeout of 20 seconds for each of the pool, the connect, the send, the headers and the first piece of the body.
  The reader App's list request lasts at most 60 seconds: 10 for each of the pool, the connect, the send and the headers, the body's deadline of 10, checked after each piece, and one read of 10 that began before it.
  A pass that fails for another cause is logged, and the next hook's pass runs; the passes run one after another.
- The queries of the measurement: deliveries found missing per day `sum by (hook) (increase(agent_hub_github_delivery_gaps_total{reason="failed"}[1d]))`; deliveries listed beyond the margin `sum by (hook) (increase(agent_hub_github_delivery_gaps_beyond_margin_total[1d]))`;
  the list's requests per hour per hook `sum by (exit, endpoint) (increase(agent_hub_github_requests_total{caller="job deliveryledger.compare"}[1h]))`, one exit per App; nothing is measured before the release.
- What S1a does not verify yet: that GitHub lists a delivery within ten minutes (the measurement above), that a deactivated hook lists nothing (the double models it so, production's lists are read after the release) and the two premises of O-10, which stays open.
  Nor whether GitHub's answer to a request with the App's JWT carries the rate headers the budget is read from: without them the ledger reads one page a pass (above).
  Amended on 2026-12-26 (#2887): without them the ledger keeps its pace within its own bound of 2 040 requests an hour (above).
  A listed `413` is recorded as a settled gap, and the read of its repository comes with the synchronizer (S3, S6).
- Built on 2026-12-23 by #2177: S1b, the echo of own writes (signal 4 of section 5.1), in comparison only, behind a switch of its own, `github_write_echo`; it switches no read off and feeds no health, gate or decision.
  The writes are every write the hub itself sends, taken where every request of the hub leaves, at the clients of S0's exits (`agent_hub.github_calls.counted`), known by what their request and GitHub's answer name (`agent_hub.github_echo.classify`).
  An answer its caller reads as a stream (the provider of "DFX Agent" and the reader App) is not read by the echo: the write waits, tied weakly to the answer, until the caller has read the body and hands it over, so nothing is buffered and the caller receives the same bytes; a streamed answer never read to its end leaves its write uncounted.
  A session's write runs on a device, and its parameters and result travel sealed, so the hub cannot know its object: those writes are not measured, and the cases of section 5.2 they would show stay bounded by the reader's reconciliation of ADR-1137 as before.
  A write and a delivery are matched by what both name: a comment by the ID of GitHub's answer, a label by its name and action, and a text change by the change its body makes (a label delivery only when it carried labels, never a merge's `closed`).
  A merge matches by the number with `merged`, Ready and draft by the node, and a ref by the ref and the commit it was set to.
  A status matches by its ID (else its commit and context), a check run by its ID (else its commit and name), a dispatch by the workflow and branch of a run of the event `workflow_dispatch`, and a re-run or cancel by the run and its action.
  A label's name is compared without its case, as GitHub matches labels; a write is read from its request's raw path, and the parts that may hold an encoded character, a label's and a ref's name, are decoded exactly once; a comment whose answer names no ID falls back to its issue's number.
  A delivery settles a write only when its `sender` is the account the write's exit writes as, so another account's action on the same object settles nothing.
  The hub learns that actor from answers it gets anyway, without a request of its own: the verification's `GET /app` names the App's slug, whose bot `<slug>[bot]` is the actor of the exit `dfx_app`, and a comment's `user` or a status's `creator` in a write's answer names the actor of the exit that wrote it.
  The sender is not compared in exactly three cases, the first a write of an exit that answered none of these since the hub started: today the merge writer's merges and merge queue mutations (a merge's `closed` with `merged` comes once per pull request) and the writes of `dfx_app` before its first verification.
  The second is a delivery without a `sender`, and the third a cancel of a run, whose echo, the run `completed` as `cancelled`, may name the run's starter as its sender.
  A delivery that waits for its write's answer waits beside the deliveries of other senders with the same key, so another account's delivery never pushes the own one out.
  What S1b does not verify yet: that the echo's sender is the account that wrote, for every family (V13 of [webhook-facts.md](github-request-inventory/webhook-facts.md)).
  The deliveries are those the job `webhooks.relay` relays: the arrival is built inside the transaction of the relay's step from the payload the step parses anyway, guarded so that a failure is counted and the step goes on, and handed to the echo after the commit and after the step's reads went to the pull reader's queue; every call of the echo in the relay is guarded the same way.
  The time is that of the webhook route's store, so the relay's lag is not measured; a delivery settles, of the open writes sent before it was stored, the one sent first, and a second copy of a delivery (the same event, action, object and update through an `owner` and an `app` hook) settles nothing more.
  Each write counts once: `echoed` within 60 seconds, `late` within 300, `missing` after them, `unhooked` when its owner sent no delivery in a day, `unseen` when another hub process relayed deliveries this one did not see, and `none` for a Git object, the merge queue's mutations and every other write, which expect no echo.
  The 300 seconds are decided on the relay's frontier (its newest arrival, or a pass that found nothing more to hand on), so a relay that falls behind makes no write `missing`, while a hook that sends nothing does.
  A second hub process on the same database is handled either way: the echo keeps the `seq` it relayed last, and when the next one does not follow it, every open write sent before that delivery is decided `unseen`, never `missing`.
  A pass that finds nothing more to hand on compares the relay's position, which the relay's one read of its next delivery returns as well (`store.NEXT_RAW`), with that `seq`: a position past it decides every open write `unseen` too, with no statement added.
  The owners counted as hooked are those of the deliveries this process relayed since its start, with nothing read for them: a write to a hooked owner that sent nothing since the hub started, or nothing for more than a day, counts `unhooked`.
  Everything is held in the hub process (no table, no statement, no route), at most 10 000 open writes.
  The job `storage.textfile` writes `agent_hub_github_echo_writes_total{exit,family,outcome}`, the histogram `agent_hub_github_echo_seconds{family}`, the overdue writes per family `agent_hub_github_echo_overdue{family}` and the echo's failures `agent_hub_github_echo_failures_total{stage}`, every series from zero while the switch is on.
  The queries of the measurement: echoes missing per day `sum by (family) (increase(agent_hub_github_echo_writes_total{outcome="missing"}[1d]))`, and the time of an echo `histogram_quantile(0.99, sum by (family, le) (rate(agent_hub_github_echo_seconds_bucket[1d])))`.
  What it does not tell apart: a write that changes nothing (a label held already, a pull request ready already) expects an echo all the same and counts `missing`; a restart of the hub drops the open writes uncounted.
  No alarm comes with it: a later package that takes a state from the echo instead of a read raises its alarm from these figures.
- Built on 2026-12-23 by #2187: S1c, the redelivery, behind a switch of its own, `github_delivery_redelivery`.
  The job `deliveryledger.compare` asks GitHub to send each missing delivery again in a pass whose walk ended and with no import of the hook pending (`POST /app/hook/deliveries/{id}/attempts` with the App's JWT, through S0's exits E2 and E3), and the gap closes `stored` when the delivery arrives.
  Amended on 2026-12-23 (#2187, Review 1 and Review 2): the write path below replaces the first round's bounds per hook.
  The bounds are per identity GitHub counts the asks against, decided against its secondary limits for content writes (80 a minute, 500 an hour per identity, shared with the identity's other writes).
  The App's JWT writes nothing else that counts: at most 4 a run of the job and 240 in the estimated rolling hour.
  The hour is kept in `hub.gh_redelivery_budget`, this hour and the hour before; the estimated rolling hour is this hour and the share of the hour before still inside it, rounded up.
  The estimate counts the hour before's asks as if they were spread evenly, so a real 60 minutes can hold more than 240 (`redelivery.py`'s module docstring).
  At one run of the job every 30 seconds the worst case is 360 in 60 minutes (1.5 x 240): 240 from minute 30 to 60 of an hour, then 120 in the first half of the next.
  However close the passes come, 60 minutes hold fewer than 480 (2 x 240); both figures stay below GitHub's 500 an hour.
  So section 5.2's 90 seconds hold for the first 4 missing deliveries of an App's webhook in a pass: asked in the pass that lists them and closed by the next, 30 seconds after the listing, which the test asserts.
  A burst of `n` takes `ceil(n / 4)` passes while the hour has room, 240 in the first half hour and 240 an hour after, so the 2 000 the walk still redelivers take about 8.3 hours, and a burst of 5 000 is an import (above `MAX_MISSING`), never 5 000 redeliveries.
  Each ask is counted before its request in one lease-checked transaction (the gap's ask and the identity's hour) and its answer recorded after; an ask whose answer was never recorded is recorded `unrecorded` by the next pass.
  A refusal is never asked again in the next pass: an answer of the gap (`202` without arrival, another `4XX`, no answer) waits 2 minutes, 15 minutes, 2 hours and 12 hours, at most 5 asks a gap over about 14.3 hours of GitHub's three days, and then the gap stays open, never due again, until it expires or a person redelivers it.
  `404` and `422` (GitHub cannot send it again) close it `expired`; `401`, a `403` that is no rate limit, a rate limit and `5XX` are the hook's: they spend no ask of the gap and hold the hook's asks until GitHub's `Retry-After` or reset, else 5 minutes doubling up to an hour.
  The hub asks only while GitHub names its public webhook address for the App's webhook (`GET /app/hook/config`, once an hour); otherwise the hook shows `foreign_address`.
  A failed read of the address counts as that hour's read, and nothing is asked until a later read finds the hub's address.
  A read that a busy provider or the source's own hold kept from leaving sent no request and is no read: the next pass reads again.
  A `signature` gap is asked only once a later delivery of its hook, stored by the hub, was listed as accepted (GitHub signs the redelivery with the hook's current secret), and asked again only after another one; a gap of S1a's version has no attempt ID and is never asked.
  Every answer is recorded in `hub.gh_redelivery`; the step runs after the comparison and the closing and is guarded, so its failure never stops the comparison.
  S1b's echo sees the request at the exits and takes it as no write of a repository: the redelivery's echo is the delivery itself, measured as `agent_hub_github_redelivery_seconds` (from the listing to the stored redelivery, the measurement of this section).
  Beside it come `agent_hub_github_redeliveries_total{outcome}` and the alarms `agent-hub-github-redelivery-refused` (GitHub refused) and `agent-hub-github-redelivery-failing` (no answer of GitHub).
  S1c builds nothing of O-3's path for the owners' webhooks: their list and redelivery need the organization permission "Webhooks" at write, the credential of an exception from E-62 and KM-36 that is not granted.
  S1c is built against the double; no run of its tests that need the hub's PostgreSQL is recorded for the final state of this change, and the one earlier run of the timing file on another commit is no evidence for it (`hub-call-inventory/F-PR2187.md`).
  Its tests (`tests/platform/hub/monitoring/test_delivery_redelivery.py`, `test_delivery_ledger_timing.py`) need the hub's PostgreSQL and are heavy test runs of the suite `platform-runner`, which run in no workflow ([ADR-4554](adr/4554-no-workflow-runs-a-heavy-suite.md)); only such a run would show that S1c works against the double.
  On GitHub's real hook it can be seen only after the release: the answer to a redelivery of the App's webhook and `GET /app/hook/config`.
- Amended on 2026-12-31 (#4715): a gap no longer stays open after its last ask.
  15 minutes later the job reads the delivery with its content (`GET /app/hook/deliveries/{id}`) and stores it through the route's checks, or closes its gap ([ADR-2032](adr/2032-webhook-deliveries-replace-github-reads.md), amendment of that day).
  The reads count in the same 4 a pass and 240 an hour as the asks, so the ledger's most requests stay the same; normally it is one read per delivery five redeliveries did not bring.
  A gap also closes `settled` once GitHub lists a later attempt the route refused with `400`, `403` or `413`.
  Its tests are `tests/platform/hub/monitoring/test_delivery_reserve.py`.

### S2: hook kinds and every event

- Changes: W2 of ADR-1937 (`owner` and `app` hooks, the owner check replaced by the App's installations for an `app` hook) and the runbook of the steps of section 7.
- Tests: a delivery of an App hook for an owner without an own hook is stored; a delivery signed with an `owner` hook for another owner stays refused.
- Measurement after the release: `hub.github_delivery_count` shows no refusal with the reason `owner` for an installed owner.
- Removes: nothing.
- Switch: `github_hook_kinds`.
- Built on 2026-12-22 (#2092): the App's installations are those that a public organization of the platform chose for the App (`hub.github_app`), looked up after the signature verified, in the first statement of the transaction that stores the delivery (with the order's lock), so a stored delivery keeps its 10 statements, nothing of a forged one is parsed, and the route makes no request to GitHub.
  That choice is unverified (Review 1 of #2092); until S5, an `app` hook's deliveries are stored for the mirror's later projection and replay and fed to the platform devices' sealed feed, but never handed to the pull reader (`agent_hub.webhooks.relay.APP_HOOK_HANDOFF`), so with S2 alone the deliveries of owners without a hook of their own feed no reader.
  The kind is the column `hub.github_hook.kind` (with `app_id` for an `app` hook), which S1's job can filter on; the runbook is section 2.4 of [hub-operation.md](runbooks/hub-operation.md).
- Measurement amended on 2026-12-22 (#2092): an `app` hook's delivery without a bound installation (or without one at all, like `github_app_authorization`) is counted with a reason of its own, `installation`, and the App webhook's `ping` is accepted by its `hook.app_id`.
  So `hub.github_delivery_count` can reach no refusal with the reason `owner` for an installed and bound owner, and `installation` counts what no public organization bound.
- Amended on 2026-12-23: decision O-3 is yes (section 10), so the steps of section 7 include the organization permissions Members and Administration at read and Webhooks at write.
  "Webhooks" at write is the credential of the exception from E-62 and KM-36, which stays open until KONZEPT E-62 names it; it is not set before then.
  Amended on 2026-12-23: the activation pull request #2185 is merged; the switch is `github_hook_kinds` in `src/agent_hub/features.json`, a running hub reports its value in `features` of `GET /v1/config`, and runbook section 2.4 says what waits for it.

### S3: the projector and the pull request part of the mirror

- Changes: the projector, `gh_projection`, `gh_sync_reason`, `gh_table_scope`, the owner mapping, and the tables for repositories, pull requests, pull events, comments, reviews, threads, labels, issues and A38 review records; the import of section 4.6 with the timeline of every open pull request.
- Tests: the fixtures in every order and over both hook kinds; the import during deliveries; the timing of the projector's statements at production-like volume.
- Compared: against `hub.core_pull`, `hub.core_review` and the anchor's query for every listed repository; shown on the operator's page.
- Measurement after the release: differences per day by cause; the projector's lag.
- Removes: nothing; the mirror is used for nothing yet.
- Switch: `github_mirror`.
- Amended on 2026-12-22: S3 is built in three pull requests, each behind `github_mirror`.
  S3a (#2110): the projector, its position (`gh_position`), `gh_sync_reason`, the tables of repositories, pull requests, pull events, labels, comments and A38 review records from deliveries, the comparison with `hub.core_pull` and `hub.core_review` counted by cause (`gh_compare`, `gh_count`), and the figures in the textfile.
  Amended on 2026-12-23 (#2110): S3a projects every hooked owner's deliveries, as O-2 recommended and the owner decided yes on 2026-12-23; the mirror is compared only, and nothing is served from it before S3b binds each row to the owner whose hook may speak for it (the limit of section 4.1, a precondition of the build).
  S3b: reviews, review comments, review threads and issues, and the owner mapping of section 4.5 with the route of an organization's administrator that creates it.
  S3c: the import of section 4.6 with the timeline of every open pull request and `gh_table_scope`, paced in the background lane and counted by S0's counter.
  Amended on 2026-12-23 (#2243): S3b is built in two pull requests; the binding is the precondition of every later reader.
  S3b (#2243): the binding of section 4.1 and the owner mapping of section 4.5 with its routes, behind the switch `github_owner_map`; S3b-2: the tables of reviews, review comments, review threads and issues, each written bound to its owner like every other row.
  Amended on 2026-12-24 (#2258): S3b-2 keeps only what a reader of the hub reads of today, behind `github_mirror`: `gh_review`, an ordinary review with its author, state, commit and submission time, and `gh_review_thread`, a review thread by the ID of its first comment with its resolution.
  A review comment is kept only as the thread it names; its text, its line and issues are left out until a package names a reader of them.
  A review's facts follow the order rules of S3a by the submission time, and a dismissal is final, as a deletion is.
  A thread payload carries no time of its resolution, so a thread's facts are merged in one statement that ends in the same row in every order: no resolution while no thread event named one, the one state every thread event named, `conflict` once two named different states.
  Only `resolved` tells a resolved thread; no row, no resolution, `unresolved` and `conflict` block, and a thread's reason is never closed by a later fact.
  The hooks the hub creates do not subscribe `pull_request_review_thread` (`agent_hub.webhooks.deliveries.EVENTS`); until a package adds it, the threads hold a resolution only from the deliveries of a hook that sends it.
  While the switch `records_decide` is on, the comparison skips the review records of a listed and coordinated repository, whose reviews come from the records; an old result of such a row and its share of the running totals stay as they were.
- Amended on 2026-12-22 (S3a, #2110): the anchor's query does not exist before S7, so S3a compares with the rows the pull reader of today writes from its reconciliation and its reads after deliveries; their `written_by` says which.
  The causes of S3a are `repository_unknown`, `not_projected` (no delivery of the object since the hook; the import of S3c brings them), `mirror_behind`, `core_behind`, `projection` and, for a review record, `ended`.
  Amended on 2026-12-23 (#2110): a difference of a row whose object has an open reason `tie` has the cause `tie` of its own, so a known tie is not counted as a defect of a projection.
  S1's list of deliveries tells `delivery_missing` from `delivery_late` once both are on `develop`.
- Amended on 2026-12-22 (S3a, #2110): the operator page `GET /v1/platform/github-mirror` is S1's (#2090); whichever of the two pull requests merges second adds the mirror's figures there (`agent_hub.ghmirror.figures.Figures.as_dict`), until then they are in the textfile.
  Amended on 2026-12-23 (#2110): #2090 merged first, so #2110 adds them: the route answers them as `mirror` while `github_mirror` is on, and leaves the key out while it is off (03-api.md section 4.17).
  Amended on 2026-12-23 (#2110, after Review 1): no figure counts rows that grow with the data; the route and the textfile read running totals (`hub.gh_total`, at most 303 rows) that the statements writing `gh_count`, `gh_compare` and the reasons move in the same statement, and `agent-hub ghmirror totals` checks them against the rows.
  Amended on 2026-12-23 (#2256, S4): the bound is `totals.ROWS_MAX`, 321 rows since S4 adds three tables of ties and three kinds of reasons.
- Amended on 2026-12-23: with decision O-2 (section 10), the owner mapping of S3b gives every member of the mapped platform organization the facts of every repository whose deliveries the hub stores (section 4.5).
  It changes no order of this package: nothing is served from the mirror before S3b binds each row to the owner whose hook may speak for it (the line of #2110 above), and no reader moves before seven clean days of comparison (ADR section 3.7).

### S4: checks, statuses, workflow runs and jobs

- Changes: `gh_check_suite`, `gh_check_run`, `gh_status`, `gh_workflow_run`, `gh_workflow_job`, and the derived CI state of a head.
- Tests: the rank rules, a re-run with a new attempt, a fork's check without a pull request, the two hook kinds with their different actions.
- Compared: against `hub.core_check`, the rollup of the anchor's query and the check lists the merge facts read, with `filter=latest` and `filter=all`; the sender of a status against its creator.
- Measurement after the release: differences per day by cause, and the answers to V1, V4 and V5 of [webhook-facts.md](github-request-inventory/webhook-facts.md) from the stored deliveries.
- Removes: nothing.
- Switch: `github_mirror_checks_model`.
- Built on 2026-12-23 by #2256 (`agent_hub.ghmirror.checks`, `.checkstore`, `.ci`, hub migration `20261223164829_github_mirror_checks`): `gh_check_run`, `gh_status` and `gh_workflow_run`, filled by S3a's projector while `github_mirror` and `github_mirror_checks_model` are on.
- Amended on 2026-12-23 (#2256): only the fields the hub's readers read today are kept; `gh_check_suite`, `gh_workflow_job` and a table of the derived state are not built, since no reader of the hub reads them.
- Amended on 2026-12-23 (#2256): a consumer reads a head's checks through `agent_hub.ghmirror.ci.head_checks`, which derives the pull reader's own rollup and answers `unknown` while the data is missing or not current; `unknown` never counts as green (E-93).
- Amended on 2026-12-23 (#2256): a status is written once, keyed by its ID, and a copy of a status already held is nothing whenever it arrived; a workflow run keeps one row per attempt, keyed by its ID and attempt, so the check suite of every attempt finds its workflow file, and a consumer reads each run at its newest attempt.
- Amended on 2026-12-23 (#2256): "the latest check run of a name" is the pull reader's rule (`agent_hub.pulls.derive.counted_results`): a newer run supersedes an older one of the same name in the same workflow or where either run's workflow is unknown (empty), the workflow being the file of the run's check suite in `gh_workflow_run`.
- Amended on 2026-12-23 (#2256): a GitHub Actions run whose workflow run the mirror does not hold makes its commit `unknown`, and a failed delivery of S4's events makes only the commit its payload names `unknown`: its open reason until a newer fact closes it, its closed record for good where its object ID cannot be read.
- Amended on 2026-12-23 (#2256): not covered is a failed delivery whose body is no JSON object or whose payload names no readable commit or repository ID; it makes no head `unknown`, and the first consumer that gates on `head_checks` lists this gap in KONZEPT part D (E-93 point 9).
- Amended on 2026-12-23 (#2256): deliveries stored while the switch was off are projected by a rebuild of the mirror with the switch on (`agent-hub ghmirror rebuild`); until then `head_checks` answers `unknown` with the reason `not_projected`, and a rebuild with the switch off leaves S4's tables as they are.
- Amended on 2026-12-23 (#2256): a replay from the first stored delivery counts as projected only when the rebuild's clearing emptied S4's tables, that is ran to its end with the switch on (`gh_position.checks_cleared`); such a replay also records a delivery whose object ID cannot be read with the commit it names, once.
- Amended on 2026-12-23 (#2318): S4's comparison is not built, by the owner's decision of 2026-12-23 to drop the comparison phase of S4.
  The lines "Compared" and "Measurement after the release" above are therefore not built for S4.
  There is no comparison with `hub.core_check`, none of the rollup with the anchor's query, and none of the merge facts' check lists with `filter=latest` and `filter=all`.
  There is no comparison of a status's sender with its creator.
  There are no differences per day by cause, no clean days of comparison (ADR section 3.7) and no answers to V1, V4 and V5 of [webhook-facts.md](github-request-inventory/webhook-facts.md).
  What gates the use of S4's answers, now that the comparison of ADR section 3.7 is not built for S4, is not decided here; it is left to the plan's amendment (task #2596) or to the owner.
- Amended on 2026-12-23 (#2318): `head_checks` reads the projector's position before and after a commit's rows and answers `unknown` with the reason `moved` when the position changed visibly between the two reads.
  Under READ COMMITTED each statement reads a snapshot of its own, so a step of the projector committed between the reads is seen by the last read.
  A caller already in a REPEATABLE READ transaction reads one snapshot, so its answer is of one state, without detecting a later commit.
  This change must be on develop before any reader uses `head_checks`.

### S5: refs, commits, installations

- Changes: `gh_ref`, `gh_commit`, `gh_ref_commit`, `gh_installation`, `gh_installation_repo`, `gh_owner`, and the derivation of "behind" and "ahead" from the commit lists.
- Tests: the chain with a missing link, a forced push, a deleted and recreated ref, a list at the cap, the empty array of cap 19.
- Compared: branch heads against the anchor; "contains its base's tip" against a compare of GitHub (`compare/{base}...{head}`; the keeper's compare it was planned against left with ADR-1316 P9a, #1965); the installation's repositories against the 300-second read.
- Measurement after the release: the share of pull requests for which the lists decide "contains its base's tip", and the differences per day by cause.
- Removes, after its comparison and behind a second switch: the rows the parts assign to S5, which are the 300-second reads of the installed repositories and the hourly read of the App's events on every device; one read an hour stays with the hub.
- Switch: `github_mirror_refs` for the tables, `github_mirror_installations` for the removal.
- Added on 2026-12-22 (#2092, Review 1): S5 also replaces S2's self-declared binding of an `app` hook's installations (`hub.github_app.installation_id`, an organization admin's unverified choice) by GitHub's own installation facts in `gh_installation`.
  Only then it lifts `agent_hub.webhooks.relay.APP_HOOK_HANDOFF`, with its tests, so an `app` hook's deliveries reach the pull reader; until then they are stored for the projection and replay, not read.

### S6: the reads by key and by event

- Changes: `gh_pull_merge`, `gh_pull_files`, `gh_pull_commits`, `gh_compare`, `gh_file_fact`, `gh_rule`, `gh_permission`; the synchronizer's reads of section 4.3 with their own budget kind, their pacing, the confirming read and the waited heads.
- Tests: one read per pair and per key under repeated consumers; no read started by a consumer's call except those of O-8 and O-9; the retries of an unknown answer; a rule file read only when a push names it; no patch and no file content in any row.
- Compared: whether a pull request can be merged against the reader's answer, the files, commits and comparisons against the merge facts' reads.
- Measurement after the release: the synchronizer's requests per hour by kind from S0's counter, against the formula of section 6.
- Removes: nothing by itself; the rows the parts assign to S6 are call sites whose read becomes a kept read, and they switch to the kept answers with the package of their consumer, S8 to S11.
- Switch: `github_mirror_reads`, which stops every read of this package without stopping the projector.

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
- Removes: the requests of every row the parts assign to S8 and of the hub's rows assigned to S6, which are H-12 to H-63 and the build's head and compare reads B-085 and B-086; where a row's verdict is (b) or (c), the fact is read once by S6's synchronizer instead of by every build.
- Switch: one per consumer, `github_mirror_facts`, `github_mirror_release`, `github_mirror_merge`.

### S9: session operations read the mirror

- Changes: the device routes of section 4.4 for pull requests in full, lists, issues, reviews, commits and the guard's facts; the own-write rule; the fact reads inside writing operations use them.
- Tests: each operation's result is equal from the mirror and from the double's API, field by field; a read right after an own write returns the written state.
- Compared: at the hub; the device reports the answer it read at GitHub with its operation's result, the hub compares it with the mirror's answer and counts the differences; the operation answers from GitHub until the comparison passed.
- Measurement after the release: `agent_runner_github_requests_total` by type, expected to lose the fact endpoints.
- Removes: the fact reads of every row [runner-operations.md](github-request-inventory/runner-operations.md) assigns to S9, and of its rows assigned to S6, with a verdict (a), (b) or (c) by key or by event; the direct reads of O-8, the content, the tokens and the writes stay.
- Stays as the fallback until O-4 is decided: the direct read for a fact that is not current, for an incomplete table and for a text no delivery holds.
- Switch: `github_mirror_sessions`.
- Amended on 2026-12-23 (S9a, #2255): the read interface is settled once, before any route is built, in [session-reads.md](github-request-inventory/session-reads.md); S9 is built in the slices S9a (that page) and S9b to S9e, each after the packages whose tables it serves.
  Every slice that builds a route waits for S5, and beyond it S9b waits for S3c and S6, S9c for S3b-2 and S3c and S9e for S4; a slice bundles routes for building only, and each route has a switch of its own.
- Amended on 2026-12-23 (S9a, #2255): the read routes are one per kind of read, not one per operation type, because the same fact read stands in several operation types (R-027, R-106 and R-119 all read `GET /repos/{r}/pulls/{n}`); each route names the operation types and rows it serves.
  The kinds are a pull request, the comments, a list of pull requests, an issue, a list of issues, the reviews, a commit, a run and the runs of a head.
- Amended on 2026-12-23 (S9a, #2255): the contracts of the planned read routes enter `contracts/api/` with the slice that builds each route, since every row of `contracts/api/INDEX.json` names a built route; until then their fields and sources are those of session-reads.md section 2.
- Amended on 2026-12-23 (S9a, #2255): S9 has no comparison phase; the line "Compared" above is not built, and a route answers from the mirror only while its facts are current and its table is complete for the repository, else `kept` false, and the operation reads GitHub (session-reads.md section 1).
- Amended on 2026-12-23 (S9a, #2255): the fact reads inside writing operations, which the line "Changes" names, stay reads at GitHub; the routes serve only operations that write nothing on GitHub (session-reads.md section 2).
- Amended on 2026-12-26 (#3054): S9b (a pull request and the comments of one) and S9c (its reviews) are built without a switch and without S5 and S3c's import; [session-reads.md](github-request-inventory/session-reads.md), status, says what proves access, completeness and currency instead.
- Amended on 2026-12-26 (#3054): S9e, the checks of `github.get_checks` with its wait and the runs of `github.get_job_logs`, is built the same way; both witnesses must name the same state and counts, which is what gates the use of S4's answers.
- Amended on 2026-12-26 (#3054): the list of open pull requests by their creation of `github.list_pull_requests` (R-074) is answered from the hub too; ended ones and any other order stay at GitHub.
  Of S10, B-056 and B-057 are not sent while the hub offers the start of checks as an action, and a missing file costs the CI controller no repeated `404` ([runner-background.md](github-request-inventory/runner-background.md), notes 21 and 22).
- Amended on 2026-12-26 (#3054): of S11, B-003, B-019 and B-020 send none for a text the hub judged itself, and B-034 is sent once per repository, identity and outcome round ([runner-background.md](github-request-inventory/runner-background.md), notes 19 and 20).
- Amended on 2026-12-26 (#3054): a facts build takes a pull request's files from the comparison of its base and head SHA, once per pair (H-16, H-33, H-46), and a missing file costs no repeated `404` (H-18, H-19, H-36, H-45, H-50).
  The checks of a draft's head come from the mirror while it is current (H-20 to H-24, H-26, H-29, H-30); a pull request that may merge, and the merge commit, are read from GitHub.
- Amended on 2026-12-24 (S9a, #2255): the one switch `github_mirror_sessions` of the line "Switch" above is replaced by one switch per read route, so each replacement is switched on and off alone (session-reads.md sections 2 and 4).
  The planned switches are `github_mirror_read_pull`, `github_mirror_read_comments`, `github_mirror_read_pulls`, `github_mirror_read_issue`, `github_mirror_read_issues`, `github_mirror_read_reviews`, `github_mirror_read_commit`, `github_mirror_read_run` and `github_mirror_read_runs`.
- Amended on 2026-12-24 (S9a, #2255): S5 is a prerequisite of every read route, since only GitHub's own installation facts prove that the operation's installation holds the repository and the permission of the read.
  Without those proofs a route answers `kept` false with the reason `access` and returns no fact (session-reads.md section 1).
  S5 keeps an installation's permissions and its suspension for that proof, which its lines above do not name yet.
- Amended on 2026-12-24 (S9a, #2255): of the rows assigned to S6 that the line "Removes" above names, the commit list of `github.list_commits` (R-093) gets no route in S9b to S9e.
  It stays a read at GitHub until an amendment of session-reads.md plans its route and switch on the list S6 keeps.

### S10: waiting for checks and the CI controller

- Changes: `github.get_checks` with `wait_seconds` is answered and ended by the mirror; the CI controller's inputs (open heads, Review 1 comments, commands, gate runs, rule files, migration series, release heads) come from the mirror.
- Tests: the load figure of ADR-798 A1.8 with zero counted requests; every poll step's decision equal from the mirror and from the poll.
- Compared: at the hub; the controller decides from its poll and reports each decision, and the hub computes the same decision from the mirror and counts the differences.
- Measurement after the release: the installation's read lane, expected to lose about 1 700 requests an hour.
- Removes: the reads of every row the parts assign to S10 (the CI controller's poll steps B-054 to B-078 except content and writes, and the rows of `github.get_checks`), and the wait's fallback poll per session, which the one read of the waited heads replaces if O-9 is decided so.
- Switch: `github_mirror_checks`, `github_mirror_ci`; this reverses the decision "no webhook" of 2026-11-30 for the controller.

### S11: the device's rounds end

- Changes: the conflict watch, the moved-target check, the outcomes and the obligations take their state from the hub, as P3, P8 and P9b plan (the keeper is gone since P9a, #1965); this package removes what those leave: the batches, the device's cache events and the device feed.
- Status of P8 on 2026-12-23: its first slice (#2178) compares the hub's own outcome of every covered link with the booked one (switch `pr_outcomes_compare`); its second slice (#2242) books it behind the switch `pr_outcomes_book`, with the device's report as the fallback.
- Status of 2026-12-23 (#2262, switch `rounds_from_hub`): the outcome round takes a covered link's merge, or a recent open state, from the `pull` the hub serves the conflict watch (`ended_at` with `served_until`, only from a reader's row at most `FRESH_S` = 120 s old) instead of B-032.
  A close is read at GitHub as before, and B-033 to B-035 and every uncovered link stay as they are.
- Beyond what #2262 takes from the hub, the device's reads B-032 and B-033 stay until the device code is removed, since the device still reports every link and the booking of #2242 reads nothing at GitHub.
- Status of 2026-12-24 (#2495, switch `pr_outcomes_book`): a link the hub covers - its assignment names `covered` - is never read for B-032, a close and a link that left the assignment included; with nothing current the device logs `hub_not_current` and reads nothing; a link still assigned whose reader's state is no longer served is read again, unless the hub named its merge.
  The review facts of a covered merge (B-035) take its head and base from the hub, with no read of the pull request, and the head, base and rule of the base are read once per merged head for every link; Review 1 and Review 2 of the comments are read again only while the hub asks, and while the review records decide not at all.
  An uncovered link (a repository outside the coordinated core list, a link watched on another device than the one that opened it) is read as before.
- Status since #2610: a covered link the assignment no longer names is read again for B-032 (at most one read per `RECHECK`), unless the hub named its merge, and the device logs `pr_outcome_uncovered` once; a merge that left the assignment stays unread.
- Status of 2026-12-26 (#3032): an uncovered link of a core repository is asked of the hub by its name before B-032 and B-033 (`GET /v1/device/core-pulls/{owner}/{name}/{number}`, the field `ended_at`), and only an answer that is not `kept` is read at GitHub.
  A due title and text is read with REST (B-003) only when no query of the round answered it, no longer because GitHub computes the merge state.
  Measured before it, in the hour 19:00 UTC of 2026-12-26: `outcomes` 244 counted `core` requests, 125 of them `GET pulls/*`, and `keeper` 185; the saving is at most those 125 plus the `GET pulls/*` part of `keeper`, whose split was not measured for that hour.
- Tests: the allow-lists of `tests/platform/runner_coordination/` shrink; a conflict and a moved base reach their sessions within seconds in the end-to-end suite.
- Measurement after the release: the background lanes of section 0, expected at F1 for `core` and 0 for `graphql`.
- Removes: the reads of every row the parts assign to S11 (B-001 to B-048 and R-032) except the content of a real merge; the reads for repositories outside the anchor's scope stay.
- Stays: `GET /v1/device/github-events` and the hint `github_events`, as long as the hub admits a runner version that ends a wait or a kept answer by them; their removal is a clean-up of its own after that.
- Switch: `github_mirror_rounds`, so the rounds can return to their reads alone.

### S12: one model

- Changes: the read routes of section 4.4 read the mirror instead of `hub.core_*`; the anchor goes to 900 seconds for a healthy owner if O-1 is decided so.
- Tests: the read routes' timing tests on the mirror at production-like volume; every route's answer equal from both sources.
- Compared: `hub.core_*` is written from the mirror since S7, so the proof is the anchor: each route's answer from the mirror is compared with the anchor's answer from GitHub for the same pull requests before the switch.
- Measurement after the release: the hub's GraphQL points per hour from S0's counter, against the two columns of section 6.2.
- Removes: nothing at once; `hub.core_*` keeps its rows (E-66) and stops being written one release after seven clean days, and the comparison code of the earlier packages goes with it.
- Switch: `github_mirror_pulls` for the routes; the anchor's interval is one setting of its own.

### Order and dependencies

- S0 first: without it no saving can be confirmed.
- S1 and S2 before any use of the mirror: they are the proof of completeness and the arrival of every event.
- S3 to S6 build the mirror in comparison; only S5 removes reads, the installation reads, behind its own second switch.
- S7 to S11 each switch one group of consumers and can go in any order after S6; the order above takes first what needs no device release (S7, S8), then the sessions, then the rounds.
- The largest savings (the background rounds in S11, the CI poll in S10) come last, because they need every part of the mirror; the order does not take the largest saving first.
- Every package from S1 on has a switch of its own, so each is rolled back alone by one line; a package that only adds a table is rolled back by its switch too, and its table stays (E-66).
- S0 is a measurement without a switch and is rolled back by a revert.
- Amended on 2026-12-24 (#2403): the order above is replaced by the order below, which follows the measured counts (ADR section 9).
  Measured on 2026-12-24 from 00:00 to 04:00 UTC, the counted requests of the organization's installation: `core` 17 847, `graphql` 3 626.
  `core` by consumer: outcomes 3 290, `github.commit` 2 560, `keeper` 2 454, `comment` 1 431, `get_pull_request` 1 381, `push` 1 041, `update_pull_request` 1 025, `get_checks` 910, `get_issue` 795, `bundle` 738, `merge_base` 678, `checkout` 601, `get_job_logs` 499.
  `keeper` by endpoint: `GET pulls/*` 1 902, `pulls/*/files` 286, `*/*` 119, `git/ref/heads/*` 91.
  outcomes by endpoint: `GET pulls/*` 1 114, `*/*/*` 706, `compare/*` 487, `issues/*/comments` 269, `pulls/*/files` 259, `commits/*` 147, `repos/{r}` 142, `*/*` 130.
  `github.commit` by endpoint: `POST commits` 531, `blobs` 517, `trees` 489, `GET trees/*` 465, `ref/heads/*` 290, `ref/heads/*/*` 226; `github.push`: `GET compare/*` 517, `PATCH refs` 517.
  Each figure below is derived from these counts as the most `core` requests an hour a step removes; a step that relieves only `graphql` is not built for now, because the bottleneck is `core`.
  Ending with the records, in no package of this plan: the review facts of merged pull requests (B-035, R-061), about 390, (487 + 269 + 259 + 147 + 130 + 269) / 4, one pull request read per merged pull taken from its 269 comment reads.

  1. The conflict watch reads the title and text the hub asks for from the round's query (#2442, merged), `core`: at most about 498, (1 902 + 91) / 4, an upper bound until the split by caller is measured.
  2. The outcome rounds' state from the hub (switch `rounds_from_hub`, B-032), `core`: about 144, (1 114 - 2 x 269) / 4; the code caps it at 240 per device.
  3. The first read of `github.update_pull_request` from the hub's facts (switch `hub_pull_facts`), `core`: at most about 128, 1 025 / 2 / 4; it requires first the correction of the hub's hand-off after a push to a base branch, which marked the rows of the pull requests on that base as read without reading them (#2427).
  4. S11, the remaining device rounds, `core` and `graphql`: about 115 after step 1, (2 454 - 1 902 - 91) / 4, plus the reads of B-032 that step 2 leaves (a close, a link the hub does not serve, `watch.served_outcome`); it needs the whole mirror.

  - The ref read of `github.commit` (R-083) stays a read at GitHub, as every read of a writing operation (session-reads.md section 1).
  - S5 is a prerequisite before every S9 route; S6 is a prerequisite of S8 to S11 and removes nothing by itself; S8 and S10 are not built for now, and B-056 and B-057 stay with S10; S12 is not built, since it removes nothing at once.

  - Not built: the batched read of the merge state (#2385, closed without merge), because it saves only `graphql` requests and the full read H-11 it replaced makes only GraphQL requests.
  - Not built for now: S7, because the pull reader and its reconciliation (H-10, H-11) read only with GraphQL.
  - Not built: the installation scope from deliveries (#2251), deferred with the comparison drafts; of its rows, H-03, H-09 and R-025 count against the installation's `core`.
  - Not built, each with its reason in ADR section 9: the event-scoped watch rounds, `github.update_pull_request` without R-062 and `github.push` without R-090.
  - `github.commit` keeps the tree listing of its own commit up to GitHub's bound of 100 000 entries, so the next commit on it reads no parent listing R-085 (#2452), `core`: at most about 116, 465 / 4.
  - Not avoidable: the comparison R-090 of `github.push`, one per push (517 for 517), which also gives the verification of every pushed commit.
  - Proposal, not built: the hub's answer names the merged head, the base and the rule decision of a merged pull request of a core repository, at most about 170, (269 + 142 + 269) / 4, the reads of B-033 and B-034, which stay with the records.
  - Of S10 the moves of B-060 to B-065 and B-067 to B-070 are dropped and B-056 and B-057 stay; of S11 the move of B-035 is dropped; S12 has no row of the parts.
  - The concept adds one `PATCH` of the link line per created pull request and one dispatch per light workflow and head.

What the packages add before anything is removed:

- S1 adds 120 to 240 requests an hour per hook; for the App's hook they are sent with the App's JWT and are expected to count against the App's own identity, not against the installation whose `core` window runs low today.
  Amended on 2026-12-22 (Review 1 of #2090, the late margin of 600 seconds): 120 to 432 an hour per hook up to the measured peak, at most 1 560 while a walk catches up (13 pages a pass with a refused cursor), never below the App's budget floor (section 8, S1); S1a sends no redelivery.
  Amended on 2026-12-23 (#2187): S1c adds at most 4 redeliveries a pass and 240 in the estimated rolling hour per App, up to 360 in a real 60 minutes at a run every 30 seconds and always fewer than 480, only for deliveries found missing (section 8, S1).
  Amended on 2026-12-26 (#2887): while GitHub's answers name no remaining budget, the ledger's own bound of 2 040 requests an hour per identity stands in for the floor (section 8, S1).
  GitHub's pages do not state the cost of these endpoints (V9 of [webhook-facts.md](github-request-inventory/webhook-facts.md)), so S1 measures it on its first day.
- The anchor adds nothing before S7: until then the comparisons use the answers of the reconciliation that runs today.
- S3 adds the import, once per repository, paced in the background lane, which ADR-1051 holds back whenever the steps a person waits for need the budget.
- S6 adds about 490 `core` requests and about 690 points an hour at the measured pushes while its reads run beside the reads they will replace; they are background work as well and wait below the same floors.
- So until S7 the installation carries up to about 500 `core` requests an hour more than today, in the lane that yields first; if the comparison of S6 cannot keep up under those floors, S7 and S8 are released before S6's comparison of the device's consumers, because they free the hub's reads after deliveries.
- S9 to S11 change the runner; none raises the hub's minimum runner version, because a runner that still reads GitHub itself stays correct (ADR-1932).

## 9. Limits kept

- The webhook route keeps its 10 statements and its 55 to 70 ms; no package adds work to it.
  Amended on 2026-12-22: S0 adds one addition in memory after the route's commit (`webhooks.sizes`), no statement.
- The projector applies one delivery in one transaction with a fixed, small number of indexed statements per kind of event, which each package states and measures.
- A `push` is the exception: its commit rows are written 200 per statement for each of the two commit tables, so the largest `push` of 2 048 commits takes 22 such statements beside the fixed ones, each within the bound.
- At the measured peak of 6 417 deliveries an hour the projector applies 1.8 deliveries a second; the relay already walks the same rows at that pace.
- Every statement of the projector and of the synchronizer is timed as a job's statement and alarmed above the default maximum (`hub.statement`), and each package shows its timing at production-like volume.
  Amended on 2026-12-22: S1's job closes at most 50 gaps per statement and reads every gap by `hook` through a partial index of the open gaps (the plans asserted).
  At 250 000 open gaps of one hook, 4 000 open `failed` and `unstored` gaps of the same hook, 98 000 of 49 others and 500 000 closed ones, S1a's slowest statement took at most 4.1 ms and its route at most 7.2 ms in three runs on one core, measured on the code of commit 6855157a of #2090 (`hub-call-inventory/M-PR2090.md`).
  Amended on 2026-12-23 (#2187): with S1c's redelivery, its due gaps read through the partial index `gh_delivery_gap_due` and 500 000 recorded redeliveries.
  The figures of these statements are not measured for this head; `hub-call-inventory/F-PR2187.md` states their standing.
- No derived column is computed by a scan: each has an index on the key it is recomputed for, as `hub.core_pull (head_sha)` today.
- The Agent API routes of the mirror read by key or by a partial index over open rows, and each is measured with 50 repositories and 50 000 pull requests before it is used.
  Amended on 2026-12-23 (S3a, #2110): no route and no figure counts rows that grow with the data.
  The mirror's figures on `GET /v1/platform/github-mirror` are read from running totals (`hub.gh_total`, at most 303 rows, all read) that the statements writing `gh_count`, `gh_compare` and the reasons move in the same statement, and its position by key.
  Since S4 (#2256) the bound is `totals.ROWS_MAX`, 321 rows.
  The route is measured with 1 000 000 compared rows, 300 000 reasons and a year of counts.
- A text is never parsed out of a stored body inside a route that also answers facts; the text route of section 4.4 is bounded by bytes per page and measured by itself.
- A wait holds no request and no connection: it is a row, and the notice of the finished operation ends it.
- A replay of the stored deliveries runs into shadow tables, so it never delays the live projection and writes no history of overwritten rows.
  Amended on 2026-12-23 (S3a, #2110), because the code is the fact: the rebuild of S3a replays into the live tables, not into shadow tables (`agent_hub.ghmirror.rebuild`).
  It empties them in batches and replays every stored delivery up to the position it had, one transaction each within the default maximum of a statement; deliveries stored after its start wait for the replay's end - about six minutes at 160 000 stored deliveries - and the comparison pauses until then.
  It writes no history of overwritten rows (the tables are of the class `projection`); a replay beside the live tables, for a projector that reads more fields, stays the plan of section 4.1 for a later package.
- The frontend reads only these routes; no page and no live view calls GitHub.
- A replay needs the disk of one more copy of the tables it rebuilds; the table it replaces is kept under an archive name and no longer written, because the hub deletes nothing (E-66).
- Growth of the stored deliveries: the measured hour stored 6 417 rows; the bytes per day are figure F7.
- How many more rows every event and a second hook per owner bring is not known before S2 is released; S0's measurement of bytes per day and event shows it, and no figure is assumed here.
- Growth of the mirror: a row holds no text, and every write of an existing row adds one row to the history; the bytes per day of both are measured per table (`agent_hub_table_bytes`) from S3 on and are part of each package's measurement.
  Amended on 2026-12-23 (S3a, #2110): the tables written from deliveries keep no history (section 4.1, amendment of 2026-12-22): an overwrite replaces its row, and the growth is that of the rows themselves, of `gh_pull_event` and of `gh_sync_reason`, measured the same way.
- Bound: the alarm of W4 fires before the disk fills, and the operator sizes the disk from seven days of measured bytes, as ADR-1937 section 4.8 decided; the hub deletes nothing.
  Amended on 2026-12-22: the alarm is `agent-hub-github-deliveries-fill-disk` of S0 (#2065), beside `agent-hub-data-volume-warning` and `-critical`: it fires while the free bytes of the data volume last fewer than 30 days at the deliveries' bytes per day of the last six hours.

## 10. Open decisions of the owner

Amended on 2026-12-23: O-2 and O-3 are decided, both as recommended.
The other decisions stay open and keep their state "until decided".

- **O-1, the anchor's interval.**
  Until decided: 60 seconds, today's value.
  Recommended: 900 seconds for a healthy owner, but only after seven days in which the anchor found no difference that the signals and the confirming reads had not shown; 60 seconds otherwise.
  Reason: with O-9 a merge is confirmed by a read at most 60 seconds old, every fault the hub can observe returns the owner to today's reads, and the stretch saves about 1 700 points an hour.
  Without O-9 the anchor is the only bound, and it should stay at 60 seconds.
  The other choice: 60 seconds for good keeps today's bound for a fault no signal shows and costs those points; every other saving of the plan stays.
- **O-2, facts of every hooked repository in the clear, readable by the mapped organization.**
  Recommended: yes, for every repository whose deliveries the hub stores, readable by every member of the platform organization the owner is mapped to.
  Reason: the stored bodies hold more than the facts, in the clear, since the decision of 2026-12-21, and ADR-1137 section 8 already reads so for the core repositories.
  What it widens: a member then reads facts of a repository that GitHub itself would not show that person; it changes E-83 from the core repositories to every hooked repository.
  The other choice: the mirror serves only the core and overview repositories, and every session read of another repository stays a request to GitHub.
  Decided: yes, as recommended; E-83 carries a dated line of it.
  Amended on 2026-12-23 (S3a, #2110): the owner decided O-2 yes on 2026-12-23.
  The limit of section 4.1 stays a precondition of the build, not a decision: a delivery is authenticated by its hook's secret alone, so an owner who holds a hook's secret can send facts naming objects of another owner and the mirror takes them.
  Nothing is served from the mirror before S3b binds each row to the owner whose hook may speak for it, or a read verifies it; until then the mirror is only compared, behind the switch `github_mirror`, with the seven clean days of section 8 before a reader moves.
- **O-3, organization permissions for the App, and who sends a redelivery.**
  Recommended: yes: the permissions of section 7, among them "Webhooks" at write, so the hub lists and redelivers the deliveries of an organization webhook; the hub's own executor sends the redelivery.
  What it changes: ADR-1759 says no operation asks for an organization permission, administration, members or hooks, and ADR-1937 section 4.7 calls the organization-webhook credential a new exception to E-62 and KM-36; both are the owner's to decide here.
  The redelivery is a write at GitHub, which E-93 point 7 gives to a central executor; the job of S1 is that executor for webhooks, on the hub.
  Reason: without it only the App's own webhook is proven complete, and the six organization-only events have no proof.
  The other choice: the organization webhook stays a second path without a proof, and its six events are never current.
  Decided: yes, as recommended; the App "DFX Agent" gets the permissions of section 7, among them the organization permissions Members and Administration at read and Webhooks at write, and the hub's own executor sends the redelivery.
  O-3 is decided for the permissions of the App; the exception from E-62 and KM-36 which the permission "Webhooks" at write is (ADR-1937 section 7) is not granted by that and stays open until KONZEPT E-62 names it, and until then nothing that needs it is built; the App gets that permission only once KONZEPT E-62 names it.
  ADR-1759, ADR-1937 and `key-model.md` carry dated lines of it; the App's owner sets the permissions in the App's settings, each organization's owner accepts them, and they are verified afterwards (section 7, step 4).
- **O-4, the direct read of a session as the fallback.**
  Recommended: keep it until the comparison of S9 passed, then end it, as E-93 point 3 asks.
  For a repository outside the anchor's scope (section 5.4) the direct read stays until the anchor is widened to it; that is part of this decision.
  Reason: with the fallback a session never waits for the mirror; without it a fact that is not current makes the session wait with a reason.
  The other choice: keep the fallback for good, which leaves a read path beside the synchronizer.
- **O-5, the webhook of the reader App.**
  Recommended: deactivate it once the App "DFX Agent" delivers every event.
  Reason: it sends a third copy of every delivery, which costs disk and proves nothing more.
  The other choice: keep it as a third path.
- **O-6, a session under a person's account.**
  Recommended: its reads stay direct reads, as a named exception to E-93, until the mirror knows what an account may see.
  Reason: no delivery says which repositories a person's token reads, and answering such a session from the mirror could show it more than GitHub would.
  The other choice: such a session gets no fact of a repository at all, which stops its work, or the hub checks the account's access with a kept permission read per repository, which is a package of its own.
- **O-7, a table of texts.**
  Recommended: keep the texts of pull requests, comments, reviews and issues in a table of their own, written at projection and at import, protected like the stored deliveries.
  Reason: a text from before the hook is in no delivery, and taking a text out of a stored body of up to 1 MiB inside a request could not be shown to hold the bound of 100 ms of that time.
  What it changes: E-67 for these texts, beyond what E-94 changed for the deliveries, and the "not kept" list of ADR-1137 section 4.
  The other choice: every read that returns a text no delivery holds stays a request to GitHub, and the text route must first prove that it holds its maximum.
- **O-8, four reads that stay with their operation.**
  They are the tip of a branch immediately before a forced update of it, a tag for which no delivery is held, a ref of a fork whose owner has no hook, and what a person's token itself may do in a repository (R-008, R-010, R-011).
  Recommended: they stay direct reads of the operation, as named exceptions to E-93 point 3.
  Reason: a tip as old as the delivery lag could let a forced update overwrite another push; GitHub sends no event for tags pushed in bulk; a person's fork sends the hub nothing; and no delivery says what a person's token may do, while an App's rights come from its installation.
  The other choice: the operation asks the synchronizer and waits for its read, which keeps E-93 without exception and adds a wait of seconds to a rebase, to a checkout of such a tag and to work in a fork.
- **O-9, three reads a decision, a wait or an operation starts.**
  They are the confirming read before a stored merge or Ready decision and before a merge older than 60 seconds, the read of the waited heads every 60 seconds, and the read of a key no delivery can create.
  Recommended: all three, as named exceptions to E-93 points 3 and 4; each is sent by the synchronizer, never by a consumer.
  Reason: they close what no signal shows in time, a family of deliveries GitHub holds back, and they keep a consumer from waiting on a key nothing would ever read.
  The other choice: none of them; then the anchor at 60 seconds is the only bound, a wait for checks has no fallback read, and the operations that need such a key keep their direct read.
- **O-10, a delivery fetched from GitHub's record.**
  Recommended: store it, marked as fetched and authenticated by the call to GitHub, once S1 has verified that the record returns the whole payload.
  Reason: it restores what a read of the repository cannot, the commit list of a large push and the actor of an event, and it lifts the body limit without making the route slower.
  What it changes: E-94 point 4 and ADR-1937 section 4.4 store only a delivery whose signature verified, byte for byte; this body has no signature and is GitHub's parsed copy.
  The other choice: such a delivery stays a gap, and its repository is read once.

Decided by this plan, with the reason:

- The model lives only on the hub and is written only by the projector and the synchronizer, because every other place would be a second reader (E-93 point 1, E-88).
- Texts stay in the stored delivery and the mirror points at them, because E-94 changed E-67 for the deliveries only.
- The comparison of the list of deliveries runs every 30 seconds, not once a day, because it is the cheapest proof that nothing GitHub listed was lost.
- Whether a pull request can be merged is read for every open pull request after a push, not only on demand, because every session on a pull request must learn of its conflict (ADR-608).
- A read by key is started by the delivery that creates the key and not by a consumer, because E-93 point 3 excludes a read an operation triggers; the exceptions are the reads of O-8 and O-9, which the owner decides.
- The projector skips a delivery it cannot apply and records a reason, because a blocked projector would make every fact stale for one faulty payload.
- The hub derives its own word for the merge state, because GitHub's word is no function of the facts the mirror keeps and the hub already does so for a brief read.
- The inventory lives under `docs/platform/github-request-inventory/`, clear of the file name #1869 plans.
- The plan stands in this repository because the order names it as the place; CONTRIBUTING.md keeps internal work plans in the private repository, and ADR-1937 section 5 is the precedent for packages in an ADR.

## 11. Figures still missing from production

Each is a read-only query; none was guessed.

- **F1, the background requests of type `keeper` by endpoint.**
  `sum by (endpoint, outcome) (increase(agent_runner_github_requests_total{type="keeper"}[1h]))` over all platform devices.
  The type `keeper` counts the conflict watch's reads (the branch keeper, which it named, left with ADR-1316 P9a, #1965, and the moved-target check, which read under it too, with P9b); it splits the background lane into the GraphQL batches and the REST reads of pull requests, branch tips, `CONTRIBUTING.md` and file lists - no compare and no merge preparation is left in it.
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
  The parts also cite F9 for the creator of a commit status: package S4 compares the `sender` of each stored `status` delivery with the creator the API names for that status, and the count of differences is the figure.
- **F10, pushes to bases and to heads per hour, and open pull requests per repository.**
  `SELECT repository, convert_from(body, 'UTF8')::jsonb ->> 'ref' AS ref, count(*) FROM hub.github_delivery_raw WHERE event = 'push' AND received_at > now() - interval '1 hour' GROUP BY 1, 2`.
  A ref that is the base of an open pull request in `hub.core_pull` (`state = 'open'`, by repository and base) counts for M, every other for H; the query returns ref names and counts, no content.
- **F12, the bytes of the mirror and of its history.**
  `agent_hub_table_bytes` for each `gh_` table and for `hub.row_history`, per day, from S3 on; it is the growth section 9 leaves open.
- **F13, the `graphql` limit and the lowest remaining of the installation.**
  `SELECT identity, date_trunc('hour', minute), max(rate_limit), min(remaining_min) FROM hub.github_budget_count WHERE resource = 'graphql' AND identity LIKE 'installation:%' GROUP BY 1, 2 ORDER BY 2 DESC LIMIT 24`; section 0 gives it only for `core`.

- **F11, the background lanes by the anchor's scope.**
  `sum by (endpoint) (increase(agent_runner_github_requests_total{type="keeper", outcome="counted"}[1h]))` split by the repository, which the metric does not carry today; S0 adds the label "in the anchor's scope or not".
  It is the share of the conflict watch's reads (type `keeper`; the branch keeper's until ADR-1316 P9a, #1965, the moved-target check's too until P9b) that stays for repositories outside the anchor's scope.
  Amended on 2026-12-22, because the code is the fact: S0 (#2065) adds no label "in the anchor's scope or not" - a device does not hold the anchor's scope - but the counter `agent_runner_github_owner_requests_total{type,hooked}` by the owner's live hook, which is not F11:
  `hooked="yes"` also holds reads for repositories of hooked owners outside the scope, and `hooked="no"` also holds reads for listed repositories whose owner has no live hook;
  the split by the anchor's scope comes with S11 on the hub (section 8, S0).

The operation `loki.query` answered without rows for every label tried on 2026-12-22, so no figure of this page comes from the hub's logs.

Amended on 2026-12-22: the queries that yield each figure once S0 (#2065) is released; S0 measures nothing before its release, so no estimate of section 6 is replaced yet.

- F1 and F3: the queries above; they need no change of S0.
- F2: `sum by (type, endpoint, outcome) (increase(agent_ci_github_requests_total[1h]))` of the CI controller's textfile; it needs the update of the CI controller on its device.
- F4: `sum by (caller, status) (increase(agent_hub_github_requests_total{resource="graphql", outcome="counted"}[1h]))` - the hub's GraphQL requests per job, which is all S0 measures: a query's points are named only in its body when it asks `rateLimit { cost }`, which the reader's queries do not, so the points stay the estimate of section 6 until S7 changes those queries.
  `outcome="counted"` leaves out a `304` (`not_modified`) and an answer of GitHub's rate limit (`refused`), which GitHub does not deduct, so F4 and F5 need no filter of the status.
  The runner's `agent_runner_github_requests_total` and the CI controller's `agent_ci_github_requests_total` keep their outcome set: there a rate-limit refusal is `counted` as before, so their `counted` is an upper bound by the refusals.
- F5: `sum by (exit, caller, endpoint) (increase(agent_hub_github_requests_total{resource="core", outcome="counted"}[1h]))` - the hub's REST requests with an installation token per job and endpoint (the App's own limit is `resource="app"`: the token exchanges, `GET /app...`, `GET /repos/{r}/installation`);
  the merge facts are built in the pass of `job pulls.read` (`hubfacts.build_due`), so its REST reads are F5's requests, not a count of builds.
  Amended on 2026-12-31: the reconciliation's requests carry `job pulls.reconcile` and no longer `job pulls.read` (ADR-4716); while the mirror process runs it, its counters stand in `agent_hub_mirror.prom` with the label `process="mirror"`, so a sum over both processes leaves that label out.
  Amended on 2026-12-27: these builds and those of `job pulls.ready` carry why they ran, `job pulls.read.<trigger>`, so a job's requests are `caller=~"job pulls[.]read([.].*)?"`; the builds themselves are counted in `hub.core_pull_build_hour` (ADR-2939).
- F6: the query above.
- F7: `sum by (event) (increase(agent_hub_github_delivery_bytes_total[1d]))` (the bodies' bytes as GitHub sent them, in the hub process since its start; the query above reads the same from the table); the bytes per delivery are that over `increase(agent_hub_github_deliveries_total[1d])`, the existing count of the stored deliveries per event.
- F11: `sum by (hooked) (increase(agent_runner_github_owner_requests_total{type="keeper"}[1h]))`, `hooked` `yes` or `no` by whether the hub's feed names the owner's webhooks live; it needs the runner's update on the central executors.
  Amended on 2026-12-22: this is the split by the owner's hook, not F11, which counts by the anchor's scope: `hooked="yes"` also holds reads for repositories of hooked owners outside the scope, and `hooked="no"` also holds reads for listed repositories whose owner has no live hook; the split by the scope is measured on the hub with S11 (section 8, S0).
- The central builds: `sum by (endpoint, outcome) (increase(agent_runner_github_requests_total{type="central_build"}[1h]))`, after the runner's update.
- F8, F9 and F10: unchanged; S0 adds nothing to them, their queries above stand.
  Amended on 2026-12-22: F12 and F13, which the plan added since, are unchanged by S0 as well.

## 12. Parallel work this plan builds on

- #1914 (use per credential, breakdown by endpoint and caller): the instrument of S0; no second counter is built.
  Amended on 2026-12-22: S0 did not build on #1914's instrument, which is not merged: it built a counter per call site in the hub process (`agent_hub.github_calls`, `agent_hub_github_requests_total`) beside the runner's `agent_runner_github_requests_total`, and gave the CI controller and the central builds a meter a textfile shows;
  #1914 measures each credential's use per hour against its limit and the executors' breakdown, stored on the hub, and composes with S0 without a common line: S0 answers which call site of the hub spends, #1914 how much of which credential is spent.
- #1968 (P3), #1965 (P9a), #1970 (P9b): #1968 and #1970 move the watch and the moved-target check to the hub's state, and #1965 removes the keeper (no platform commit on a task branch; the hub only detects and instructs, D-4);
  S11 removes what they leave, and S5 tells the watch and the moved-target check from the commit lists of `push` when a head contains its base's tip, so the compare is asked only where the lists cannot prove it.
- #1948 (a brief pull request read from the hub): the precedent S9 widens.
- #1939 (Ready on the hub), #1950 (the hub posts review comments): writes whose own deliveries are their confirmation.
- #2021 and #1958: more readers of the stored pull request state; they read the mirror through the same routes after S12.
- #2020 (only a minimal VM launcher on a runner's macOS): this plan puts no logic on a device.
- #1869 (E-93 as a whole): an empty branch today; this plan's inventory is the one E-93's status line asks for, and its packages cover the reads a delivery can replace.
- #1987 edits the E-94 entry of KONZEPT part D; this plan leaves that entry alone.
- W2, W3 and W4 of ADR-1937 have no pull request; they are S2, S1 and a part of S0 here.

## 13. Sentences of other documents this plan amends

Each carries a dated line at its place ("Amended on 2026-12-22", in KONZEPT "Ergänzt am 2026-12-22"); the proposal changes no behaviour, so each line names what the packages will change.

- [ADR-1937](adr/1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md): its status, section 4.1 (two delivery IDs), section 4.6 (the body limit), section 4.7 (the comparison once a day), section 4.9 (who reads a body) and section 7 (step 2 has no decision).
- [ADR-1759](adr/1759-one-github-app-for-dfx-agent.md): the sentence that no operation asks for an organization permission (decision O-3).
  Amended on 2026-12-23: decision O-3 is yes, and ADR-1759 carries a dated line of it.
- [ADR-1137](adr/1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md): section 3 (the reads after a delivery, the name of the job, the bound of a lost delivery) and the rejected alternative on payloads.
- [ADR-798](adr/798-github-limit-never-holds-up-work.md): A1.5 (an event only says that something changed).
- [ADR-1051](adr/1051-github-budget-shared-across-the-executors.md): section 6 (the CI controller's poll, and what the view does not hold).
- [ADR-1661](adr/1661-the-hub-orchestrates-pull-request-events-and-the-employee-write-path.md): the sentence that an event only tells the hub to read again.
- [github-events.md](github-events.md): the decision "no webhook" of the CI controller.
- [KONZEPT.md](KONZEPT.md): the lines "Umsetzung" of E-93 and E-94.
- The specifications (`02-data-model.md`, `03-api.md`, `04-crypto.md` section 7), the runbook `hub-operation.md` and `hub-call-inventory.md` describe the built state and change with the package that builds each table and route.
