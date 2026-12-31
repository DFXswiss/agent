# ADR-817: CI never queues for hours: the suites of this repository can run on the platform CI

Status: Accepted (2026-12-08); switched off until the owner switches it on (section 6); amended by
[ADR-863](863-heavy-suites-only-by-manual-start.md) (2026-12-09): the heavy GitHub suites have no pull request trigger
any more and run only on a manual start, so the gate that delegated a head to the platform CI, the release workflow
and its stale-run cancel are gone; amended by
[ADR-854](854-only-lean-checks-run-automatically.md) (2026-12-09): a release pull request is still never delegated but
runs its suites on GitHub only with the label `CI` (section 2, point 4), and `platform-web` is a
light check without a gate like `platform-static`, so it is not delegated and its job `web` always runs its steps
(point 4); amended by [ADR-889](889-one-ci-start-rule.md) (2026-12-10): the checks of `.agent/ci.json` name their
kind, the controller starts only light ones by itself (`static`; `platform`, `legacy` and `web` are heavy and start on
a person's command `/agent-ci run <head sha>`), and within a rank the head accepted first takes the room first.
Amended by [ADR-1085](1085-vm-sizes-are-cpu-packages.md) (2026-12-14, rule E-84, D10): a check of `.agent/ci.json` names `cpus`, a size of the class of the device that runs the CI; during the transition a former size name is read by that class's `legacy_names` with the notice `ci.definition_deprecated`.
This repository keeps its size names in pull request #1085; pull request #1173 names `platform` 8, `legacy` 8, `static` 4, `web` 8, sizes every class offers, because runner devices are interchangeable and every check must run on any of them ([E-78](../KONZEPT.md#e-78)); the controller's keys are `cpus` and `build_cpus`.

- [KONZEPT](../KONZEPT.md): [E-34](../KONZEPT.md#e-34), [E-35](../KONZEPT.md#e-35), [E-36](../KONZEPT.md#e-36), [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: On 2026-12-08 the pull request CI of this repository waited up to 23 hours for one of the 20 GitHub-hosted runners the DFX organization's free plan runs at once.
  This decision measures the queue, compares the ways out and builds the one that removes the limit instead of sharing it better: the platform's own CI controller (spec 16 section 18) runs this repository's suites in fresh CI VMs on the platform's hardware, after the same Review 1 hold,
  and GitHub's workflows hold a head it checks until its `agent/ci` is `success` and then pass without their suites (`delegated`), so after its held push a head takes about nine short GitHub jobs instead of up to 27.
  A fork's head is never delegated, and a pull request a person opens never runs on the platform's hardware.
  The controller starts waiting checks by priority, the release sweep cancels the runs of closed pull requests, and the platform's queue gets an alert.
  Everything is built switched off; switching it on narrows E-54 for this repository and is the owner's decision (section 6).

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-08: „GitHub-Limit darf nicht ein problem sein, suche dafür eine robuste lösung! denke gross und
grundsätzlich".
The rule quoted in ADR-370 stands: „wir haben genug speicher und rechenkapazität, es gibt keine
knappheit, wenn es irgendwo zu überlastungen kommt dann ist es ein bug".
No money goes to GitHub: no paid plan, no paid
or larger hosted runners.
[ADR-798](798-github-limit-never-holds-up-work.md) answers the same order for GitHub's REST
quota; this decision answers it for GitHub's runners.

### Measured

Read from GitHub on 2026-12-08 (the API and the repository's Actions pages; times UTC):

- When: 18:10 (task brief)
  - Queued runs: 76
  - Running runs: 16
  - Queued by workflow: `test` 18, `dfx pr guard` 15, `a38 pr event` 14, `platform-static` 10, `platform-web` 8, `platform-runner` 6, `platform-review-hold` 3
- When: 18:25
  - Queued runs: 59
  - Running runs: 3
  - Queued by workflow: `a38 pr event` 17, `test` 12, `dfx pr guard` 10, `platform-static` 9, `platform-web` 5, `platform-runner` 3, `platform-review-hold` 3

- The free plan runs at most 20 jobs of the organization at once, on all its repositories together; at 18:25 only 3
  runs of this repository ran, the other repositories of the organization held the rest.
- The oldest queued run was created 2026-12-07 19:12:10 (`platform-web` of #641): **23 hours** in the queue, an hour
  before GitHub drops a queued job (24 h). 19 of the 58 queued runs read at 18:26 belong to #637 and #641, created
  2026-12-07 19:12-19:29; neither pull request is open any more.
  A closed pull request's runs are never cancelled by
  a newer push of the same pull request, which is the only thing the workflows' concurrency groups react to.
- Waits of single runs at 18:26: `a38 pr event` of #801 (the repair of `develop` that every pull request waited for),
  created 17:50, still queued after **36 minutes** although its one job takes seconds; the first runs of this pull
  request, created 18:14, queued after 12 minutes.
- Jobs per head (the workflows as committed, ADR-552 and ADR-692): a push before Review 1 starts 11-12 jobs that only
  decide that they are held (`a38 pr event` 1, `test` 4, `platform-runner` 4-5, `platform-static` 1, `platform-web` 1,
  each a few seconds) plus up to two guard runs; the release after Review 1 re-runs them with up to 27 jobs (12
  platform shards of up to 9 minutes, 4 legacy shards of up to 7, guest tests, static, web, `timing`, the scope,
  plan and combine jobs).
  The task brief counted 12-19 platform shards per pull request.
  Ten pull requests released
  together are about 270 jobs and about 1,400 runner minutes: on 20 runners at least 70 minutes, without any other
  repository of the organization.

So the limit is not a burst that better ordering absorbs: the demand of one review round of ten pull requests is
larger than what the free plan delivers in an hour, and every other repository of the organization takes from the
same 20.

## Decision

### 1. Directions compared

- Direction: (a) Self-hosted GitHub runners in disposable VMs on the platform's devices (`actions/scaleset`, JIT, `runs-on: [self-hosted, …]`)
  - Effect on the limit: Removes it for the jobs moved
  - Verdict: Rejected.
    GitHub advises against self-hosted runners for public repositories; a fork's pull request can name any label in its own workflow file, so only GitHub's approval of fork runs would keep fork code off the hardware, and the stale-approval and `head_ref` pitfalls of `docs/a38-guard.md` apply.
    Spec 16 section 18.3 removed exactly this machinery (listener, JIT, runner in the image) on 2026-11-30 („Actions müssen vollständig über agent laufen, zwingend! kein Github!!!").
- Direction: (b) The platform's own CI: the CI controller (spec 16 section 18) runs `.agent/ci.json` in fresh CI VMs and reports the commit status `agent/ci`
  - Effect on the limit: Removes it for every pull request a session of the platform created - all of this repository's pull requests in practice
  - Verdict: **Chosen.**
    Built and tested for private repositories (spec 16 sections 17 and 18, stages R2 to R4); no GitHub runner and no GitHub Actions at all; serves only pull requests a session of the platform created (D-12), never one a person opened; holds every check until the defect-free Review 1 comment (ADR-655); billed and audited per task (D-13).
- Direction: (c) Do less on GitHub: narrower selection, cancel superseded runs, no full suite before Review 1, one summary check
  - Effect on the limit: Shares the limit better
  - Verdict: Already built (ADR-552 path filters and scope jobs, #621 `plan`, ADR-692 the Review 1 hold, concurrency groups, `combine` and `pytest` as the summary checks).
    Kept; one gap closed (section 4).
    It cannot remove a limit whose demand is larger than the supply.
- Direction: (d) Priority on GitHub
  - Effect on the limit: None
  - Verdict: GitHub has no job priority; the only lever is fewer jobs.
    Priority is built where the platform schedules (section 3).
- Direction: (e) A paid plan or larger runners
  - Effect on the limit: Raises it
  - Verdict: Excluded by the team rule.

### 2. The platform CI runs the suites, GitHub delegates (built)

1. **`.agent/ci.json`** (read by the controller on the base branch, so it takes effect once merged): four checks, each
   `python3 -I scripts/agent_ci_check.py <suite>` - `platform` (size `xlarge`, 16 CPUs: the shards, the Linux guest
   tests and `combine` with the coverage gate in one VM), `legacy` (`large`), `static` and `web`.
   Note of 2026-12-14: since #1173 the checks name `cpus` (`platform` 8, `legacy` 8, `static` 4, `web` 8; E-78).
2. **`scripts/agent_ci_check.py`** runs each suite with the steps, options and gates of its workflow, in the CI VM as
   root with the head's archive and no credential (the repository is public): it rebuilds the git history the archive
   leaves out (a partial fetch of the head and the base branch from the public repository, `git reset` of the index
   only) and merges the base into the head, since GitHub tests a pull request's merge (`refs/pull/<n>/merge`; a head
   that does not merge fails the check).
   For Markdown files alone it runs the selection of `scripts/ci_plan.py` instead
   of the `docs` job of `platform-runner.yml`, which holds every test that job runs.
   It skips a suite its
   workflow would not run for the change (the path filters of `platform-static.yml` and `platform-web.yml`, the scope
   rule of `test.yml`, the selection of `scripts/ci_plan.py`; a test keeps them equal to the workflows), installs what
   GitHub's image has and the CI image lacks (PostgreSQL 16, Node.js of `web/.nvmrc`, Rust for the OPAQUE binding,
   Chromium) and runs the tests as an account `ci` (PostgreSQL's `initdb` refuses root; the Linux guest tests run as
   root, as the guest workflow runs them with `sudo`).
   One exception to those path filters: the check `static` also runs for a change of Markdown files alone (`MARKDOWN_PATHS` of `scripts/agent_ci_check.py`), because it runs the Markdown check of ADR-1040.
   Tried in a work VM as the controller runs it: the `static`
   suite passed in 2 min 8 s on 8 CPUs, and from GitHub's archive of this pull request's head, merged with that day's
   `develop`, in 1 min 21 s on 4 CPUs; the platform suite's setup took 161 s, its PostgreSQL 2 s, and three targeted
   test files then ran as `ci` (90 passed; the one failure was a defect of this change that the run found, fixed in
   the same change).
3. **The head as data** (`agent_runner.ci.area.head_env`): the controller names the head it checks with every `check`
   (repository, pull request number, head SHA, base branch), and the runner gives it to the command as
   `AGENT_CI_REPOSITORY`, `AGENT_CI_PULL_REQUEST`, `AGENT_CI_HEAD_SHA` and `AGENT_CI_BASE_REF` after checking each
   value.
   Names and numbers only, no credential, so rule E-62 is kept: the runner device holds, opens and uses nothing
   new.
   An older controller names none; an older runner ignores the key.
4. **Delegation** (`scripts/review_hold.py gate`, the step `review 1` that every suite already starts with, from the
   default branch's sources), for a head of this repository's own branches only (a fork's head is tested on GitHub
   whatever statuses it carries; the controller does serve a pull request a session opened from its account's fork,
   D-12) and never for a release pull request (`develop` -> `staging`, `staging` -> `main`: neither held nor
   delegated, it runs its suites on GitHub as before, while the controller checks it under its release rule as well):
   when the newest `agent/ci` status of the head was created by the bot account of the app "agent CI" that
   `CONFIG.platform_ci` names, the gate decides by its state - counted only under the digest the controller stamps for
   the base's current `.agent/ci.json` (another digest holds the run as `superseded`) and only while no other open pull
   request into another base has the same head (GitHub keeps statuses per commit, so a stacked pull request's checks
   under another definition would land on the same `agent/ci`; such a head is tested on GitHub).
   Since
   [ADR-823](823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md) the gate answers `released` and a held run
   skips its heavy jobs instead of failing them; for such a head the platform's state alone decides, before the label
   `CI`, ready for review and the Review 1 comment, so the suites never run in both places.
   `success` - the platform's
   suites passed - answers `released=true` and `delegated=true`; the workflows then skip their shards, guest, docs and
   `timing` jobs and their install steps, and their deciding jobs (`pytest`, `combine`, `web`) pass with "The platform
   CI passed this head".
   Any other state (`pending`, `failure`, `error`) answers `released=false`, like a held run, so
   the heavy jobs are skipped and no required check of the head is green before the platform passed it.
   A head without
   that status - one a person opened directly on GitHub, every head while `CONFIG.platform_ci` is empty - is decided by
   ADR-823's trigger and tested on GitHub exactly as before, like every fork's head.
   `platform-static` (lint, format,
   types, about two minutes) is a light check that ADR-823 runs on every push without a gate; it is not delegated.
5. **The release.**
   `platform-review-hold.yml` re-runs the held runs of a delegated head once the app's `agent/ci` of
   the head is `success`: on that status (`status` event, a job only for context `agent/ci` and state `success`) and in
   the sweep twice an hour.
   While the status is not `success` it re-runs nothing, also when the pull request carries the
   label `CI` or is ready for review, so no attempt is spent on a run its gate would hold again.
   The re-run passes
   without the suites.
6. **The evidence stays GitHub's check runs.**
   The guard's lifecycle (`pr_lifecycle.ci_state`) needs the required
   checks `pytest` and `combine` green, and only the gate, running the default branch's code, makes them green for a
   delegated head.
   A commit status is no evidence: whoever may write statuses (a person with write access, a workflow)
   can post `agent/ci`, but a status another account posted never delegates and never releases, and one posted after
   the app's takes the delegation away; the guard refuses Ready while the newest of each context is not `success`.
   Nothing in the guard or its pinned action changes (`tests/platform/test_review_hold.py` plays the workflows into the
   guard's real `ci_state`).

Per head the push is a held run (the platform's `agent/ci` is `pending` then): under ADR-823 its heavy jobs are
skipped, so it starts about seven jobs (`scope`, `review 1`; `scope`, `review 1`; `review 1`; `a38 pr event`; and the
light `static` of about two minutes), and the re-run after the platform passed it takes about nine more of seconds
each (`scope`, `review 1`, `pytest`; `scope`, `plan`, `review 1`, `combine`; `review 1`, `web`) instead of up to 27
jobs of minutes.
Ten pull requests are then about 160 jobs, about 100 runner minutes (the light `static` the largest
part), which 20 runners serve in about five minutes.
These counts were written for the workflows before ADR-823 as 11
to 12 held and nine delegated jobs; the merge with ADR-823 lowered the held count, the delegated one stays.

The `status` trigger of the release workflow is the one ADR-692 avoided for `workflow_run`: every run, also one whose
job is skipped, leaves a check run on the default branch's tip, the head of the release pull request.
Its volume is
bounded here.
A commit status posted with a workflow's `GITHUB_TOKEN` - the guard's - starts no workflow (GitHub's
rule for that token), so only the statuses of the app "agent CI" count: none while the controller does not serve this
repository, and once it does, about five per head with the setting `statuses=aggregate` (`agent/ci` held, queued,
running, final, and `agent/migrations` when it changes); with `both` one more per check and state.
At the 40 to 60
heads a day of early December that is 200 to 300 runs a day, a quarter of what ADR-692 rejected; all but the
platform's `agent/ci` success skip their job within seconds and take no runner.
The consequences on the release pull
request's head: the guard ignores the workflow (ADR-692 section 6); the platform's own check summary
(`github.get_checks`, the brief `github.get_pull_request`, `github.merge`) has no ignore list and reads `pending`
while such a run is going (seconds) and refuses a commit with more than 1,000 check runs - the tip moves with every
merge into `develop`, many times a day, so no tip comes near that.
The alternative, the sweep alone (twice an hour),
would leave a head the platform passed red on GitHub for up to 30 minutes.

### 3. Priority where the platform schedules (built)

The controller starts the checks that wait for room by rank (`controller.priority_of`): release pull requests first,
then a repair of the target branch - a title that starts with "Unblocks develop" (also behind the session prefix) or
the label `unblocks-develop` -, then every other; within a rank the head whose Review 1 comment the controller found
first.
The order is strict: once a check of a head finds no room, no check of a later head starts in that tick, so the
smaller checks of later heads never take the room a larger check ahead of them waits for (the head's own other checks
may start).
Title and label only order; they never decide whether a check runs.
The device's admission (spec 16
section 6.6) still decides whether there is room.

### 4. Runs of closed pull requests are cancelled (built, needs no switch)

The release sweep of `platform-review-hold.yml` (twice an hour, it already holds `actions: write`) cancels every queued
or running `pull_request` run of the held workflows and of `a38-pr-event.yml` whose head is the head of no open pull
request (`review_hold.cancel_stale`); `409` (it ended meanwhile) is no error.
GitHub lists the newest runs first and
the stale runs are the oldest of a backlog, so the sweep reads each state page by page (100 runs a page, at most
`STALE_PAGES` = 10 pages) until a page is short or the list's `total_count` is reached: one read per state up to 100
runs, one more per further 100.
This removes the 19 runs of #637 and #641 of the measurement and takes effect with the
merge.

### 5. Monitoring (built)

The controller already writes `agent_ci_checks_waiting` and `agent_ci_oldest_waiting_seconds`
(`agent_ci.prom`).
`deploy/monitoring/agent_monitoring/actions_queue.py` reads the queued and running runs of the
configured public repositories from GitHub every few minutes (at most two reads per repository and state, `PAGES`: one
repository on a 5-minute timer needs at most 48 reads an hour, within GitHub's 60 per address without a token; more
repositories or a shorter interval need a read-only token, `--token-file`) and writes `agent_ci_github_actions_runs{repo,workflow,status}` and
`agent_ci_github_actions_oldest_queued_seconds{repo,workflow}` into a textfile.
The controller gets the gauge
`agent_ci_oldest_room_wait_seconds`: how long the oldest check whose Review 1 comment was found has waited for room
(a check held for Review 1 waits for the review, not for the platform).
`alerting/ci-queue.yaml` has six rules:
`ci-github-actions-queue-wait` when a run of a watched repository has waited more than 15 minutes for 5 minutes,
`ci-platform-checks-wait` when a check of the platform CI has waited more than 15 minutes for room,
`ci-github-actions-exporter-stale` when the installed exporter's file is older than 15 minutes,
`ci-github-actions-read-failed` when the exporter could not read a repository's runs for 15 minutes,
`ci-controller-stale` (critical) when the controller has not rewritten `agent_ci.prom` for 15 minutes
(node_exporter's `node_textfile_mtime_seconds`: a stopped controller freezes its own series), and
`ci-controller-polls-failing` when it runs but has not completed a poll of GitHub for 15 minutes.
Its
`promtool test rules` cases pass with the pinned Prometheus of the test stack.

### 6. Switched off; what the owner does once

Merged, this changes nothing but section 4: `CONFIG.platform_ci` is empty, and the controller serves only the
repositories of its configuration.
Switching on narrows [E-54](../KONZEPT.md#e-54) („Bei öffentlichen Repos laufen
Tests und CI-Prüfungen von PRs immer auf den Runnern von GitHub … nie auf Arbeits-VMs der Plattform") for this
repository: its suites then run in CI VMs of the platform (not in work VMs of sessions; `test.run` and `agent a38 run`
stay refused for public repositories as ADR-552 builds it).
The addendum of ADR-552 of 2026-12-23 withdraws that refusal.
E-54 gave the waste of the platform's capacity as its
reason; the owner's rule of 2026-12-01 says that capacity is not scarce and the order of 2026-12-08 says that GitHub's
limit must not be a problem.
That weighing is the owner's; this decision prepares it and does not make it.
To switch
on, in this order:

1. The app "agent CI" (spec 16 section 17.9) is installed on `DFXswiss/agent` with its permissions of section 18.4.
2. The controller of one pool device serves the repository:
   `agent-ci install --repository repo=DFXswiss/agent,org=<org>,wg=<workgroup>,task=<fixed task>,session=<its session>,statuses=aggregate,release=develop>staging`
   Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the entry never names the release rule from `staging` into `main`, which from ADR-1929 until [ADR-4552](4552-no-heavy-check-runs-in-the-ci.md) started every heavy check by itself; no heavy check runs in the CI any more.
   (runbook `ci-controller.md` section 9; `statuses` `aggregate` or `both`, so `agent/ci` exists).
   Until #1085 the entry also named `size=xlarge`; since ADR-1085 that option is refused with `vm_size_invalid`, and each check names its own `cpus` in `.agent/ci.json` (the option `build_cpus=` is only for `build=`).
3. A reviewed one-line change sets `CONFIG.platform_ci = ("<slug>[bot]",)` in `scripts/review_hold.py` with the slug
   the app's setup recorded; it acts once merged into `develop`.
   The owner's decision is recorded as a rule next to
   [E-54](../KONZEPT.md#e-54) in the same change.
4. The exporter of section 5 runs on the monitoring host (a timer, `--repo DFXswiss/agent`), and `ci-queue.yaml` is
   provisioned next to `agent-platform.yaml`.

Switching off: empty `CONFIG.platform_ci` (every new run and every re-run is gated and tested on GitHub again) or
remove the repository from the controller's configuration (no new `agent/ci`; a head whose `agent/ci` stays `pending`
needs a new push).

## Consequences

- With the switch on, a pull request of this repository no longer waits for GitHub's runners: its GitHub jobs are short
  and few, and its suites start when the platform has room - within the tick after the Review 1 comment is found when
  the device admits them (`tests/platform/runner/ci/test_controller.py`: ten reviewed heads with the four checks of
  `.agent/ci.json` all start in the first tick).
  The room is the pool's: one `platform` check takes 16 CPUs and 32 GiB,
  so ten at once need the pool, not one device; the admission queues the rest and the alert of section 5 names a wait
  over 15 minutes.
  Note of 2026-12-14: since #1173 one `platform` check takes 8 CPUs and 16 GiB (E-78).
  Note of 2026-12-24: since #2713 a pull request runs one heavy check at a time, so in the first tick each of the ten heads starts its light check and its first heavy one.
  The platform's own start queue counts as well: on 2026-12-08 at 19:37 a work VM of this task waited
  at place 9 of its device's start queue (40 starts in the 21 minutes before, about five minutes of wait).
  How long
  the platform suite takes in a 16-CPU CI VM, and how long its checks wait for a VM, is to be measured on the first
  real runs.
  Note of 2026-12-14: since #1173 that time is to be measured on 8 CPUs (E-78).
- Fork pull requests keep running on GitHub-hosted runners with the read-only token, after the guard's approval of
  held runs, and are never delegated.
  A pull request a person opens - from a fork or from a branch of this repository -
  never runs on the platform's hardware (D-12: the controller serves only pull requests a session of the platform
  created).
  A pull request a session opened from its account's fork (when that account may only read the repository)
  is served by the controller like every session pull request, after its defect-free Review 1 comment, while GitHub
  still tests it as well, since its head is a fork's.
- A delegated head's GitHub checks stay red (held) while the platform holds or runs its suites and turn green after the
  re-run that the platform's success starts.
  The guard re-reads a head on the completion of that run.
- A controller that stops after posting `pending` keeps the head held until it serves it again or the head is pushed
  anew; the alert `ci-controller-stale` of section 5 names it after 15 minutes.
  A platform `failure` or `error`
  keeps the head red; a new push checks it again.
- The cancellation of stale runs takes effect with the merge, independent of the switch.
  It keeps the owner's rule of
  2026-12-08 for pull requests on GitHub: a newer commit cancels the runs of the superseded head (the workflows'
  `cancel-in-progress`), and a closed pull request's runs go the same way; the rule that a started run is never
  cancelled holds for an agent's own local tests and reviews only.
- When heavy CI starts on GitHub (the label `CI`, ready for review, light checks on every push) is the trigger policy of
  [ADR-823](823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md), merged into `develop` first; this decision
  only decides where a head's suites run.
  The merge keeps both: for a head the platform does not check, ADR-823's
  trigger decides whether the gate lets a run start; for a head it checks, its `agent/ci` decides, and the suites run
  on the platform.
  The controller's own start rule (the defect-free Review 1 comment, ADR-655) does not yet follow
  ADR-823's label and ready for review: a delegated head's checks start on the platform only after Review 1 (a
  follow-up adds the label and ready to the controller's start rule).
- Not done here: self-hosted GitHub runners (rejected, section 1); moving the guard and the event signal off GitHub
  (they are a few seconds each and run from the default branch); the infrastructure-side installation of the exporter
  (a prepared step, `deploy/monitoring/README.md`).
