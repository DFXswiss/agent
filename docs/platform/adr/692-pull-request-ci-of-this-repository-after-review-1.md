# ADR-692: The pull request CI of this repository runs only after the defect-free Review 1 of its head

Status: Accepted (2026-12-07); partly superseded by [ADR-758](758-three-environments-each-follows-its-branch.md)
(2026-12-07): the release pull requests that are not held are `develop` -> `staging` and `staging` -> `main`, no
longer `develop` -> `main`, and pushes to `staging` run the suites as well (since
[ADR-854](854-only-lean-checks-run-automatically.md), 2026-12-09, the release pull requests wait for the label `CI`
and no push to a branch runs the heavy suites); amended by
[ADR-823](823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md) (2026-12-08): the heavy suites start with the
label `CI`, ready for review or the defect-free Review 1 comment (which sets `CI`), a held run skips its heavy jobs
instead of failing them, the release also starts on the label and on ready for review (sections 2 to 6 below describe
the state before), and `platform-static` is no longer held; extended by
[ADR-817](817-ci-never-queues-for-hours.md) (2026-12-08): the gate delegates a head the platform CI checks (built
switched off), the release workflow also starts on a commit status, and the release sweep cancels the runs of closed
pull requests; amended by [ADR-863](863-heavy-suites-only-by-manual-start.md) (2026-12-09): nothing is held or
released any more - the heavy suites run only on an explicit manual start, never on a pull request event, a label or
the Review 1 comment; superseded where they conflict by [ADR-902](902-no-ci-before-review-1.md) (2026-12-10): nothing
that takes a runner starts on a pull request before its head's Review 1 comment - no held run fails on a runner while
it waits; the gate `ci after review 1` dispatches the light checks without a runner of its own until a valid comment

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The GitHub Actions suites of a pull request in this repository (`test`, `platform-static`, `platform-web`, `platform-runner`) start for a head only once the defect-free Review 1 comment of exactly that head exists, decided by the guard's own `first_review_on_head_at`;
  until then the step `review 1` fails and the job that decides each workflow fails with it, never skipped and never green.
  The workflow `platform-review-hold` re-runs a held run once the comment exists, and the gate holds only while that workflow is active.
  Pushes to `develop` and `main` and the release pull request run everything as before.

The owner, 2026-12-07 (task, in translation): the runs on intermediate heads are waste; CI runs when the pull request
head is final in the sense of the review process - the defect-free Review 1 comment for exactly this head - not on
every push, with the same rule and wording as the platform CI.
(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-655 holds the full suite of a pull request until its defect-free Review 1 comment: the guard refuses an earlier
local CI report, the runner holds `agent a38 run`, and the CI controller holds the checks of `.agent/ci.json` with the
status "waiting for the defect-free Review 1 comment of this head".
Its consequences left out the GitHub Actions a
repository starts on every push.
This repository's tests run there (ADR-552), on every `pull_request` event, drafts
included: pull request #690 had six commits and got six full runs, each superseded by the next push.

## Decision

### 1. Designs compared

1. **(a) The guard's mechanism releases the suites of the reviewed head** - chosen.
   The suites stay on
   `pull_request`, the only trigger that runs pull request code without a write token or secrets, also for a fork.
   Their first step `review 1` holds them; a release re-runs a held run once the comment exists, started like the
   guard workflow by a comment and a schedule and deciding with the guard's own function.
   A re-run keeps the event, the
   head, the read-only token and the privileges of the actor who started the run.
   The release is not a step of
   `a38-guard.yml` itself: that workflow is disabled in this repository's Actions settings (as is `platform-runner`),
   so a release inside it would never run and every held run would stay held.
   It is the small workflow
   `platform-review-hold.yml`, and the gate holds only while that workflow is active (section 2).
   Unlike the guard it
   does not react to the completion of every suite (`workflow_run`): each of its runs, also a skipped one, leaves a
   check run on the default branch's tip, the head of the release pull request (section 6).
2. **(b) This repository adopts the platform CI (`.agent/ci.json`) and drops the Actions suites** - rejected.
   ADR-552:
   the tests of a public repository run on GitHub's runners, never in work VMs of the platform.
   Since the addendum of ADR-552 of 2026-12-23 an agent's own tests of it run in a test VM of `test.run`; the required checks stay on GitHub's runners.
   It would also move
   every required check of the guard's lifecycle (`test` / `pytest`) to statuses of another app at once.
3. **(c) Only static checks on every push, the rest after Review 1** - rejected as the default.
   `platform-static`
   installs the platform extras and runs ruff and mypy over the platform paths; its last 20 pull request runs on
   2026-12-06 took 28 s to 1 min 27 s each (most about 1 min), and each takes a runner of the organization's shared
   pool of 20 concurrent jobs like the others.
   Nothing on a push is cheap enough to keep.
4. **Dispatching the suites (`workflow_dispatch`) instead of re-running them** - rejected: a dispatch runs the head
   branch of this repository only (never a fork's), with the repository's secrets in reach, and a dispatched run is
   not linked to the pull request.

### 2. The gate (`scripts/review_hold.py gate`, step `review 1`)

The first steps of every held workflow on a pull request: a checkout of the **default branch** (sparse: `scripts`,
`src/agent_cli`; no credentials kept) and `PYTHONPATH=src python3 -P scripts/review_hold.py gate`.
The pull request's
code is not checked out before the decision, and its copy of the script is never run: `CONFIG` and the decision are
the default branch's. The step reads GitHub's own `pull_request` payload through `env` (number, head SHA, base ref,
head repository and head ref; never as shell text) and the workflow's read-only token (`contents`, `actions`,
`pull-requests` and `issues` read).
It passes when:

- `CONFIG.enabled` is false on the default branch, or the default branch has no `scripts/review_hold.py` (before this
  change is merged);
- the pull request is the release pull request: head repository this repository, head `develop`, base `main` (ADR-655
  section 4; a fork with the same branch names waits);
- the release workflow (`CONFIG.release_workflow`) is missing or not `active` (`GET
  /repos/{repo}/actions/workflows/platform-review-hold.yml`): then nothing would start a held run again, so the run
  starts as before instead of waiting forever;
- `first_review_on_head_at` - the guard's record `first_on_head_at`, ADR-655 section 2 - finds the defect-free Review 1
  comment of exactly the event's head: a first run of the pull request's author (numeric GitHub user ID), counted by
  the guard (well-formed, `defects` 0, created after the head commit, rules of `REVIEW.md` at the base), naming that
  head.
  A comment for an ancestor, a malformed one, another account's and the guard's own do not count; a head the pull
  request has moved past never does.
  A fact it cannot read holds the run.

Otherwise it fails with `waiting for the defect-free Review 1 comment of this head` (annotation and job summary).

### 3. What a held head shows

A completed GitHub job cannot be "pending" without a deployment environment (a repository setting) or a runner that
waits; a held run therefore **fails**, the strictest state: the job `review 1` fails, the matrix jobs behind it are
skipped, and every other job that the change's scope needs runs and fails at its first step (only `timing` and `docs`
start their PostgreSQL service before their steps; no job checks out the pull request or installs anything before it
fails), so no check that carries a job's own name is ever skipped while its tests did not run.
The `scope` jobs of
`test` and `platform-runner` (they read the pull request's file list and test nothing) and the job `plan` of
`platform-runner` (it reads the change and tests nothing, #621) pass, and a job the scope rules out for the change -
`timing` without a legacy change, `guest-linux` for Markdown files alone or a code change whose `plan` leaves it out,
`docs` for anything else - is skipped held or not (07-testing.md section 8):

- Workflow: `test`
  - Deciding job: `pytest` (required by `.github/pr-guard.json`)
  - Held head: failure: it runs unless cancelled and fails at once when `review 1` did not pass
  - Other jobs: `review 1` failure; `scope` success; `timing` failure (runs unless cancelled when the legacy suite is in scope, fails at once); shards skipped
- Workflow: `platform-static`
  - Deciding job: `static`
  - Held head: failure: the step `review 1` is its first step
  - Other jobs: -
- Workflow: `platform-web`
  - Deciding job: `web`
  - Held head: failure: the step `review 1` is its first step
  - Other jobs: -
- Workflow: `platform-runner`
  - Deciding job: `combine`
  - Held head: failure: it runs unless cancelled and fails when a job it needs did not pass
  - Other jobs: `review 1` failure; `scope` success; `plan` success for a code change (it reads the change and tests nothing, #621); `guest-linux` failure (called with `held`, fails at once) for a code change whose `plan` selects it, else skipped; `docs` failure (fails at once) for Markdown files alone; shards skipped

The guard's lifecycle (`pr_lifecycle.ci_state`) then reports `CI not green: .github/workflows/test.yml (failure)`,
`Required CI check not green: .github/workflows/test.yml / pytest` and every failed check: no Ready, no merge signal.
An A38 report can never stand in for these checks, because it covers only a `skipped` or `neutral` required check, never
a failed one.
A skipped matrix job keeps its unexpanded name, so a required `pytest 1/4` would be missing, not green.
`tests/platform/test_review_hold.py` plays every committed workflow through GitHub's `needs`/`if` rules for a held, a
released and a push run, and feeds the held state to the guard's real `ci_state` with this repository's lifecycle.

### 4. The release (`scripts/review_hold.py release`)

The job `release` of `platform-review-hold.yml`: it runs from the default branch, checks out only the default branch
(sparse, no credentials kept) and holds a token that may re-run workflows (`actions: write`; contents, issues and pull
requests read).
It starts on a comment on a pull request that carries the review marker `A38-REVIEW:v1`, twice an hour
and by hand; any other comment starts no job.
Since ADR-817 it also starts on a commit status, whose job runs only for
the platform CI's `agent/ci` success and whose volume and check runs ADR-817 section 2 bounds.
It names the pull requests from trusted reads only: the commented pull
request; for the schedule and a dispatch of all open pull requests, those whose current head has a failed or
cancelled held run among the newest 100 of each, a dispatch with `pr` that one.
For each it checks the comment of the
**current** head as the gate does, then re-runs (`POST /actions/runs/{id}/rerun`) the newest completed run of each
held workflow for that head and head repository whose step `review 1` did not pass (failed, cancelled, or skipped
because the checkout of the default branch before it failed; on a pull request nothing else skips it).
A run still
going is left to the schedule; a run whose gate passed is never re-run (failed tests stay failed); a run at its third
attempt is left failed, so a gate that keeps failing cannot loop.
When GitHub refuses a re-run because another release
(a comment and the schedule can come together) already started the run again, that is no error.
A pull request that
fails to release, and a failure to find the pull requests of the event, are warnings of the job, not failures: the job
ends red only when its own setup fails (no token, an event file that cannot be read, a failed checkout of the default
branch) or it runs past its five minutes, and it has no concurrency group, so no run of it is ever cancelled by a newer
one.
For a pull request it first looks for held runs and checks the comment only when there is one.
The schedule reads the
comments of at most 40 pull requests, those with the newest held runs, and releases at most 20 of them whose head has
a comment of the author that may be its Review 1 (pull requests still being pushed, without Review 1, have the newest
held runs; a reviewed head whose release was missed is older); a pull request whose comments it cannot read is
released as well, so its release names the error.
Every read shares the repository's hourly token quota with the
guard.

### 5. Sequences

- **Same-repository pull request**: push -> gate fails (red, Draft stays) -> Review 1 comment of that head -> the
  release workflow runs on the comment and re-runs the held runs -> the suites run -> their completion starts the
  guard (when its workflow is enabled) -> Review 2 comment -> Ready when both reviews and every check are green.
  If the
  comment arrives while a gate is still running, the gate either sees it or fails; a failed gate is released by the
  next sweep, at most 30 minutes later.
  Every step is started by an event the step before it causes or by the
  schedule, so the sequence ends.
  When the release workflow is disabled, the gate does not hold at all (section 2).
- **A push after Review 1**: the concurrency group cancels the runs of the old head as before; the new head's gate
  fails until a Review 1 comment of the new head exists (also when only markdown changed, ADR-655 section 1).
- **Fork pull request whose runs GitHub holds for approval**: unchanged; the guard (when enabled) or a maintainer
  approves the held runs, the guard only after the review rule passed (`workflow_approval.py`), so the gate finds the
  comment and passes at once.
  A maintainer who approves before Review 1 gets a held run; whether GitHub asks for an
  approval again when the release re-runs it is not verified (the guard approves only first attempts).
- **Fork pull request whose runs start at once**: as the same-repository case; the re-run keeps the fork's
  unprivileged `pull_request` run.

### 6. Limits

- The gate's reads count against the repository's `GITHUB_TOKEN` quota with the guard's: three reads per held gate
  (the release workflow's state, the pull request, its comments), the full guard check only when a comment of the
  author names this head with 0 defects.
- The checks of a held head are red, not yellow (section 3).
- A held push still takes runners, each for seconds instead of minutes: `test` 4 jobs (`review 1`, `scope`, `timing`
  with its PostgreSQL service when the legacy suite is in scope, `pytest`), `platform-static` 1 and `platform-web` 1
  where their paths changed, `platform-runner` 4 or 5 (`review 1`, `scope`, for a code change `plan` and `guest-linux`
  when `plan` selects it, for Markdown files alone `docs`, `combine`); a released or unheld head starts the jobs its
  scope and its `plan` need, at most about 27 (ADR-552, Consequences).
- Runs of `platform-review-hold.yml` carry the default branch's tip as their head, which is the head of the release
  pull request, and every run leaves a check run there (a skipped one for a comment without the review marker): one per
  comment in the repository and 48 a day from the schedule, about 110 a day at the comment rate of 2026-12-06; the tip
  starts afresh with every merge into `develop`.
  `.github/pr-guard.json` lists the workflow in
  `lifecycle.ignored_workflows`, like the guard itself, so the guard never counts a release run, and its `ci_state`
  reads up to 999 check runs.
  The platform's own check summary of that head (`github.get_checks`, the brief
  `github.get_pull_request` and the gate of `github.merge`, `agent_runner.github.merge.checks_of`) has no ignore list:
  a release run turns it red only in the cases of section 4 (no token, an event file that cannot be read, a failed
  checkout of the default branch, more than five minutes), until the next merge into `develop` moves the tip, and is
  never cancelled; while a release run is going, that summary of the release pull request reads `pending`.
  That summary read only the first 100 check runs of a commit; it now reads every page up to 1000 and refuses a commit
  with more (`invalid_response`), so a failed check of the release pull request on a later page is never missed.
  A
  `workflow_run` trigger, as the guard has, would add one check run there for every suite run of the repository (about
  a thousand a day) and is therefore left out.
- Sessions of the platform read in `images/harness/RULES.md` ("The full test suite runs only after Review 1") that a
  failed `review 1` in this repository means a held run, not a defect of the change.
- Two open pull requests with the same head share their runs; the release re-runs the newest run of that head, so the
  other pull request may need a push.
- A gate that fails for a read error after Review 1 also uses up an attempt; after the third attempt only a push or a
  person re-running the run helps.
  GitHub re-runs no run older than 30 days, so a held run whose Review 1 comes later
  needs a push.
- Whether the completion of a run that a `GITHUB_TOKEN` re-ran starts the guard (`workflow_run`) is not verified; the
  guard's schedule covers it once its workflow is enabled again.
- `test.yml` runs on every pull request, also one to `main` that is not the release pull request (`.github/pr-guard.json`
  excludes `main` from A38); such a pull request waits for a Review 1 comment as well, as the CI controller holds it.
- The release and the re-run with `GITHUB_TOKEN` can be seen working only once this change is on `develop`.
  If the job
  `release` breaks while its workflow stays active, every pull request stays held until it is fixed or the workflow
  is disabled (then nothing is held).
- A pull request can remove the step `review 1` from its own workflow files; its suites then run at once.
  That weakens
  no gate, it only costs runner time, and a workflow change needs a maintainer's approval anyway.
- A change of `scripts/review_hold.py` acts only once it is on the default branch; a pull request that changes it is
  held by the old copy.

## Consequences

- No suite of a pull request runs on an intermediate head; a defect-free Review 1 costs the time until its comment
  starts the run.
- `CONFIG.enabled = false` on the default branch lets every run start as before, in one reviewed change.
- ADR-655's consequence that GitHub Actions on every push are not held no longer applies to this repository.
