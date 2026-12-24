# ADR-2559: A release needs fresh results of the heavy tests, not a heavy run on its head

Status: Accepted (2026-12-24), on the owner's concept of that day.
It amends [ADR-1065](1065-a38-test-and-review-protocol.md) sections 4 and 7 to 11 for `DFXswiss/agent`: the condition "every heavy suite green on exactly the release head" and the workflow `release suites` end there.
It amends [ADR-863](863-heavy-suites-only-by-manual-start.md), [ADR-889](889-one-ci-start-rule.md) and [ADR-902](902-no-ci-before-review-1.md): nobody has to start a heavy suite on a `staging` head any more.
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) and [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md): the checks no push runs reach a release through the results of the heavy tests.
It amends [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md): `DFXswiss/agent` never gets the controller entry that starts heavy checks by itself.
It amends [ADR-2111](2111-dispatched-runs-report-a-commit-status.md): the release suites and their statuses on the release pull request are gone, and a dispatched run posts the status `heavy results check`.
Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): a pull request into `develop` renews the rows of everything it touches and is held only for those, the release `staging` -> `main` is held for all rows within 72 hours, and heavy tests run singly when they are due.
Every sentence below on a run of all suites as the way to results, or on a condition for `develop` -> `staging` reads that way.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: Heavy tests run only when a person orders them, on a commit of `develop`, and their results are entered in `docs/platform/test-results.csv`.
  Both release pull requests need every heavy test in that file to have passed within the last 72 hours; the heavy results check only reads the file and starts no test.
  Into `staging` a person starts the check by hand; into `main` the release gate makes it by itself.
  The limit is exactly 72 hours at the moment of judging, without a reserve; point 14 names the gap that remains until the merge.
  Without an order nothing runs, and after 72 hours no release passes.
  Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): a pull request into `develop` is held only for what it touches, the release `staging` -> `main` for all rows within 72 hours, and tests run singly.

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
   Without an order nothing runs, and 72 hours after the last good results no release passes; that is wanted.
   Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): only the tests that are due run.

### One definition, one row per test

3. `tests/platform/heavy-suites.json` is the one definition of the heavy suites; every other list is compared with it by a test.
4. `docs/platform/test-results.csv` holds one row per test function, and one row `job::<suite>/<job>` per required job whose result no test holds, such as the web build and the coverage gates.
5. A heavy test in the source without a row fails the check, and so does a row without a test in the source.
   So a new, renamed or removed test never passes unseen.
6. A test no suite can run is listed in the definition with its reason, and the report of the check shows it every time.
   Every other skipped test counts as not passed.
   A test that no heavy suite runs is listed there under `outside` with its reason, and the report names it too.
   Its row needs no fresh pass: it counts only when it failed, when its result has another form or when the source does not hold its test any more.
7. Results enter the file only through `scripts/last_test_results.py`, from the reports of a real run; nobody estimates a result or writes one by hand.
   A failed test is entered as failed.
   An ordered run writes the rows of every suite anew: a test without a report is entered without a result, never with an older pass.
   Its result pull request changes only that file and names the tested commit and the run; a person merges it.
   Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): a single run enters only its own rows, and a test that did not run keeps its old time.
8. Results may also be handed in piece by piece (owner's decision): a pull request into `develop` may enter single rows from the reports of real runs, through the same script, which merges them row by row, the newer run first.
   What the script takes today: the reports of pytest, Vitest, Playwright and Go, for a test with cases together with the list of its cases.
   A row `job::` it takes only from the complete list of jobs of one run of `heavy-results`; single job rows need a change of the script, which is later work.
   The author of a feature pull request has to do nothing for a new, renamed or removed heavy test: the next ordered run enters or prunes the row.
   Until its row is entered, a new or renamed heavy test locks the release.
   Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): the pull request that touches a heavy test runs it and renews its row in the same pull request.

### The heavy results check

9. `scripts/heavy_results_check.py` reads the result file and the source of the tests at the exact head of the release pull request.
   It ends 0 (passed), 1 (not passed) or 2 (not judged), and only 0 is green.
   It fails on a heavy test that failed, is missing, was skipped, lies in the future, or whose last run is 72 hours old or older at the moment of judging.
10. The limit is exactly 72 hours, for the moment of judging: every heavy test needs a pass whose run is younger than that (owner's decision).
    There is no reserve before it, neither in the check nor in the gate, and a definition that names one is refused.
    A green verdict names the time at which its oldest run gets 72 hours old; every judgement from then on is red.
    What a late judgement leaves open is stated in point 14 and never shortens the limit.
11. The status belongs to one commit, so a new head has none and needs a new check.
12. The files of the head are read as data and nothing of the head runs.
    The script comes from the commit of the workflow file that judges, which point 16 names for each event; for the release pull request's own run that is a merge commit with the files of `staging`.
    `tests/platform/test_ci_start_rule.py` pins the scripts a control workflow runs.

### `staging` -> `main`: automatic

13. The check is the item `heavy results` of the existing `release gate`, in place of its items per heavy suite.
    The gate judges on the events it already had and on its schedule, so no workflow, no new status and no minute of the CI budget is added.
14. A green gate turns to `failure` on the first judgement after the 72 hours ended.
    The gate judges when the release pull request `staging` -> `main` is opened, reopened, edited, marked ready or gets a new head, on a comment with a release record, on a run of a light workflow on `staging` (not the first attempt of a push run), on a dispatch on `main` and on its schedule.
    What remains: between two of these events nothing ends a green status, so it can outlive the 72 hours.
    GitHub starts far fewer scheduled runs than the cron line asks for.
    Review 1 of #2559 measured it: a commit of `develop` was the tip for 479 minutes, about 32 scheduled runs were due and one run of the gate started; [ADR-1065](1065-a38-test-and-review-protocol.md) section 9 saw three runs in a day.
    After a gap as long as the measured one a merge can pass with results about 80 hours old, and after a longer one with older results; no upper bound is known.
    The same gap holds for a green `heavy results check` of `develop` -> `staging`, which the same runs of the gate end (point 19).
    The status names the time until which it is valid, so whoever merges compares it with the clock, and a dispatch of the gate on `main` judges at once.
    Before the first release that brings this decision to `main`, such a dispatch still runs the older gate of `main`, which judges no results.
    A check that is not done in time turns the status to `pending`: the gate ends it before the limit of its job, because a run that limit kills posts nothing.
    The hub's merge executor does not close the gap: before a merge it reads the state of `release gate` on the head (kept for at most 10 minutes), and never the result file or the time a status names.
    It is closed for good when the executor judges the result file at the moment of the merge; that is later work of the hub, not part of this decision.
15. The status `release gate` holds a merge on GitHub only once the ruleset of `main` requires it, as `docs/platform/runbooks/ci-rules/main.json` says, and today that ruleset does not ([ADR-1688](1688-the-merge-executor-decides-with-the-merge-assessment.md), [runbook](../runbooks/hub-only-merge-github-enforcement.md)).
    Until the owner applies that file, a person can merge `staging` -> `main` on GitHub past a red or pending gate, as happened with #2593, whose head had `release gate` pending.
    Only merges through the hub wait for the gate.
    The release review and the Cloudflare security review are enforced through `release gate` alone, so the same holds for them.
16. Which file runs: the release pull request's own run uses the gate and the script of its merge ref, whose tree is that of `staging`.
    Comment, `workflow_run` and schedule runs use those of `develop`, and a dispatch on `main` uses those of `main`.
17. The light checks, the release review and the Cloudflare security review stay required on exactly the head, unchanged.

### `develop` -> `staging`: by hand only

18. A person starts `gh workflow run platform-heavy-results-check.yml` on `develop`; no event starts it.
    The run posts the commit status `heavy results check` on the head of the release pull request, because GitHub does not evaluate the check run of a dispatched run for a required check ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md)).
    Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): the check stays as a voluntary one; no release needs it.
19. The ruleset of `staging` requires that status once an administrator applied `docs/platform/runbooks/ci-rules/staging.json`.
    A judging run of the release gate may only end a green one after its time; it never sets one green and never judges a head without one.
    Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): `staging.json` no longer names the status, so no ruleset requires it.
20. Accepted risk: `heavy results check` can be forged as `release gate` can, by any workflow of a branch with `statuses: write`, whose source is GitHub Actions as well.
    That includes `platform-heavy-results-check.yml` itself, started from a branch whose file lacks its first step.
    The gate ends a green status only by the time in its text, so a forged text that names a time far ahead is never ended.
    [ADR-1065](1065-a38-test-and-review-protocol.md) section 8 accepts the same limit for `release gate`.
    Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): a forged `heavy results check` opens nothing, because no merge waits for it.

### What has no heavy results check

21. A pull request into `develop` has none, and no ruleset of `develop` requires one.
    A missing, failed or old result turns no light check red either: the light checks test the logic of the check on small repositories of their own, and of the real result file only its form.
    Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): a pull request into `develop` answers for the rows of what it touches; no light check enforces that yet.
22. This decision covers `DFXswiss/agent` only; the other core repositories keep [ADR-1065](1065-a38-test-and-review-protocol.md) as it is.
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

- One ordered run serves every release of the next 72 hours, whatever the head (point 10).
  Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): each row serves every release of the 72 hours after its own run, and only what is due runs.
- What `develop` took in after the tested commit reaches `main` without a heavy run of exactly that state.
  A failure two such changes cause together shows with the next ordered run, at the latest when the results are too old.
  The light checks and both reviews still judge exactly the release head.
- The measurement `platform-hub-volume` was required by no release before; its rows are required now.
- A heavy suite shows its commit status on the tested commit of `develop` and no longer on the release pull request.
  The summary of the release gate lists the tests that hold a release back.
- A change of the check or of the scripts it uses needs new pins in `tests/platform/test_ci_start_rule.py`, so a person's review sees it.
- `docs/platform/test-results.csv` need not be complete when this decision is merged.
  While a result is missing, failed or too old, the check at both release pull requests is red and nothing else is; the owner wants it so.
  Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): a pull request into `develop` is held only for what it touches, and the release `staging` -> `main` for all rows within 72 hours.
- If the live controller entry named `release=staging>main`, every heavy check of `.agent/ci.json` would start by itself on the `staging` -> `main` head, against point 1; so the owner checks the entry (point 23).
- An administrator applies both rulesets of `docs/platform/runbooks/ci-rules/`, each status from the source GitHub Actions and without a bypass actor; this decision changes no ruleset itself:
  - `staging` (`staging.json`): `check`, `static`, `release source branch`, `heavy results check`; until then nothing enforces point 19.
    Changed by the [amendment of 2026-12-24](#amendment-of-2026-12-24-a-pull-request-renews-what-it-touches): `check`, `static` and `release source branch`, without `heavy results check`.
  - `main` (`main.json`): `check`, `static`, `release source branch`, `release gate`; until then GitHub enforces neither the results of the heavy tests nor the two release reviews before `main` (point 15).

## Alternatives considered

- **Keep the heavy runs on the release head**: every new head voids them, and the owner replaced that condition.
- **Start the suites on a schedule**: then nobody decides when they run; the owner wants an order each time.
- **A second workflow for `staging` -> `main`**: one more required status and one more schedule, although the release gate already has both.
- **An automatic check on `develop` -> `staging`**: the owner wants that check started by hand only.
- **A reserve before the 72 hours end**, for example 12 hours: it would cover the measured gap of the schedule (point 14), but it would shorten the owner's limit to 60 hours.
- **A shorter interval of the schedule**: GitHub delays and drops scheduled runs, so a faster cron line does not close the gap.
- **Events of `develop` -> `staging` that start the gate**: a new head has no status to end, and the owner wants that check started by hand only.

## Amendment of 2026-12-24: a pull request renews what it touches

The owner's rule, in the owner's words: «ein feature pr nach develop muss immer alles abdecken was er anfasst, also zu allen endpoints die er mit seinem pr berührt müssen messzeiten aktualisiert werden und die tests laufen gelassen und aktualisiert werden.
staging to main verlangt dass alle tests und endpoints innert der letzten 72h erneuert gemessen und dokumentiert wurden»

What a pull request runs and measures in detail says [`images/harness/RULES.md`](https://github.com/DFXswiss/agent/blob/develop/images/harness/RULES.md#what-a-pull-request-tests-and-measures).
It covers two lists: the results of the heavy tests (`docs/platform/test-results.csv`) and the response times of the hub's endpoints (`docs/platform/measurements/response-times.csv`).

**A feature pull request into `develop`**

1. It covers everything it touches: every touched endpoint is measured anew, every touched heavy test runs, and the rows of both lists are renewed in the same pull request.
2. It is red when the row of a touched endpoint or test was not renewed in it, or when a touched test failed.
3. What it does not touch does not concern it, even when that row is old, empty or failed.
4. It never needs a whole suite.
   What "touched" means is the owner's decision of the same day, because tracing every import made most pull requests of another repository touch nearly every endpoint, a whole suite through the back door:
   - An endpoint is touched when the pull request changes its handler or code this handler calls directly (one level); further levels do not count.
   - A test run is touched when the pull request changes one of its test files or code of the topic the run belongs to by its definition; imports across topics do not count.
   - Central files (configuration, shared helpers, dependencies, the database layer) touch no list by themselves: the check names them in its report as a hint and turns nothing red for them.
     What they trigger elsewhere is caught by points 6 to 8.
5. The order: the code is finished, what it touches is measured and run singly with `test.run` in a test VM, never on a GitHub runner, the rows are entered, the head is pushed, and then come Review 1 and the light checks of that head.
   So "no CI before Review 1" ([ADR-902](902-no-ci-before-review-1.md)) stays unbroken.

**The release `staging` -> `main`**

6. It is red until every row of both lists was renewed within the last 72 hours and every test passed.
   The limit has no deduction; code reads it for the heavy tests from one place, `max_age_hours` in `tests/platform/heavy-suites.json`.
7. A missing row and a value `0`, which means never measured, are red.
8. The check starts nothing.
   What no pull request touched and grew old is handed in singly, with the command for what is due.
9. The release pull request `develop` -> `staging` waits for no result; that replaces points 18 and 19 as a condition.
   `platform-heavy-results-check.yml` stays as a voluntary check whose status informs.
   `docs/platform/runbooks/ci-rules/staging.json` no longer names `heavy results check`; an administrator who applied the earlier version takes that status out of the ruleset of `staging` again, and this decision changes no ruleset itself.

**The entries**

10. A row comes only from a real run, through the script of its list, never by hand or estimated.
    A failed test is entered as failed, a test that did not run keeps its old time, and a response time over 100 ms is entered and named.
11. Rows enter singly, so two rules end: that only the reports of a complete run of `heavy-results` count, and that a feature pull request leaves the rows to the next ordered run (points 2, 7 and 8).
12. Only the pull requests that create the two lists may enter the value `0`.

**What is built and what is not**

13. The release gate judges the results of the heavy tests as points 6 to 8 say.
    The gap of point 14 above stays: a green status ends with the next judgement, not with the hour.
14. Not built yet, each in a pull request of its own:
    - the release gate does not judge the response times;
    - no light check enforces point 2, so until then the author and both reviews see to it; before it is merged, the rows each of the last about 80 merges into `develop` touches are counted, and the cut is too coarse when an ordinary pull request touches more than about 10;
    - no command runs only what is due: `scripts/heavy_results_check.py` names it, and `heavy-results.yml` runs all suites at once;
    - `scripts/last_test_results.py` takes a row `job::` only from the complete list of jobs of a run of `heavy-results`.
