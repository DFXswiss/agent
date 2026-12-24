# ADR-2559: A release needs fresh results of the heavy tests, not a heavy run on its head

Status: Accepted (2026-12-24), on the owner's concept of that day.
It amends [ADR-1065](1065-a38-test-and-review-protocol.md) sections 4 and 7 to 11 for `DFXswiss/agent`: the condition "every heavy suite green on exactly the release head" and the workflow `release suites` end there.
It amends [ADR-863](863-heavy-suites-only-by-manual-start.md), [ADR-889](889-one-ci-start-rule.md) and [ADR-902](902-no-ci-before-review-1.md): nobody has to start a heavy suite on a `staging` head any more.
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) and [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md): the checks no push runs reach a release through the results of the heavy tests.
It amends [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md): `DFXswiss/agent` never gets the controller entry that starts heavy checks by itself.
It amends [ADR-2111](2111-dispatched-runs-report-a-commit-status.md): the release suites and their statuses on the release pull request are gone, and a dispatched run posts the status `heavy results check`.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: Heavy tests run only when a person orders them, on a commit of `develop`, and their results are entered in `docs/platform/test-results.csv`.
  Both release pull requests need every heavy test in that file to have passed within the last 72 hours; the heavy results check only reads the file and starts no test.
  Into `staging` a person starts the check by hand; into `main` the release gate makes it by itself.
  Without an order nothing runs, and after 72 hours no release passes.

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

### One definition, one row per test

3. `tests/platform/heavy-suites.json` is the one definition of the heavy suites; every other list is compared with it by a test.
4. `docs/platform/test-results.csv` holds one row per test function, and one row `job::<workflow>/<job>` per required job whose result no test holds, such as the web build and the coverage gates.
5. A heavy test in the source without a row fails the check, and so does a row without a test in the source.
   So a new, renamed or removed test never passes unseen.
6. A test no suite can run is listed in the definition with its reason, and the report of the check shows it every time.
   Every other skipped test counts as not passed.
   A test that no workflow runs is listed there under `outside` with its reason; of its row only a failure counts, and the report names it too.
7. Results enter the file only through `scripts/heavy_tests.py`, from the reports of a real run.
   A failed test is entered as failed, and a test without a report without a result, never with an older pass.
   The result pull request changes only that file and names the tested commit and the run; a person merges it.
8. A feature pull request never edits a result value.
   Its author does nothing for a new, renamed or removed heavy test: the next ordered run enters or prunes the row.
   Until then a new or renamed heavy test locks the release.

### The heavy results check

9. `scripts/heavy_results_check.py` reads the result file and the source of the tests at the exact head of the release pull request.
   It ends 0 (passed), 1 (not passed) or 2 (not judged), and only 0 is green.
   It fails on a heavy test that failed, is missing, was skipped, lies in the future, or whose last run is 72 hours old or older.
10. The 72 hours hold at the moment of the merge.
    The check counts a run as too old 60 minutes earlier (`margin_minutes`), and a green status names the time until which it holds.
11. The status belongs to one commit, so a new head has none and needs a new check.
12. The files of the head are read as data and nothing of the head runs.
    The script comes from the commit of the workflow file that judges, and `tests/platform/test_ci_start_rule.py` pins the scripts a control workflow runs.

### `staging` -> `main`: automatic

13. The check is the item `heavy results` of the existing `release gate`, in place of its items per heavy suite.
    The gate judges on the events it already had and four times an hour, so no workflow, no required status and no minute of the CI budget is added.
14. A green gate turns to `failure` once the margin is reached, on the next scheduled run at the latest.
    The interval is 15 minutes and the margin 60, so a green status does not outlive the 72 hours unless GitHub delays the schedule by more than about 45 minutes.
15. Which file runs: the release pull request's own run uses the gate and the script of its merge ref, whose tree is that of `staging`.
    Comment, `workflow_run` and schedule runs use those of `develop`, and a dispatch on `main` uses those of `main`.
16. The light checks, the release review and the Cloudflare security review stay required on exactly the head, unchanged.

### `develop` -> `staging`: by hand only

17. A person starts `gh workflow run platform-heavy-results-check.yml` on `develop`; no event starts it.
    The run posts the commit status `heavy results check` on the head of the release pull request, because GitHub does not evaluate the check run of a dispatched run for a required check ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md)).
18. The ruleset of `staging` requires that status.
    The scheduled run of the release gate may only end a green one after its time; it never sets one green and never judges a head without one.

### What has no heavy results check

19. A pull request into `develop` has none, and no ruleset of `develop` requires one.
20. This decision covers `DFXswiss/agent` only; the other core repositories keep [ADR-1065](1065-a38-test-and-review-protocol.md) as it is.
21. For `DFXswiss/agent` the CI controller starts no heavy check, on no pull request and on no release.
    The rule of [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md) stays in the controller's code, because it serves other repositories and acts only for one whose controller entry names `release=staging>main`.
    So the live entry of `DFXswiss/agent` on the controller's device must not name `release=staging>main`.
    That is a setting outside the repository, which no test sees; the owner checks it when this decision is merged and after every change of the entry.
    `tests/platform/runner/ci/test_start_rule.py` pins the documented entry, so no document of the repository names that rule for it.
    No runner code changes, so no new runner version is needed ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md)).
22. The workflow `platform-release-suites.yml` is removed.

### The light checks

23. The 10 minutes per event stay.
    The same concept redistributes the limits of the light jobs inside them (#2540) and lets a feature pull request run the web part of `check` only when it changes what that part reads ([ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md)).

## Consequences

- One ordered run serves every release of the next 72 hours, whatever the head.
- What `develop` took in after the tested commit reaches `main` without a heavy run of exactly that state.
  A failure two such changes cause together shows with the next ordered run, at the latest when the results are too old.
  The light checks and both reviews still judge exactly the release head.
- The measurement `platform-hub-volume` was required by no release before; its rows are required now.
- A heavy suite shows its commit status on the tested commit of `develop` and no longer on the release pull request.
  The summary of the release gate lists the tests that hold a release back.
- A change of the check or of the scripts it uses needs new pins in `tests/platform/test_ci_start_rule.py`, so a person's review sees it.
- `docs/platform/test-results.csv` has to be complete before this decision is merged; otherwise both releases are locked from that moment on.
- If the live controller entry named `release=staging>main`, every heavy check of `.agent/ci.json` would start by itself on the `staging` -> `main` head, against point 1; so the owner checks the entry (point 21).
- An administrator adds `heavy results check` to the required statuses of `staging` as in `docs/platform/runbooks/ci-rules/staging.json`; until then nothing enforces point 18.

## Alternatives considered

- **Keep the heavy runs on the release head**: every new head voids them, and the owner replaced that condition.
- **Start the suites on a schedule**: then nobody decides when they run; the owner wants an order each time.
- **A second workflow for `staging` -> `main`**: one more required status and one more schedule, although the release gate already has both.
- **An automatic check on `develop` -> `staging`**: the owner wants that check started by hand only.
- **A shorter interval instead of a margin**: GitHub may delay a scheduled run, so a margin in the check is safer than a faster schedule.
