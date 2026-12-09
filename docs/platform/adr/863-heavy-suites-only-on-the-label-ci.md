# ADR-863: The heavy suites start only with the label `CI` or by hand; the guard runs once per pull request event

Status: Accepted (2026-12-09); amends [ADR-854](854-only-lean-checks-run-automatically.md),
[ADR-823](823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md) and
[ADR-692](692-pull-request-ci-of-this-repository-after-review-1.md)

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: Automatic CI of this repository runs only the light checks, well under ten minutes. The heavy suites (`test`, `platform-runner`) start on a pull request only when it carries the label `CI`, or by a manual run (`workflow_dispatch`). Ready for review and the defect-free Review 1 comment start nothing any more, and `platform-review-hold` never sets the label: it starts on the signal of the label, the platform CI's status, the schedule and by hand, never on a comment. The guard `dfx pr guard` starts on `workflow_run` only for its event signal `a38 pr event`, no longer for every finished CI workflow; its schedule reconciles a pull request after its CI finished. The adopter template lists no CI workflow either.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-09 (decision for the repositories of the organization, this one included): automatic CI runs only
lean checks that finish well under ten minutes; every heavy suite runs only on explicit request - the label `CI` on a
pull request or a manual run. Nothing else may start a heavy suite automatically: not ready for review, and not the
Review 1 comment.

Until now three more things started the heavy suites of a pull request here (ADR-823, ADR-854):

- **Ready for review.** A pull request marked ready ran `test` and `platform-runner` on every later head without a
  further request.
- **The Review 1 comment.** `platform-review-hold` read every review comment (`issue_comment`), judged it with the
  guard's own `first_review_on_head_at` and set the label `CI` once the defect-free Review 1 comment of the head
  existed; the gate read the comments of every held draft for the same purpose. So each agent's Review 1 started both
  heavy suites, and every later push ran them again.
- **The guard cascade.** `a38-guard.yml` started on `workflow_run` of `a38 pr event` and of `test`,
  `platform-static`, `platform-runner` and `platform-web`: one real pull request event produced up to five guard runs
  (the event signal and four CI completions), each reading the whole pull request. The adopter template asked adopters
  to list their CI workflows the same way.

## Decision

1. **The gate** (`scripts/review_hold.py gate`, step `CI trigger` of the job `review 1` of `test` and
   `platform-runner`) releases a pull request run only when the pull request carries the label `CI` - every pull
   request alike, the release pull requests (ADR-758) included. It reads no comment and no longer looks at `draft`.
   Unchanged: the delegation to the platform CI (ADR-817, `agent/ci`), the escape while the release workflow is not
   active, the output `released`/`delegated` and the exit-code form of the gate before ADR-823.
2. **The release** (`platform-review-hold.yml`) re-runs the held runs of a pull request only once it carries the label
   `CI` (or, for a head the platform CI checks, once its `agent/ci` is `success`). It never sets a label, reads no
   comment, and has no `issue_comment` trigger any more; its token needs `issues: read` only. The sweep names only
   labelled pull requests (and delegated heads), so a draft without the label costs it no read at all. Unchanged:
   release pull requests (label only, a manual run of a held workflow that never ran on the head), the stale-run cancel
   of ADR-817 and `former_workflows` of ADR-854.
3. **The signal** (`platform-ci-signal.yml`) runs only on `labeled` and only for the label `CI`; `ready_for_review` is
   gone.
4. **A manual run** (`gh workflow run test.yml --ref <branch>`, `platform-runner.yml` likewise, or Actions -> Run
   workflow) stays the other request; it is released without a gate, as since ADR-854.
5. **The light jobs** stay automatic: `platform-static`, `platform-web`, and in `test` and `platform-runner` the jobs
   `scope` and `review 1`, which read the change and decide the hold in seconds.
6. **The guard runs once per pull request event.** `a38-guard.yml` lists on `workflow_run` only `a38 pr event`. Comments,
   manual runs and the schedule (`17,47 * * * *`) start it as before; the schedule is the safety net that picks up a
   pull request whose CI finished. `examples/a38-guard.yml` does the same, and its comment tells adopters not to list
   CI workflows. The composite action `.github/actions/a38-guard`, its pin and the concurrency and `if` expressions
   stay as they are (other repositories pin them as the template).

## Consequences

- An agent that wants the full suite after its defect-free Review 1 comment (ADR-655, `docs/a38.md` "Full suite after
  Review 1") sets the label `CI` itself; the comment alone starts nothing. Until then `pytest` and `combine` stay
  skipped, and a skipped required check is never green, so the guard marks no pull request into `develop` ready
  without the label.
- A pull request that carries `CI` runs the heavy suites on every new head, as before; removing the label stops that
  for the next head.
- The guard turns Ready up to 30 minutes later than before after CI finished, unless a comment or a manual run starts
  it earlier: it no longer runs on each CI completion.
- The harness rules of the platform (`images/harness/RULES.md`, "The full test suite runs only after Review 1", as
  ADR-478 lets them change by pull request) tell a session to set the label `CI` itself after the defect-free Review 1
  comment of the head (`github.update_pull_request` with the existing labels plus `CI`) or to start the workflow by
  hand; ready for review starts nothing.
- Adopters that copied the earlier template keep their list until they adopt the new one; their guard then runs more
  often, which is harmless.
