# ADR-1051: One GitHub budget across the central executors; writes never meet GitHub's 0

Status: Accepted (2026-12-12)

- [KONZEPT](../KONZEPT.md): [E-19](../KONZEPT.md#e-19), [E-62](../KONZEPT.md#e-62), [E-66](../KONZEPT.md#e-66), [E-76](../KONZEPT.md#e-76)
- Deviates from DESIGN.md: no
- Summary: On 2026-12-12 the hourly `core` budget of the DFX App installation (6 750) reached GitHub's own 0 35 minutes into its hour; three central executors each scheduled on their own figures, and a Review 1 comment waited 171.7 s. The executors now report their budgets to the hub every ten seconds;
  the hub merges them into one view per identity and resource and decides the floors of the lanes from the measured rates - reads never use what the writes need until the reset plus a margin, background work only what the steps a person waits for leave over.
  Every request of an operation type that writes is in the write lane, and a write is sent once even at a closed rate gate.
  The hub shows every budget to the platform's admins and the operator and alarms below 30 % early in the window and on every hold of a step a person waits for.
  The CI controller, a fourth consumer of the same installation, reports its budgets through the runner; it polled as background work until the addendum of 2026-12-15 made its polls reads of its own session.
  Two webhook alarms show an App that does not send every routed event and a hook silent for 30 minutes while its owner has open pull requests.
  Amends ADR-798 section 3.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner's requirement: no step a person waits for - comments, reviews, pushes, pull requests created, made ready or
merged, CI reads - ever waits for GitHub's quota.

### Observed (2026-12-12)

- The DFX organization acts through the GitHub App `dfx-agent` (ADR-681, ADR-798 section 7).
  Its installation's `core`
  budget is shared by every DFX task; GitHub named a limit of 6 750 per hour.
- 16 of 55 working tasks got `operation_waiting reason=github_quota` between 14:42 and 15:07:16 UTC.
  All 27 waits had
  the same `until`, GitHub's `x-ratelimit-reset` 15:07:16: the primary limit, used up 35 minutes into the window that
  began at 14:07:16 - not a secondary limit.
- A Review 1 comment (a write) waited 171.7 s. `client._ask` ran `_gate_wait` for every request, writes included:
  `blocked_until` was 165 s away, more than `RATE_WAIT_MAX_S`, so it failed `rate_limited` and the pipeline held it to
  the reset.
  The comment's own A38 guard reads before it were in the read lane and held as well.
- At least three central executors (daemons) served the hour.
  Each kept its own `RateGate` keyed
  `installation:<id>` with its own `Budget`, reserve and fair share and no view of the others: the 30 % background
  reserve and the 5 % read floor of ADR-798 acted on each daemon's last own answer from GitHub, and the fair share
  counted one daemon's sessions.
  ADR-798 section 3 had assumed one central executor per quota owner.

### Measured load of the hour 14:07-15:07

The platform's operation journal by type (all devices): `get_pull_request` 302, `bundle` 146, `commit` 135, `push`
122, `checkout` 110, `comment` 111, `get_checks` 75, `update_pull_request` 75, `get_issue` 61, `list_commits` 35,
`merge_base` 45, others about 126 - 1 343 operations. 6 750 counted requests in 35 minutes is about 11 550 an hour,
some 8.6 per operation with the background work (the keeper, the conflict watch, the outcome reads) and the CI
controller (section 6); about 600 of them were write methods in the busiest hour, about 3 100 an hour in the write
lane once every request of a writing operation counts there (section 3).
Only the operations per type and that total
are measured (6 750 used up 35 minutes in, about 11 550 an hour extrapolated).
The split the replay uses
(`tests/platform/runner/github/replay.py`, `CALIBRATED`) is calibrated to that total, its parts are estimates from the
code paths (follow-up 3): 6 996 requests of operations (5.2 per operation; write lane 3 103, read lane 3 893), 4 310 of
background work, a quarter of it the CI controller's polls, and 244 status writes of the CI controller (two per pushed
head).

## Options and their effect

- Option: A budget shared across the executors and the CI controller, lanes decided by the hub from the measured rates (this decision)
  - Effect on the hour: No write meets GitHub's 0 at any load the writes alone fit into; reads a person waits for keep everything the writes do not need; background work gets only the rest
  - Taken: yes
- Option: Fewer requests per operation (#1052: one read token per installation and repository, GraphQL brief reads, the keeper's and the watch's reads, a read cache of the A38 guard, the CI controller's open pull requests)
  - Effect on the hour: 59 % fewer counted requests on a test load: about 2.1 instead of 5.2 per operation
  - Taken: #1052
- Option: Webhooks live for the DFX App (its `events`, ADR-798 A1; section 7 alarms on their loss)
  - Effect on the hour: about 350-450 fewer (polls instead of deliveries)
  - Taken: open, owner (the App's settings)
- Option: A second App installation (an own budget for part of the tasks)
  - Effect on the hour: +6 750 an hour
  - Taken: open, owner
- Option: GitHub Enterprise Cloud
  - Effect on the hour: 15 000 an hour per installation
  - Taken: open, owner (paid: team rule of ADR-798)

The replay takes the cost per operation as a parameter (`replay.at_mean`: the hour's profile of the types and its
background work scaled to a mean): 5, 6 and 7 counted requests per operation before #1052, 2, 2.5 and 3 after it;
`replay.CUT` is #1052's measured cut (2.1).

## Decision

### 1. Measure what each executor spends, per lane

Every counted request is counted per lane (`quota.Budget.spend`), every hold - by the scheduler, by the rate gate or by
GitHub's own `403` at 0 - per lane with its longest wait (`quota.Budget.waited`), and the time of GitHub's last word
is kept (`quota.Budget.seen`).

### 2. One view per identity and resource at the hub

Every central executor reports every `view.NEXT_S` (10 s) `POST /v1/device/github-budgets` (`agent_runner.github.
budgets`): per identity (`account:<id>`, `installation:<id>`, `app:<id>`, any other rate gate's key only as a digest)
and resource GitHub's last word to it, what it counted, held and held longest per lane since its last report, and the
sessions that spent a request of their own in the window.
Only platform devices report (`403` for an organization's
device: the view is the platform identities', and an organization's device schedules on its own word until D-538-1).

The hub (`agent_hub.github_budgets`) keeps each executor's newest word (`hub.github_budget_word`), adds the counts up per
minute (`hub.github_budget_count`) and the sessions per window (`hub.github_budget_window`) - no row is deleted (E-66) -
and answers the merged view of each reported budget: of the words younger than `view.FRESH_S` (2 minutes) of a window
that has not ended, the earliest reset, the lowest remaining of that window and the highest limit; the sessions of
every executor; the floors of the lanes (section 3), the floors of the next window (`following`: the operations held
to a reset go on all at once, before the next report brings the new window's view), and the low alarm.

The executor goes by the view for `view.VALID_FOR_S` (60 s): the scheduler takes the lower remaining and the earlier
reset of GitHub's word to it and the view (less what it counted since, `quota.Budget.current`), the hub's floors
(`quota.Budget.basis`) and the sessions of all executors for the fair share (`quota.Budget.fair`).
A hub out of reach
never blocks a request: once the view has run out the executor goes by its own word and its own floors (40 % and 15 %,
`quota.RESERVE_SHARE`, `quota.FLOOR_READ`).
A report the hub did not take gives its counts to the next one.

The hub decides; the executor measures, reports and carries out the floors it was sent (E-76, ADR-820): the floors are
the hub's (`agent_hub.github_budgets.view.floors`); the executor's own shares are only the fallback while it holds no
view, as before this decision.

### 3. Lanes: writes never meet GitHub's 0

- **Write** - every write method, every further request of a step that wrote (ADR-798), and now every request of an
  operation type that writes (`quota.WRITE_KINDS`: comment, commit, push, create branch or pull request, update a pull
  request or an issue, create an issue, merge, merge base, rebase, re-run; and the hub's Ready and dispatch orders since
  the addendum of 2026-12-22): a comment's guard reads and a push's pre-check reads no longer hold the write a person
  waits for.
  A write never waits for the scheduler, and it is sent
  once even while the executor's rate gate is closed (`client.GitHubClient._gate_wait`): the gate is a daemon's last
  word, GitHub's own refusal decides.
  When GitHub refuses it at 0, the step is held to the reset as before.
- **Read** (a step a person waits for) waits below the **write reserve**: what the write lane needs until the reset at
  its rate of the last hour, plus a margin of `view.WRITE_RESERVE_SHARE` (15 %) of the limit at the start of the
  window, falling with the time left to `view.WRITE_RESERVE_END_SHARE` (5 %) at the reset - for what the rate does not
  foresee, such as the operations held to a reset. 15 % is the measured write rate's size: about 600 write methods in
  the busiest hour are 9 % of 6 750, and the margin covers them twice before the measured rate itself is added.
- **Background** waits below the read floor plus what the reads need until the reset at their rate, and never below
  `view.BACKGROUND_SHARE` (40 %, 30 % since ADR-798): it only uses what the steps a person waits for leave over.
  Its
  types of work (`quota.BACKGROUND_KINDS`): the conflict watch (`keeper`, the name of the branch keeper, which left
  the runner with ADR-1316 P9a; the moved-target check was part of it until the hub took that check over, ADR-1316
  P9b, `agent_hub.movedtarget`) and the outcome reads (`outcomes`); the CI controller's polls (`ci`) were among them until the addendum of
  2026-12-15 made them reads of a session of their own.
  The reads of the repository overview of ADR-1035 (`overview`) were among them until their device reader was removed (ADR-1137 section 9).
  Since 2026-12-15 the auto-merge facts of the conflict watch's rounds are among them too (`auto_merge`, `github.automerge.KIND`; before, they ran as `other` in the read lane).
  An auto-merge attempt is not (`auto_merge_attempt`, `github.automerge.ATTEMPT_KIND`): it reads under `github.merge`'s lock in the read lane.
  Status of 2026-12-21 (WP-29a, RG-04): no device carries out an auto-merge attempt any more, so the type of work `auto_merge_attempt` and `ATTEMPT_KIND` are removed; `quota.UNFRESH_KINDS` holds only `github.merge`.
  A GraphQL query of background work is a read (`graphql_read`): sent as
  `graphql`'s `POST` they would be in the write lane, never held below a floor, able to use up the write reserve, and
  a refused one would count a write hold and raise `github_person_held` although nobody waits for it.
  A hold of
  background work raises no alarm.
- The rates are measured over a whole window (`view.RATE_S`): a burst of held operations at a reset is real demand and
  must not become the rate of the hour.
- The fair share of ADR-798 stays: the limit without the write reserve, split between the sessions of every executor.
  Amended on 2026-12-23 (addendum below): it holds only below the hub's floor `fair`, under which the reads' own demand until the reset is no longer covered.

**When the shared budget is nonetheless at 0.**
The write is still sent once (above).
Another identity of the task is
not tried: an operation acts with the identity its resolution chose (`github.identity.resolve`, KOR-47, ADR-078,
ADR-628), and a default that cannot act holds the operation, it never falls through to another account - a write in
the name of another account would act as someone who did not act (ADR-798, "More accounts in turn").
More capacity is
a second identity chosen for tasks on purpose (a second App installation), not a fallback at 0.

### 4. Replay

`tests/platform/runner/github/test_adr1051_replay.py` replays the hour: the journal's operations by type, evenly over
the hour, round robin over three executors and 55 sessions, and the CI controller as the fourth consumer (its polls as
reads of its own session since the addendum of 2026-12-15, before as background work, two status writes per pushed
head, its report through the runner of one executor); their requests
through the real `quota.Budget` and the hub's real `view.merge` every ten seconds; GitHub as a counter of `limit` per
hour, refused at 0.
Two hours of the same load come first, so the rates and the held operations settle.
The longest
wait of an operation a person waits for in the measured hour, per lane (the CI controller's status writes wait exactly
when the writes do; the figures since the addendum of 2026-12-15, those before it in brackets where they differ):

| Requests per operation | Load | Budget | Write | Read | GitHub at 0 |
|---|---|---:|---:|---:|---|
| 5.2 (calibrated to the measured total, split estimated) | 1x | 6 750 | 0 s | 3 600 s (796 of 855 reads; before 2 867 s, 615) | never |
| 5 / 6 / 7 | 1x | 6 750 | 0 s | 3 074 / 3 600 / 3 600 s (before 1 998 at 5) | never |
| 5 / 6 / 7 | 2x | 6 750 | 0 / 1 346 / 2 641 s (before 2 629 at 7) | 3 600 s | 5: never; 6, 7: yes - the writes alone are 7 636 and 8 827 an hour |
| 5 / 6 / 7 | 3x | 6 750 | 3 346 / 3 599 / 3 599 s (before 3 340 at 5) | 3 600 s | yes - the writes alone are 9 667 and more |
| 2 / 2.5 / 3 (after #1052) | 1x | 6 750 | 0 s | 0 s | never |
| 2 / 2.5 / 3 | 2x | 6 750 | 0 s | 370 / 3 600 / 3 600 s (before 0 / 2 862 / 3 600) | never |
| 2 / 2.5 / 3 | 3x | 6 750 | 0 s | 3 600 s | never |
| 2.1 (#1052's measured cut) | 1x / 2x / 3x | 6 750 | 0 s | 0 / 997 / 3 600 s (before 0 / 0 / 3 600) | never |
| 2.1, the hub out of reach | 1x | 6 750 | 0 s | 0 s | never |
| 3, a second installation | 2x | 13 500 | 0 s | 0 s | never |
| 3, Enterprise Cloud | 2x | 15 000 | 0 s | 0 s | never |
| 3, three installations | 3x | 20 250 | 0 s | 0 s | never |

So: with this decision no write - of an operation or of the CI controller - waits and GitHub never reaches 0 while the
writes alone fit into the budget, at every cost and load the replay runs; the measured hour's reads need more than
6 750 and wait until #1052 is in; with it nobody waits at today's load.
At twice today's load the reads now wait at every cost (from 2.0 requests per operation, at #1052's measured cut
997 s), since the CI controller's polls are among them (addendum of 2026-12-15); before, they waited from 2.5.
Three times today's load holds reads at every cost: that
needs a second installation or Enterprise Cloud - no scheduler makes the reads and writes of a busier hour fit into
6 750.

### 5. Monitoring and alarm

- Hub textfile (`agent_hub.storage.textfile`): per identity and resource `agent_hub_github_budget_limit`,
  `_remaining`, `_reset_timestamp_seconds`, and per lane `_floor`, `_rate`, `_held`, `_held_longest_seconds`.
- Rules (`deploy/monitoring/alerting/agent-platform.yaml`): `agent-hub-github-budget-low` (warning) while less than
  30 % is left more than 15 minutes before the reset; `agent-hub-github-budget-person-held` (critical) on any hold of a
  read or a write in the last 15 minutes.
  Amended by [ADR-1914](1914-every-github-quota-wait-is-a-defect.md) section 4: `agent-hub-github-budget-person-held` is retired and replaced by the counter rule `agent-hub-github-quota-wait` (critical) on the lanes `write`, `read` and `operation`.
  `agent-hub-github-quota-wait-background` (warning) covers `background`, so one hold raises one critical alert; the gauge `agent_hub_github_budget_held` stays for the view.
- The platform: `GET /v1/platform/github-budgets` (platform admins) shows every budget with its rates, floors, holds
  and both alarms; the executor writes the outbox audit `runner.alert` (target `github_budget`, alerts
  `github_person_held` and `github_budget_low`), once per identity, resource and window, where the platform's other
  operator alarms already are.

### 6. The CI controller is the fourth consumer

The CI controller (`agent_runner.ci`, the App `dfx-agent`, formerly `dfx-agent-ci`) acts through the same installation
and polls every repository every minute (open pull requests up to ten pages, the newest comments, the Review 1
comments), with rate gates and a cache of its own: none of it reached the executors' figures.
Its gates are now keyed
exactly like the executors' (`installation:<id>` with the numeric installation ID, `app:<id>` with the App's numeric
ID for its JWT - from its configuration's `app.app_id`, else from its first `GET /app` - never the App's client ID),
so the hub adds its requests to theirs; its requests are the type of work `ci` - background work, so its polls wait
below the hub's floors while its status and check-run writes are writes by their method (amended 2026-12-15, below:
its polls are reads) - and a background task of
its own (`agent_runner.ci.budgets.Budgets.run`, like the daemon's `budgets.run`) reports its budgets every 10 s, or
the period the hub named, through the local socket to the runner's CI area (`budgets`), which sends them to the hub
like an executor's own report and hands the view back.
Each report has a time limit of its own
(`ci.budgets.REPORT_TIMEOUT_S`, 15 s): the controller's polls, its steps and its status writes never wait for the
runner or the hub.
A runner without the operation, a hub out of reach or a report over its time limit leaves the
controller on its own word, as for every executor.
Amended on 2026-12-22: [ADR-2032](2032-webhook-deliveries-replace-github-reads.md) proposes that the controller's poll ends and its inputs come from the hub's stored deliveries (package S10), and that the hub counts its own requests (package S0), which this decision's view does not hold.

### 7. Webhook alarms

Measured: the DFX App's public `GET /apps/dfx-agent` answers `events: []` since 2026-12-10 15:45:56Z, and no delivery
reached the hub after 15:53Z.
Every fresh window of ADR-798 A1 and every wait for checks then falls back to polling, and
nothing alarmed for two days.
Same alert path as the budget alarms:

- **Events of an App** - each executor reads the `events` of every App it acted through (`GET /app` with the App's JWT)
  at its start and hourly, the CI controller its own App's; the hub answers the events the platform routes
  (`agent_hub.webhooks.deliveries.EVENTS` without `ping`) that an App does not send.
  Alert `github_app_events` (log
  line and audit row `runner.alert`, target `github_app`), hub metric `agent_hub_github_app_events_missing`, rule
  `agent-hub-github-app-events-missing` (critical).
- **A silent hook** - the CI controller reports the open pull requests per GitHub owner of the repositories it polls;
  the hub keeps them only for owners with an active hook and answers the seconds since the last delivery of that
  owner's active hooks (their creation while none came).
  More than 30 minutes while the owner has open pull requests is
  the alert `github_webhook_silent` (target `github_hook`), metric `agent_hub_github_hook_silent_seconds`, rule
  `agent-hub-github-hook-silent` (warning).
  Owners whose repositories the controller does not poll are not covered.
- `GET /v1/platform/github-budgets` lists both (`apps`, `owners`).
  The App's settings are the owner's to fix; this
  decision only makes the loss visible within the hour.

### Addendum of 2026-12-15: the CI controller's polls are reads

Measured: from 11:53 to 12:21 CET on 2026-12-15 the CI controller released with this decision refused its own reads
(`ci.github_failed ... error=rate_limited`, 1 088 reads of the definition, 248 of the migration series, 138 of the
orders, 16 release compares) while GitHub answered the same installation with 5 490 of 7 850 left, also after the
reset; no check of any repository started, and the controller was rolled back.
The background floor of section 3 is the read floor plus the reads' whole demand until the reset: on a busy day that is
more than is left in the window, and a background lane waits for the whole hour.
That is right for the conflict watch (the keeper until ADR-1316 P9a), the outcome reads and the overview, which nobody waits for; it is wrong for the CI
controller, whose every poll a person waits for (the checks of a pull request, the release pull requests).
So the controller's requests (`ci`) are no background work any more: its polls are reads, which wait below the read
floor (the write reserve) or while the fair share of their session holds them, like a session's reads; its status and
check-run writes stay writes.
Its requests count for a session of its own (`ci.github.CI_SESSION`), so the fair share of section 3 bounds its polls
like a busy session's once the budget falls behind its window; the name is no session ID, and the report to the hub
leaves it out.
The replay of section 4 (`tests/platform/runner/github/replay.py`) shows the price: at today's load nothing waits, as
before; at twice today's load the sessions' reads now wait up to about 17 minutes of the hour (before: none, while the
controller's polls waited the whole hour); at three times, reads wait as before.
Section 3's list of background work, section 4's replay table and its sentences, section 6's "background work", the
Summary's line on the controller, the Consequences' "Reads wait only while ..." and the share of the background work
in Follow-up 3 are amended by this.

### Addendum of 2026-12-21: a hold below a floor of the hub ends with the view that named the floor

Observed on 2026-12-21 in one task of the DFX organization: waits of up to about 15 minutes, each ending at the reset of the DFX App installation's `core` window (09:56, 11:56 and 12:56:49 UTC), and later ones to 13:56:51 UTC.
A checkout for a Review 1 subagent waited from 12:42 to 12:56:49 UTC, and the subagent polled the operation for 14 minutes.
The operations acted through the App installation (`dfx-agent[bot]`, the organization's default identity); the task owner's personal token, which had 4 978 of 5 000 left, was not used by them and is not the budget that ran low.
In the minutes before that reset, checkouts that cost no counted request (a commit already kept, a fresh answer) went on in seconds, while those that needed one were held; the journal does not show whether the scheduler or GitHub's own 0 held them, and the hub's figures of that day were not read.
The mechanism this addendum changes is in `quota.Budget.hold`: a read below a floor waited until GitHub's reset, and the pipeline parked its operation for exactly that time.
The hub's floors hold for `view.VALID_FOR_S` only, are decided anew every `view.NEXT_S`, and fall with the time left in the window (the margin from 15 % to 5 % of the limit, the write lane's need until the reset), so a hold to the reset on one view of them could outlast them.
The held reads then all went at once at the reset, into the floors of the following window.
Decision: a request held below a floor of the hub waits at most until the hub's view that named the floor runs out (`quota.Budget.recheck`; the pipeline's own margin before it checks again keeps a short hold from a busy loop); then the scheduler admits it under the next view or holds it again.
The floors are the hub's under the condition of `quota.Budget.basis`: a view that has not run out, and either its window has not ended or it names the floors of the following window.
A floor of the daemon's own (no view of the hub, or a view whose window ended without following floors) still held to the reset, since such a floor is a fixed share of the limit while the remaining only falls within a window;
superseded by the addendum of 2026-12-22 "a hold below the daemon's own floors is checked again too" below (Review 2 of #1906): such a hold lasts at most `quota.OWN_FLOOR_RECHECK_S`, since the next report may bring a view.
GitHub's own 0 (the rate gate) still holds to the reset.
No floor, lane, rate or write rule changes: the hub decides the floors as before, and the daemon only stops holding a request past the decision that held it (E-76).
The replay of section 4, run once with every floor hold to the reset and once with this addendum, gives for the read operations of the measured hour (reads that waited, mean, median of those that waited, longest):

| Case | Before | With this addendum |
|---|---|---|
| #1052's cut, twice today's load | 410 of 1 710, 118 s, 488 s, 997 s | 444 of 1 710, 100 s, 330 s, 948 s |
| #1052's cut, 2.5 times | 1 947 of 2 138, 1 653 s, 1 833 s, 3 600 s | 2 118 of 2 138, 1 567 s, 1 460 s, 3 600 s |
| Calibrated hour, today's load | 796 of 855, 1 683 s, 1 822 s, 3 600 s | 854 of 855, 1 579 s, 1 478 s, 3 598 s |

So the mean wait of the reads is 15 %, 5 % and 6 % shorter in the three cases, and the median of the reads that waited 32 %, 20 % and 19 % shorter, while more reads wait at all (410 to 444, 1 947 to 2 118, 796 to 854: a short hold ends sooner, so more reads meet the floor once);
none is removed while an hour needs more than the installation's limit: GitHub's remaining ends each measured hour at about 5 % of the limit (corrected by Review 2 of #1906, which said "15 to 30 % shorter").
Section 4's table and the Consequences keep the figures before this addendum; with it, the row of #1052's measured cut at twice today's load reads 948 s instead of 997 s.
What this does not change: when the reads and writes of an hour need more than the installation's limit, reads still wait; that needs fewer requests or more capacity (follow-up 2).
The runner's waiting sentence of a held operation and the task overview's text (`reason.github_wait.at`) now name the time of the next check ("checks again at"), since the operation may be held again then.
The monitoring of section 5 changes meaning: a held request is held once per view now, so `held` counts one hold per recheck, and `_held_longest_seconds` is capped near `view.VALID_FOR_S` for a hold below the hub's floors (and, since the addendum of 2026-12-22 "a hold below the daemon's own floors is checked again too", below the daemon's own floors at `quota.OWN_FLOOR_RECHECK_S`),
while the rate gate's holds at GitHub's own 0 still last to the reset; neither shows any more how long an operation waited in all.

### Addendum of 2026-12-22: the hub's orders for a finished pull request are writes

Measured on 2026-12-22 for the DFX App installation's `core` budget (limit 7 850): about 1 000 writes and 400 reads counted per 10 minutes; from 13:20 to 13:30 UTC 2 704 left with about half the window to the reset, 828 reads held in those 10 minutes and one for 34 minutes; finished pull requests (agent#2034, #2035) waited for reads held in that time.
The read floor of section 3 was the margin plus the writes' whole demand until the reset: 785 + 3 000 = 3 785, above the 2 704 left.
The floor stays: a rule that let the reads use part of the writes' projected demand (their share of the window by the lanes' rates) was tried, and the replay of section 4 run with it made writes meet GitHub's 0 in cases where the writes alone fit the budget (for example 1 643 s of write waits and 836 refusals at three times #1052's cut, none before), against the guarantee of section 3.
Reads wait while an hour needs more than the limit; that needs fewer requests (follow-up 2), not a lower floor.
What this addendum changes is the lane of what a finished pull request needs from a device, so that a held read no longer stops it.
The lanes of section 3 gain two types of work that write (`quota.WRITE_KINDS`): `github.ci_ready` and `github.ci_dispatch`, the hub's orders a device carries out for a finished pull request (`agent_runner.github.automerge.ready`, `dispatch`).
Their reads of the head, the draft and the reviews are the pre-checks of the Ready mutation and of the start of the light checks; before, they ran as `other` in the read lane, and a held read lost the hub's order of the head.
The fair share of section 3 and the background floor are unchanged.

### Addendum of 2026-12-22: background work is paced, and the newest word's window sets the floors

Observed on 2026-12-22 on the DFX App installation 189561978 (`core`, limit 7 850 per hour), read from `hub.github_budget_count` and `hub.github_budget_word` by the owner's orchestrator: in twenty minutes this budget alone held 3 521 reads and 880 background requests, the longest read for 1 159 s, and writes never; every account budget was 70 to 99 % free.
Reads stood still at 2 400 to 3 300 of 7 850 remaining (14:10, 14:15, 15:25), and a window ended with 979 left two minutes before its reset (15:55) while 446 reads were held in those five minutes.
Background work counted 1 852 and 2 679 requests within five minutes at the turn of a window (13:55, 14:55): its floor was 40 % of the limit, so 4 710 were open to it at once, before the reads held to the reset got theirs.
Two windows of the same installation were reported at once (resets 16:19 and 16:57), and the earliest reset set the floors.
Decision, two changes of `agent_hub.github_budgets.view`:

- Background work spends at most `view.BACKGROUND_PACE_SHARE` (25 %) of the limit per window, paced over the window.
  Once what it counted in the window reached that share of the part of the window that has passed (at least a minute's), its floor is the limit until the window has passed further; its floor of 40 % and the reads' need stay as before.
  The hub counts per minute from the minute's start and a window turns at any second, so the minute the window turns in counts for it in full.
- The view goes by the window of the word GitHub gave last (`Word.seen`, from `hub.github_budget_word.seen_at`); words of another reset are older readings or another bucket and set no floor.
  A `Word` built without `seen` counts as given when the hub heard it (every report and `hub.github_budget_word.seen_at` carry it), and among equally new words the earliest reset wins as before.

The read floor stays as section 3 and the addendum before decide: the writes' demand until the reset at the hour's rate plus the margin.
A write reserve at the lower of the hour's and the last quarter hour's rate was tried and dropped: on the day's figures the writes went on at 247 and 251 per five minutes around 14:10, about 3 000 an hour, so it would not have released those reads, and after a quiet quarter hour it lets the reads spend what writes resuming at the hour's pace need, which the replay of section 4 does not run.
So the reads held at 2 400 to 3 300 remaining waited for the writes' real demand or for the fair share of section 3, not for a stale rate; the five-minute rows name no cause of a hold, and the listed rows alone give a read floor of 3 061 at 14:10, below the 3 299 left.
A write type counts every request in the write lane (section 3), so a write type's reads also reserve; which requests make up the 250 to 680 writes per five minutes needs the per-endpoint breakdown of #1914, and fewer writes there lower the reserve (follow-up 2).
The background floor changes here (paced), which the addendum before leaves unchanged.
Tests: `tests/platform/hub/test_github_budgets_view.py` (the background, the minute of the turn and the window with the day's figures, red on the state before; a quiet quarter hour keeps the writes' reserve of the hour).
Tests: `tests/platform/hub/monitoring/test_github_budgets.py` (two devices with two windows through the store: the newest reading's window and its sessions, red on the state before and without `seen_at`).

### Addendum of 2026-12-22: a session's writes are no part of its fair share

The fair share of section 3 is the limit without the write reserve, split between the sessions (`quota.Budget.fair`): a share of the reads.
`quota.Budget.spend` counted every request of a session for it, its writes included, and `quota.Budget.hold` held the session's reads once that count passed its share.
So a session that commits, pushes and comments a lot had its reads held behind its own writes, although the writes are reserved apart (the write reserve) and never wait.
How large that is: on the day of the addendum before, the DFX App installation's `core` budget counted 250 to 680 writes per five minutes, at least 3 000 an hour (250 × 12; 1 000 per 10 minutes, about 6 000 an hour, measured at 13:20 UTC), while the even part of the reads of four sessions is 7 850 × 85 % / 4 = 1 668.
These are totals of the installation across every session: they bound what one session's writes can reach, and the figures read name no session, so they do not show which session passed its share by its writes; the defect is the rule itself, shown by the test below.
Decision: `quota.Budget.spend` counts a session's request for its fair share only outside the write lane; a write is still counted for the report and taken from the hub's view as before.
The sessions a daemon reports to the hub (`budgets.collect`) are those that read in the window, so a session that only wrote does not divide the reads' share either.
No floor, lane, rate or reserve changes.
The replay of section 4 gives the same figures before and after (for example #1052's cut at twice today's load: 444 of 1 710 reads waited, longest 948 s, 337 holds by the fair share): it spreads the operations of each type evenly over 55 sessions, so none of its sessions passes its share by its writes; a task whose session writes much more than it reads is not in it.
Tests: `tests/platform/runner/github/test_adr1051_budget.py` (a session with more writes than its even part keeps its reads, red on the state before with a read held for 539 s); `test_adr1051_report.py` and `test_adr798_budget.py` now count the reads alone.

### Addendum of 2026-12-22: limit and remaining of one word, and a report counted once

Two defects of section 2, found while the held reads of 2026-12-22 were traced; neither was shown in that day's figures.

- **Limit and remaining.**
  Section 2 merged "the lowest remaining of that window and the highest limit", and a device's row (`store.WORD_UPSERT`) kept the new limit and the lower remaining of the window as well.
  An App installation's limit grows with its repositories and users (5 000 and 50 for each repository: the DFX App's 7 850 is 57 repositories), so a repository added within a window changes the limit, while GitHub keeps what was used and answers the new limit less it.
  The view then paired the new limit with the remaining of a word before the change (7 850 with 200 left instead of 3 040), and the read floor held every read.
  Decision: of a window's words the limit and remaining of the one that shows the most used (`limit - remaining`) count together (`view.limit_and_remaining`), in the view, in a device's row and in the minute's row (`hub.github_budget_count`); what was used only grows in a window, so that word is the newest reading, and while the limit stays this is the lowest remaining as before.
  Of equally used words the newer reading wins: a 304 counts nothing, so the first answer after a raise often shows the used of the last word before it (5 000 with 200 left, then 7 850 with 3 050 left); the view and a device's row go by when GitHub gave the word (`seen`), the minute's row and the daemon, which keep no such time, by the higher limit.
  The daemon goes by the same rule between its own last word and the hub's view (`quota.Budget.current`, and the limit of its fair share): before, its own limit took the lower remaining of the two, so its word from before a raise (5 000 with 200 left) held its reads under a correct view (7 850 with 3 040 left) every 60 s until the reset, since a held read gets no answer that renews the word.
  The fold of ADR-1914 (section 2b) keeps the same pair: the minute's merge of a budget named twice in one report (`store._minutes`) takes the word `MINUTE_UPSERT` keeps, and the device's merged word a kept report carries (`store._merged_word`, which `store._needed` compares) the word `WORD_UPSERT` keeps, never the report's limit with the device's remaining.
  One edge stays: a limit lowered below what was already used makes GitHub answer 0 left, so `limit - remaining` understates that word's use and an older word may win; the difference is at most the lowered amount (50 for each repository removed), below every read floor, and the daemon's own newer word bounds it.
- **A report counted once.**
  The hub adds every report's counts to its minutes (`store.record`).
  A report that went out but whose answer was lost or did not verify gave its counts back (`budgets.give_back`), and the next report carried them again, so the hub counted them twice - and the write reserve of section 3 grows with the counted writes.
  The CI controller did so after its own time limit of 15 s (`ci.budgets.REPORT_TIMEOUT_S`) while its runner went on with the report up to its control deadline of 60 s and a resend.
  Decision: a report gives its counts back only when the hub surely did not take it - no hub runtime, a verified refusal, a request that never went out (`HubTransportError.sent`),
  the controller's `LinkUnreached` or a refusal of its runner that comes before any report reached the hub (`ci.budgets.NOT_SENT`: `unknown_op`, `request_invalid`, `hub_unavailable`);
  one that went out without an answer that verifies, or may have, gives nothing back (`budgets.Unconfirmed`, the runner's line `report_unconfirmed`, the controller's refusal `hub_unconfirmed`,
  the runner's `internal`, which its link answers for any exception of the handler, also one after the hub counted the report, the controller's time limit and a link that broke after the report went out).
  A request the client sent again after a failure on a reused connection (`agent_runner.sync.http`) keeps `sent` of its first attempt when the repeat fails, since the first one went out.
  That repeat itself is an accepted exception of the client's rule that every device endpoint treats a repeated body as a repeat: this route adds counts, so a repeat after the hub carried out the first attempt counts the report twice; the case is a connection the hub closed while the request was on it, and a report covers seconds of counts.
  Such a report's counts may be lost when the hub did not take it after all: a count missing for one report of about 10 s lowers a rate of the hour a little, while a count added twice raised the write reserve; GitHub's own word (`remaining`) is unaffected either way.

No floor, lane, share or runner version changes; a runner before this change still gives back what it may have sent, as before.
Tests: `tests/platform/hub/test_github_budgets_view.py` and `tests/platform/hub/monitoring/test_github_budgets.py` (a limit raised and lowered within a window in the view, a raised one and an equally used one through the store and its minute),
`tests/platform/hub/monitoring/test_github_capacity.py` (the minute of a raised or lowered limit, also within one report, and a kept report of the device's other reporter after a raise),
`tests/platform/runner/github/test_adr1051_budget.py` (the daemon's word and the view, both ways, also equally used),
`tests/platform/runner/github/test_adr1051_report.py` and `tests/platform/runner/ci/test_budgets.py` (a report without an answer is not counted twice), `tests/platform/runner/sync/test_http_keepalive.py` (`sent`, also of a repeat); each red on the state before.
The cases where a report that never went out, or that the runner refused with `hub_unavailable` or `request_invalid` or never reached (`LinkUnreached`), still gives its counts back keep the give-back that was there before; their tests guard it and pass on the state before.

### Addendum of 2026-12-22: a hold below the daemon's own floors is checked again too

Review 2 of #1906 (the addendum of 2026-12-21) found that a read held below the daemon's own floors still waited to the reset: the addendum of 2026-12-21 reasoned that asking again before the reset would find the same, which is wrong once a view of the hub arrives.
The daemon's own floors hold only while no view of the hub does - at its start before the first answer, while the hub is out of reach, for a budget the hub has no view of yet - and it reports every few seconds, so the next answer may name lower floors (600 of 5 000 left held a read 2 600 s, while a view 10 s later admitted it).
Decision: such a hold lasts at most `quota.OWN_FLOOR_RECHECK_S` (60 s, as long as a view of the hub holds), never past the reset; a held request sends nothing to GitHub, and the pipeline's margin keeps it from a busy loop.
The fair share's pace wait is not capped by a view's end (Review 2's defect 2 was about the merged head of #1906; `Budget.hold` on develop computes it apart from `recheck`, pinned by `test_the_fair_share_counts_the_sessions_of_every_daemon`).
Tests: `tests/platform/runner/github/test_adr1051_budget.py` (`test_without_a_view_of_the_hub_a_floor_is_checked_again_within_a_view_s_life`, red on the state before with 840 s; the own-floor expectations of the other tests follow).

### Addendum of 2026-12-23: the fair share holds only while the reads' demand is not covered

Measured on 2026-12-23 for the DFX App installation's `core` budget (limit 7 850), in the hour from 11:00 UTC: the most used GitHub named was 4 495 (57 %), yet 365 reads were held, the longest for 565 s; the lanes counted about 1 400 to 2 700 writes, 2 300 reads and 2 100 background requests an hour, with 29 sessions.
The hub's read floor (5 to 15 % of the limit plus the writes' demand until the reset) cannot reach the 43 % left, so these were holds of the fair share: below `quota.FAIR_FROM` (50 %), while `quota.Budget.behind` (less of the budget left than of the window), a session over `7 850 × 85 % / 29` (about 230 reads) waited.
`behind` judges the use of every lane on a straight line, but a window's use is front-loaded (the operations held to a reset go on at once) and partly limits itself (background work stops at its floor, at least 40 % of the limit, and is paced), so the budget is `behind` while the reads and writes are covered to the reset.
The module's promise "nobody waits while the budget lasts to the reset" was not kept.
Decision: the hub names a third floor in `floors` and `following`, `fair` (`view.floors`): the read floor plus the reads' demand until the reset at their measured rate times `view.FAIR_DEMAND_FACTOR` (1.25).
The factor stands for the reads the scheduler held, which the rate counts only once they go: 365 next to about 2 300 sent is about 16 %, which leaves about 9 % of the rate, about 210 an hour, for a burst (corrected on 2026-12-23 after the second review of #2246, which found that a quarter does not cover a second burst of 365).
The daemon holds a session by the fair share only while the remaining is also below that floor (`quota.Budget.hold`), and such a hold ends, besides on pace, once the view that named the floor runs out, since the floor falls with the time left (`quota.Budget.recheck`, as for the other floors of the hub); the fair share's pace wait without that floor stays as the addendum before says.
Without the floor - a hub before this addendum, no view, an organization's own device - the fair share holds as before; a daemon before this addendum reads `read` and `background` only and ignores `fair`.
No lane, rate, read floor, background floor or pace changes, and a write never waits: the write reserve is the read floor, which `fair` never goes below.
Tests: `tests/platform/hub/test_github_budgets_view.py` (the floor and its figures), `tests/platform/runner/github/test_adr1051_budget.py` (no hold above `fair` although behind and over the share, red on the state before; below it and without it as before; writes and background unchanged), `tests/platform/runner/github/test_adr1051_report.py` (the floor kept, an older hub's answer).

### Addendum of 2026-12-24: the answer to a daemon is the view of the window it goes by

Recorded on 2026-12-24 for the DFX App installation's `core` budget (limit 7 850): from 01:03 to 01:20 UTC up to 87 reads a minute were held with 3 691 down to 2 408 left, and the holds stopped at the end of the window at 01:20.
Recorded: they came in bursts with gaps, 0 or 3 in the minutes 01:08, 01:11, 01:13 and 01:14 and 38 to 87 in the minutes between, and the hour from 01:00 counted 970 held reads, all between 01:03 and 01:20.
Recorded: the hub's table of windows held ends around 00:20, 00:58, 01:20, 01:58 and 02:20.
Recorded: `hub.github_budget_word` read at 01:25 held three devices in the window to 01:58:07 (7 587 left at 01:01:39, 6 656 at 01:20:13 and 6 475 at 01:23:02), one device in the window to 01:20:04 (3 855 at 01:02:15) and the other eight in the window to 02:20:05 (7 273 to 7 812 left).
Recorded: at 01:53 all twelve devices stood in the window to 02:20, since 01:25 no read was held, and in the devices' logs no single hold between 01:02 and 01:20 lasted longer than 65 s.
Recorded: `hub.github_budget_report` was empty, and `hub.github_budget_count` does not separate the read floor from the fair share.
Not recorded: the write rate of that night, how often the newest word changed its window per minute, and which floor held each request.
Derived: words of the window to 01:58:07 kept arriving between 01:01 and 01:23 and what was left in it fell from 7 587 to 6 475, while the window to 02:20 had more than 7 200 left, so two budgets both in use is what the data suggests; it is not proven.
Derived from the code, why a word of the window to 01:58:07 that keeps arriving alternates as the newest: a device's row keeps the word of the later reset (`store.WORD_UPSERT`, `store.py:100-108`), and within that reset the later `seen` (`store.py:106-107`), while a word of an earlier window changes none of its figures.
So each new answer of the window to 01:58:07 to such a device moves its row's `seen`, and the view goes by that window (`view.window_of`, `view.py:224`) until a device of the window to 01:20 reports a later answer, and then the other way round.
Derived: a daemon goes by the one of its own word and the view that shows more used (`quota.Budget.current`), so with its own word of the window to 01:20:04 (recorded 3 855 at 01:02:15; 3 691 left when the holds began) against 7 587 of the other window it goes by its own.
Derived, assuming about 3 000 writes an hour, the rate measured on 2026-12-22 (the addenda of 2026-12-22 above) and not recorded for that night: whenever the newest word at the hub was of the window to 01:58:07, such a daemon was answered that window's read floor, about 3 870 at 01:03 and about 2 925 at 01:18, above what was left.
Derived under the same assumption: the write reserve of its own window until 01:20:04 was about 1 470 at 01:03 and lower later, below every remaining recorded.
The change fits the measurements, as a derivation: holds in bursts with gaps, as a newest word that changes its window gives, and none after the window to 01:20 ended.
Derived: the fair share did not hold them, since it needs the share left below the share of the window left to the earlier end (`quota.Budget.behind` and `quota.Budget.left`, with the earlier reset `quota.Budget.current` took then), and at least 2 408 of 7 850 (31 %) was left while at most 28 % of the window to 01:20 was left (28 % at 01:03, 3 % at 01:18).
Decision: per identity and resource, the hub answers each reporting daemon the view of the window that daemon's scheduler goes by (`view.window_for`).
The rule is the daemon's own, in one function of the hub (`view.goes_by_own`, the mirror of `quota.Budget.basis` with nothing spent since the view): its own word counts while its window has not ended and its limit is not 0, and the newest window's view wins only when it shows more used, or as much with a higher limit.
When the daemon goes by its own word of another window, the answer is that window's view: the most used any daemon named in it, its sessions, its floors and the floors that follow its reset; otherwise the newest word's window as before.
The daemon's own word of the report counts in the answered window whenever it is of that window, also when the device's row holds a later word of its other reporter (`view.merge`).
The daemon's word is the item of its report (`routes.post_report`, the last item of a name, as the daemon takes the answer by name).
The platform's view, the monitoring and every other reader of `store.views` go by the newest word's window as before.
The store runs the same statements either way, and no contract, lane, rate or floor formula changes.

- The daemon decides its limit, remaining, reset, floors, their end and the sessions together in one place (`quota.Budget.basis`), so every one of them comes from the window of the figures it goes by; `current`, `low`, `left`, `fair`, `recheck` and `hold` read them from there, and no other place decides floors.
- A word of another window than the answered view's - heard after the report, or after the view's reset while the view has not run out - has no floors of the hub yet: it is compared with the view's floors of a window from its start (`following`), the highest the hub's read and fair floors reach for the rates it measured, and with the daemon's own floors where a view names none.
- Where that word's limit is higher than the view's, each of those floors is scaled up to it and rounded up, so no read passes that window's write reserve: a floor's limit parts grow in proportion to the limit, and its rate parts do not depend on it.
- A word of the view's own window (the same reset, or none named) whose limit is higher than the view's meets the view's floors scaled up the same way (`quota._scaled`).
- Background work gets the following floor without the hub's pacing (`view.floors` with `background_spent` 0), since the daemon does not know what background work that window already counted; the hub's paced floor of that window comes with its next answer.
- Following floors hold at most until the view that named them runs out, `valid_for` after that answer arrived (`budgets.take`; the hub's `view.VALID_FOR_S`, 60 s), and the next answer the daemon takes (`next`, `view.NEXT_S`, 10 s) is the view of its word's window with its own floors, the paced background floor included.
- Without that answer the daemon's own floors follow, also without pacing, as for a hub out of reach before; and a word that names another window again after that report starts the same at most 60 s anew.
- The daemon counts each request in the window of its word after the client noted the answer (`quota.Budget.spend` after `quota.Budget.note`, also on the streaming paths; the binding window, also for an answer of the other one).
  Only a request of the view's window is taken from the view, and a session's reads count per window, so the fair share compares a session's reads of the window the daemon goes by alone; a window that has ended is dropped.
- A new word that shows less used than the answer is no mismatch: the daemon goes by the answer, its reset and its floors.
- A daemon's word of an ended window or with limit 0 gives the newest word's window; an old reading of a window that has not ended still counts, as for the daemon.
- A write never waits, and the read floor stays the write reserve, now of the window the daemon goes by.
- The daemon times a wait by the reset of the window it goes by; before this correction it took the earlier of its own word's reset and the view's.

The daemon logs which floor held a request, at most once per budget, floor and minute: the line `runner.github_budgets floor_held` with the floor's kind (`read`, `fair`, `background`), the remaining, the floor rounded up, the limit and the ends of its own window and of the hub's view (`quota.Budget.held_facts`, written by `budgets.held_lines` with each report).
That line needs a runner rollout; the change of the answer itself is the hub's alone.
The longest hold a report names (`longest_read` of `hub.github_budget_count` and `hub.github_budget_hour`) is the largest planned wait of one hold, never a sum (`GREATEST` in `store.MINUTE_UPSERT` and `store.HOUR_UPSERT`).
A daemon's scheduler plans a hold at most until its view runs out or for `quota.OWN_FLOOR_RECHECK_S` (`quota.Budget.recheck`).
A planned wait to the reset comes from GitHub's own 0 (`client.py:648-651`) or GitHub's refusal with its wait (`client.py:930-931`) on a daemon, or from the hub's own clients, which note the time to the moment their guard waits for (`dfx_app/provider.py:474`, `pulls/github_app.py:607`, into `hub.github_budget_hour`).
Recorded: the reported longest wait was up to 997 s.
Derived: if it was planned to the reset at 01:20:04, it began at about 01:03:27; its start is not recorded.
Which of the paths above named it is not recorded either, so this addendum changes none of them.

Correction: GitHub keeps two overlapping windows of one budget, observed and not documented by GitHub, with resets at about :20 and :58 of the hour.
Both windows count the same calls, and the one that binds is the one with the most used, the lower remaining while the limits agree.
A daemon keeps its word of a live window against an answer of the other window that shows less used (`quota.Budget.note`); a word of the same window, and any word once the kept word's window ended, replace it as before.
So its report names the binding window, and the hub answers that window's view and floors (`view.window_for`).
The hour takes a word of an earlier window while that window is live and shows more used, although the device's row keeps the later window (`store._merged_word`), and the hub's own meter keeps the word of the binding window of two live ones (`hub_meter.Meter.reading`).
A write never waits, and the write reserve and the 40 % background floor stay as they are.
Tests: `tests/platform/hub/test_github_budgets_one_window.py` uses the recorded limit, remainders and resets and sets the order of `seen` per case, as the two cases the data shows: the newest word in another window than the daemon's own, and the newest word in its own window.
It covers the view and the daemon's scheduler, the most used of a window, ended and old words, a word heard after the answer in both directions and switching back and forth, and one table of cases that pins `view.goes_by_own` against `quota.Budget.current`.
It also covers a later word of a higher limit than the view's on both sides of the answered reset, reads counted in the other window, and a session's reads of another window; `tests/platform/runner/github/test_adr1051_budget.py` covers a word of the view's own window whose limit is higher than the view's.
`tests/platform/hub/monitoring/test_github_budgets_one_window.py` takes two devices through the route and the store with the platform's view unchanged, and one device with two reporters whose row holds the later window; `tests/platform/runner/github/test_budget_floor_log.py` takes the daemon's line; each is red on the state before.
Corrected again on 2026-12-27 (#3241): they are two separate `core` budgets split by endpoint family, not two windows of one; [ADR-1914](1914-every-github-quota-wait-is-a-defect.md) names the measurement, and the rule of this section stays.

### Addendum of 2027-01-02: a reserved share for what a merge or a Ready waits for

Measured on 2027-01-02 for the DFX App installation: `core` was below 1,000 points in 133 minutes of the day, in every minute from 19:19 to 19:34 UTC, and below 200 points in 2 minutes.
DFXswiss/backend#7637 waited 7 minutes 23 seconds for one read of its merge state after the hub had taken it out of draft.
From 19:20 to 19:26 UTC the job `pulls.ready` sent no request in six of seven minutes.

Before this addendum the last 200 points of a window belonged to nobody.
The hub's guard (`agent_hub.pulls.github_app.RateGuard`) stopped every request of the hub there, the reads of a merge included, while a session's write on an executor went on down to GitHub's 0.

Decision:

1. **The writer class** (`github_app.writer_class`) is what the hub must still ask GitHub right before it writes a Ready or a merge:
   - the pass of the merge executor (`merging.execute`), its token and its read right before the write included;
   - the pass that writes Ready (`prflow.ready`);
   - the one build of the facts a merge or a Ready waits for (`hubfacts._WRITER`).
     It is the build for a live merge request, or for a head with its clean reviews, ended checks, no failed check and no conflict.
     The kept facts must miss a change, be asked for once more, or be what the request waits for.
     Facts that merely aged, a draft without its clean reviews and the plain retry of a failed build are no writer's.
2. **The reserve** is the last 200 points of each window (`github_app.PAUSE_BELOW`), a fixed number.
   It is the measured need of one hour: the hub merged 738 pull requests in three and a half days, about 210 a day, so an hour at three times the average has about 27 merges.
   A merge needs one build, about 11.5 counted requests split over the two `core` budgets (ADR-2939), and one or two requests of the executor: about 7 points of each budget, 190 in such an hour.
3. Every other request of the hub stops at the reserve as before: builds of drafts and of aged facts, the reconciliation, and the merge bases of the light checks.
   The writer class goes on below it until no point is left.
   Neither the one build at a time below 1,000 points nor the pause below 200 holds it.
   A rate limit GitHub answered (`403`, `429`, `Retry-After`) holds it like every other request.
4. **A session's write has a floor**, `write`, in `floors` and `following` (`view.WRITE_FLOOR`, 300 points): the reserve and 100 points for what the executors send before they know the budget passed it.
   The hub names it for `core` and `graphql` of an App installation alone, and no other floor is below it.
   A step that sent a write already finishes, as it may not stop halfway.
   This amends the rule that a write never waits: below the floor it waits until the hub's view runs out, at most 60 seconds, and is asked again.
   The CI controller's writes are in the same lane and wait there as well.
   An executor before this addendum ignores the floor.
5. The counter `agent_hub_github_writer_reserve_requests_total` shows how many requests the reserve carried.

What this does not cover: pushes and fetches of Git spend no point, and the hub's own writes with an App token are not held by the guard, as before.

Tests: `tests/platform/hub/pulls/test_github_app.py` (the class, its end at 0, a rate limit, the counter), `tests/platform/hub/automerge/test_hubfacts_told.py` (what is built in the reserve and what waits), `tests/platform/hub/merging/test_writer_class.py` (the two passes), `tests/platform/hub/test_github_budgets_view.py` (the floor), `tests/platform/runner/github/test_adr1051_budget.py` and `test_adr1051_report.py` (the executor holds a session's write).

## Rejected alternatives

- **Leases of requests per executor** (the hub hands each executor a number of requests per lane): a burst on one
  executor would wait for the next lease while another executor's lease lies unused; the floors on a shared remaining
  need no split.
- **A device-side estimate of the rates**: a decision on the device (E-76); the hub measures across the executors.
- **Holding writes below a floor**: a write a person waits for would wait; GitHub's own 0 is the only limit of a write.
  Amended on 2027-01-02: only the last 300 points of an App installation's window hold a write (the addendum of that day), because a merge waits for them.
- **Falling back to another identity at 0**: acts as another account (ADR-628, ADR-798).
- **Overwriting the per-minute counts**: the hub does not delete (E-66); they only add up.

## Consequences

- Writes never wait for the scheduler or a daemon's closed gate; they meet GitHub's 0 only when the writes alone exceed
  the budget, which the alarm shows long before.
  Since the addendum of 2027-01-02 they wait below 300 points of an App installation's window.
- Reads wait only while the writes' need until the reset and the margin are all that is left; with #1052's cuts that
  does not happen at today's load (since the addendum of 2026-12-15 the CI controller's polls are among the reads: at
  twice today's load the reads wait up to about 17 minutes of the hour).
- Background work stops earlier (40 %, or earlier when the steps a person waits for need the rest).
- Each executor sends one report every ten seconds; the hub keeps a row per executor and budget, a row per budget and
  minute and a row per budget and window.
- ADR-798 section 3's floors (30 %, 5 %) are the executor's fallback no more; its "one scheduler per quota owner" is the
  hub's view now.

## Follow-ups

1. #1052: the consumption cuts of "Options".
2. The owner's decision on capacity: a second App installation or Enterprise Cloud before the load doubles; the
   App's webhook `events` (section 7).
3. The replay's cost per operation, the CI controller's share of the background work and its status writes per head
   are estimates from the journal and the code paths; the production split by lane (`agent_hub_github_budget_rate`)
   replaces them after the release.
