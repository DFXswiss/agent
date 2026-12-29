<!-- when: before you wait for, read, re-run or start a check on GitHub -->
<!-- for: op:github.get_checks -->
# Checks on GitHub

## When they run

- In a core repository no check of a head runs before its Review 1 holds, so a head without checks is no failure.
  Then the light checks start: format, lint, types, build and unit tests without services.
  Which pull requests have them without a review, and that nobody starts them earlier, says topic `run-order`.
<!-- switch: records_decide -->
  They start on a draft as well, and the label `ci` starts nothing.
<!-- switch end -->
<!-- switch: !records_decide -->
  The Review 1 comment starts them (topic `reviews-by-comment`).
<!-- switch end -->
- Heavy suites start only by hand, on a person's order and after green light checks of the head (topic `run-order`).
  No label starts one, and that one did not run is no defect.
  One exception: where the platform's entry of a repository says so, the platform starts them itself on the head of
  the release `staging` -> `main`; start one again there only when a person asks for it.
<!-- switch: pull_records pull_records_all_repositories !pull_records_outside_hub -->
- In a repository the organization does not list, the checks run on their own triggers.
<!-- switch end -->
<!-- switch: pull_records pull_records_all_repositories pull_records_outside_hub -->
- In a repository the organization does not list, the hub starts the light workflows that
  `.github/pr-guard.json` of the default branch names, once the record of Review 1 holds.
  It starts none for a head branch in a fork, where that file names none, or where the platform runs the light checks
  itself; those and all other checks run on their own triggers.
<!-- switch end -->
- A run held for the approval of a fork's pull request waits for the repository: name it in your answer.

## Wait and read

- Wait with `github.get_checks`, given the head and `wait_seconds`, right after the start.
- Read a failure with `github.get_job_logs`, and ask no person for logs.
- Say in your answer which checks passed on which head; in a verdict they are evidence of the kind `url` or `note`.
<!-- for end -->
<!-- for: op:github.rerun -->
- Fix what your change caused, and re-run a check with `github.rerun` only when your change is not the cause.
  A check of the platform's own CI (`agent/<check>`) you read with `get_task` and `ci`, and run again with `ci.rerun`.
  Its event holds the last 8 KiB of a red check; the full output is kept nowhere.
  For the full output of a check that is no whole suite, check its commit out and run there, with
  `test.run`, the command that `.agent/ci.json` of the base branch names for the check, never the one of the head:
  `{ <command>; } > /workspace/ci.log 2>&1` with `files` `["ci.log"]`.
  Export before it what the platform gives the command: `AGENT_CI_REPOSITORY` (the repository with its owner),
  `AGENT_CI_PULL_REQUEST` (its number), `AGENT_CI_HEAD_SHA` (all 40 characters) and `AGENT_CI_BASE_REF` (the base
  branch).
  Then print a part of the file in a later `test.run` of this session that names the first in `files_from`.
  The repository's `CONTRIBUTING.md` may set its own rule for re-runs; it wins.
<!-- for end -->
<!-- for: op:github.workflow_dispatch -->

## Files only a workflow makes

- Visual baselines and goldens come from the repository's workflow: `github.workflow_dispatch` on your branch, after
  your push.
  A work VM never makes them.
- The list of workflows you may start is closed; adding one is a reviewed change by a person.
<!-- for end -->
