# ADR-798: GitHub's request limit never holds up work

Status: Accepted (2026-12-08)
Amended by [ADR-809](809-github-quota-installation-cache-inline-merges-graphql-rounds.md) (2026-12-08): follow-ups 3,
4 and 5 are carried out - an App's kept answers by installation, repository and permission set (§4, §7), inline texts
for the keeper's merge commit and `github.rebase` (§2), GraphQL batch reads of the keeper's and the watch's rounds.

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-62](../KONZEPT.md#e-62)
- Deviates from DESIGN.md: no
- Summary: The REST quota of the one account all sessions work through ran out again on 2026-12-07 and 2026-12-08 although ADR-370 was in place. ADR-370 made unchanged reads free; what is left are writes and reads of things that change. This decision measures the consumers, makes a commit of text files cost two writes whatever their number, schedules every request by lane (writes first, background work never below 30 %, reads never below 5 %, a fair share per session below 50 % while the budget would not last to the reset), gives the repository and the checks of a commit again without asking while they are fresh, sends the same read once when several sessions ask at the same time, and stops held operations from expiring at the reset. GitHub's webhooks and the organization's GitHub App are decided as the next steps with a checklist for the owner. Supersedes in part ADR-370 (sections 2 and 4).

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-08: „GitHub-Limit darf nicht ein problem sein, suche dafür eine robuste lösung! denke gross und
grundsätzlich". The rule of 2026-12-01 quoted in ADR-370 stands: „wir haben genug speicher und rechenkapazität, es gibt
keine knappheit, wenn es irgendwo zu überlastungen kommt dann ist es ein bug". No paid GitHub plan and no paid minutes.

### Observed

- 2026-12-07, 21:00-21:56 UTC, and 2026-12-08, 08:00-08:57 UTC: the `core` quota of the platform's GitHub account (5 000 per hour),
  the account every `github.*` type of the DFX organization acts with, was 0. Tasks could not push, open pull requests,
  read checks or post review comments for up to an hour. On 2026-12-08 at 09:31 UTC `core` was at 412 of 5 000 again
  (reset 09:56), `graphql` untouched at 5 000; this pull request's own first checkout waited from 09:34 to 09:57.
- Operations that expired instead of waiting: on 2026-12-07 operations held for the quota ended `expired` with
  `timeout` right after the reset (for example requested 21:17-21:20 UTC, ended 21:56:21-21:56:29: `github.get_pull_request`,
  `github.get_checks`, `github.commit`, `github.comment`, `github.merge_base`); of the operations requested 20:00-21:00
  UTC alone 43 `github.get_pull_request`, 20 `github.get_checks`, 19 `github.commit`, 14 `github.checkout` and 4
  `github.comment` ended so, of those requested 21:00-22:00 another 13 `github.get_pull_request`. Cause: a pre-check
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
journal of `test_commit.py`, `test_hot52_quota.py`, `test_adr798_budget.py`). ADR-370 made a read of something that
did not change free (`304`) and an object named by its SHA free (kept), so only writes and reads of things that changed
count:

| Type | Counted requests before this decision | After |
|---|---|---|
| pre-check of every type with `repo`: `GET /repos/{r}` | 1 whenever any branch of the repository moved since the token's last read (GitHub changes `pushed_at`); in this repository that is most of them | 0 while fresh (5 min, or until a write of the platform to the repository) |
| `github.get_checks`, `checks` of a brief `github.get_pull_request`, while CI runs | 2 per poll (check runs per hundred, the combined status): a workflow of many jobs changes them between two polls | at most 2 per minute and head, whoever asks |
| `github.get_pull_request` | 1-3 for the pull request (`mergeable` read again after 1 s and 2 s while GitHub computes it), files and comments per page | the same |
| `github.commit` of N changed files | N blobs + tree + commit (+ ref and repository reads) | tree + commit (texts go inline into the tree), + one blob per binary file |
| `github.push`, `github.create_branch` | ref, compare, ref update | the same |
| `github.comment` with `a38_review` | the guard's reads (commits, compare, `REVIEW.md`, files) + the comment | the same |
| branch keeper, per pull request and round | 0-2 (`304` while the base and the head did not move) | the same, and never below 30 % |

The meter of ADR-370 (`agent_runner_github_requests_total{type,endpoint,outcome}`) runs on every daemon; a session of
the platform cannot read the monitoring, so the production split by endpoint is not part of this record. The
query that names it for an hour of normal load is
`topk(20, sum by (type, endpoint) (increase(agent_runner_github_requests_total{outcome="counted"}[1h])))`; it is the
first check after the release (Consequences).

Estimate for 2026-12-08 08:00-09:00 from the two tables (an average commit in this repository changes eight files, an
average poll of a session waiting for CI changes both check reads): commits about 1 800 (167 x 11), pull request reads
about 1 300, pushes about 450, check reads about 350, comments about 400, bundles and checkouts about 600, the rest
and the keeper about 500 - some 5 400 counted requests, which matches a quota that ran out before the hour ended. With
this decision commits fall to about 500 and the check and repository reads to about a third.

### Why ADR-370 was not enough

ADR-370 made polling of unchanged things free and let the keeper wait below 20 %. It left four gaps: (1) the writes
of a commit grow with its files; (2) reads of things that change - the checks of a head while CI runs, the repository
whose `pushed_at` moves with every push - are counted on every poll, and ten sessions waiting for CI poll them every
few seconds; (3) apart from the keeper's own check every request could use the budget to 0, background reads included,
and one busy session could use up what the others needed; (4) the end of the quota still failed work - operations held
longer than 29 minutes expired at the reset.

## Decision

### 1. Measure

The meter of ADR-370 stays and counts two new outcomes, `fresh` (answered from a fresh kept answer, section 4) and
`coalesced` (answered by the same read on its way, section 4); the reads of the pull requests' outcome count as type of
work `outcomes`. The figures of the Context are the platform's operation journal and the code paths counted against the
double; the production split by endpoint comes from the query above after the release, and section 6 is built against
it.

### 2. A commit of text files costs two writes

`github.commit` sends every changed file that is UTF-8 text without a NUL byte inline in `POST /git/trees`
(`content` instead of `sha`, decided per path, up to 2 MiB per commit, `commit.INLINE_BYTES`); every other file, and
every text beyond those 2 MiB, is posted as a blob, each content once. A commit then writes the tree and the commit,
plus one blob per file that is no text or does not fit. The tree SHA GitHub answers must still equal the local one; if
GitHub refuses the tree that carries texts inline (a retryable failure aside) or builds another one, the texts are
posted as blobs and the tree is built again from the SHAs, so neither fails a commit. The
keeper's merge commit and `github.rebase` kept their blobs (follow-up 4; inline as well since ADR-809).

### 3. One budget scheduler per quota owner

Every request is admitted by the budget of its quota owner (the gate of ADR-370 section 3: the GitHub account, an App's
installation, an App's JWT) before it is sent (`quota.Budget.hold`). Its lane comes from the method and the type of work
(`quota.lane_of`):

| Lane | What | Goes while the budget's share left is |
|---|---|---|
| `write` | every `POST`, `PATCH`, `PUT`, `DELETE`, and every further request of a step (a pre-check or an executor's attempt) that sent a write to a repository or a GraphQL mutation (not the mint of an App token) - a step that began writing finishes, such as the verification reads after a push (`Note.wrote`) | always (until GitHub's own 0, where the gate waits for the reset as before) |
| `read` | the reads of operations and of everything a person waits for | at least 5 % (`FLOOR_READ`) |
| `background` | the branch keeper with the conflict watch and the moved-target check (`keeper`), the outcome reads (`outcomes`) | at least 30 % (`RESERVE_SHARE`, ADR-370's 20 % raised) |

Below 50 % (`FAIR_FROM`), and only while the budget is used faster than its window passes - less of it left than of
the hour (`Budget.behind`), so that at this pace it would end before the reset - a read of a session that spent more
than its even part of the window waits too: the limit without the last 5 %, split between the sessions that spent a
request of their own in it (`Budget.fair`; what the keeper and the outcome reads do for a session is not counted) - and
only until the window has passed as far as the budget, when it is on pace again (`Budget.left`), not until the reset.
One session cannot use up what the others need, and nobody waits while the budget lasts to the reset (Review 2: with 30
sessions, six of them working, 2 502 requests spent at minute 38 nobody is held; at minute 27.8 the six wait 134 s). A held request fails `rate_limited` with the seconds of its wait and writes them into the
step's note (ADR-370 section 4): a pre-check is held, an executor waits, the keeper skips its round - all go on by
themselves at the reset, nobody is asked. The central executor runs one daemon (ADR-538), so its gates are the one
scheduler per quota owner of the platform; a device of an organization keeps its own until D-538-1.

### 4. Ask once: fresh answers and one request for the same read

- **Fresh answers** (`quota.fresh_for`): a kept answer of the repository (`GET /repos/{r}`) is given again without
  asking for 5 minutes, the check runs and the combined status of a commit named by its SHA for 60 seconds. A write of
  the platform to the repository ends this at once (`ResponseCache.written`, a write generation per repository; an
  answer that was on its way during the write is stale). The gates of `github.merge` always ask (`UNFRESH_KINDS`). A
  session waiting for CI sees a check at most a minute late; the brief `github.get_pull_request` reads the checks the
  same way.
- **One request for the same read** (`quota.Flights`): while a `GET` is on its way, the same read of the same token
  waits for its answer; a read after a write of the repository never joins one from before it; a failed read gives
  nothing, each caller then asks itself.
- Kept answers stay keyed by the token's digest (ADR-370 section 2; an App's installation tokens by installation,
  repository and permission set since ADR-809): an answer is only ever given to the token GitHub gave
  it to. Only successful answers are kept, so a refusal is never fresh; access that GitHub withdraws within the 5
  minutes of a fresh repository answer is met by the executor's own requests, which are refused as before. A
  repository answer that does not grant push is never fresh (`quota.keeps`): a right a person grants after
  `repo_read_only` is seen by the next pre-check at once.

### 5. Never fail for the quota

- The 29 minutes of an `accepted` operation count from the end of its hold, not from its request
  (`Pipeline._accepted_age`); a held operation runs at the reset.
- Every path goes through the pipeline's hold and wait of ADR-370 section 4 - review comments and check reads included,
  since both are operations - and the scheduler's refusals are `rate_limited` failures like GitHub's own, so they are
  held, never rejected. The task list shows „Wartet auf GitHub-Kontingent – weiter um {time}" as built by ADR-370 stage 3.
- Monitoring: the alarm `agent-runner-github-quota-low` (below 20 %, warning, routed like every platform alarm) and
  the panels "GitHub quota" and "GitHub requests by type of work" of ADR-370 stage 2 stay; the new outcomes show in the
  panel. The alarm now means: the reserve of the background work is already in use.

### 6. Events instead of polling (decided, the next step)

GitHub's webhooks of the organization's App (`check_run`, `check_suite`, `workflow_run`, `status`, `pull_request`,
`pull_request_review`, `push`, `issue_comment`) reach the hub at `POST /v1/github/webhooks`, verified with the App's
webhook secret (`X-Hub-Signature-256`, HMAC SHA-256 of the raw body; a delivery that does not verify is refused and
counted); the hub keeps each delivery's kind, repository, head SHA, number and action (append-only, rule E-66) and hands
them to the central executor through a device feed. The executor (a) ends the fresh answers of what an event touched,
so its windows can grow to 15 minutes while the feed is live (the slow fallback poll), and (b) tells the sessions that
wait for the checks of a head when they finished, so "waiting for checks" costs no request. Not built in this pull
request: it is a change of its own through the hub (route, store, feed), the executor and the notice to sessions, and
after sections 2-4 it saves the remaining check reads of changing CI (the burst below: 404 of 1 210 requests left).

### 7. A quota of its own: the organization's GitHub App (ADR-681, carried out)

ADR-681 decided that a team organization acts through its own GitHub App; the code is in place, the DFX organization
does not use it yet. An installation token has its installation's own quota: 5 000 per hour, plus 50 per repository and
50 per user of the organization above 20 each, at most 12 500 (15 000 for an organization on GitHub Enterprise Cloud),
apart from any person's account. The person's account is then used only where a person's identity is required (a
private organization, ADR-113 section 1; a task's explicit choice). What an admin of DFX does once (the guide is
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

- **`git` over HTTPS for commits and pushes.** A Git push (`git-receive-pack`) does not count against the REST quota,
  and the runner already speaks Git's smart HTTP without the `git` binary for fetches (HOT-58, `gitwire`), so ADR-015's
  reason - no binary, nothing of the repository runs - would hold for a native push as well. Not taken now: with
  section 2 a commit of text files costs two writes, so the gain is small, a second write path doubles what branch protections, fork
  routing and the verification of commits must be proven against, and a commit of a GitHub App is only signed by
  GitHub when GitHub creates it through the API (ADR-681 section 4). To be looked at again if the meter shows commits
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

1. Webhooks into the hub, the device feed, the executor's consumer and the "checks finished" notice (section 6).
2. The DFX GitHub App (section 7, the owner's checklist), then the per-hour figure of the meter per quota owner.
3. Kept answers of an App keyed by installation, repository and permission set (section 7). Done: ADR-809.
4. Inline texts for the keeper's merge commit, `github.merge_base` commits and `github.rebase` (section 2). Done: ADR-809
   (a `github.merge_base` merge is committed by `github.commit`, inline since this decision).
5. GraphQL batch reads for the keeper's and the watch's rounds over many pull requests. Done: ADR-809.
6. The production split by endpoint (section 1's query) for an hour of normal load after the release, added to this ADR.
