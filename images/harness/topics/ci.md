<!-- when: before you wait for, read, re-run or start a check on GitHub -->
<!-- for: op:github.rerun -->
# Checks on GitHub

## When they run

- In a core repository no check of a head runs before its Review 1 holds, so a head without checks is no failure.
  Then the light checks start: format, lint, types, build and unit tests without services.
<!-- switch: records_decide -->
  They start on a draft as well, and the label `ci` starts nothing.
<!-- switch end -->
<!-- switch: !records_decide -->
  The Review 1 comment starts them (topic `reviews-by-comment`).
<!-- switch end -->
- Heavy suites start only by hand, on a person's order; that one did not run is no defect.
<!-- switch: pull_records pull_records_all_repositories !pull_records_outside_hub -->
- In a repository the organization does not list, the checks run on their own triggers.
<!-- switch end -->
<!-- switch: pull_records pull_records_all_repositories pull_records_outside_hub -->
- In a repository the organization does not list, the hub starts the workflows its `.github/pr-guard.json` names once
  Review 1 holds; every other check runs on its own trigger.
<!-- switch end -->
- A run held for the approval of a fork's pull request waits for the repository; name it as a point for a person.

## Wait and read

- Wait with `github.get_checks`, given the head and `wait_seconds`, right after the start.
- Read a failure with `github.get_job_logs`, and ask no person for logs.
- Fix what your change caused, and re-run a check with `github.rerun` only when your change is not the cause.
  The repository's `CONTRIBUTING.md` may set its own rule for re-runs; it wins.
- Say in your answer which checks passed on which head; in a verdict they are evidence of the kind `url`.

## Files only a workflow makes

- Visual baselines and goldens come from the repository's workflow: `github.workflow_dispatch` on your branch, after
  your push.
  A work VM never makes them.
- The list of workflows you may start is closed; adding one is a reviewed change by a person.
<!-- for end -->
