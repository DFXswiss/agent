# ADR-692: The pull request CI of this repository runs only after the defect-free Review 1 of its head

Status: Accepted (2026-12-07)

- [KONZEPT](../KONZEPT.md): [E-57](../KONZEPT.md#e-57)
- Deviates from DESIGN.md: no
- Summary: The GitHub Actions suites of a pull request in this repository (`test`, `platform-static`, `platform-web`, `platform-runner`) start for a head only once the defect-free Review 1 comment of exactly that head exists, decided by the guard's own `first_review_on_head_at`; until then the step `review 1` fails and the job that decides each workflow fails with it, never skipped and never green. The guard workflow re-runs a held run once the comment exists. Pushes to `develop` and `main` and the release pull request run everything as before.

The owner, 2026-12-07 (task, in translation): the runs on intermediate heads are waste; CI runs when the pull request
head is final in the sense of the review process - the defect-free Review 1 comment for exactly this head - not on
every push, with the same rule and wording as the platform CI. (Numbered after its pull request, `adr/README.md`.)

## Context

ADR-655 holds the full suite of a pull request until its defect-free Review 1 comment: the guard refuses an earlier
local CI report, the runner holds `agent a38 run`, and the CI controller holds the checks of `.agent/ci.json` with the
status "waiting for the defect-free Review 1 comment of this head". Its consequences left out the GitHub Actions a
repository starts on every push. This repository's tests run there (ADR-552), on every `pull_request` event, drafts
included: pull request #690 had six commits and got six full runs, each superseded by the next push.

## Decision

### 1. Designs compared

1. **(a) The guard workflow releases the suites of the reviewed head** - chosen. The suites stay on `pull_request`,
   the only trigger that runs pull request code without a write token or secrets, also for a fork. Their first step
   `review 1` holds them; the guard workflow, which already reacts to every comment and to the completion of every
   suite, re-runs a held run once the comment exists. A re-run keeps the event, the head, the read-only token and the
   privileges of the actor who started the run. No second mechanism and no new trigger.
2. **(b) This repository adopts the platform CI (`.agent/ci.json`) and drops the Actions suites** - rejected. ADR-552:
   the tests of a public repository run on GitHub's runners, never in work VMs of the platform. It would also move
   every required check of the guard's lifecycle (`test` / `pytest`) to statuses of another app at once.
3. **(c) Only static checks on every push, the rest after Review 1** - rejected as the default. `platform-static`
   installs the platform extras and runs ruff and mypy over the platform paths; its runs take minutes, not seconds, and
   occupy a runner of the organization's shared pool like the others. Nothing on a push is cheap enough to keep.
4. **Dispatching the suites (`workflow_dispatch`) instead of re-running them** - rejected: a dispatch runs the head
   branch of this repository only (never a fork's), with the repository's secrets in reach, and a dispatched run is
   not linked to the pull request.

### 2. The gate (`scripts/review_hold.py gate`, step `review 1`)

The first steps of every held workflow on a pull request: a checkout of the **default branch** (sparse: `scripts`,
`src/agent_cli`; no credentials kept) and `PYTHONPATH=src python3 -P scripts/review_hold.py gate`. The pull request's
code is not checked out before the decision, and its copy of the script is never run: `CONFIG` and the decision are
the default branch's. The step reads GitHub's own `pull_request` payload through `env` (number, head SHA, base ref,
head repository and head ref; never as shell text) and the workflow's read-only token (`contents`, `pull-requests` and
`issues` read). It passes when:

- `CONFIG.enabled` is false on the default branch, or the default branch has no `scripts/review_hold.py` (before this
  change is merged);
- the pull request is the release pull request: head repository this repository, head `develop`, base `main` (ADR-655
  section 4; a fork with the same branch names waits);
- `first_review_on_head_at` - the guard's record `first_on_head_at`, ADR-655 section 2 - finds the defect-free Review 1
  comment of exactly the event's head: a first run of the pull request's author (numeric GitHub user ID), counted by
  the guard (well-formed, `defects` 0, created after the head commit, rules of `REVIEW.md` at the base), naming that
  head. A comment for an ancestor, a malformed one, another account's and the guard's own do not count; a head the pull
  request has moved past never does. A fact it cannot read holds the run.

Otherwise it fails with `waiting for the defect-free Review 1 comment of this head` (annotation and job summary).

### 3. What a held head shows

A completed GitHub job cannot be "pending" without a deployment environment (a repository setting) or a runner that
waits; a held run therefore **fails**, the strictest state: the job `review 1` fails, the jobs behind it are skipped,
and the job that decides each workflow fails instead of being skipped:

| Workflow | Deciding job | Held head | Other jobs |
| --- | --- | --- | --- |
| `test` | `pytest` (required by `.github/pr-guard.json`) | failure: it runs `always()` and fails when shards and timing were skipped | `review 1` failure; shards and `timing` skipped |
| `platform-static` | `static` | failure: the step `review 1` is its first step | - |
| `platform-web` | `web` | failure: the step `review 1` is its first step | - |
| `platform-runner` | `combine` | failure: it runs unless cancelled and fails when a job it needs did not pass | `review 1` failure; shards and `guest-linux` skipped |

The guard's lifecycle (`pr_lifecycle.ci_state`) then reports `CI not green: .github/workflows/test.yml (failure)`,
`Required CI check not green: .github/workflows/test.yml / pytest` and every failed check: no Ready, no merge signal.
An A38 report can never stand in for these checks, because it covers only a `skipped` or `neutral` required check, never
a failed one. A skipped matrix job keeps its unexpanded name, so a required `pytest 1/4` would be missing, not green.
`tests/platform/test_review_hold.py` plays every committed workflow through GitHub's `needs`/`if` rules for a held, a
released and a push run, and feeds the held state to the guard's real `ci_state` with this repository's lifecycle.

### 4. The release (`scripts/review_hold.py release`)

A step of the guard workflow after the guard, also when the guard step failed, from a sparse checkout of the default
branch with the guard's token (`actions: write`). It runs on every event of the guard workflow and names the pull
requests from trusted reads only (never `workflow_run.pull_requests`): the commented pull request; for the completion
of a held workflow on `pull_request`, the open pull requests of its head branch and commit (the guard's own lookups);
for the schedule (twice an hour) and a dispatch of all open pull requests, those whose current head has a failed or
cancelled held run among the newest 100 of each. For each it checks the comment of the **current** head as the gate
does, then re-runs (`POST /actions/runs/{id}/rerun`) the newest completed run of each held workflow for that head and
head repository whose step `review 1` failed or was cancelled. A run still going is left to its completion, which
starts the release again; a run whose gate passed is never re-run (failed tests stay failed); a run at its third
attempt is left failed, so a gate that keeps failing cannot loop.

### 5. Sequences

- **Same-repository pull request**: push -> gate fails (red, Draft stays) -> Review 1 comment of that head -> the guard
  workflow runs on the comment, the release re-runs the held runs -> the suites run -> their completion starts the
  guard -> Review 2 comment -> Ready when both reviews and every check are green. If the comment arrives while a gate
  is still running, the gate either sees it or fails; the failed run's completion starts the release again, and the
  schedule repeats it. Every step is started by an event the step before it causes, so the sequence ends.
- **A push after Review 1**: the concurrency group cancels the runs of the old head as before; the new head's gate
  fails until a Review 1 comment of the new head exists (also when only markdown changed, ADR-655 section 1).
- **Fork pull request whose runs GitHub holds for approval**: unchanged; the guard approves the held runs only after
  the review rule passed (`workflow_approval.py`), so the gate finds the comment and passes at once.
- **Fork pull request whose runs start at once**: as the same-repository case; the re-run keeps the fork's
  unprivileged `pull_request` run.

### 6. Limits

- The gate's reads count against the repository's `GITHUB_TOKEN` quota with the guard's: two reads per held run
  (pull request and comments), the full guard check only when a candidate comment exists.
- The checks of a held head are red, not yellow (section 3).
- A change of `scripts/review_hold.py` acts only once it is on the default branch; a pull request that changes it is
  held by the old copy.

## Consequences

- No suite of a pull request runs on an intermediate head; a defect-free Review 1 costs the time until its comment
  starts the run.
- `CONFIG.enabled = false` on the default branch lets every run start as before, in one reviewed change.
- ADR-655's consequence that GitHub Actions on every push are not held no longer applies to this repository.
