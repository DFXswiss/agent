# ADR-798: GitHub's request limit never holds up work

Status: Accepted (2026-12-08); addendum 1 (2026-12-08): section 6, events instead of polling, carried out
Amended by [ADR-809](809-github-quota-installation-cache-inline-merges-graphql-rounds.md) (2026-12-08): follow-ups 3,
4 and 5 are carried out - an App's kept answers by installation, repository and permission set (§4, §7), inline texts
for the keeper's merge commit and `github.rebase` (§2), GraphQL batch reads of the keeper's and the watch's rounds.
Amended by [ADR-1051](1051-github-budget-shared-across-the-executors.md) (2026-12-12): §3's scheduler goes by one view
across the central executors with floors the hub decides (writes never wait and are sent once at a closed gate; every
request of a writing type is a write; the executor's own floors are 40 % and 15 % while it holds no view).
Superseded in part by [ADR-1316](1316-hub-work-runs-only-on-the-hub.md) (work package P9a, #1965, decision D-4): the branch keeper is gone, with its merge commit and its rounds; the background type `keeper` (§3) counts the reads of the conflict watch (and of the moved-target check until ADR-1316 P9b), and the watch skips a link for a round where the keeper skipped its round.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-62](../KONZEPT.md#e-62); addendum 1 also [E-50](../KONZEPT.md#e-50), [E-66](../KONZEPT.md#e-66)
- Deviates from DESIGN.md: no
- Summary: The REST quota of the one account all sessions work through ran out again on 2026-12-07 and 2026-12-08 although ADR-370 was in place.
  ADR-370 made unchanged reads free; what is left are writes and reads of things that change.
  This decision measures the consumers, makes a commit of text files cost two writes whatever their number, schedules every request by lane (writes first, background work never below 30 %, reads never below 5 %, a fair share per session below 50 % while the budget would not last to the reset), gives the repository and the checks of a commit again without asking while they are fresh,
  sends the same read once when several sessions ask at the same time, and stops held operations from expiring at the reset.
  GitHub's webhooks and the organization's GitHub App are decided as the next steps with a checklist for the owner.
  Supersedes in part ADR-370 (sections 2 and 4).

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-08: „GitHub-Limit darf nicht ein problem sein, suche dafür eine robuste lösung! denke gross und
grundsätzlich".
The rule of 2026-12-01 quoted in ADR-370 stands: „wir haben genug speicher und rechenkapazität, es gibt
keine knappheit, wenn es irgendwo zu überlastungen kommt dann ist es ein bug".
No paid GitHub plan and no paid minutes.

### Observed

- 2026-12-07, 21:00-21:56 UTC, and 2026-12-08, 08:00-08:57 UTC: the `core` quota of the platform's GitHub account (5 000 per hour),
  the account every `github.*` type of the DFX organization acts with, was 0.
  Tasks could not push, open pull requests,
  read checks or post review comments for up to an hour.
  On 2026-12-08 at 09:31 UTC `core` was at 412 of 5 000 again
  (reset 09:56), `graphql` untouched at 5 000; this pull request's own first checkout waited from 09:34 to 09:57.
- Operations that expired instead of waiting: on 2026-12-07 operations held for the quota ended `expired` with
  `timeout` right after the reset (for example requested 21:17-21:20 UTC, ended 21:56:21-21:56:29: `github.get_pull_request`,
  `github.get_checks`, `github.commit`, `github.comment`, `github.merge_base`); of the operations requested 20:00-21:00
  UTC alone 43 `github.get_pull_request`, 20 `github.get_checks`, 19 `github.commit`, 14 `github.checkout` and 4
  `github.comment` ended so, of those requested 21:00-22:00 another 13 `github.get_pull_request`.
  Cause: a pre-check
  held for the quota is registered at the reset; the runner then expired an `accepted`
  operation whose **request** was older than 29 minutes (`pipeline.ACCEPTED_EXPIRY_S` against `op.age`), although the
  hub counts its 30 minutes from its decision, after the hold.

### Measured consumers

The platform's operation journal (workgroup DFX, all devices; `list_workgroup_operations`, grouped by type) for the
hour before each exhaustion:

| Type | 2026-12-08 08:00-09:00 | 2026-12-07 20:00-21:00 |
|---|---:|---:|
| `github.get_pull_request` | 377 | 277 |
| `github.bundle` | 219 | 90 |
| `github.get_checks` | 172 | 141 |
| `github.commit` | 167 | 147 |
| `github.push` | 149 | 110 |
| `github.checkout` | 160 | 157 |
| `github.update_pull_request` | 99 | 77 |
| `github.comment` | 97 | 79 |
| `github.get_issue` | 71 | 98 |
| `github.create_pull_request` (also `duplicate`) | 38 | 32 |
| `github.list_commits` | 34 | 37 |
| `github.get_job_logs` | 28 | 0 |
| `github.list_pull_requests` | 22 | 30 |
| others (`merge_base`, `rebase`, `create_branch`, `list_reviews`, `merge`, ...) | 36 | 77 |
| **all `github.*`** (every final state) | **1 669** | **1 352** |

Runner log of one device for 09:00-09:59 UTC (from the task's brief): 226 keeper rounds, 136 commit phases, 67
bundles, 39 checkouts, 15 merge bases, 132 quota reports; about ten tasks open, most of them waiting for CI.

What one operation costs in counted `core` requests, from the code paths and counted against the GitHub double (the
journal of `test_commit.py`, `test_hot52_quota.py`, `test_adr798_budget.py`).
ADR-370 made a read of something that
did not change free (`304`) and an object named by its SHA free (kept), so only writes and reads of things that changed
count:

- Type: pre-check of every type with `repo`: `GET /repos/{r}`
  - Counted requests before this decision: 1 whenever any branch of the repository moved since the token's last read (GitHub changes `pushed_at`); in this repository that is most of them
  - After: 0 while fresh (5 min, or until a write of the platform to the repository)
- Type: `github.get_checks`, `checks` of a brief `github.get_pull_request`, while CI runs
  - Counted requests before this decision: 2 per poll (check runs per hundred, the combined status): a workflow of many jobs changes them between two polls
  - After: at most 2 per minute and head, whoever asks
- Type: `github.get_pull_request`
  - Counted requests before this decision: 1-3 for the pull request (`mergeable` read again after 1 s and 2 s while GitHub computes it), files and comments per page
  - After: the same
- Type: `github.commit` of N changed files
  - Counted requests before this decision: N blobs + tree + commit (+ ref and repository reads)
  - After: tree + commit (texts go inline into the tree), + one blob per binary file
- Type: `github.push`, `github.create_branch`
  - Counted requests before this decision: ref, compare, ref update
  - After: the same
- Type: `github.comment` with `a38_review`
  - Counted requests before this decision: the guard's reads (commits, compare, `REVIEW.md`, files) + the comment
  - After: the same
- Type: branch keeper, per pull request and round
  - Counted requests before this decision: 0-2 (`304` while the base and the head did not move)
  - After: the same, and never below 30 %

The meter of ADR-370 (`agent_runner_github_requests_total{type,endpoint,outcome}`) runs on every daemon; a session of
the platform cannot read the monitoring, so the production split by endpoint is not part of this record.
The
query that names it for an hour of normal load is
`topk(20, sum by (type, endpoint) (increase(agent_runner_github_requests_total{outcome="counted"}[1h])))`; it is the
first check after the release (Consequences).

Estimate for 2026-12-08 08:00-09:00 from the two tables (an average commit in this repository changes eight files, an
average poll of a session waiting for CI changes both check reads): commits about 1 800 (167 x 11), pull request reads
about 1 300, pushes about 450, check reads about 350, comments about 400, bundles and checkouts about 600, the rest
and the keeper about 500 - some 5 400 counted requests, which matches a quota that ran out before the hour ended.
With
this decision commits fall to about 500 and the check and repository reads to about a third.

### Why ADR-370 was not enough

ADR-370 made polling of unchanged things free and let the keeper wait below 20 %.
It left four gaps: (1) the writes
of a commit grow with its files; (2) reads of things that change - the checks of a head while CI runs, the repository
whose `pushed_at` moves with every push - are counted on every poll, and ten sessions waiting for CI poll them every
few seconds; (3) apart from the keeper's own check every request could use the budget to 0, background reads included,
and one busy session could use up what the others needed; (4) the end of the quota still failed work - operations held
longer than 29 minutes expired at the reset.

## Decision

### 1. Measure

The meter of ADR-370 stays and counts two new outcomes, `fresh` (answered from a fresh kept answer, section 4) and
`coalesced` (answered by the same read on its way, section 4); the reads of the pull requests' outcome count as type of
work `outcomes`.
The figures of the Context are the platform's operation journal and the code paths counted against the
double; the production split by endpoint comes from the query above after the release, and section 6 is built against
it.

### 2. A commit of text files costs two writes

`github.commit` sends every changed file that is UTF-8 text without a NUL byte inline in `POST /git/trees`
(`content` instead of `sha`, decided per path, up to 2 MiB per commit, `commit.INLINE_BYTES`); every other file, and
every text beyond those 2 MiB, is posted as a blob, each content once.
A commit then writes the tree and the commit,
plus one blob per file that is no text or does not fit.
The tree SHA GitHub answers must still equal the local one; if
GitHub refuses the tree that carries texts inline (a retryable failure aside) or builds another one, the texts are
posted as blobs and the tree is built again from the SHAs, so neither fails a commit.
The
keeper's merge commit and `github.rebase` kept their blobs (follow-up 4; inline as well since ADR-809).

### 3. One budget scheduler per quota owner

Every request is admitted by the budget of its quota owner (the gate of ADR-370 section 3: the GitHub account, an App's
installation, an App's JWT) before it is sent (`quota.Budget.hold`).
Its lane comes from the method and the type of work
(`quota.lane_of`):

- Lane: `write`
  - What: every `POST`, `PATCH`, `PUT`, `DELETE`, and every further request of a step (a pre-check or an executor's attempt) that sent a write to a repository or a GraphQL mutation (not the mint of an App token) - a step that began writing finishes, such as the verification reads after a push (`Note.wrote`)
  - Goes while the budget's share left is: always (until GitHub's own 0, where the gate waits for the reset as before)
- Lane: `read`
  - What: the reads of operations and of everything a person waits for
  - Goes while the budget's share left is: at least 5 % (`FLOOR_READ`)
- Lane: `background`
  - What: the branch keeper with the conflict watch (`keeper`; the moved-target check runs on the hub since ADR-1316 P9b, `agent_hub.movedtarget`), the outcome reads (`outcomes`), since 2026-12-15 the auto-merge facts of the watch's rounds (`auto_merge`)
  - Goes while the budget's share left is: at least 30 % (`RESERVE_SHARE`, ADR-370's 20 % raised)

Below 50 % (`FAIR_FROM`), and only while the budget is used faster than its window passes - less of it left than of
the hour (`Budget.behind`), so that at this pace it would end before the reset - a read of a session that spent more
than its even part of the window waits too: the limit without the last 5 %, split between the sessions that spent a
request of their own in it (`Budget.fair`; what the keeper and the outcome reads do for a session is not counted) - and
only until the window has passed as far as the budget, when it is on pace again (`Budget.left`), not until the reset.
One session cannot use up what the others need, and nobody waits while the budget lasts to the reset (Review 2: with 30
sessions, six of them working, 2 502 requests spent at minute 38 nobody is held; at minute 27.8 the six wait 134 s).
A held request fails `rate_limited` with the seconds of its wait and writes them into the
step's note (ADR-370 section 4): a pre-check is held, an executor waits, the keeper skips its round - all go on by
themselves at the reset, nobody is asked.
The central executor runs one daemon (ADR-538), so its gates are the one
scheduler per quota owner of the platform; a device of an organization keeps its own until D-538-1.

### 4. Ask once: fresh answers and one request for the same read

- **Fresh answers** (`quota.fresh_for`): a kept answer of the repository (`GET /repos/{r}`) is given again without
  asking for 5 minutes, the check runs and the combined status of a commit named by its SHA for 60 seconds.
  A write of
  the platform to the repository ends this at once (`ResponseCache.written`, a write generation per repository; an
  answer that was on its way during the write is stale).
  Amendment of 2026-12-23: the repository's own answer has a scope (`quota.FACTS`) and a write generation (`fact_generations`) of its own, and no event generation (A1.4).
  Its readers take only access, `permissions`, `default_branch`, `private`, `fork`, `parent`, `full_name`, `html_url`, `owner` and `allow_forking`, which no push changes.
  So only a write that may change them ends it (`quota.changes_facts`: the repository itself, `forks`, `merge-upstream` and every write outside `FACT_FREE_WRITES` - git objects and refs, issues, pulls, comments, labels, statuses, check runs, actions), and a `push` event no longer does (A1.4).
  Before, the writes and pushes of DFXswiss/agent ended it almost at once: 767 of 6,919 counted `core` requests in 70 minutes were `GET /repos/{r}` (about 657 an hour, 11 %).
  The checks of a commit keep the rule above unchanged.
  The gates of `github.merge` and of an auto-merge attempt (`auto_merge_attempt`) always ask (`UNFRESH_KINDS`).
  Status of 2026-12-21 (WP-29a, RG-04): no device carries out an auto-merge attempt any more, so `auto_merge_attempt` is gone and `UNFRESH_KINDS` holds only `github.merge`.
  A
  session waiting for CI sees a check at most a minute late; the brief `github.get_pull_request` reads the checks the
  same way.
- **One request for the same read** (`quota.Flights`): while a `GET` is on its way, the same read of the same token
  waits for its answer; a read after a write of the repository never joins one from before it; a failed read gives
  nothing, each caller then asks itself.
- Kept answers stay keyed by the token's digest (ADR-370 section 2; an App's installation tokens by installation,
  repository and permission set since ADR-809): an answer is only ever given to the token GitHub gave
  it to.
  Only successful answers are kept, so a refusal is never fresh; access that GitHub withdraws within the 5
  minutes of a fresh repository answer is met by the executor's own requests, which are refused as before.
  A
  repository answer that does not grant push is never fresh (`quota.keeps`): a right a person grants after
  `repo_read_only` is seen by the next pre-check at once.

### 5. Never fail for the quota

- The 29 minutes of an `accepted` operation count from the end of its hold, not from its request
  (`Pipeline._accepted_age`); a held operation runs at the reset.
- Every path goes through the pipeline's hold and wait of ADR-370 section 4 - review comments and check reads included,
  since both are operations - and the scheduler's refusals are `rate_limited` failures like GitHub's own, so they are
  held, never rejected.
  The task list shows „Wartet auf GitHub-Kontingent – weiter um {time}" as built by ADR-370 stage 3.
- Monitoring: the alarm `agent-runner-github-quota-low` (below 20 %, warning, routed like every platform alarm) and
  the panels "GitHub quota" and "GitHub requests by type of work" of ADR-370 stage 2 stay; the new outcomes show in the
  panel.
  The alarm now means: the reserve of the background work is already in use.

### 6. Events instead of polling (decided, the next step)

GitHub's webhooks of the organization's App (`check_run`, `check_suite`, `workflow_run`, `status`, `pull_request`,
`pull_request_review`, `push`, `issue_comment`) reach the hub at `POST /v1/github/webhooks`, verified with the App's
webhook secret (`X-Hub-Signature-256`, HMAC SHA-256 of the raw body; a delivery that does not verify is refused and
counted); the hub keeps each delivery's kind, repository, head SHA, number and action (append-only, rule E-66) and hands
them to the central executor through a device feed.
The executor (a) ends the fresh answers of what an event touched,
so its windows can grow to 15 minutes while the feed is live (the slow fallback poll), and (b) tells the sessions that
wait for the checks of a head when they finished, so "waiting for checks" costs no request.
Not built in this pull
request: it is a change of its own through the hub (route, store, feed), the executor and the notice to sessions, and
after sections 2-4 it saves the remaining check reads of changing CI (the burst below: 404 of 1 210 requests left).

### 7. A quota of its own: the organization's GitHub App (ADR-681, carried out)

ADR-681 decided that a team organization acts through its own GitHub App; the code is in place, the DFX organization
does not use it yet.
An installation token has its installation's own quota: 5 000 per hour, plus 50 per repository and
50 per user of the organization above 20 each, at most 12 500 (15 000 for an organization on GitHub Enterprise Cloud),
apart from any person's account.
The person's account is then used only where a person's identity is required (a
private organization, ADR-113 section 1; a task's explicit choice).
What an admin of DFX does once (the guide is
`docs/github-app-company-identity.md`):

1. Create the App under the GitHub organization DFXswiss with the permissions of the guide, section 1.
2. Generate its private key (section 2) and install it on the repositories tasks work on (section 3).
3. Store it on the platform: `agent-platform github connect --org <DFX org id> --app-id <id> --private-key <file>`.
4. Enable it for the workgroup and make it the default: `github enable` and `github default set` (guide section 5).
5. For section 6, when it is built: switch the App's webhook on with the hub's URL and a secret, subscribe to the
   events above, and store the secret on the platform.

Kept answers are keyed by the token, and installation tokens are narrowed per operation and renewed every hour, so an
App's tokens start with an empty cache more often than a person's token: follow-up 3 (ADR-809) keys an App's answers by
installation, repository and permission set instead.

## Load figure

`test_adr798_budget.py::test_a_burst_of_tasks_waiting_for_ci_does_not_exhaust_the_budget` against the GitHub double:
ten sessions poll the checks of their own head every 20 s for 20 minutes (what `github.get_checks` asks: the
repository, the check runs, the status), CI changes every head between two polls, another task pushes every 2 minutes.

| | Counted requests in 20 min | Per hour |
|---|---:|---:|
| before (ADR-370: `ETag`, `304`) | 1 210 | 3 630 |
| after (sections 3 and 4) | 404 | 1 212 |

A commit of N text files: N + 2 writes before, 2 after (`test_commit.py`, the journal of a commit of two changed
files after a checkout: eight requests before, five after - the repository was fresh, both texts went inline).

## Rejected alternatives

- **`git` over HTTPS for commits and pushes.**
  A Git push (`git-receive-pack`) does not count against the REST quota,
  and the runner already speaks Git's smart HTTP without the `git` binary for fetches (HOT-58, `gitwire`), so ADR-015's
  reason - no binary, nothing of the repository runs - would hold for a native push as well.
  Not taken now: with
  section 2 a commit of text files costs two writes, so the gain is small, a second write path doubles what branch protections, fork
  routing and the verification of commits must be proven against, and a commit of a GitHub App is only signed by
  GitHub when GitHub creates it through the API (ADR-681 section 4).
  To be looked at again if the meter shows commits
  and pushes on top after this release.
- **More accounts in turn** (round robin over several personal tokens): acts as people who did not act (ADR-628) and
  breaks GitHub's terms; the App of section 7 is the account of its own that is meant for it.
- **A paid plan or GitHub Enterprise Cloud** (15 000 per hour per installation): no money to GitHub (team rule).
- **Caching across tokens**: an answer would reach a token GitHub never gave it to (ADR-370 section 2).
- **GraphQL for many reads at once** (its own budget of 5 000 points): kept for the keeper's and the watch's reads of
  many pull requests (follow-up 5, ADR-809); for a session's own checks sections 4 and 6 leave nothing to batch.
- **Telling agents to poll less** (harness text): does not hold for every agent; the platform must hold with any
  agent.

## Consequences

- A commit's cost no longer grows with its text files; ten sessions waiting for CI cost a third of what they cost;
  background work stops at 30 %, reads at 5 %, writes go on; one busy session cannot use up the rest while the budget
  would not last to the reset; no operation expires because it waited for the quota.
- A session sees the checks of a head and the repository's metadata at most 60 s and 5 min old; a write of the
  platform to the repository makes them current at once.
- ADR-370 section 4 (the keeper's reserve of 20 %) and the "not taken" of section 2 (`git` over HTTPS, GraphQL) are
  superseded by sections 3 and "Rejected alternatives" here.

## Follow-ups

1. Webhooks into the hub, the device feed, the executor's consumer and the "checks finished" notice (section 6) -
   carried out by addendum 1.
2. The DFX GitHub App (section 7, the owner's checklist), then the per-hour figure of the meter per quota owner.
3. Kept answers of an App keyed by installation, repository and permission set (section 7).
   Done: ADR-809.
4. Inline texts for the keeper's merge commit, `github.merge_base` commits and `github.rebase` (section 2).
   Done: ADR-809
   (a `github.merge_base` merge is committed by `github.commit`, inline since this decision).
5. GraphQL batch reads for the keeper's and the watch's rounds over many pull requests.
   Done: ADR-809.
6. The production split by endpoint (section 1's query) for an hour of normal load after the release, added to this ADR.

## Addendum 1 (2026-12-08): events instead of polling, carried out

Carries out section 6 and follow-up 1 (pull request #808).
GitHub tells the hub when something changes; the hub keeps
each delivery's routed fields and hints the central executors, which read a feed.
An event ends exactly the kept
answers it can change and wakes whoever waits for the checks of its commit; while an owner's webhooks are live the
fresh windows of section 4 grow to 10 minutes, the slow fallback.
`github.get_checks` gets `wait_seconds`: an agent
waits for CI with one operation and learns the result with `operation.finished` instead of polling.

What was left after sections 2-4: every session that waits for CI still asks every minute, every head whose CI changes
costs two counted requests per minute and session, and an agent has no way to wait for CI but to ask again and again.

### A1.1 The webhook endpoint

`POST /v1/github/webhooks` (anonymous; body at most 1 MiB - a larger `push` of many commits is refused and the slow
fallback covers it -, its HMACs and parse in a worker thread, not on the event loop; a rate class of its own, `webhook`, 3 000 per minute and
source, because a CI run of many jobs sends dozens of deliveries from a few of GitHub's addresses - the anonymous 30
per minute would refuse them).
In this order, the first failure refused and counted by reason
(`hub.github_delivery_count`):

1. the headers `X-GitHub-Event`, `X-GitHub-Delivery` and `Content-Type: application/json` (`headers`, `400`);
2. `X-Hub-Signature-256`: the HMAC SHA-256 of the raw body with the secret of an active hook, compared in constant time
   with every active secret (`signature`, `401`);
3. a JSON object (`body`, `400`);
4. the GitHub owner the delivery speaks for is the hook's owner (`owner`, `403`): with a repository the owner part of
   `repository.full_name` - the name the delivery is stored and routed by -, and only when `repository.owner.login`
   names the same owner (a delivery whose two fields differ speaks for nobody); without a repository
   `organization.login`, else `sender.login`.
   Whoever holds one owner's secret cannot announce events of another
   owner's repositories;
5. its delivery ID was not stored before (`replay`, `409`): the replay guard.
   GitHub's own redelivery of a delivery the
   hub kept is answered the same way; the hub has it already.

Section 6 names the events: `check_run`, `check_suite`, `workflow_run`, `status`, `pull_request`,
`pull_request_review`, `pull_request_review_comment` (ADR-1137 section 3), `issue_comment`, `push`, `issues`
(ADR-1137 section 3), and `ping` (GitHub's test of a new hook); any other is answered `ignored`.
A delivery is stored with its event, action and the time the payload names, never the payload
(`hub.github_delivery`, append-only, rule E-66), and every active platform device gets the content-free hint
`github_events`.
What the platform routes by - repository, head commit, pull request number, state - the hub keeps
only sealed for the platform key (A1.3a): it stores no repository, commit or pull request in the clear (04-crypto.md
section 7), as the hub keeps pull-request links only as opaque tags (ADR-608).
The route's audit is the generic row
(`agent_hub.audit.generic_routes`): the delivery table is its record.

### A1.2 Hooks and their secrets

A hook belongs to one GitHub owner (an organization, or a user account).
The hub makes its secret itself - 32 random
bytes - and answers it once to the platform operator who asked (`POST /v1/platform/github-hooks {owner}`, right
`platform:operator`, audit `github_hook.create`); the operator pastes it into GitHub's form.
It is stored only in the
hub's database (`hub.github_hook`), like the hub's push key: it never reaches a device (rule E-62), never the
repository, and nobody can read it back.
A second hook of the same owner is a rotation: the older ones stay valid for
one more day, then end.
`POST /v1/platform/github-hooks/{id}/retire` ends one at once; `GET /v1/platform/github-hooks`
lists the newest 100 with their deliveries (`truncated` when older ones were left out; never a secret).
At most 20 are
active.
The CLI is `agent-platform github webhook
create --owner <login>`, `list` and `retire --id <id>`.

The same endpoint and secret serve an organization webhook today and the webhook of the organization's GitHub App
(section 7, ADR-681) once it exists: both sign the same way and send the same payloads.

### A1.3 The feed to the central executor

`GET /v1/device/github-events?after=<seq>` gives a platform device the deliveries after `seq` (at most 500 per page,
oldest first) and the owners of the active hooks with their last delivery.
`seq` is one above the highest, taken under
a transaction lock, so a reader that went past a `seq` never misses an earlier one committed later.
Only platform
devices read it: the central executors run the GitHub steps of every organization (ADR-538); an organization's device
gets `403` and keeps polling as before (until D-538-1).

### A1.3a The routed fields stay sealed

The hub reads a delivery in memory while it verifies it - it terminates GitHub's request - but stores only the
ciphertext of the routed fields: `canonical({head_sha, number, repo, state})` sealed by HPKE to the newest certified
epoch of the platform key (ADR-470; label `platform-github-delivery`, bound to the epoch and the delivery's `seq`,
04-crypto.md section 4.15).
The feed serves `epoch` and `sealed`; a platform device opens them with the platform key
it holds.
Before the first epoch is certified the hub keeps nothing routed, and a device that does not hold the epoch
of a delivery (or whose ciphertext does not open) applies nothing for it: the fallback poll of ADR-798's windows
covers both, as for a delivery that never came - the owner is not live then (below).
So an organization's
repositories, commits and pull requests are known to the platform devices that already serve them, never to the hub's
database or a copy of it.
The deliveries `0100_github_webhooks` stored in the clear lose those fields in
`0102_github_delivery_sealed`, which drops the columns and rewrites the table, so its files keep no dropped value; the
write-ahead log and the physical backups of before age out on their own.
Removing those received values is a one-time
data change of a migration against E-66 (the hub does not delete): the owner decided it on 2026-12-09 with option A
("the hub stores no repository, SHA, number or state in plaintext"), and
[KONZEPT's list of such changes](../KONZEPT.md#d-offen) names it.

**Changed by [ADR-1937](1937-the-hub-takes-every-github-webhook-event-and-stores-every-delivery.md) W1** (rule
[E-94](../KONZEPT.md#e-94), the owner's decision of 2026-12-21 "Vollständig im Klartext"): the hub now stores every
accepted delivery of every event completely and in the clear, headers and body, in `hub.github_delivery_raw`, so its
database knows the repositories, commits and pull requests a delivery names, and every text and code excerpt it
carries, for every repository.
The feed keeps the routed fields sealed as above, because that is how the platform devices read them; the seal no
longer keeps them from the hub.
The feed and the hand-off to the pull reader are written by the relay `webhooks.relay` after the delivery is stored,
outside GitHub's request (ADR-1937 section 4.5).

The executor (`agent_runner.github.events`) reads the feed on every hint and at least every minute (a hint may be lost:
the hub never queues one).
Its first read starts at the current end: what happened before is in no kept answer of the
new daemon.
Each answer marks the webhooks live for three minutes of the named owners whose hook GitHub delivered to
at least once (`delivered_at`; a hook not yet set up at GitHub, or set up with a wrong secret, never makes its owner
live) - but only
while the device can route what comes: the answer names the epoch the hub seals for (`epoch`, absent while none is
certified), the device holds that epoch's key, and every event of the answer opened.
Otherwise deliveries arrive that
route nothing here, and the fresh windows stay ADR-798's (60 s for the checks of a commit), not the slow fallback.

### A1.4 Routing events: what an event ends, who it wakes

| Event | Ends | Wakes the checks of its commit |
|---|---|---|
| `check_run` `created`, `rerequested`, or `completed` with a conclusion that is no success | the checks of its commit | yes |
| `check_run` otherwise (`in_progress`, `completed` with `success`, `neutral`, `skipped`) | nothing: the state of the commit's checks stays what it was | no |
| `check_suite`, `workflow_run` (every action) | the checks of its commit | yes |
| `status` | the checks of its commit | yes |
| `push` | everything of the repository but its own answer (since 2026-12-23) | no |
| `pull_request`, `pull_request_review`, `issue_comment` | nothing (no fresh answer they change) | no |

Amendment of 2026-12-23: a `push` changes the repository's `pushed_at`, but none of the facts the readers of its own answer take (`quota.FACTS`, section 4), so it no longer ends that answer.
No event of the feed changes those facts, so the window alone bounds them.

The response cache of section 4 keeps an event generation per repository (all of its kept answers but its own, since 2026-12-23) and per commit's checks (`sha:<commit>`); an
answer is fresh only while neither changed since its request (at most 100 000 scopes are counted; a dropped one counts
as an event of its repository).
While an owner's webhooks are live, the fresh window of the repository and of the
checks of a commit is `FRESH_LIVE_S` = 10 minutes: every event that can change such an answer ends it, so the window is
only the fallback for a delivery that never came.
Amendment of 2026-12-23: the repository's own answer (`GET /repos/{r}`, `quota.FACTS`) has no event generation, because no event ends it; for it the window of 10 minutes is the only bound, not a fallback.
So while an owner's webhooks are live, every expiry of that window counts in `agent_runner_github_fallback_reads_total{endpoint="GET /repos/{r}"}`, and that series no longer tells of stopped deliveries for this endpoint (A1.6).
The state a session reads (`pending`, `failure`, `success`) is never
older than the event that changed it; a single run's details may lag by up to the window.
A pull request gets no fresh
window: its `mergeable_state` changes with every check or status of its head, and the events of a status or of a pull
request from a fork do not name it.
Without live webhooks (an owner without a hook, or the feed silent for three
minutes) the windows of section 4 apply unchanged.
The gates of `github.merge` and of an auto-merge attempt (`auto_merge_attempt`) always ask, as before.
Since WP-29a (2026-12-21, RG-04) only those of `github.merge`: no device carries out an auto-merge attempt any more.

The branch keeper's reads use the same cache, and a `push` or `pull_request` event starts its next round early (at
least 15 s after the last one), so a moved base is merged sooner.
How the keeper's remaining reads are made (GraphQL
batches) and how an App's answers are keyed stay follow-ups 5 and 3, a task of their own.

### A1.5 Waiting for checks is one operation

`github.get_checks` takes `wait_seconds` (up to 1 800).
While the checks are `pending` the executor waits for an event
of the commit's checks, reads again after it - or after the fallback time without one (10 minutes while live, else the
minute of section 4) - and answers once they are no longer `pending` (`wait_ended: finished`), the wait ran out
(`timed_out`) or a planned restart's drain began.
It follows the commit the last read named, so a waited branch whose
head moves is followed.
A commit without any check yet (`none`: right after a push GitHub has not created its suites)
is waited for the same way, until a read after the fallback time still finds none (`no_checks`: the commit runs no
CI).
A planned restart ends the wait (`restart`; checked at least every 30 s, so a release never waits for
it).
Its session's MCP call answers `pending` after 20 s as for every long operation, and the notice
`operation.finished` tells the agent when the checks finished, green or red.
The harness tells agents to wait this way.
The wait costs one read at its start and one after each event that changed the commit's checks; an event only says
that something changed - the executor reads the checks themselves, so a forged or partial event never makes a session
believe CI is green.
Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) section 3.2 proposes that the stored delivery carries the checks' state and a wait costs no read of its own; one read of all waited heads every 60 seconds is its proposed fallback (open decision O-9), and only a delivery whose signature verified is stored, so a forged event still reaches nobody.

### A1.6 Monitoring

- Hub textfile: `agent_hub_github_deliveries_total{event}`, `agent_hub_github_deliveries_refused_total{reason}`,
  `agent_hub_github_delivery_lag_seconds_max`, `_sum`, `_count` (the time the payload names to the receipt, last hour).
- Runner textfile: `agent_runner_github_fallback_reads_total{endpoint}` (reads that asked again only because a live
  window ran out - the fallback polls), `agent_runner_github_webhook_total{what}` (`events` applied, `woken_event`,
  `woken_poll`).
- A hook whose deliveries stop shows in `agent-platform github webhook list` (`last_delivery_at`) and as rising
  fallback reads.
- Amendment of 2026-12-23: the fallback reads of `GET /repos/{r}` rise with every expiry of its live window whether deliveries come or not (A1.4), so only the other endpoints of the series tell of stopped deliveries; no alert rule reads the series.

### A1.7 The owner's checklist (replaces step 5 of section 7)

Once, by an owner of the GitHub organization DFXswiss who is also a platform operator (or the two together):

1. `agent-platform github webhook create --owner DFXswiss` - prints the payload URL, the content type, the secret and
   the events.
   The secret is shown only this once and is stored only in the hub's database.
2. GitHub: organization DFXswiss → Settings → Webhooks → Add webhook:
   - Payload URL: the printed URL (`https://<hub>/v1/github/webhooks`, reached through the existing tunnel);
   - Content type: `application/json`;
   - Secret: the printed secret;
   - SSL verification: enabled;
   - Which events: "Let me select individual events" → Check runs, Check suites, Workflow runs, Statuses, Pull
     requests, Pull request reviews, Issue comments, Pushes;
   - Active: on.
3. GitHub sends a `ping`; `agent-platform github webhook list` shows the hook with a `last_delivery_at`.
4. Once the DFX GitHub App exists (ADR-681): in the App's settings → Webhook, Active on, the same URL and the secret of
   a new `agent-platform github webhook create --owner DFXswiss` (a rotation: the organization hook's secret stays valid
   for a day), the same events; then delete the organization webhook at GitHub.

### A1.8 Load figure

`test_adr798_webhooks.py::test_ten_tasks_waiting_for_ci_cost_almost_no_requests_with_webhooks` against the GitHub double
on a virtual clock: ten tasks, each head with a CI of 60 jobs, one job of every head finishing every 20 s (with its
`check_run` delivery), the last one with the `check_suite` and `workflow_run` deliveries.
The figures the test prints:

| | Counted requests | When the task learns the result |
|---|---:|---|
| polling `github.get_checks` every 20 s (sections 2-4) | 221 | at its next poll |
| `wait_seconds` with webhooks | 41 | at once |
| `wait_seconds`, no delivery came | 41 | at the fallback poll, at most 10 minutes later |

With webhooks a wait costs a fixed number of reads per head, whatever CI takes; polling grows with every minute CI
runs (the test asserts at most 60 and at least four times fewer than polling).

### A1.9 Rejected alternatives

- **The hub reads the secret from its environment** (`AGENT_HUB_*`): a person would copy a secret onto the hub's host
  (rule E-50), and a rotation would need a restart.
  The hub makes and keeps it.
- **One secret for every owner**: whoever holds it could announce events of any repository; a hook per owner binds the
  secret to that owner's repositories.
- **Pushing the payload to the devices**: the feed carries only routed fields; a device never sees comments, diffs or
  names beyond what routes an event.
- **Routed fields in the clear in the hub's database** (the first draft of this addendum): the hub would keep the
  repositories, commits and pull request numbers of every hooked owner, which 04-crypto.md section 7 does not allow
  it; they are sealed for the platform key instead (A1.3a, owner decision of 2026-12-09).
- **Opaque tags instead of a ciphertext** (as `hub.pr_link`, ADR-608): a tag needs a key per workgroup that the hub
  cannot know, but the hub must route a delivery before it knows any workgroup; the platform key is the one key every
  reader of the feed holds.
- **A notice of its own for "checks finished"**: `operation.finished` exists, carries no content and reaches the agent
  whatever it does meanwhile; a wait that is an operation needs nothing new in the guest.

### A1.10 Consequences and follow-ups

- Waiting for CI costs no request while nothing changes.
  A missed or late delivery leaves a session at most 10 minutes
  behind; a feed that stops answering ends the long windows within three minutes, and so does a feed whose deliveries
  a device cannot open (no certified epoch, an epoch it does not hold yet): the windows are then ADR-798's.
- Rollout: the hub first, as always (ADR-758 section 6).
  A runner of before reads the sealed deliveries as events that
  name nothing; the feed names a hook's last delivery `delivered_at`, not the `last_delivery_at` such a runner goes
  live on, so it keeps ADR-798's windows until it is updated instead of waiting on events it cannot route.
- The hub keeps one more append-only table, about one row per CI job; its size shows in `agent_hub_table_bytes`.
- Follow-ups: measure fallback reads and delivery lag per hour after the release and shorten `FRESH_LIVE_S` if
  deliveries prove late; wake the conflict watch (ADR-608) per pull request from `pull_request` events instead of its
  periodic round.

## Addendum 2026-12-12: no patches in the stored result

The owner's decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git" (ADR-111 addendum 2026-12-12).
The `operation.result` event of
`github.get_pull_request` with `brief: false` keeps every changed file's path, status, additions and deletions, never
its `patch`: the session gets the patches with its answer, and git holds the code - `github.checkout` or
`github.bundle` of the head show it again at any time.

## Addendum 2026-12-14: the hub reads the deliveries of the core repositories itself

The owner's decision of 2026-12-14 (rule [E-83](../KONZEPT.md#e-83), [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md)): the hub keeps the current state of every pull request of the core repositories of `docs/a38.md` itself.
For a delivery of such a repository, `POST /v1/github/webhooks` hands its routed fields in memory to the hub's own reader after the checks of A1.1, besides storing it sealed and hinting the platform devices as before.
The reader writes what it then reads at GitHub in the clear into the tables of ADR-1137 section 4; the stored delivery stays sealed (A1.3a), and option A of 2026-12-09 stays for every other repository.
The event `pull_request_review_comment` is added to the subscribed events (A1.7).
The webhook of the hub's read-only GitHub App uses the same endpoint; its secret is a new hook of the owner `dfxswiss` (A1.2), a rotation.
Within the day the older secret stays valid, every webhook of DFXswiss signed with it gets the new secret or is removed at GitHub: the organization webhook of A1.7 step 2, where it still exists, and the webhook of the DFX GitHub App of ADR-681, where A1.7 step 4 was carried out.
A webhook missed there is refused (`401 signature_invalid`) once the older secret ended; the runbook `hub-operation.md` section 2.1 names the steps of every later rotation.
