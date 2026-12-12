# ADR-854: Only lean checks run automatically; the heavy suites run only on request

Status: Accepted (2026-12-09); amends [ADR-823](823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md),
[ADR-552](552-tests-of-public-repositories-run-on-github-actions.md),
[ADR-692](692-pull-request-ci-of-this-repository-after-review-1.md),
[ADR-758](758-three-environments-each-follows-its-branch.md) and [ADR-817](817-ci-never-queues-for-hours.md); amended
by [ADR-863](863-heavy-suites-only-by-manual-start.md) (2026-12-09): the heavy suites run only on an explicit manual
start - no pull request event, label, ready for review or Review 1 comment starts them, the label `CI` only starts the
fast checks again, and nothing is held or released any more (decision 2 below describes the state before) - and the
guard no longer starts on the completion of CI workflows; amended by [ADR-889](889-one-ci-start-rule.md) (2026-12-10):
`platform-web` (4 to 7 minutes) is heavy and runs only by hand, and the light checks run on a pull request only while
it is not a draft or carries the label `ci`

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: An automatic run of this repository's CI keeps only lean checks, each job at most nine minutes: `platform-static` (lint, format, types) and, newly, `platform-web` (lint, types, Vitest, build) on every push.
  The heavy suites (`test`, `platform-runner` with the Linux guest tests, `platform-web-e2e`) run only on request: the label `CI` on a pull request (as ADR-823 builds it, also set by the release after the defect-free Review 1 comment) or a manual run (`gh workflow run <workflow>.yml --ref <branch>`).
  A push to `develop`, `staging` or `main` and the night start no heavy suite any more, and the release pull requests wait for the label `CI` (ready for review is no request for them).

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-09 (task text): in this repository only sensible, lean tests may run automatically, and every
automatic run must reliably finish in under ten minutes; every demanding test runs only on explicit request - the same
rule the owner applied to the other repositories of the organization that day.

Measured on GitHub's Actions pages on 2026-12-09 (wall time of the run, queue included; job time where named):

- `platform-runner` on a push to `develop`: 10 to 78 minutes, most of them cancelled by the next merge before they
  ended (for example runs 1316: 12 min 49 s, 1299: 19 min 11 s, 1221: 1 h 18 min).
  A push runs all nineteen shards,
  the guest tests and `combine`.
- `platform-runner` on a released pull request: 27 minutes to 1 h 35 min (runs 1164, 1187, 1201, 1234, 1256, 1263,
  1302, 1311).
- The release pull request `develop` -> `staging` (#826) gets a new head with every merge into `develop` and was never
  held (ADR-823 section 1), so every merge started the whole of `test`, `platform-runner` and `platform-web` a second
  time.
- `platform-web-e2e` runs every night with a limit of 90 minutes.
- The job `web` of `platform-web` took 4 min 15 s and 6 min 6 s (runs 48130331068 and 47971214808); the rest of its
  run times (up to 1 h 19 min) was the queue for the 20 jobs the organization's free plan runs at once.

The heavy suites cannot reliably finish in ten minutes: their jobs alone take up to nine minutes each, and the queue for
the shared runners adds more the more jobs every merge starts.

## Decision

1. **Automatic (every push, no gate):** `platform-static` (lint, format, types, ADR-823) and `platform-web` (release
   checks, lint, types, Vitest with its thresholds, build).
   `platform-web` loses its job `review 1` and its hold
   (`scripts/review_hold.py` `CONFIG.workflows` names only `test.yml` and `platform-runner.yml`) and keeps only
   `contents: read`.
   The light jobs that decide a held run (`scope`, `review 1` of `test` and `platform-runner`), the
   guard's event signal and the CI signal stay automatic; they test nothing and take seconds.
2. **On request only:** `test` (the legacy suite with its coverage floor), `platform-runner` (the platform suite with
   the 100 % gate and the reusable `platform-guest-linux`) and `platform-web-e2e`.
   They have no `push`, `schedule` or
   other automatic trigger any more; each has `workflow_dispatch`.
   On a pull request `test` and `platform-runner`
   start as ADR-823 says: the label `CI`, ready for review, or the defect-free Review 1 comment of the head, which makes
   `platform-review-hold.yml` set the label - the request of the agent that posted it.
   The command and the UI path of
   each suite are in `CONTRIBUTING.md`, "Heavy test suites (on request)".
3. **Release pull requests** (`develop` -> `staging`, `staging` -> `main`) are no longer released without a trigger:
   the gate holds them until they carry the label `CI`.
   Ready for review is no request for them: a release pull
   request must be ready to be merged, and it stays open across every merge into its head branch, so a ready one
   (#826 was) would run the heavy suites on each of them.
   They have no Review 1, so a comment never releases them,
   and they are still never delegated to the platform CI (ADR-817) - neither by the gate nor by the release or its
   sweep.
   The release automation opens them with the workflow token, which starts no workflow run, and until now the
   push to their head branch ran the suites on their head.
   So when the label is set,
   `platform-review-hold.yml` re-runs their held runs and starts every held workflow that has no run at all for the
   head by hand on the head branch (`workflow_dispatch`, with its `actions: write`), but only while that branch's tip
   is still the head; the check runs of such a manual run land on the head.
   Whether a workflow ran is GitHub's count of
   that workflow's runs for the head, never one page of all runs (the default branch's tip carries every comment,
   schedule and status run).
   The sweep names a labelled release pull request of which a held workflow never ran on
   the head, before it reads anything for the held drafts, so a start that failed is tried again also when the drafts
   spend its read budget.
   Two releases that start the same suite at once start it twice; the concurrency group of the
   branch cancels the older run.
   A suite started by hand runs in the branch's concurrency group, so a later head of the
   pull request does not cancel it.
4. **Transition:** a head pushed before this change still has a `platform-web` run whose job `web` the gate skipped.
   `CONFIG.former_workflows` names `platform-web.yml`, so the release and the sweep re-run such a held run like the
   others once the trigger is met; it is never started by hand.
   The entry goes once no open pull request has such a
   head.
5. **Unchanged:** the required checks of the guard (`pytest` of `test`, `combine` of `platform-runner` for `develop`,
   `.github/pr-guard.json`), the merge rule (every check of the head green) and the guard and its pinned action.
   A pull
   request into `develop` still needs both checks green; it gets them on request, as since ADR-823.
   The release
   workflows (`auto-release-pr.yaml`, `agent-core-dev.yaml`, `agent-core-prd.yaml`) are no tests and keep their
   triggers.
   Nothing adopters of the A38 standard run changes.

## Consequences

- A merge into `develop` starts no heavy suite: the suites of a change ran on its pull request.
  Coverage that a change
  lowers outside the modules its pull request gates shows on the next manual run of the whole suite instead of on the
  push (spec 07 section 8).
- A release pull request shows `pytest` and `combine` skipped or missing until someone sets `CI`; the person who merges
  it sets the label first when the release needs the suites on its exact head.
  A manual run needs `workflow_dispatch`
  in the workflow file of the head branch, so `staging` -> `main` can be started this way once this change reached
  `staging`; until then `gh workflow run` on `develop` or a push to the head starts the suites.
- The platform CI of ADR-817 is still switched off; its checks (`.agent/ci.json`, up to an hour for `platform`) start
  only after Review 1, which is a request in the sense of this decision.
- Branch protection and rulesets are GitHub settings outside this repository; a required status check that names a
  heavy job on `staging` or `main` would now wait for the label (an admin item, not changed here).
