# ADR-2111: Dispatched runs report a commit status

Status: Proposed (2026-12-22).
It amends [ADR-902](902-no-ci-before-review-1.md) (the gate posts a status before each dispatch; the last step of each light job runs after a failure, pinned whole).
It amends [ADR-1065](1065-a38-test-and-review-protocol.md) sections 9 and 11 (the jobs of the release suites show in no pull request's checks; each suite shows as a commit status).
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the release suites are removed, so a heavy suite's status shows on the commit it tested and on no release pull request; `platform-heavy-results-check.yml` posts the status `heavy results check`, which informs and which no ruleset requires.
Changed by [ADR-2775](2775-caches-of-the-light-checks-and-the-budget-of-the-event.md): the part `platform` of `platform-pr-check` runs the static checks and the job `check` posts their status `platform-static / static (workflow_dispatch)`; `platform-static` posts none, so the gate posts none for its dispatch.
Changed by the [amendment of 2026-12-27 in ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early): the part `platform` of `platform-pr-check` judges the two lists and the job `check` posts the statuses `heavy results check` and `response times check`, also for a push to `develop`.
Changed by [ADR-957](957-fewer-ci-runs-per-head.md), addendum "Every head of develop gets its light result": a push to `develop` posts the status `light checks of develop`, `pending` by the release automation and again by the job `begin` when a run repeats it, and its result by the job `check`.
A newer head of `develop` cancels the runs of older heads (the later addendum there); the status of such a head stays `pending` or ends `error`, unless its result was stored before.
Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): a step posts `pending` for a run only over an earlier result of the same head, the gate posts nothing before a dispatch, and the hub shows each dispatched run as a check run of the App while it runs.
Points 1 to 4 and the consequences below hold without their `pending`; the result a run posts at its end stays.
Only where an earlier result of the same context stands on the commit the first step replaces it by `pending` (point 6 there), so a repeated run is not red while it goes.
Changed by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): no heavy suite runs in the CI, so none posts a commit status.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: Every run started with `workflow_dispatch` - the light checks the gate dispatches after Review 1 and the heavy suites a person starts - posts a commit status on its head, `pending` at its start and its result at its end.
  GitHub lists no check run of a dispatched run in a pull request's checks section, while a commit status always shows there.
  No job is added, so the default CI budget stays unchanged.
  Changed by the amendment of 2026-12-23 (below): a suite with an aggregator gains one job, `cancelled`; the default CI budget stays unchanged, since only a person starts a heavy suite.

(Numbered after its pull request, `adr/README.md`.)

## Context

- GitHub documents in "Troubleshooting required status checks", section "Checks from some workflow jobs are not evaluated" (docs.github.com), that check runs of workflow jobs appear in a pull request's checks section only for runs triggered by `push`, `pull_request`, `pull_request_review`, `pull_request_target`, `deployment` or `deployment_status`.
- The same section says: "if a workflow is triggered by workflow_dispatch on a pull request's head branch, checks reported by its jobs do not appear in the pull request's checks section".
- The same page says that a check run created with the workflow token through the REST API is added to some existing check suite of GitHub Actions on the commit, so a check run written by the workflow itself does not solve it.
- The gate `ci-after-review-1.yml` starts `platform-pr-check.yml` (job `check`) and `platform-static.yml` (job `static`) with `gh workflow run --ref <branch>`, an event `workflow_dispatch`.
- The heavy suites run only by a manual `workflow_dispatch`, on `staging` as called workflows of `platform-release-suites.yml`, itself a dispatched run.
- Measured on head `6bb3b831244bc862b1c99fff67222c35fb325bf7` of #1965: the commit's check runs held `check` and `static` and the twelve skipped canceller jobs.
- The pull request page of #1965 showed only the skipped canceller jobs of the push, whose events are eligible, and not the dispatched `check` and `static`.
- The commit had no status.
- A commit status (`POST /repos/{owner}/{repo}/statuses/{sha}`) belongs to no check suite and always shows in the pull request's checks section.

## Decision

1. Each job of a light workflow, `check` of `platform-pr-check.yml` and `static` of `platform-static.yml`, posts a commit status only for a run whose event is `workflow_dispatch`.
   Its context is `platform-pr-check / check (workflow_dispatch)` or `platform-static / static (workflow_dispatch)`.
   Its second step, right after the fail-closed head check of ADR-902 and before the checkout, posts `pending`.
   Its last step, with `if: always() && github.event_name == 'workflow_dispatch'`, posts the job's result: `success`, `failure`, or `error` for a cancelled job.
   The head check stays the first step, as ADR-902 requires, so a step before it was not allowed.
   A dispatch whose head moved fails in the head check, and the last step then posts `failure` on the head the gate named.
2. The status is posted on the input `head` when it is exactly 40 lower-case hexadecimal characters, checked in bash, and else on the run's commit.
   Every value of the event reaches the script through `env`; the script holds no expression.
   The description is a fixed word (`running`, `passed`, `failed`, `cancelled`), and the link is the run (`$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID`).
   Any other result gets the description `unknown result`.
   A post is tried three times, two seconds apart.
   A `pending` that is not posted only warns; a result that is not posted fails the step, so no stuck `pending` hides a result.
3. The gate posts `pending` with the light job's context on the head right before each `gh workflow run`, linking the gate's run, with the description `dispatched after Review 1; waiting for the run`.
   When GitHub refuses the dispatch, the gate posts `error` (`the gate's dispatch failed`) and fails as before.
   A failed post fails the gate, like every other error of the gate.
   A workflow the gate finds already dispatched gets no status from it.
   The gate posts both only when the head's copy of the workflow, which it reads anyway for the input `head`, holds a line that is exactly `CONTEXT: <that context>`, so the run resolves the status; it dispatches any other copy without a status and prints so.
4. Each heavy suite posts one status per suite without a new job.
   Changed by the amendment of 2026-12-23 (below): a suite with an aggregator gains one job, `cancelled`.
   `test.yml` (`test (workflow_dispatch)`), `platform-runner.yml` (`platform-runner (workflow_dispatch)`) and `platform-web-e2e.yml` (`platform-web-e2e (workflow_dispatch)`) each have an aggregator that runs unless the run was cancelled and fails when a job before it did not pass (`pytest`, `combine`, `merge`).
   In these suites the jobs without `needs` post `pending` first, every job before the aggregator posts `error` in a last step when the run is cancelled, and the aggregator posts the result last.
   `platform-guest-linux.yml` has one job and the context `platform-guest-linux / guest-linux (workflow_dispatch)`.
   `platform-web.yml` has three independent jobs and no aggregator, so each has its own context `platform-web / <job> (workflow_dispatch)`.
5. Every job that posts holds `statuses: write` besides `contents: read`.
   A called workflow gets no more rights than its calling job (GitHub's reusable workflows), so each call of a suite in `platform-release-suites.yml` and the call of `platform-guest-linux.yml` in `platform-runner.yml` grant both; the workflow-level `contents: read` stays.
   Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): `heavy-results.yml` calls the suites now.
6. No context is the name of a check run, a required check or a release gate status, and none starts with a required check's name and ` / `, which the hub would count for that check.
   A push or merge queue run posts no status: its check runs already show on the pull request.
   The one exception is the status `release source branch` of the release source check that the release automation dispatches ([ADR-943](943-release-pull-request-within-seconds.md), addendum): its context is that required check on purpose, because GitHub does not evaluate the check run of a dispatched run for a required check; its step is the pinned final step of point 1.
   A run of that check whose head a newer one replaced posts the same context as `pending`, on either event, with a step of its own instead of the final one (ADR-943, addendum of 2026-12-29).
   Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the status `heavy results check` is the second one, for the same reason; its job is named `heavy results check run`.
   Changed by the [amendment of 2026-12-27 in ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early): a push to `develop` posts the statuses of the two lists, so that the release pull request shows each list with its message beside the check run.
   Changed by [ADR-957](957-fewer-ci-runs-per-head.md), addendum "Every head of develop gets its light result": a push to `develop` also posts `light checks of develop`, because a missing or cancelled run lists no check run on the head.
7. `tests/platform/dispatch_status.py` pins every status step, and `tests/platform/test_dispatch_status.py` checks the steps, their order, conditions, rights and contexts and runs the script with a fake `gh`.
   `tests/platform/test_ci_start_rule.py` pins the gate's new script and lets the last step of a light job run after a failure only exactly as pinned.

## Alternatives

- A check run written by the workflow: GitHub adds a check run created with the workflow token to some existing check suite of GitHub Actions on the commit, which the pull request does not show for a dispatched run either.
- A `workflow_run` mirror that copies each result: it needs a job of its own on a runner for every light and heavy run, beyond the default CI budget of `CONTRIBUTING.md`.
- A light check started by `pull_request`: ADR-902 forbids every run before Review 1, and ADR-957 takes the release pull requests' results from their push runs.

## Consequences

- The pull request page shows the dispatched light checks and each heavy suite with its state and a link to its run.
- The hub and auto-merge already count statuses: a `pending` status keeps a head pending, a `failure` or `error` fails it, the same as the check run of that run.
- A run that never starts after the gate's dispatch leaves the gate's `pending`, which keeps the head pending (fail closed) and links the gate's run.
- A heavy suite cancelled before any job ran, or after its jobs ended but before its aggregator ran, can stay `pending` on that head until a new run of the suite posts again.
  Changed by the amendment of 2026-12-23 (below): a suite with an aggregator ends that `pending` itself, in its own run and in the run the release suites call.
- The release pull requests `develop` -> `staging` and `staging` -> `main` keep showing the light checks of their head's push run.
- Until now the heavy suites of the release suites showed on the release pull request only through the status `release gate`; now each suite also shows its own status.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): they show there no more; the gate's item `heavy results` stands for them.
- Until now only the release gate held `statuses: write`; now the gate `ci-after-review-1.yml` and every job that posts a status of this decision hold it too, each job with exactly `contents: read` and `statuses: write`, and `tests/platform/test_release_gate.py` allows no other.
  Changed by the amendment of 2026-12-23 (below) only in that a suite with an aggregator gains one job of that kind, `cancelled`.
- A job that runs the head's code now runs with a token that may write any status of the repository, `release gate` included.
- That adds no actor: every account that can push a branch can already add a workflow with `statuses: write` that runs before any review, the residual the owner accepted with the choice "c" of ADR-1065 section 8.
- The residual also covers the light checks a task in the working mode `coordinator` dispatches on push before Review 1 ([ADR-1478](1478-coordinator-light-checks-on-push.md)): there the token runs next to an agent's code that no review has seen yet, which the owner decides knowingly with this ADR.
  Since the amendment of 2026-12-24 to ADR-1478 the light checks of such a task start only after Review 1; this residual exists only while the switch `coordinator_light_on_push` is on.
- The transition: a branch cut after ADR-902 but before this decision declares the input `head` and posts no status, so the gate dispatches its light checks without a status, and its pull request shows them only once the branch takes `develop`.
- The result step runs before GitHub's post-job steps (the cache save of `setup-python` and `setup-node`, the cleanup of the checkout).
  A post step that fails after `success` was posted can fail the job with a green status on the head; this is rare, and a failed cache save only warns.
- A manual dispatch by someone with write access whose input `head` names another 40-hex commit fails its head check and posts `failure` on that commit, never `success`.
- Two runs of one workflow or suite on the same head share one context, and the last writer wins, so an older run that ends later can overwrite the state of a newer run.
  No gate takes these statuses as its verdict: the release gate judges the runs, and the hub counts the check runs as well.

## Amendment (2026-12-23): a cancelled suite ends its own status

The release review of DFXswiss/agent#2112 (head 43e2a805, low defect 5) found the case of the consequence above in a run of the release suites.

- The moment: a person, or a newer run in the suite's group (`<suite>-<ref>`, or `release suites-refs/heads/staging` for the run that calls it), cancels the run after every job before a suite's aggregator ended and before the aggregator started.
  The `start` steps of the first jobs had posted `pending`.
  No job of the suite still runs, so no `cancel` step posts `error`, and the aggregator (`pytest`, `combine`, `merge`, `if: ${{ !cancelled() }}`) is skipped, so no `final` step posts.
  The context `<suite> (workflow_dispatch)` then stays `pending` on the head, linking the cancelled run, until a new run of the suite posts again.
  The same holds for a suite's own run (`gh workflow run test.yml --ref staging`), which the release gate counts as well (ADR-1065 section 11).
  A job of one context per job (`platform-web`, `platform-guest-linux`) posts its result in a step that runs `always()` once the job began, so the gap is the aggregator's.
- The release gate itself already judged such a run `failure` ("failed: <conclusion>; start a new run by hand"), and its required status `release gate` held the merge.
  Only the suite's own status on the pull request kept showing `pending`, as if the suite still ran.

Decision:

1. Each heavy suite with an aggregator (`test.yml`, `platform-runner.yml`, `platform-web-e2e.yml`) gets one last job, `cancelled`, that needs the aggregator.
   It lives in the suite itself, so it covers the suite's own run and the run the release suites call alike.
2. Its one step is the pinned `cancel` step of decision 4 above with another condition: `(needs.<aggregator>.result == 'skipped' || needs.<aggregator>.result == 'cancelled') && github.event_name == 'workflow_dispatch'`.
   The aggregator's one condition is `!cancelled()`: it ends `skipped` when the run was cancelled before GitHub queued it, and `cancelled` when the run was cancelled while it waited for a runner (GitHub checks the condition again) or while it ran.
   A running aggregator posts the same `error` (`cancelled`) itself, so the second post changes nothing; its result is set before this job starts.
   A job that starts after the cancel cannot use `cancelled()`: in its steps that function reads the job's own status, which was never cancelled.
   The step posts `error` (`cancelled`) with the run's link, so a person sees which run to start again.
   `error` is a final state that never counts as passed; `cancelled` stays no test failure, which is why the state is not `failure`.
3. The job runs in every dispatched run (`always() && github.event_name == 'workflow_dispatch'`), and its step only when the aggregator did not run to its result.
   A skipped job would count against the suite: the release gate passes a suite only when every job of its run succeeded, and a skipped job did not.
   It costs one short job per dispatched run of these suites, which only a person starts (CONTRIBUTING.md, "Default CI budget").
4. A newer run of the same group starts only after the cancelled run ended, its job `cancelled` included, so it never overwrites the newer run's `pending`.
5. The job holds exactly `contents: read` and `statuses: write`, checks out nothing and runs no code of the commit.
   `tests/platform/dispatch_status.py` pins it (`cancelled_job`, `heavy_step`, `not_run_condition`, `HEAVY_STEPS`), and `tests/platform/test_dispatch_status.py` checks it in each suite.

## Amendment (2026-12-24): the light statuses say what runs

The owner saw on #2501 that a running light check was only the word `pending` with a cut-off name.
This amendment changes decision 2 and decision 5 for the two light jobs only; the heavy suites and the gate keep their fixed words.

### The check run, tried again on a real pull request

The owner asked first whether a dispatched run can report itself as a real check run (`in_progress` with `started_at` and `details_url`, then `completed`).
#2526 tried it at head 00b6a912 with two temporary steps in each light job that created and completed such a check run with the workflow token.

- GitHub listed both, `static (dispatched trial)` and `check (dispatched trial)`, among the head's check runs, but in the check suite of the push run of `ci cancel` (run 51566923268), not in the dispatched run's.
- So the pull request showed them under the wrong workflow, beside the commit status of the same run: a double row.
- Their link pointed at the check run, not at the dispatched run, as for every check run of GitHub Actions.

That is the case of the first alternative above, now seen on a real pull request.
The light jobs keep the commit status, and the trial steps were removed before review.

### Decision

1. The two light jobs keep their contexts, so the hub, the branch rules and the guard read them unchanged.
2. The description says what is happening instead of a fixed word:
   - `pending`: `running since HH:MM UTC, usually about N min`, the start of its own job and the median of the last ten successful dispatched runs of the workflow;
   - `success`: `passed in M:SS`, from the start of its own job;
   - `failure`: `failed: <step>`, the name of the first failed step of its own job;
   - a cancelled job: `cancelled by a newer commit` when the branch's tip is no longer the head, `cancelled by the time limit` when its job carries GitHub's annotation of the exceeded time limit, else `cancelled`.
3. Each part comes from a read of the run through the API; a failed read only shortens the text to the word before it, and the description is cut at 140 characters.
   Without a read start the description is only `running` or `passed`, never a time the step could not read.
   No read decides the state, and the head, the context and the link are as in decision 2.
   Values of the event still reach the script only through `env`; text read from the API goes only into `jq` filters and `-f` fields.
4. For these reads each light job holds `actions: read` and `checks: read` besides `contents: read` and `statuses: write`.
   It reads no time limit itself, so a change of `timeout-minutes` needs no change of the step.
5. `tests/platform/dispatch_status.py` pins the light script (`LIGHT_RUN`) and the permissions (`LIGHT_PERMISSIONS`), and `tests/platform/test_dispatch_status.py` runs it with a fake `gh` for every description.

## Amendment (2026-12-24): one status for the parts of platform-pr-check

[ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (amendment on runners of their own) splits `platform-pr-check` into the parts `platform` and `web` (`web checks and release build`), each a job on its own runner, and the job `check` after them.
This amendment changes decision 1 and the amendment of 2026-12-24 above for that workflow only; `platform-static` keeps its one job.

1. The context stays one, `platform-pr-check / check (workflow_dispatch)`, so the hub, the branch rules, the guard and the gate read it unchanged.
2. The job `begin`, which runs on every event beside the parts, replaces an earlier result by `pending` right after its head check ([ADR-3794](3794-a-run-that-is-running-shows-as-running.md) point 6).
   The job `check` posts the result in its last step, after the head check and its verdict over the parts.
   The parts `platform` and `web` run code of the branch, so they post nothing and hold only `contents: read` ([ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early) point 3).
   The job `check` keeps `actions: read`, `checks: read`, `contents: read` and `statuses: write`, and the job `begin` holds `contents: read` and `statuses: write`.
   Every job of the workflow starts with the head check of ADR-902.
3. The result of the last step is `cancelled` when a part was cancelled, by a newer commit or by its time limit, and else the job's own result.
   The check run of the job `check` cannot say the same: a step ends `success` or `failure`, never `cancelled`, and the job `check` must not be green without its parts, so its verdict fails and the check run concludes `failure`.
   Its annotation names the part as cancelled by a newer commit or its time limit and says that the commit status reads `cancelled`, so the two never contradict each other in words.
   Cancelling the run from inside instead would need `actions: write` for every dispatched run and would end the other parts as well, so the difference stays.
4. The script of both light workflows (`LIGHT_RUN`) reads its times from the earliest start of the attempt's jobs that ran, since the job `check` starts after the parts; without a start read, `running` and `passed` stand alone, never with a time.
5. `failed: <part>` names the part the job `check` found red (`FAILED_PART`, the fixed name of the part's job, written to `GITHUB_ENV`), else the first failed step of the job that posts.
   The script knows that job by its own ID, GitHub's `job.check_run_id` in the step's `env` (`OWN_JOB`), which is the ID the jobs API lists for it; it matches no runner name and no job name.
6. `cancelled by the time limit` reads the annotations of every job of the attempt, so the limit of a part counts as well as the limit of the job that posts.
