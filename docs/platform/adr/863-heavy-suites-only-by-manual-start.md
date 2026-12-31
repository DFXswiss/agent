# ADR-863: The heavy suites start only by hand; the label `CI` restarts only the fast checks; the guard runs once per pull request event

Status: Accepted (2026-12-09, corrected by the owner the same day); amends
[ADR-854](854-only-lean-checks-run-automatically.md),
[ADR-823](823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md),
[ADR-817](817-ci-never-queues-for-hours.md) and
[ADR-692](692-pull-request-ci-of-this-repository-after-review-1.md); amended by [ADR-889](889-one-ci-start-rule.md)
(2026-12-10): the label is `ci`, the light checks (`platform-static`, `platform-pr-check`) run on a pull request only
while it is not a draft or carries it, leaving draft starts nothing; the label `ci` starts them, `platform-web` is heavy and runs only by hand, and
the platform CI controller follows the same rule; its start parts are superseded by
[ADR-902](902-no-ci-before-review-1.md) (2026-12-10): no light check and no signal or guard job starts on a pull request
before a Review 1 comment names its current head, the gate `ci after review 1` dispatches the light checks, and the
guard no longer runs once per pull request event
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the heavy suites still start only by hand, and no release needs them on its head any more (see the addendum at the end).
Amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): on a pull request a start by hand waits for a Review 1 without a defect and green light checks of the head.
Since [ADR-2852](2852-the-hub-measures-develop-every-night.md) the hub's measuring run starts the heavy test runs of `develop` every night by itself, in test VMs and not on GitHub; no check of a pull request starts one.
Amended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): no heavy suite runs in the CI at all, on a start by hand neither; their workflows are removed.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: Pull requests of this repository run only fast checks (`platform-static`, `platform-web`, the small required `platform-pr-check`) and become ready on them alone.
  The heavy suites (`test`, `platform-runner` with `platform-guest-linux`, `platform-web-e2e`) run only on an explicit manual start (`workflow_dispatch`): no pull request event, no label, no ready for review, no Review 1 comment and no push starts them or even a gate job of them.
  The label `CI` (any case) starts the fast checks of the current head again and nothing else.
  The hold of ADR-823 and its release workflow are gone.
  The guard `dfx pr guard` starts on `workflow_run` only for its event signal `a38 pr event`.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-09 (decision for the repositories of the organization, this one included): automatic CI runs only
fast checks that finish well under ten minutes; every heavy suite runs only on explicit request.

The first version of this ADR (pull request #863) made the label `CI` that request: the heavy suites `test` and
`platform-runner` still started on every pull request event, their jobs `scope` and `review 1` ran on every push and
held the rest until the label `CI` was set, `platform-review-hold` re-ran the held runs once it was, and the harness
rules told sessions to set the label after their defect-free Review 1 comment.
The required checks `pytest` and
`combine` stayed skipped until then, so no pull request became ready without the heavy suites.

The owner corrected it the same day: the label `CI` is for the fast, small checks only.
A heavy suite never starts
through the label `CI`, any other label, ready for review or a Review 1 comment; it runs only when someone starts it by
hand.
A pull request becomes ready on the fast checks alone.

Before both, three more things started the heavy suites of a pull request (ADR-823, ADR-854): ready for review, the
Review 1 comment (the release set the label `CI` once the defect-free comment existed), and - for the guard - every
finished CI workflow: `a38-guard.yml` started on `workflow_run` of `a38 pr event` and of four CI workflows, up to five
guard runs per real pull request event.

## Decision

1. **The heavy suites run only on an explicit manual start.**
   `test.yml`, `platform-runner.yml` and
   `platform-web-e2e.yml` have `on: workflow_dispatch` and nothing else; `platform-guest-linux.yml` has
   `workflow_call` (the manual run of `platform-runner`) and `workflow_dispatch`.
   Their pull-request-only jobs are
   gone: `scope` and `review 1` of both suites and `docs` of `platform-runner`, with every condition that only served
   them.
   A manual run runs everything with its coverage gates: the four legacy shards, `timing` and `pytest` with
   `fail_under`; all platform shards, the Linux guest tests and `combine` with the 100 % gate (`plan` selects
   everything for an event that is no pull request).
   Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md) point 9: the branch is that of an open pull request, `develop`, `staging` or `main`; the workflow refuses every other one.
   Start one with `gh workflow run <workflow> --ref <branch>`, or on
   GitHub Actions -> the workflow -> Run workflow, and only when a person asks for it.
2. **The label `CI` restarts only the fast checks.**
   `platform-static.yml` (lint, format, types) and
   `platform-web.yml` (release checks, lint, types, Vitest, build) take `labeled` in their `pull_request` types; their
   job runs on a `labeled` event only for the label `CI` (GitHub compares it without case).
   Any other label starts a
   run whose job is skipped; that run has a concurrency group of its own, so it cancels no running check.
   Their
   `paths` filters stay: the label `CI` on a pull request outside a workflow's paths starts nothing there.
3. **A pull request becomes ready on fast CI alone.**
   `.github/pr-guard.json` no longer names `test.yml` or
   `platform-runner.yml` (not in `required_workflows`, `conditional_workflows`, `workflow_approval` or
   `required_checks`).
   The lifecycle reports a required workflow without a run for the head as missing
   (`src/agent_cli/pr_lifecycle.py`, `ci_state`), and both fast workflows have `paths` filters, so neither can be the
   required one: a pull request outside their paths (Markdown alone, a workflow file) would never become ready.
   The
   required workflow is the new `platform-pr-check.yml`: it runs for every pull request into every branch, in
   seconds, and checks that the repository's JSON configuration files parse.
   Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `platform-static.yml` is a required workflow beside `platform-pr-check.yml`, since the gate dispatches it for every change.
   The fast checks that do run for a head
   still block Ready while they are not green, as every workflow does.
   `workflow_approval` names the three fast
   workflows, so the guard approves them for a fork's pull request.
   Removing the `paths` filter of `platform-static`
   instead was the alternative; it would install the whole platform for every Markdown change and break the
   agreement of `scripts/agent_ci_check.py` with that filter.
4. **A skipped run decides nothing.**
   The lifecycle takes the newest run of each workflow for the head.
   A label other
   than `CI` would make that a skipped run and hide an older failed check of the same workflow and head.
   A run GitHub
   concluded `skipped` therefore neither decides nor hides an older run of the same workflow that did run
   (`ci_state`); a workflow whose runs were all skipped is still decided by its newest run.
5. **Nothing is held, so nothing is released.**
   `platform-review-hold.yml` and its signal `platform-ci-signal.yml` are
   removed, and with them the delegation of ADR-817 (`agent/ci` of the platform CI made the GitHub suites skip) and
   the stale-run cancel of closed pull requests: the GitHub runs of a pull request are now only the fast checks of a
   few minutes, which no backlog of hours can build up from.
   `scripts/review_hold.py` stays as a stub on the default
   branch: a workflow file from before this decision (a re-run of an old run, a merge that still carries the old
   `test.yml`) runs its gate from there and would start its heavy jobs if the file were missing; the stub answers
   `released=false` for every such run.
6. **The guard runs once per pull request event** (unchanged from the first version).
   `a38-guard.yml` lists on
   `workflow_run` only `a38 pr event`.
   Comments, manual runs and the schedule (`17,47 * * * *`) start it as before; the
   schedule is the safety net that picks up a pull request whose CI finished.
   `examples/a38-guard.yml` does the same,
   and its comment tells adopters not to list CI workflows.
   The composite action `.github/actions/a38-guard`, its pin
   and the concurrency and `if` expressions stay as they are.

## Consequences

- A session never sets the label `CI` or any other label to start a heavy suite, and never starts one itself
  (`images/harness/RULES.md`, "No CI before Review 1", as ADR-478 lets them change by pull
  request).
  A person who wants a heavy suite starts it by hand, or asks a session to.
- That a heavy suite did not run on a pull request is no failure and no defect of the change; the guard marks a pull
  request ready on its fast checks, its reviews and its report rule (`docs/a38.md`).
- A failure of a heavy suite surfaces only when someone runs it: before a release, or when a change needs it.
- The guard turns Ready up to 30 minutes after CI finished, unless a comment or a manual run starts it earlier.
- Adopters that copied the earlier guard template keep their list until they adopt the new one; their guard then runs
  more often, which is harmless.

## Addendum of 2026-12-16: the release gate starts the heavy suites of the newest staging head

The owner's words of 2026-12-16 on the release gate showing the four heavy suites as "not started - start by hand": "das scheint mir ein fehler zu sein".
And on where they run: "das muss wo immer möglich immer auf github laufen, Minuten auf 0 gilt nur für privat repos".
So, overriding this ADR for the newest staging head only, the release gate (`.github/workflows/platform-release-gate.yml`) dispatches each heavy suite that has no run at that head, once per head, on GitHub Actions ([ADR-1065](1065-a38-test-and-review-protocol.md) section 8).
Since [ADR-1065](1065-a38-test-and-review-protocol.md) section 11 (the default CI budget) neither a push nor the release gate starts a heavy suite.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): no release needs a heavy run on its head; the one into `main` needs fresh results of the heavy tests.
Every other branch keeps the manual start.
