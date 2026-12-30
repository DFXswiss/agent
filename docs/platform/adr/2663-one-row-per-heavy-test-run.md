# ADR-2663: The result file holds one row per heavy test run

Status: Accepted (2026-12-24), on the owner's order of that day.
It amends [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md) points 4 to 9.
Amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): a pull request starts the runs it touches after Review 1 and the light checks, so its rows make a new head, which keeps its reviews and needs only the light checks again ([ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)).
Amended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): no row comes from the report of a GitHub run; a suite of the definition names no workflow.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: `docs/platform/test-results.csv` shows the heavy test runs, each with a fixed name, in place of 46 640 test functions.
  A run is what can be started alone and gives one result.
  `tests/platform/heavy-suites.json` defines name, paths and start command of each run, and every heavy test belongs to exactly one.
  A row with the time 0 stands for a run that never ran; it holds the release into `main` back and nothing else.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The file had one row per test function, so nobody could read from it which runs are done and which are due.
- A single row could not be renewed by itself, because nothing said which command gives it.
- Numbered shards are no names: their content changes with the measured seconds.

## Decision

1. A heavy test run has a fixed name by its topic, for example `hub/merging` or `web e2e/tasks`.
   Its paths and its kind stand in `tests/platform/heavy-suites.json`; the kind holds the start commands and the suite whose workflow sets up what the tests need.
2. A heavy test belongs to the run with the longest path that fits, so to exactly one.
   A light check fails for a test file in no run, for a path that names nothing, and for a test with the marker `linux` or `volume` in a run whose command leaves it out.
3. The columns are `test` (the name of the run), `last_run` (UTC), `duration_seconds`, `cpu_cores` and `result`.
   Changed by [ADR-2777](2777-a-row-of-the-two-lists-can-be-ignored-until-a-time.md): `ignored_until` is the last column.
   A run that never ran has the time 0, the duration 0 and no result.
   One blank line stands between two rows (amendment of 2026-12-25).
   Git reports a conflict when two branches change adjacent lines, so without it two pull requests that renew neighbouring rows conflict.
   The list stays one file, and `docs/platform/measurements/response-times.csv` has the same form.
   The scripts read a list without these lines as well and write a list in the form it has, so the lists of other repositories stay valid.
4. `scripts/last_test_results.py` writes exactly one row per run of the definition.
   A run is `pass` only when the reports of one call hold every test of it with every case, and all passed.
   A run with a failed test is `fail`; which test failed stands in the report of the run.
   A run without the report of a test, and without a failure, is no result: its row stays, and the script names the test.
   Its time is the start of its first test, so a row is as old as its oldest part.
5. `scripts/heavy_results_check.py` judges the runs by ["What a pull request tests and measures"](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) with the limit `max_age_hours` of the definition.
   It also fails for a run without a row, a row without a run, a heavy test in no run and a test file it cannot read.
6. No row of the old file is converted, because none stands for a whole run of the new definition; every row starts as one that never ran.
7. Three runs are a job of `platform-web`, because they hold checks without a test: the build with lint and types, the unit tests with their coverage thresholds, and the static checks of the end-to-end tests.
   Their rows come from their own commands, or from the list of jobs of a run of `heavy-results`.
8. The jobs `pytest`, `combine` and `e2e merge` have no row any more.
   They judge the coverage and the inventory of a whole suite, which no single run has; they still run and fail with their suite.
9. `code` of the definition says which runs a source file touches (amendment of 2026-12-25).
   For a directory of the source it names the directories of its tests, and a source file belongs to the run that would hold a test of the same path and name there.
   Many source files have such a test, but it lies in a run by its directory alone, for example `guest/basics`, so their path does not tell their topic.
   Such a file has an entry of its own when at most five runs import it; the entry names one test file of each of these runs, and the file touches all of them.
   A light test compares these entries with the imports of all tests: it fails for a test file that does not import the source file and for a run that imports it and is missing.
   It also fails for such a file without an entry, and for an entry of a file that more than five runs import.
   A file that more runs import, such as the configuration or the database layer, has no entry and stays central.
   So does a file whose imports do not settle its runs.

## What each job of a suite is now

A release needs no run of a suite; it needs the rows below, so every heavy test a job of a suite ran is in one of them.
`tests/platform/test_heavy_results_check.py` holds the same table and fails when a job is missing in it, when a job and its runs select other tests or checks, or when a test file is in no run.

- `test`: `shard` and `timing` are the 9 runs `legacy/...`.
- `platform-runner`: `runner`, `realhub` and `timing` are the 186 runs `hub/...`, `runner/...`, `tool/...`, `realhub/...`, `repository/...`, `guest/...`, `doubles/...` and `hostchrome/...`.
- `platform-guest-linux`: `guest-linux` and `linux-root` are the 3 runs `linux/...`.
- `platform-hub-volume`: `volume` is the 3 runs `hub volume/...`.
- `platform-web`: `web` is `web/build lint and types`, and `e2e static` is `web/static checks of the end-to-end tests`.
  `vitest` is `web/unit test coverage`, and its tests are also the 21 runs `web build and scripts`, `web core/...` and `web ui/...`.
- `platform-web-e2e`: the shards are the 33 runs `web e2e/...`, `web e2e devices/...` and `web e2e volume/...`.

These jobs test nothing by themselves and have no row:

- `plan`, `cancelled` and the call of `platform-guest-linux` prepare, report or start.
- `pytest` and `combine` judge the coverage of the whole pytest suites, `e2e unit coverage` and `e2e merge` that of the browser suite, its volume and its inventory (point 8).
  No release checks these any more: only a run of the suite a person orders does.
- The jobs of `platform-runner` also run the light test files (`tests/platform/light-consistency.json`), which have no row: the light checks run them on every head, and the release needs those green.
- A test no hosted suite can run stands under `skipped` of the definition with its reason, as before.

## Consequences

- The release into `main` stays red until each run has a pass, as before with a missing row.
- The check `heavy test rows` of a pull request into `develop` holds it while a run it touches has no renewed row that passed or is ignored, and is red only for one that failed ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)); the other rows hold nothing there.
  It is no light check, so it never holds the start of a heavy run ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
- A release no longer needs a pass of the coverage gates of the pytest and browser suites (point 8).
- A new test in the path of a run needs no change of the definition, and an older pass of its run stays valid until its limit ends.
- A test that is renamed or removed changes no row.

## Alternatives considered

- **Keep one row per test and add a summary**: two files for one fact, and the rows still name nothing a person can start.
- **One row per workflow or shard**: a suite takes up to 80 minutes, and the content of a shard changes with each measurement.
- **Convert the old rows**: a run would get a time and a result no whole run stands for.
