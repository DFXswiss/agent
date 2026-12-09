# ADR-862: Release pull requests run no heavy suite, and the guard starts only on what decides readiness

Status: Accepted (2026-12-09); amends [ADR-854](854-only-lean-checks-run-automatically.md) section 3,
[ADR-823](823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md) and
[ADR-758](758-three-environments-each-follows-its-branch.md)

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: A release pull request (`develop` -> `staging`, `staging` -> `main`) starts no run of a heavy suite any more, also not with the label `CI`: `test.yml` and `platform-runner.yml` do not start on pull requests into `staging` or `main`, the gate and the release of `scripts/review_hold.py` never release one and never start a suite by hand on its branch, and a push to `staging` or `main` starts no check. Its only automatic checks are `release source branch` and the lean `platform-static`. The guard workflow starts on the completion of the required workflows of `.github/pr-guard.json` only (`test`, `platform-runner`), and neither the guard's event signal nor the CI signal runs for the release pull requests, whose bases the guard excludes.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-09 (task text, highest priority): the release pull request #826 (`develop` -> `staging`, opened by
the release automation) started `platform-runner` with its nineteen shards, and the workflow `dfx pr guard` ran dozens
of times per pull request on `workflow_run`; together they filled all 20 GitHub-hosted runners the organization
shares. Heavy suites must never start automatically, and the guard must not cascade.

What led there under ADR-854:

- A release pull request started `test` and `platform-runner` with the label `CI`. Since the release automation opens it
  with the workflow token, which starts no workflow run, `platform-review-hold.yml` then started every held workflow by
  hand on the head branch (`workflow_dispatch`), and a manual run of `platform-runner` runs all nineteen shards, the
  guest tests and the whole gate. Every merge into `develop` gives the release pull request a new head.
- The guard started on the completion of `test`, `platform-static`, `platform-runner` and `platform-web`. The push runs
  of `platform-static` and `platform-web` on `develop` name the release pull request (its head is `develop`), so every
  merge into `develop` started guard runs for it, next to the runs of every pull request's light checks. The guard
  only answers `not_applicable` for the release pull requests: `a38.exclude` of `.github/pr-guard.json` names
  `staging` and `main`, and its lifecycle writes only on enforced bases (docs/a38-guard.md).

The principle the owner applies to the release pull requests of the organization's repositories: a release pull
request carries only commits that passed their CI in their own pull requests into `develop`.

## Decision

1. **Heavy suites never on a release pull request.** `platform-runner.yml` starts on pull requests into `develop` only
   (`branches: [develop]`), `test.yml` on every pull request except one into `staging` or `main`
   (`branches-ignore: [staging, main]`), so GitHub creates no run at all - not even the light jobs `scope` and
   `review 1`. Both keep `workflow_dispatch`: a person who needs a suite on a release branch starts it by hand.
   `platform-guest-linux.yml` runs only through `platform-runner.yml`, `platform-web-e2e.yml` only by hand (unchanged).
2. **Nothing releases a release pull request.** The gate of `scripts/review_hold.py` answers `RELEASE_HELD` for a
   release pull request at once, without a read and whatever its label, so a run that an older workflow file of the
   head branch still starts (`staging` -> `main` until this change reached `staging`) never starts a heavy job. The
   release leaves a release pull request as it is: no label, no re-run, no start by hand; the start by hand of ADR-854
   section 3 and its sweep (`_unstarted_releases`) are gone, and the sweep spends no read on a release pull request.
3. **Light checks on a release pull request.** `platform-release-source.yml` (`release source branch`) is unchanged.
   `platform-static.yml` (ruff, mypy, migration series, one job, no database) still runs on pull requests into
   `staging` and `main` that touch its paths. `platform-web.yml` (Vitest and build) runs on pull requests into
   `develop` only: the push to `develop` runs it on the head of the release pull request `develop` -> `staging`
   anyway. A push to `staging` or `main` - the merge of a release pull request - starts neither of them; a push to
   `develop` still starts both.
4. **The guard starts only on what decides readiness.** Its `workflow_run` names the event signal and the workflows of
   `lifecycle.required_workflows` and `conditional_workflows` of `.github/pr-guard.json` (`test`, `platform-runner`),
   no longer `platform-static` and `platform-web`. A light check finishes in minutes, long before a heavy suite that
   waits for Review 1; one that finishes last is read by the next comment, event signal or the schedule. The
   workflow-level concurrency stays as it is: one group per pull request, one run working and at most one waiting,
   the newest replacing the waiting one before it takes a runner, and a run without work in a group of its own with
   its job skipped. The schedule stays at every 30 minutes (`17,47`).
5. **No signal for a release pull request.** `a38-pr-event.yml` and `platform-ci-signal.yml` of this repository do not
   start on pull requests into `staging` or `main` (`branches-ignore`), the bases `a38.exclude` names: the guard
   answers `not_applicable` there, and the release ignores them. A comment on a release pull request still starts
   the guard and the release, whose jobs end quickly; the guard's schedule keeps reconciling release pull requests.
   The example `examples/a38-pr-event.yml` keeps no filter; it knows no adopter's excluded bases.
6. **Unchanged:** the Review 1 hold of pull requests into `develop` (ADR-692, ADR-823): the heavy suites start there
   only with the label `CI`, ready for review or the defect-free Review 1 comment, never before. The composite action
   `.github/actions/a38-guard` and everything other repositories pin, the guard's job condition and concurrency
   (identical to `examples/a38-guard.yml`), `.github/pr-guard.json`, and the release workflows (`auto-release-pr.yaml`,
   `agent-core-dev.yaml`, `agent-core-prd.yaml`).

## Consequences

- After this change reaches `develop`, the release pull request `develop` -> `staging` runs `release source branch` and,
  when its change touches the static paths, `platform-static`; the push runs of `platform-static` and `platform-web`
  on `develop` land on its head as well. `staging` -> `main` follows once the change reached `staging`; until then the
  gate holds its heavy runs (decision 2), which then show `pytest` and `combine` skipped.
- Required checks: the branch rules of `develop`, `staging` and `main` (repository rulesets, read on 2026-12-09) require
  no status check, so no required GitHub check disappears. The guard requires `pytest` and `combine` only for its
  lifecycle on enforced bases (`develop`); release pull requests are excluded and never needed them for the guard.
  A person who merges a release pull request no longer sees `pytest`, `combine`, `web` or the guard's event checks
  on it; the evidence of each commit is the green pull request into `develop` it came from.
- A merge into `develop` starts no guard run for the release pull request through the light checks; the guard's
  schedule still publishes its `not_applicable` status.
