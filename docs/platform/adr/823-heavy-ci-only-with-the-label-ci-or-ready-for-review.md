# ADR-823: Heavy pull request CI starts only with the label `CI` or ready for review; a held run starts no heavy job

Status: Superseded by [ADR-889](889-one-ci-start-rule.md) (2026-12-10): no label and no ready for review starts a heavy
suite; the label `ci` starts only the light checks, a draft without it starts nothing, and heavy suites start only by
hand.
Accepted (2026-12-08); amends [ADR-692](692-pull-request-ci-of-this-repository-after-review-1.md); amended by
[ADR-854](854-only-lean-checks-run-automatically.md) (2026-12-09): `platform-web` is a light check and is not held, a
push to `develop`, `staging` or `main` starts no heavy suite, and the release pull requests wait for the label `CI`
(ready for review is no request for them); amended by [ADR-863](863-heavy-suites-only-by-manual-start.md)
(2026-12-09): only a manual run starts the heavy suites - no pull request event, label (the label `CI` included),
ready for review or Review 1 comment does; the gate, the hold and `platform-review-hold` are gone, and the label `CI`
only starts the fast checks again (the text below describes the state before)

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The heavy GitHub Actions suites of a pull request in this repository (`test`, `platform-web`, `platform-runner`) start only when the pull request carries the label `CI`, is ready for review, or has the defect-free Review 1 comment of its head; that comment makes the release workflow set `CI`.
  A run whose trigger is not met skips its heavy jobs instead of failing them, and `platform-review-hold` re-runs it once the trigger is met (comment, label, ready, schedule).
  `platform-static` (lint, format, types) is a light check and runs on every push.
  A new head still cancels the runs of the old head.
  Merging needs every check of the head green and a Review 2 without blocking defects.
  Since the addendum of 2026-12-14 (ADR-1153) a merge needs a Review 2 of the merged head without any defect.
  Tests and reviews an agent starts itself run to the end.

The owner, 2026-12-08 (task, in German; quoted from the task text): "Tests sollen nicht sofort laufen.
Es macht Sinn,
dass wir CI-Tests nur laufen lassen, wenn jemand entweder CI als Label hinterlegt oder wenn der Pull-Request von Draft
auf Ready for Review gestellt wird. [...]
Die Reviews sollen direkt laufen.
Die Reviews haben keine Abhängigkeit zu den
Tests. [...]
Es könnte sinnvoll sein, leichte Tests wie zum Beispiel Lint und Prettier direkt laufen zu lassen, aber die
aufwendigen Tests [...] lassen wir erst laufen, wenn die KI wirklich Review 1 abgeschlossen hat. [...]
Für Mergen braucht
es dann grüne CI und absolut grüne CI [...]
Und Review 2 muss auch keine blockierenden Mängel mehr haben."
The same day
the owner corrected the part about cancelling (in translation): on a GitHub pull request superseded runs **are**
cancelled - a new commit stops the runs of the old head (`cancel-in-progress: true` stays); "never cancel a started
run" applies only to an agent's own local work: a test or a review an agent starts runs to the end and its result is
used, unless the agent itself decides otherwise.
The heavy CI runs only with the label `CI` or ready for review, an
agent sets `CI` once Review 1 is posted without defects, and no run is started only to be cancelled by the review hold.
(Numbered after its pull request, `adr/README.md`.)

## Context

ADR-692 holds the suites until the defect-free Review 1 comment of the head by failing them: on every push the step
`review 1` fails, the job that decides each workflow fails with it, and the release re-runs the run after the comment.
A draft therefore shows red checks after every push, each held push still takes four to ten runners for seconds, and a
red `review 1` reads like a defect.
`platform-static` was held as well, although it only lints and type-checks.
ADR-692
section 1 (c) had rejected "light checks on every push"; the owner decided the opposite.

## Decision

### 1. Triggers

- What: A push to a pull request (`pull_request`: opened, synchronize, reopened)
  - Starts: `platform-static` (where its paths changed), the light jobs `scope` of `test` and `platform-runner`, and the job `review 1` of `test`, `platform-web` (where its paths changed) and `platform-runner`.
    The heavy jobs start in the same run only when the trigger below is met.
- What: The trigger
  - Starts: The pull request carries the label `CI` (GitHub compares label names without case), or it is ready for review (`draft` false), or the defect-free Review 1 comment of exactly the event's head exists (as in ADR-692 section 2).
- What: The defect-free Review 1 comment
  - Starts: `platform-review-hold` sets the label `CI` and re-runs the held runs of the current head.
- What: The label `CI` set, or the pull request marked ready for review
  - Starts: The permissionless signal `platform-ci-signal.yml` (`pull_request`: labeled, ready_for_review; its job runs only for `CI` and ready) completes, and its completion (`workflow_run`) starts `platform-review-hold`, which re-runs the held runs of the current head.
- What: The schedule (twice an hour)
  - Starts: `platform-review-hold` re-runs held runs whose trigger is met but whose release was missed.
- What: A push to `develop`, `staging` or `main`, and the release pull requests of ADR-758
  - Starts: Everything, as before.

The heavy workflows keep the default `pull_request` event types.
With `labeled` and `ready_for_review` there, every
label (also one the guard sets) would start a whole new run and, through the concurrency group, cancel the suite that
is running for the same head.
A held run is re-run instead: a re-run keeps the `pull_request` event, its head, its
read-only token and the privileges of the actor who started the run, also for a fork.

### 2. A held run starts no heavy job

The job `review 1` checks out the default branch (sparse, no credentials kept) and runs
`PYTHONPATH=src python3 -P scripts/review_hold.py gate --output "$GITHUB_OUTPUT"` in its step `CI trigger`.
The script
writes `released=true` or `released=false` and passes in both cases; the job answers it as its output `released`.
Its
step `review 1` runs only when `released` is `true`, so a held run leaves that step skipped, which is how the release
finds a held run (as in ADR-692, which looked for a failed step).
Every heavy job needs `review 1` and starts only when
`released` is not `false`:

- Workflow: `test`
  - Held run: `review 1` and `scope` pass; the shards, `timing` and the required `pytest` are skipped
  - Gate could not decide (a fact it cannot read): `review 1` fails; `timing` and `pytest` run and fail at their first step; shards skipped
- Workflow: `platform-web`
  - Held run: `review 1` passes; `web` is skipped
  - Gate could not decide (a fact it cannot read): `review 1` fails; `web` runs and fails at its first step
- Workflow: `platform-runner`
  - Held run: `review 1` and `scope` pass; `plan`, the shards, `guest-linux`, `docs` and the required `combine` are skipped
  - Gate could not decide (a fact it cannot read): `review 1` fails; `guest-linux` (called with `held`), `docs` and `combine` run and fail at their first step; `plan` and the shards skipped

A held run is not started only to fail or to be cancelled, and it shows no red check: its run succeeds with its heavy
jobs skipped.
It is never green either: `.github/pr-guard.json` requires `pytest` and, for `develop`, `combine`, and the
guard's lifecycle (`pr_lifecycle.ci_state`) refuses a skipped required check, so a held head gets neither Ready nor a
merge signal.
The workflow `platform-web` has no required check, but its run is held under the same condition as
`test` and `platform-runner` of the same pull request and released by the same call, so a held `web` never stands
alone.
Without `--output`, the script answers with its exit code as before (0 starts the run, 1 holds it), and the
step falls back to that when the default branch still carries the old script: the hold of this pull request itself
is decided by the old rule until it is merged.

### 3. The release

GitHub restricts `pull_request_target` on public repositories (`docs/a38-guard.md`, "Installation without
pull_request_target"), so the label and ready events reach the release the way pull request events reach the guard:
the new workflow `platform-ci-signal.yml` runs on `pull_request` (`labeled`, `ready_for_review`) with no permissions,
checks out nothing, and its job runs only for the label `CI` and for ready for review (any other label skips it).
`platform-review-hold.yml` now also starts on the completion of that signal (`workflow_run`, only this workflow) and
its job runs only for a review comment or a signal that succeeded.
It takes only the head SHA and head repository of
the signal's run from the event and finds the open pull request of that head through the API, never through the run's
own pull request links (empty for a fork).
It still checks out only the default branch, and nothing of the pull
request's code runs.
Its token may re-run workflows and, newly, write issues (`issues: write`), which it needs for the
label.
A label or a ready event caused by a workflow's `GITHUB_TOKEN` starts no workflow run, so the release re-runs
the held runs itself after it set the label.

For a pull request it reads the pull request, finds the held runs of the current head (the newest completed run of
each held workflow whose step `review 1` did not run, below the third attempt) and:

- re-runs them when the pull request carries `CI` or is ready for review, without reading a comment;
- otherwise, when there is a held run or the event is a review comment, checks the Review 1 comment of the current head
  with the guard's own function; when the guard counts it, it sets the label `CI` and re-runs the held runs.

The sweep reads one page (100) of the newest completed `pull_request` runs of each held workflow, so the runs of other
workflows never push a held run out of its window (a held run under this ADR ends `success`).
For each open pull
request it takes the newest of those runs per held workflow for the current head and names the pull request only
when one of them is held (one job-list read each) and its trigger may be met: the label `CI` or ready for review
without a further read, otherwise a comment of the author that may be its Review 1 (one read).
Pull requests with the
newest runs come first, at most 60 job and comment reads are spent and at most 20 pull requests are named, so a
labelled pull request whose runs all ran never takes a place.

### 4. Cancelling

On GitHub, a new head cancels the runs of the old head: every pull request workflow keeps its concurrency group per
pull request with `cancel-in-progress: true` (the owner's correction).
Nothing else cancels a run: the hold no longer
fails or cancels anything.
The rule "a started test or review runs to the end" is a rule of an agent's own local work
(its session, its work VM, `test.run`, a subagent review) and is written in `CONTRIBUTING.md`, apart from the CI rules.

### 5. Merge

Unchanged and written in `CONTRIBUTING.md`: every check of the head is green - none failed, cancelled, skipped by the
hold or missing; a skip a workflow documents for the change's scope (for example the shards of a change that touches
only platform Markdown) is not a hold - and Review 2 reports no blocking defect.
Changed by the addendum of 2026-12-14 below: Review 2 of the merged head reports no defect at all.

### 6. Designs compared

1. **(a) Hold by skipping, release by re-running (chosen).**
   No red check, no runner for a heavy job of a held run, the
   same fork-safe re-run as ADR-692.
2. **(b) `labeled` and `ready_for_review` in the heavy workflows' event types.**
   Rejected: every unrelated label starts
   a full run and cancels the one going for the same head.
3. **(b') `pull_request_target` for the release.**
   Not possible: GitHub restricts it on public repositories, and an
   Actions policy that allows it again allows it for every workflow with a write token (`docs/a38-guard.md`).
4. **(c) Keep failing held runs (ADR-692).**
   Rejected by the owner: red checks on every push.
5. **(d) A separate marker job that the lifecycle refuses.**
   Not needed: the required checks are skipped in a held run,
   and a marker job would take a runner on every held push.

## Consequences

- A push to a draft without `CI` starts `platform-static` (where its paths changed), `scope` of `test` and
  `platform-runner` and the three jobs `review 1`: at most six light jobs, instead of up to sixteen that failed.
- The label `CI` and ready for review start the heavy CI without a review; once a pull request carries `CI` or is ready,
  every push runs it at once, and the new head cancels the old head's runs.
- Pushes of a reviewed pull request no longer wait for a new Review 1 comment once the label is set: the owner's rule.
- The label `CI` is created by GitHub on its first use if the repository has none.
- Runs of `platform-review-hold.yml` still carry the default branch's tip; every completed signal adds a check run
  there (skipped when the signal was skipped for another label), as the comments do (ADR-692 section 6).
  Every label
  set on a pull request starts one signal run of a few seconds on the pull request's head (skipped for any other label
  than `CI`); a fork's signal waits for the repository's approval like its other runs, and the schedule covers it.
- `platform-static` no longer reads the pull request or its comments and keeps only `contents: read`.
- The label and ready triggers and the label set by the release act only once this change is on `develop`; until then
  the hold of every pull request, this one included, follows ADR-692's Review 1 rule, now by skipping.

## Addendum of 2026-12-14: no merge without a defect-free Review 2

[ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) (decision of the owner of 2026-12-14) changes the merge condition of the summary and of section 5: a merge needs Review 1 and Review 2 of exactly the merged head, and Review 2 without any defect, also one that does not block the merge, for every opener.
