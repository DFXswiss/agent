# ADR-817: CI never queues for hours: the suites of this repository can run on the platform CI

Status: Accepted (2026-12-08); switched off until the owner switches it on (section 6)

- [KONZEPT](../KONZEPT.md): [E-34](../KONZEPT.md#e-34), [E-35](../KONZEPT.md#e-35), [E-36](../KONZEPT.md#e-36), [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: On 2026-12-08 the pull request CI of this repository waited up to 23 hours for one of the 20 GitHub-hosted runners the DFX organization's free plan runs at once. This decision measures the queue, compares the ways out and builds the one that removes the limit instead of sharing it better: the platform's own CI controller (spec 16 section 18) runs this repository's suites in fresh CI VMs on the platform's hardware, after the same Review 1 hold, and GitHub's workflows hand a head it checks over to it (`delegated`), so a head takes about ten short GitHub jobs instead of up to 27. Fork pull requests never run on the platform's hardware. The controller starts waiting checks by priority, the release sweep cancels the runs of closed pull requests, and the platform's queue gets an alert. Everything is built switched off; switching it on narrows E-54 for this repository and is the owner's decision (section 6).

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-08: „GitHub-Limit darf nicht ein problem sein, suche dafür eine robuste lösung! denke gross und
grundsätzlich". The rule quoted in ADR-370 stands: „wir haben genug speicher und rechenkapazität, es gibt keine
knappheit, wenn es irgendwo zu überlastungen kommt dann ist es ein bug". No money goes to GitHub: no paid plan, no paid
or larger hosted runners. [ADR-798](798-github-limit-never-holds-up-work.md) answers the same order for GitHub's REST
quota; this decision answers it for GitHub's runners.

### Measured

Read from GitHub on 2026-12-08 (the API and the repository's Actions pages; times UTC):

| When | Queued runs | Running runs | Queued by workflow |
|---|---:|---:|---|
| 18:10 (task brief) | 76 | 16 | `test` 18, `dfx pr guard` 15, `a38 pr event` 14, `platform-static` 10, `platform-web` 8, `platform-runner` 6, `platform-review-hold` 3 |
| 18:25 | 59 | 3 | `a38 pr event` 17, `test` 12, `dfx pr guard` 10, `platform-static` 9, `platform-web` 5, `platform-runner` 3, `platform-review-hold` 3 |

- The free plan runs at most 20 jobs of the organization at once, on all its repositories together; at 18:25 only 3
  runs of this repository ran, the other repositories of the organization held the rest.
- The oldest queued run was created 2026-12-07 19:12:10 (`platform-web` of #641): **23 hours** in the queue, an hour
  before GitHub drops a queued job (24 h). 19 of the 58 queued runs read at 18:26 belong to #637 and #641, created
  2026-12-07 19:12-19:29; neither pull request is open any more. A closed pull request's runs are never cancelled by
  a newer push of the same pull request, which is the only thing the workflows' concurrency groups react to.
- Waits of single runs at 18:26: `a38 pr event` of #801 (the repair of `develop` that every pull request waited for),
  created 17:50, still queued after **36 minutes** although its one job takes seconds; the first runs of this pull
  request, created 18:14, queued after 12 minutes.
- Jobs per head (the workflows as committed, ADR-552 and ADR-692): a push before Review 1 starts 11-12 jobs that only
  decide that they are held (`a38 pr event` 1, `test` 4, `platform-runner` 4-5, `platform-static` 1, `platform-web` 1,
  each a few seconds) plus up to two guard runs; the release after Review 1 re-runs them with up to 27 jobs (12
  platform shards of up to 9 minutes, 4 legacy shards of up to 7, guest tests, static, web, `timing`, the scope,
  plan and combine jobs). The task brief counted 12-19 platform shards per pull request. Ten pull requests released
  together are about 270 jobs and about 1,400 runner minutes: on 20 runners at least 70 minutes, without any other
  repository of the organization.

So the limit is not a burst that better ordering absorbs: the demand of one review round of ten pull requests is
larger than what the free plan delivers in an hour, and every other repository of the organization takes from the
same 20.

## Decision

### 1. Directions compared

| Direction | Effect on the limit | Verdict |
|---|---|---|
| (a) Self-hosted GitHub runners in disposable VMs on the platform's devices (`actions/scaleset`, JIT, `runs-on: [self-hosted, …]`) | Removes it for the jobs moved | Rejected. GitHub advises against self-hosted runners for public repositories; a fork's pull request can name any label in its own workflow file, so only GitHub's approval of fork runs would keep fork code off the hardware, and the stale-approval and `head_ref` pitfalls of `docs/a38-guard.md` apply. Spec 16 section 18.3 removed exactly this machinery (listener, JIT, runner in the image) on 2026-11-30 („Actions müssen vollständig über agent laufen, zwingend! kein Github!!!"). |
| (b) The platform's own CI: the CI controller (spec 16 section 18) runs `.agent/ci.json` in fresh CI VMs and reports the commit status `agent/ci` | Removes it for every pull request a session of the platform created - all of this repository's pull requests in practice | **Chosen.** Built and tested for months for private repositories; no GitHub runner and no GitHub Actions at all; serves only pull requests a session of the platform created (D-12), never a fork's; holds every check until the defect-free Review 1 comment (ADR-655); billed and audited per task (D-13). |
| (c) Do less on GitHub: narrower selection, cancel superseded runs, no full suite before Review 1, one summary check | Shares the limit better | Already built (ADR-552 path filters and scope jobs, #621 `plan`, ADR-692 the Review 1 hold, concurrency groups, `combine` and `pytest` as the summary checks). Kept; one gap closed (section 4). It cannot remove a limit whose demand is larger than the supply. |
| (d) Priority on GitHub | None | GitHub has no job priority; the only lever is fewer jobs. Priority is built where the platform schedules (section 3). |
| (e) A paid plan or larger runners | Raises it | Excluded by the team rule. |

### 2. The platform CI runs the suites, GitHub delegates (built)

1. **`.agent/ci.json`** (read by the controller on the base branch, so it takes effect once merged): four checks, each
   `python3 -I scripts/agent_ci_check.py <suite>` - `platform` (size `xlarge`, 16 CPUs: the shards, the Linux guest
   tests and `combine` with the coverage gate in one VM), `legacy` (`large`), `static` and `web`.
2. **`scripts/agent_ci_check.py`** runs each suite as its workflow does, in the CI VM as root with the head's archive
   and no credential (the repository is public): it rebuilds the git history the archive leaves out (a partial fetch
   of the head and the base branch from the public repository, `git reset` of the index only), skips a suite its
   workflow would not run for the change (the path filters of `platform-static.yml` and `platform-web.yml`, the scope
   rule of `test.yml`, the selection of `scripts/ci_plan.py`; a test keeps them equal to the workflows), installs what
   GitHub's image has and the CI image lacks (PostgreSQL 16, Node.js of `web/.nvmrc`, Rust for the OPAQUE binding,
   Chromium) and runs the tests as an account `ci` (PostgreSQL's `initdb` refuses root; the Linux guest tests run as
   root, as the guest workflow runs them with `sudo`). Tried in a work VM as the controller runs it: the `static`
   suite passed in 2 min 8 s on 8 CPUs; the platform suite's setup took 161 s, its PostgreSQL 2 s, and three targeted
   test files then ran as `ci` (90 passed; the one failure was a defect of this change that the run found, fixed in
   the same change).
3. **The head as data** (`agent_runner.ci.area.head_env`): the controller names the head it checks with every `check`
   (repository, pull request number, head SHA, base branch), and the runner gives it to the command as
   `AGENT_CI_REPOSITORY`, `AGENT_CI_PULL_REQUEST`, `AGENT_CI_HEAD_SHA` and `AGENT_CI_BASE_REF` after checking each
   value. Names and numbers only, no credential, so rule E-62 is kept: the runner device holds, opens and uses nothing
   new. An older controller names none; an older runner ignores the key.
4. **Delegation** (`scripts/review_hold.py gate`, the step `review 1` that every suite already starts with, from the
   default branch's sources): when the newest `agent/ci` status of the head was created by the bot account of the app
   "agent CI" that `CONFIG.platform_ci` names, the gate passes with `delegated` and writes `delegated=true` to its
   output. The workflows then skip their shards, guest, docs and `timing` jobs and their install steps, and their
   deciding jobs (`pytest`, `combine`, `static`, `web`) pass with "The platform CI checks this head". A head without
   that status - a fork's pull request, one a person opened directly on GitHub, every head while `CONFIG.platform_ci`
   is empty - is gated and tested on GitHub exactly as before; a status another account posted never delegates, and
   only the newest status of the context counts.
5. **The guard waits for the platform.** The guard's lifecycle (`pr_lifecycle.ci_state`) refuses Ready while any commit
   status of the head is not `success`, so a delegated head stays draft until `agent/ci` is `success`; `pending`,
   `failure` and `error` block (`tests/platform/test_review_hold.py` plays the delegated workflows into the guard's
   real `ci_state`). Nothing in the guard or its pinned action changes.

Per head a delegated push takes about ten GitHub jobs of seconds each (`a38 pr event`; `scope`, `review 1`, `pytest`;
`scope`, `plan`, `review 1`, `combine`; `static`; `web`) and the re-run after Review 1 about eight more, instead of
11-12 and then up to 27 jobs of minutes. Ten pull requests are then about 180 short jobs, about 90 runner minutes, which
20 runners serve in under five minutes. The first push of a head usually reaches GitHub before the controller's next
poll (every 60 s) has posted `agent/ci`; that run is held as today, and its re-run after Review 1 is delegated.

### 3. Priority where the platform schedules (built)

The controller starts the checks that wait for room by rank (`controller.priority_of`): release pull requests first,
then a repair of the target branch - a title that starts with "Unblocks develop" (also behind the session prefix) or
the label `unblocks-develop` -, then every other; within a rank the head whose Review 1 comment the controller found
first. Title and label only order; they never decide whether a check runs. The device's admission (spec 16 section
6.6) still decides whether there is room.

### 4. Runs of closed pull requests are cancelled (built, needs no switch)

The release sweep of `platform-review-hold.yml` (twice an hour, it already holds `actions: write`) cancels every queued
or running `pull_request` run of the held workflows and of `a38-pr-event.yml` whose head is the head of no open pull
request (`review_hold.cancel_stale`); `409` (it ended meanwhile) is no error. This removes the 19 runs of #637 and #641
of the measurement and takes effect with the merge.

### 5. Monitoring (built)

The controller already writes `agent_ci_checks_waiting` and `agent_ci_oldest_waiting_seconds`
(`agent_ci.prom`). `deploy/monitoring/agent_monitoring/actions_queue.py` reads the queued and running runs of the
configured public repositories from GitHub every few minutes (no token needed; one or two reads per repository and
state) and writes `agent_ci_github_actions_runs{repo,workflow,status}` and
`agent_ci_github_actions_oldest_queued_seconds{repo,workflow}` into a textfile. `alerting/ci-queue.yaml` fires
`ci-github-actions-queue-wait` when a run of a watched repository has waited more than 15 minutes for 5 minutes,
`ci-platform-checks-wait` when a check of the platform CI has waited more than 15 minutes for room, and
`ci-github-actions-exporter-stale` when the exporter's file is older than 15 minutes.

### 6. Switched off; what the owner does once

Merged, this changes nothing but section 4: `CONFIG.platform_ci` is empty, and the controller serves only the
repositories of its configuration. Switching on narrows [E-54](../KONZEPT.md#e-54) („Bei öffentlichen Repos laufen
Tests und CI-Prüfungen von PRs immer auf den Runnern von GitHub … nie auf Arbeits-VMs der Plattform") for this
repository: its suites then run in CI VMs of the platform (not in work VMs of sessions; `test.run` and `agent a38 run`
stay refused for public repositories as ADR-552 builds it). E-54 gave the waste of the platform's capacity as its
reason; the owner's rule of 2026-12-01 says that capacity is not scarce and the order of 2026-12-08 says that GitHub's
limit must not be a problem. That weighing is the owner's; this decision prepares it and does not make it. To switch
on, in this order:

1. The app "agent CI" (spec 16 section 17.9) is installed on `DFXswiss/agent` with its permissions of section 18.4.
2. The controller of one pool device serves the repository:
   `agent-ci install --repository repo=DFXswiss/agent,org=<org>,wg=<workgroup>,task=<fixed task>,session=<its session>,size=xlarge,statuses=aggregate,release=develop>staging,release=staging>main`
   (runbook `ci-controller.md` section 9; `statuses` `aggregate` or `both`, so `agent/ci` exists).
3. A reviewed one-line change sets `CONFIG.platform_ci = ("<slug>[bot]",)` in `scripts/review_hold.py` with the slug
   the app's setup recorded; it acts once merged into `develop`. The owner's decision is recorded as a rule next to
   [E-54](../KONZEPT.md#e-54) in the same change.
4. The exporter of section 5 runs on the monitoring host (a timer, `--repo DFXswiss/agent`), and `ci-queue.yaml` is
   provisioned next to `agent-platform.yaml`.

Switching off: empty `CONFIG.platform_ci` (every new run tests on GitHub again) or remove the repository from the
controller's configuration (no new `agent/ci`; a head that already has a `pending` one needs a new push).

## Consequences

- With the switch on, a pull request of this repository no longer waits for GitHub's runners: its GitHub jobs are short
  and few, and its suites start when the platform has room - within the tick after the Review 1 comment is found when
  the device admits them (`tests/platform/runner/ci/test_controller.py`: ten reviewed heads with the four checks of
  `.agent/ci.json` all start in the first tick). The room is the pool's: one `platform` check takes 16 CPUs and 32 GiB,
  so ten at once need the pool, not one device; the admission queues the rest and the alert of section 5 names a wait
  over 15 minutes. How long the platform suite takes in a 16-CPU CI VM is to be measured on the first real runs.
- Fork pull requests keep running on GitHub-hosted runners with the read-only token, after the guard's approval of
  held runs; fork code never runs on the platform's hardware (D-12: the controller serves only pull requests a session
  of the platform created). Same-repository pull requests a person opens directly on GitHub stay on GitHub as well.
- A delegated head's GitHub checks pass while the platform holds or runs its suites; the head's combined state is
  `pending` until `agent/ci` ends, and Ready waits for it. The guard re-reads a head on its schedule (twice an hour) or
  on the next event; a status change itself starts no guard run.
- A controller that stops after posting `pending` keeps the head out of Ready until it serves it again or the head is
  pushed anew; its metrics (`agent_ci_poll_age_seconds`) and the alert of section 5 show it.
- The cancellation of stale runs takes effect with the merge, independent of the switch.
- Not done here: self-hosted GitHub runners (rejected, section 1); moving the guard and the event signal off GitHub
  (they are a few seconds each and run from the default branch); the infrastructure-side installation of the exporter
  (a prepared step, `deploy/monitoring/README.md`).
