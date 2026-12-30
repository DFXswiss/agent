# ADR-2559: A release needs fresh results of the heavy tests, not a heavy run on its head

Status: Accepted (2026-12-24), on the owner's concept of that day.
It amends [ADR-1065](1065-a38-test-and-review-protocol.md) sections 4 and 7 to 11 for `DFXswiss/agent`: the condition "every heavy suite green on exactly the release head" and the workflow `release suites` end there.
It amends [ADR-863](863-heavy-suites-only-by-manual-start.md), [ADR-889](889-one-ci-start-rule.md) and [ADR-902](902-no-ci-before-review-1.md): nobody has to start a heavy suite on a `staging` head any more.
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) and [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md): the checks no push runs reach a release through the results of the heavy tests.
It amends [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md): `DFXswiss/agent` never gets the controller entry that starts heavy checks by itself.
It amends [ADR-2111](2111-dispatched-runs-report-a-commit-status.md): the release suites and their statuses on the release pull request are gone, and a dispatched run posts the status `heavy results check`.
Its points 4 to 9 are amended by [ADR-2663](2663-one-row-per-heavy-test-run.md): the result file holds one row per heavy test run, no longer one per test.
Amended by [ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md): a row that is ignored until a time holds no release back until then.
Its points 1 and 2 are amended by [ADR-2852](2852-the-hub-measures-develop-every-night.md): the hub's measuring run starts the heavy test runs of `develop` by itself, in test VMs.
Its point 2 is amended by [ADR-2968](2968-the-heavy-tests-a-branch-touches-run-on-one-github-runner.md): a person may also order exactly the heavy test runs a branch touches, on one GitHub runner.
Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-the-working-rule-stands-in-one-place): the working rule stands in ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) alone, and the sentences of this decision that restated or contradicted it are replaced.
Changed by the [amendment of 2026-12-26 in ADR-1065](1065-a38-test-and-review-protocol.md#13-amendment-of-2026-12-26-the-release-gate-is-an-ordinary-check): the release gate runs like an ordinary check and on no schedule; points 10, 13, 14, 16, 19 and 20 state that.
Its points 1 and 2 and point 3 of the amendment of 2026-12-24 are amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): on a pull request a heavy run starts only after a Review 1 without a defect and green light checks of the head.
Changed by the [amendment of 2026-12-27](#amendment-of-2026-12-27-both-lists-are-judged-early): the light checks judge both lists on every pull request into `develop` and on `develop`, and a red row holds `develop` -> `staging`.
Changed by [ADR-4552](4552-no-heavy-check-runs-in-the-ci.md): the start rule of ADR-1929 is gone from the controller's code, for every repository; what point 23 and the consequences say of it no longer applies.
Amended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): `heavy-results.yml` and the workflows it called are removed; the rows come from the measuring run and from `scripts/due_tests.py run`, never from a GitHub run.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: No heavy suite starts by itself, and no release needs one on its head.
  The results of the heavy tests stand in `docs/platform/test-results.csv`; the heavy results check only reads that file and starts no test.
  Into `main` the release gate makes the check by itself; before that the light checks make it on every pull request into `develop` and on `develop`, whose result holds the merge into `staging`.
  What a pull request tests and measures and what the release into `main` needs says ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) alone.
  Point 14 names the gap that remains until the merge.

(Numbered after its pull request, `adr/README.md`.)

## Context

- Until this decision the release gate required a green run of every heavy suite on exactly the head of `staging`.
- Every new head of `staging` voided those runs, so each release needed all suites again, also when only a text had changed.
- The suites take up to 80 minutes and many runners, and a person had to start them at the right moment on the right branch.
- `develop` -> `staging` had no such condition, so a failure showed only after the release was frozen.
- The light checks have to stay within the 10 minutes per event of the default CI budget (`CONTRIBUTING.md`).

## Decision

### Heavy tests start only on a person's order

1. No heavy suite starts by itself: not on a push, a pull request, a comment, a label or a schedule, not by another workflow, the hub or the CI controller.
   No release needs one on its head either, so nobody starts one by hand for the merge into `main`.
2. A person orders a run with `gh workflow run heavy-results.yml`, or asks an agent task to start it.
   The workflow runs every heavy suite on one commit of `develop` and enters the results.
   What has to run at all says the rule the [amendment of 2026-12-24](#amendment-of-2026-12-24-the-working-rule-stands-in-one-place) names.

### One definition, one row per test

3. `tests/platform/heavy-suites.json` is the one definition of the heavy suites; every other list is compared with it by a test.
4. `docs/platform/test-results.csv` holds one row per test function, and one row `job::<suite>/<job>` per required job whose result no test holds, such as the web build and the coverage gates.
   Changed by [ADR-2663](2663-one-row-per-heavy-test-run.md): one row per heavy test run, and no row for the coverage gates of the pytest and browser suites.
5. A heavy test in the source without a row fails the check, and so does a row without a test in the source.
   So a new, renamed or removed test never passes unseen.
   Changed by [ADR-2663](2663-one-row-per-heavy-test-run.md): the same holds for a run without a row, a row without a run and a test in no run.
6. A test no suite can run is listed in the definition with its reason, and the report of the check shows it every time.
   Every other skipped test counts as not passed.
   A test that no heavy suite runs is listed there under `outside` with its reason, and the report names it too.
   Changed by [ADR-2663](2663-one-row-per-heavy-test-run.md): such a test has no row.
7. Results enter the file only through `scripts/last_test_results.py`, from the reports of a real run.
   An ordered run of all suites writes the rows of every suite anew: a test without a report is entered without a result, never with an older pass.
   Its result pull request changes only that file and names the tested commit and the run; a person merges it.
   Changed by [ADR-2663](2663-one-row-per-heavy-test-run.md): a run with a failed test is entered as failed, and one without the report of each of its tests without a result.
8. Results may also be handed in piece by piece (owner's decision), through the same script, which merges them row by row, the newer run first.
   What the script takes today: the reports of pytest, Vitest, Playwright and Go, for a test with cases together with the list of its cases.
   When this was decided, it took a row `job::` only from the complete list of jobs of one run of `heavy-results`.
   Changed by [ADR-2663](2663-one-row-per-heavy-test-run.md): each of the three runs that are a job of `platform-web` may also be entered by itself, from its own commands (point 7 there).
   The script takes no report of Go, and a new test in an existing run needs no row of its own.

### The heavy results check

9. `scripts/heavy_results_check.py` reads the result file and the source of the tests at the exact head of the release pull request.
   It ends 0 (passed), 1 (not passed) or 2 (not judged), and only 0 is green.
   It fails on a heavy test that failed, is missing, was skipped, lies in the future, or whose last run is 72 hours old or older at the moment of judging.
   Changed by [ADR-2663](2663-one-row-per-heavy-test-run.md): it judges the heavy test runs in place of the single tests.
10. The limit is exactly 72 hours, for the moment of judging: every heavy test needs a pass whose run is younger than that (owner's decision).
    There is no reserve before it, neither in the check nor in the gate, and a definition that names one is refused.
    A green verdict names no time until which it holds; what that leaves open is stated in point 14 and never shortens the limit.
11. The status belongs to one commit, so a new head has none and needs a new check.
12. The files of the head are read as data and nothing of the head runs.
    The script comes from the commit of the workflow file that judges, which point 16 names; for the release gate that is a merge commit with the files of `staging`.
    `tests/platform/test_ci_start_rule.py` pins the scripts a control workflow runs.

### `staging` -> `main`: automatic

13. The check is the item `heavy results` of the existing `release gate`, in place of its items per heavy suite.
    The item `response times` beside it judges the measurements of the endpoints the same way.
    The gate judges on the events of the release pull request, so no workflow and no new status is added.
14. The gate judges when the release pull request `staging` -> `main` is opened, reopened or gets a new head, and when a person re-runs its newest run ([amendment of 2026-12-26 in ADR-1065](1065-a38-test-and-review-protocol.md#13-amendment-of-2026-12-26-the-release-gate-is-an-ordinary-check)).
    A run after the 72 hours ended is `failure`; without a new run nothing ends a green status, so it can outlive the 72 hours.
    So whoever merges re-runs the check before the merge, at the latest once both reviews are recorded.
    A check that is not done in time turns the status to `pending`: the gate ends it before the limit of its job, because a run that limit kills posts nothing.
    Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): `platform-heavy-results-check` posts its verdict, and `pending` before it only over an earlier verdict.
    The hub's merge executor does not close the gap: before a merge it reads the state of `release gate` on the head (kept for at most 10 minutes), and never the result file.
15. The status `release gate` holds a merge on GitHub only once the ruleset of `main` requires it, as `docs/platform/runbooks/ci-rules/main.json` says, and today that ruleset does not ([ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md), [runbook](../runbooks/hub-only-merge-github-enforcement.md)).
    A person can therefore merge `staging` -> `main` on GitHub past a red or pending gate, as happened with #2593, whose head had `release gate` pending.
    Nobody applies that file as it stands, since it has no bypass for the owner; whether a ruleset with one is wanted is open for the owner ([amendment of 2026-12-27 of ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging)).
    Only merges through the hub wait for the gate.
    The release review and the Cloudflare security review are enforced through `release gate` alone, so the same holds for them.
16. Which file runs: the release pull request's run uses the gate and the scripts of its merge ref, whose tree is that of `staging`; a re-run uses the same commit again.
17. The light checks, the release review and the Cloudflare security review stay required on exactly the head, unchanged.

### `develop` -> `staging`: voluntary, by hand only

Changed by the [amendment of 2026-12-27](#amendment-of-2026-12-27-both-lists-are-judged-early): the light checks of `develop` judge both lists by themselves and hold this merge; the start by hand of points 18 to 20 stays as a second look.

18. A person may start `gh workflow run platform-heavy-results-check.yml` on `develop`; no event starts it, and no merge waits for it.
    The run posts the commit status `heavy results check` on the head of the release pull request ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md)).
19. No ruleset requires that status.
    It holds for the moment of its run: nothing ends a green one, and the release gate neither sets nor reads it.
20. `heavy results check` can be forged as `release gate` can, by any workflow of a branch with `statuses: write`, whose source is GitHub Actions as well.
    That includes `platform-heavy-results-check.yml` itself, started from a branch whose file lacks its first step.
    It opens nothing, because no merge waits for this status; for `release gate` [ADR-1065](1065-a38-test-and-review-protocol.md) section 8 accepts the same limit.

### What has no heavy results check

21. The heavy results check does not judge a pull request into `develop`, and no ruleset of `develop` requires it.
    There the check `heavy test rows`, which is no light check, reads the rows of the runs the pull request touches ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
    The light checks also test the logic of the heavy results check on small repositories of their own, and the form of the real result file.
    Changed by the [amendment of 2026-12-27](#amendment-of-2026-12-27-both-lists-are-judged-early): the light check also judges every row and names it, and only what the change brings holds the pull request.
    What such a pull request owes says the rule the [amendment of 2026-12-24](#amendment-of-2026-12-24-the-working-rule-stands-in-one-place) names.
22. This decision covers `DFXswiss/agent` only; the other core repositories follow the same rule since 2026-12-24 with checks of their own ([ADR-1065](1065-a38-test-and-review-protocol.md)).
23. For `DFXswiss/agent` the CI controller starts no heavy check, on no pull request and on no release.
    The rule of [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md) stays in the controller's code, because it serves other repositories and acts only for one whose controller entry names `release=staging>main`.
    So the live entry of `DFXswiss/agent` on the controller's device must not name `release=staging>main`.
    That is a setting outside the repository, which no test sees; the owner checks it when this decision is merged and after every change of the entry.
    `tests/platform/runner/ci/test_start_rule.py` pins the documented entry, so no document of the repository names that rule for it.
    No runner code changes, so no new runner version is needed ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
24. The workflow `platform-release-suites.yml` is removed.

### The light checks

25. The 10 minutes per event stay.
    The same concept redistributes the limits of the light jobs inside them (#2540) and lets a feature pull request run the web part of `check` only when it changes what that part reads ([ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md)).

## Consequences

- A result serves every release until it is too old, whatever the head (point 10).
- What `develop` took in after the tested commit reaches `main` without a heavy run of exactly that state.
  A failure two such changes cause together shows with the next run of the tests concerned, at the latest when their results are too old.
  The light checks and both reviews still judge exactly the release head.
- The measurement `platform-hub-volume` was required by no release before; its rows are required now.
- A heavy suite shows its commit status on the tested commit of `develop` and no longer on the release pull request.
  The summary of the release gate lists the tests that hold a release back.
- A change of the check or of the scripts it uses needs new pins in `tests/platform/test_ci_start_rule.py`, so a person's review sees it.
  `tests/platform/test_ci_pins.py` compares the pins in the light checks, so a pull request that changes such a script without its pin fails before its merge.
- `docs/platform/test-results.csv` need not be complete when this decision is merged.
  While a result is missing, failed or too old, the release into `main` waits; the owner wants it so.
- If the live controller entry named `release=staging>main`, every heavy check of `.agent/ci.json` would start by itself on the `staging` -> `main` head, against point 1; so the owner checks the entry (point 23).
- ~~An administrator applies both rulesets of `docs/platform/runbooks/ci-rules/`.~~
  Withdrawn on 2026-12-27 by the owner's correction ([amendment of ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md#amendment-of-2026-12-27-red-light-checks-show-before-staging)): GitHub never holds the owner's merge by hand, the file of `staging` holds no rule any more, and nobody applies that of `main` as it stands.
  GitHub enforces neither the results of the heavy tests nor the two release reviews before `main` (point 15).

## Alternatives considered

- **Keep the heavy runs on the release head**: every new head voids them, and the owner replaced that condition.
- **Start the suites on a schedule**: then nobody decides when they run; the owner wants an order each time.
- **A second workflow for `staging` -> `main`**: one more required status, although the release gate already has one.
- **An automatic check on `develop` -> `staging`**: that check is started by hand only.
  Changed by the [amendment of 2026-12-27](#amendment-of-2026-12-27-both-lists-are-judged-early), which makes it a light check.
- **A reserve before the 72 hours end**, for example 12 hours: it would shorten the owner's limit to 60 hours.
- **A schedule or a comment that runs the gate again**: the owner wants an ordinary check that runs when a commit is pushed.
- **Events of `develop` -> `staging` that start the gate**: a new head has no status to end, and that check is started by hand only.

## Amendment of 2026-12-24: the working rule stands in one place

The owner's rule, in the owner's words: «ein feature pr nach develop muss immer alles abdecken was er anfasst, also zu allen endpoints die er mit seinem pr berührt müssen messzeiten aktualisiert werden und die tests laufen gelassen und aktualisiert werden.
staging to main verlangt dass alle tests und endpoints innert der letzten 72h erneuert gemessen und dokumentiert wurden»

What a pull request tests and measures, what it touches, how the runs go and what the release into `main` needs is defined in ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) alone.
This decision keeps what was decided for this repository and why:

1. A pull request answers for what it touches, and the release `staging` -> `main` for every row of both lists.
   That ends a run of all suites as the only way to results (points 2 and 7) and the sentence that the author of a feature pull request has nothing to do (point 8).
2. What a pull request touches is cut to one level, because tracing every import made most pull requests of another repository touch nearly every endpoint, a whole suite through the back door.
3. The touched runs come after Review 1 and after green light checks of the head, wherever they run ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)), so "no CI before Review 1" ([ADR-902](902-no-ci-before-review-1.md)) stays unbroken.
4. The release pull request `develop` -> `staging` waits for no result; points 18 to 20 state the check as a voluntary one.
   No rule file names `heavy results check`.
   Changed by the [amendment of 2026-12-27](#amendment-of-2026-12-27-both-lists-are-judged-early): the hub's merge waits for both lists through `check`, and the rule file of `staging` holds no rule any more.
   An administrator who applied the earlier version takes that status out of the ruleset of `staging` again; this decision changes no ruleset itself.
5. Code reads the limit for the heavy tests from one place, `max_age_hours` in `tests/platform/heavy-suites.json`; the gap of point 14 stays.

What serves the rule here:

- Two scripts compare the rows with what a pull request touches: `scripts/list_checks.py --rows` those of the heavy test runs, as the check `heavy test rows` ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)), and `scripts/response_times_touched.py` those of the endpoints, as part of the light checks.
- `scripts/due_tests.py list` names what is due, and `scripts/due_tests.py run` starts one run by itself and enters its row; `heavy-results.yml` still runs all suites in one run, their jobs one after the other.
- The rows of the three runs that are a job of `platform-web` come from their own commands or from the list of jobs of a run of `heavy-results` ([ADR-2663](2663-one-row-per-heavy-test-run.md) point 7).
- The release gate judges the rows of both lists: `scripts/heavy_results_check.py` and `scripts/response_times_check.py`.

## Amendment of 2026-12-27: both lists are judged early

The owner's order, in the owner's words: «jede prüfung die schnell und unkompliziert ausgeführt werden kann soll schon vorher im feature branch und auch danach im develop branch stattfinden, das sind leichte tests [...] leichte tests gehören nach vorne nicht erst in den allerletzten release»

The occasion: on 2026-12-27 the release pull request `staging` -> `main` turned red twice, for a failed run and for runs that were too old, and nothing before it had shown either.
Judging the two lists only reads files and takes about ten seconds, so it is a light check.

1. The part `platform tests` of `platform-pr-check` runs `scripts/list_checks.py` on every pull request into `develop` and on every push to `develop`.
   The script judges the files of its own checkout by the code of the release gate, `scripts/heavy_results_check.py` and `scripts/response_times_check.py`, and says the same message.
   It starts no test and measures nothing.
2. The release pull request `develop` -> `staging` has no run of its own; its checks are those of the head of `develop` ([ADR-957](957-fewer-ci-runs-per-head.md)), so it shows this result as well.
3. Each list has a commit status with that message, `heavy results check` and `response times check`; the job summary has the whole report.
   What decides is the check `check`, which is red when the script says that something holds; the two statuses only show, so a failed post warns.
   The part that runs the script of the branch holds no token that writes; it hands what was judged to the job `check` as an output, and a step there posts it as untrusted data.
   No step can protect a token from an earlier step of its own job: `GITHUB_ENV` and `GITHUB_PATH` decide which shell functions and commands it has before its first line runs.
   So in `platform-pr-check` only the jobs `begin` and `check` have a token that writes, and neither checks out, installs or runs anything of the branch (`tests/platform/test_ci_token_apart.py`).
   What the branch judged stays its own word all the same: the script is the branch's, and the review of the change covers it.
   A repeat of `check` in which the part did not run again posts a verdict only where none stands, because another run may have judged since.
   Both steps also run after a failed consistency test, so that both statuses show when another test is red; the static checks before it must have passed, and with them the head check, so they never run on a head the run may not test ([ADR-902](902-no-ci-before-review-1.md)).
4. On `develop` every reason holds: a failed run, a row that is too old, a row that is missing and a row without a run.
   `check` is then red, and a merge of `develop` -> `staging` through the hub waits for it; on the release pull request it shows, and GitHub holds no merge by hand on it.
   A red `develop` holds no pull request into it and no deployment, so the repair can always merge.
5. On a pull request into `develop` only what its own change brings holds it:
   - a run or endpoint without a row, a row without a run or endpoint, a test in no run and a file that cannot be read, because these never come from time;
   - a row the change entered that does not pass;
   - a row that is too old and that `develop` does not have at all, or has in a form that still passes: the change took the newer result away.

   Every other reason is named with the words "Not of this change" and leaves the check green: the row was red or old before the change.

   Amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): on a pull request a missing, red or old row of a heavy run no longer fails `check`, because that run may start only once `check` is green.
   The check `heavy test rows` holds every Ready and merge through the hub for it instead, without a commit status until each due run has its row.
6. One exception to point 5: a pull request that changes nothing but the two lists is not held by a red run it enters.
   The measuring run of [ADR-2852](2852-the-hub-measures-develop-every-night.md) reports what `develop` gives and did not cause it; holding it back would keep the good rows of that night away from `develop` too.
   Once it is merged, the red row holds `develop` -> `staging` by point 4.
   The runs a change touches are judged as before.
7. The report and a warning of the run name the rows that pass today and are too old within the next 24 hours, so that they are renewed before they hold a release.
   They fail nothing.
8. On `staging` and `main` the step ends at once, because the release gate judges there.
   The release gate, its events and the 72 hours stay exactly as they are.
9. `platform-heavy-results-check.yml` stays as the start by hand that judges the heavy test runs of the same head again.
   It changes the status `heavy results check` alone and never the check `check`; for that a person re-runs the run of `develop`.

The gap of point 14 exists here as well: a green head of `develop` without a new push can outlive the 72 hours, which point 7 names a day ahead and the release gate catches before `main`.

The other items of the release gate need no earlier check: the light checks run on every pull request and on `develop` already, and the release review and the Cloudflare security review are reviews of exactly one release.
