<!-- when: before you wait for, read, re-run or start a check on GitHub -->
<!-- for: op:github.rerun -->
# Checks on GitHub

## When they run

- No check of a head runs before its Review 1 holds without a merge blocker, so a head without checks is no failure.
  The platform then starts the light checks: format, lint, types, build and unit tests without services.
- Set no label to start a check; the label `ci` has no effect where a review is a record.
- Heavy suites start only by hand; that one did not run is no defect.
- The checks of a repository outside the core repositories run on their own triggers.
- A run held for the approval of a fork's pull request waits for the repository; name it as a point for a person.

## Wait and read

- Wait with `github.get_checks`, given the head and `wait_seconds`, right after the start.
- Read a failure with `github.get_job_logs`.
- Fix what your change caused, and re-run a check with `github.rerun` only when your change is not the cause.
  The repository's `CONTRIBUTING.md` may set its own rule for re-runs; it wins.
- Say in your answer which checks passed on which head.

## Files only a workflow makes

- Visual baselines and goldens come from the repository's workflow: `github.workflow_dispatch` on your branch, after
  your push.
  A work VM never makes them.
- The list of workflows you may start is closed; adding one is a reviewed change by a person.
<!-- for end -->
