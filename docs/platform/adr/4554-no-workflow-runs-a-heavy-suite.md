# ADR-4554: No workflow and no start of the hub runs a heavy suite

Status: Accepted (2026-12-30), on the owner's order of that day.
It amends [ADR-863](863-heavy-suites-only-by-manual-start.md), [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) and [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): a heavy suite starts in the CI on nobody's order any more, and the run of every heavy suite on GitHub is gone.
It supersedes the workflow of [ADR-2968](2968-the-heavy-tests-a-branch-touches-run-on-one-github-runner.md); the command `scripts/due_tests.py` stays.
It ends point 9 of [ADR-3794](3794-a-run-that-is-running-shows-as-running.md) and the statuses of the heavy suites in [ADR-2111](2111-dispatched-runs-report-a-commit-status.md), whose runs exist no more.
It amends [ADR-902](902-no-ci-before-review-1.md): after Review 1 only the light checks start in the CI, and no person starts a heavy suite there.
It amends [ADR-957](957-fewer-ci-runs-per-head.md): the chain of the canceller holds the two light workflows alone.
It amends [ADR-2663](2663-one-row-per-heavy-test-run.md): no row comes from the report of a GitHub run.
It amends [ADR-1137](1137-the-hub-keeps-the-pull-requests-of-the-core-repositories.md): the hub's list of the core repositories names no heavy suites.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: No heavy suite runs in the CI, on no pull request, no branch and no release head, neither by itself nor on an order.
  A check of the CI only judges whether the documentation of the heavy runs meets the criteria.
  The runs happen in test VMs: the hub's nightly measuring run and `python3 scripts/due_tests.py run`.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner ordered on that day that heavy checks are forbidden in the CI altogether.
  The one thing allowed there is to check whether the documentation of the heavy runs meets the criteria.
- Until this decision no heavy suite started by itself, but six workflows ran one on a person's order: `test.yml`, `platform-runner.yml`, `platform-guest-linux.yml`, `platform-web.yml`, `platform-web-e2e.yml` and `platform-hub-volume.yml`.
  `heavy-results.yml` called all of them, and `due-tests.yml` ran the single runs a branch touches.
- The hub offered these starts on `develop`, `staging` and `main` as well (`src/agent_hub/workflowruns/catalog.py`).
- Every heavy test run has a row in `docs/platform/test-results.csv` and a definition with its command in `tests/platform/heavy-suites.json`.
  The rows are renewed without a workflow already: by the measuring run ([ADR-2852](2852-the-hub-measures-develop-every-night.md)) and by `scripts/due_tests.py run`, both in test VMs.

## Decision

1. **No workflow runs a heavy suite.**
   The eight workflows above are removed, with the four links of the canceller that served only them.
   A heavy suite is every test suite, coverage, projection, flow, full-stack or visual run beyond the light checks that CONTRIBUTING.md names.
2. **No start of the hub runs one.**
   The list of the workflow starts names the light workflows and two workflows of the app repositories that make files on a branch and check nothing: `visual-update.yml` and `golden-regenerate.yaml`.
   A stored request for a removed workflow stays readable and starts nothing.
3. **A check of the CI judges the documentation alone.**
   `heavy test rows`, `heavy results check`, `response times check` and the release gate read the rows and stay as they are.
   None of them, and no merge, asks for the commit status of a heavy suite.
4. **Every row can still be renewed.**
   Each of the 259 runs of the definition has its own command, and `scripts/measuring_setup.sh` prepares everything a run names in `needs`.
   `tests/platform/test_due_tests.py` holds that.
5. **A heavy suite cannot come back unseen.**
   `tests/platform/test_ci_start_rule.py` fails when a job of any workflow calls or starts a heavy suite, and `tests/platform/test_workflow_run_catalog.py` when the hub's list does.
6. **The keys of the definition stay, empty.**
   Each suite of `tests/platform/heavy-suites.json` keeps `workflow`, `called_by` and `check` with the value `null`.
   The release gate runs its own version of the scripts against the definition of the release head, and an older version asks for the keys.
   The reader refuses any other value.
7. **The hub's list of the core repositories names no heavy suite.**
   `src/agent_hub/pulls/core_repos.json` has no key `heavy_suites` any more, and an entry that brings it back is refused (`tests/platform/hub/pulls/test_core_repos_file.py`).
   Its one use was to mark the checks of a release head as heavy.
   The column `hub.core_check.heavy` stays without a writer, and the pull request answer says `heavy` false for every check, because its contract requires the field.
   This holds for every core repository: the section "Core repositories" of `docs/a38.md` names the heavy suites of each only as runs outside the CI.
   A release gate's item `Full-stack E2E` keeps its place on the owner's GitHub page, worded as the check of the app's results.

The checks the platform runs from `.agent/ci.json` follow the same order in a pull request of their own (#4552).

## Consequences

- A broken launcher, a broken guest test or a broken page shows in the nightly measuring run or in the renewal of a touched row, never as a check of the CI.
- Three gates over a whole suite ran in the workflows and have no row: the coverage floor of the legacy suite, the 100 % coverage gate of the platform, and the merged browser coverage with the complete test inventory of the Playwright suite.
  No merge and no release ever asked for them, and no command of a row runs them; a person runs them outside the CI, for example with `make platform-ci`.
- What only the removed workflows used is removed as well: the comparison of two storages for the test database (`storage_comparison` in `scripts/ci_plan.py`) with `scripts/slow_statements.py`, and `web/e2e/shards/run.ts` and `web/e2e/shards/merge.ts`, which ran one shard of the Playwright suite and merged the shards.
- `scripts/last_test_results.py` reads the reports of pytest, Vitest and Playwright only, no list of jobs of a GitHub run.
- A branch from before this decision still holds the old files, but GitHub offers a start by hand only for a workflow of the default branch.
  `staging` and `main` lose the files with the next releases.
- `golden-regenerate.yaml` of `RealUnitCH/app` stays startable ([ADR-1259](1259-sessions-start-allowed-workflows.md)): it writes files into the branch of a pull request and is no check.
  `visual-update.yml` of `DFXswiss/app` stayed startable as well until 2026-12-31, when the app had removed it and its entry left the lists (ADR-1259, amendment of that day).

## Alternatives considered

- **Keep the start by hand**: the order forbids the heavy runs in the CI altogether, not only their automatic start.
- **Keep `heavy-results.yml` as a tool that proposes rows**: it did nothing but call the removed workflows, and the measuring run proposes the same rows.
- **Remove the keys of the definition**: the release gate of `main` would refuse the definition until its own version is released.
- **A feature switch**: a rule that forbids a start needs none.
