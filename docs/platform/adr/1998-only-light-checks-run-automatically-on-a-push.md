# ADR-1998: Only light checks run automatically on a push

Status: Accepted (2026-12-22), on the owner's decision of that day.
It amends [ADR-902](902-no-ci-before-review-1.md) (the addendum of #1489: a push no longer runs the static checks of the web client and the E2E harness; the addendum of #1268: a push no longer runs the release build checks of the web client).
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) decision 3 (a push no longer runs the web consistency and UI tests) and its consequences and alternatives (the push run of `develop` shows what two pull requests break together only for the checks a push still runs).
It amends [ADR-1471](1471-a-merge-queue-on-develop.md) section 1 (a push run of `develop` no longer runs the release build checks of the web client; a merge group run still does).
It amends [ADR-1065](1065-a38-test-and-review-protocol.md) section 11 (`platform-web` of the release suites holds these checks for the release head, and the release gate requires its three jobs).
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the release suites are removed; the jobs `web`, `vitest` and `e2e static` of `platform-web` run in the run of the heavy suites a person orders on `develop`, and the release into `main` needs their fresh results instead of a run on the release head.
Every sentence below on the release suites or on a required run at the release head reads that way.
Amended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): `platform-web` is removed; three heavy test runs outside the CI hold its checks, and the release into `main` needs their fresh rows.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The automatic push run of `static` on `develop`, `staging` and `main` runs only the Python lint and types, the same work as on every other event.
  The web and E2E static checks, the web consistency and UI tests and the release build checks of the web client leave the push runs: a feature pull request keeps them in the job `check`, and the release head gets them in `platform-web` of the manual release suites, whose jobs `web`, `vitest` and `e2e static` the release gate requires before `main`.
  Changed by [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md): a feature pull request keeps the web checks only when it changes what they read.
  The push run of `check` keeps the JSON, Markdown and platform consistency checks and sets up no Node.
  The default CI budget of 10 runner-minutes per push stays unchanged, and `static` keeps 3 minutes on every long-lived branch.
  Changed by the amendment of 2026-12-24 on the job limits (below): `static` has 2 minutes on every event, and the push run of `check` has the minute.
  Changed by the amendment of 2026-12-24 on runners of their own (below): the parts of `platform-pr-check` run as jobs on runners of their own, and every light job has a time limit of 10 minutes as a safety net against a hung job.
  The default CI budget of 10 runner-minutes in total per push or pull request update stays and is held by the measured running time of all automatic jobs (`tests/platform/test_ci_budget.py`).
  Changed by [ADR-2775](2775-caches-of-the-light-checks-and-the-budget-of-the-event.md): the part `platform tests` of `platform-pr-check` runs the static checks of `platform-static` with its one setup and its job `check` posts their status, `static` ends within seconds, the light jobs cache their Python environment and mypy's results, and `check` warns when the whole event nears the budget.
  Changed by the amendment of 2027-01-02 (below): the platform consistency tests run in two jobs of their own beside `platform tests`.
  Changed by the second amendment of 2027-01-02 (below): the parts repeat less work, and no check changes.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The release pull request #1997 (`develop` -> `staging`) showed `static` red: run 51037473033 on `3f5d9044` ended with "The job has exceeded the maximum execution time of 3m0s", and no check had failed.
- Of the 92 push runs of `platform-static` on `develop`, `staging` and `main` from 2026-12-21 to 2026-12-22 11:00 UTC, 20 ended at that limit after 182 to 197 s (15 on `develop`, 3 on `staging`, 2 on `main`), and 12 more were replaced by a newer push.
- The successful push runs took 93 to 177 s.
- A dispatch on a feature branch, which runs the Python checks alone, took 31 to 60 s for the same step (12 runs of 2026-12-22); on a long-lived branch the step took 163 s (run 51039220316 with `extended`).
- So the web part of the push run cost about 110 to 130 s of the 180 s.
- The budget leaves no minute to give: a push to `develop` already allocates 5 minutes to `check`, 3 to `static` and 1 each to the release pull request and the release source, and a push to `staging` 4, 3, 1, 1 and 1.
- `check` itself took up to 234 s of its 300 s on `develop` and up to 229 s of its 240 s on `staging`.

## Owner decision of 2026-12-22

- In the owner's words: „du musst es so bauen dass wir nur leichte tests automatisch laufen lassen, dann reichen auch die 10 minuten“.
- In English: "you must build it so that only light tests run automatically; then the 10 minutes are enough".
- The budget of 10 runner-minutes per push stays unchanged on `develop`, `staging` and `main`.

## Measurements

Each part of the former push run of `static` alone, on the content of this pull request, in a work VM with one core (aarch64, 2 GiB) on 2026-12-22.
The times are single-core times, while GitHub's runner has four cores; `npm ci` fetched from a near registry mirror, so its time is lower than on GitHub.

- `npm ci --prefix web`: 2.4 s with an empty npm cache, 1.5 s with a warm one.
- `scripts/light_consistency.py web` (32 files, 437 tests): 4.4 s.
- `scripts/light_consistency.py ui` (2 files, 44 tests): 4.5 s.
- Web ESLint (`make platform-static-web-lint`): 32.3 s.
- Web Prettier (`make platform-static-web-format`): 17.9 s.
- Web tsc (`make platform-static-web-types`): not measured; Node ran out of its heap within 2 GiB after 13 s, twice.
- E2E JavaScript checks (`make platform-static-e2e-js`): 5.5 s.
- E2E Python checks (`make platform-static-e2e-py`): 0.9 s.
- mypy in one process (`make platform-types`): not measured; the kernel ended it at 2 GiB after 39 s.
- mypy with two workers (`make platform-types MYPY_WORKERS=2`), empty cache: 25.7 s and 27.0 s.
- `make platform-lint` (Ruff, format, migrations, Markdown): 3.3 s.
- The new step of `static` (`make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint`), empty cache: 28.1 s.

The web part without tsc took about 69 s on one core, ESLint of `web/` the most of it, which matches the log of run 51039220316, where it ended last.
On GitHub the step of `static` took 31 to 60 s on a feature dispatch, which runs exactly the new step, and 163 s on a long-lived branch with the web part.
The step logs show when a target ended, not how long it took (`--output-sync=target`), and under `-j4` the targets competed for the four cores.

## Decision

1. Every run of `static` runs `make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint` and nothing else: Ruff (lint and format), the migration series, the Markdown rule and mypy.
   No setup-node, no `npm ci`, no web part and no condition by branch.
2. These checks leave the automatic push runs, and each still has to pass on exactly the release head before `main`:
   - ESLint and Prettier of `web/` (`make platform-static-web-lint`, `platform-static-web-format`): the job `web` of `platform-web.yml` runs `npm run lint`, the same two commands.
   - tsc of `web/` (`make platform-static-web-types`): the job `web` runs `npm run typecheck`.
   - The web consistency tests (`scripts/light_consistency.py web`) and the UI tests (`scripts/light_consistency.py ui`): the job `vitest` runs `npm run test:coverage`, every Vitest file of both projects `node` and `ui`.
   - ESLint, Prettier, tsc, Ruff and mypy of `e2e/platform` (`make platform-static-e2e-js`, `platform-static-e2e-py`): the new job `e2e static` of `platform-web.yml`; before, no heavy suite ran them.
   - The release build checks of the web client, which the push run of `check` ran (`make platform-web-check`: `npm ci` and `npm run build:check`, that is `web/scripts/build-check.mjs` with the reproducible build, CSP/SRI, the guide's bytes and the first-load budget): the job `web` runs the same `npm ci` and `npm run build:check` in `web/`.
3. The release suites call `platform-web.yml` on `staging`, and the release gate requires a green run of it at exactly the release head; every job of that run must succeed, and its table `REQUIRED_JOBS` names `web` and `e2e static`, so a run without one of them never passes.
   The job `vitest` counts like every job of the run; the gate's script does not name it, since a control workflow may not name the command of a heavy suite (`HEAVY_COMMAND` of `tests/platform/test_ci_start_rule.py`), and `tests/platform/test_release_gate.py` keeps it in `platform-web.yml`.
   Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): each of the three jobs has a row of its own in the result file, and the table `REQUIRED_JOBS` is gone.
4. A feature pull request keeps every one of these checks in the job `check` of `platform-pr-check.yml`, unchanged, and the merge queue of `develop` keeps them there as well.
   Changed by [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md): a feature pull request that changes nothing the web checks read runs only the Python checks of `e2e/platform` of its web part; the merge queue still runs all of them.
5. The push run of `check` keeps the JSON and Markdown checks and the platform consistency tests; it skips both web steps and sets up no Node (`actions/setup-node` runs only when the event is no push).
   In seven push runs of 2026-12-21 and 2026-12-22 the platform consistency tests took 97 to 176 s, the release build checks 17 to 22 s, setup-node 2 to 3 s and the rest of the setup about 30 s; on `staging` the job reached 229 s of its 240 s, a margin of 11 s.
   Without the release build checks and setup-node the slowest of these runs would have taken about 205 s, a margin of about 35 s on `staging`.
   The release build checks guard no step before the deploy of an environment: every release build (`npm run build -- --release`, `web/scripts/build.mjs`) runs `build-check.mjs` itself and refuses a build that fails it, so a push to `develop`, `staging` or `main` never deploys such a build; the push run only reported it earlier.
6. The limits stay: `static` 3 minutes on `develop`, `staging` and `main`, 2 on a feature dispatch and in the merge queue, 9 for a manual `extended` dispatch; the budget sums stay 600, 600, 600, 480 and 540 seconds for a feature pull request, `develop`, `staging`, `main` and the merge queue.
   Changed by the amendment of 2026-12-24 on the job limits (below): the sums stay, the limits of the push runs do not.

## Consequences

- The push run of `static` takes about the time of a feature dispatch, about 1.5 minutes, so its 3 minutes leave about half as headroom.
  Changed by the amendment of 2026-12-24 on the job limits (below): it has 2 minutes.
- The push run of `check` on `staging` loses about 20 to 25 s, so its slowest expected run is about 205 s of 240 s.
  Changed by the same amendment: the push run of `check` has 300 s on `staging`.
- A web or E2E static finding, a failing web consistency or UI test, or a release build that fails its checks (for example two pull requests that each fit the first-load budget but exceed it together) shows on `develop` no earlier than in the release suites on `staging`, where the release gate holds the merge into `main`.
- A release build that fails its checks also fails the deploy of an environment, which then keeps its running version.
- `develop` and `staging` may stay red on such a finding until the release suites run; each pull request still gets these checks before its merge.
  Changed by [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md): each pull request that changes what they read.
- The release suites cost one more job, `e2e static`, of about a minute; they run only by hand.
- `tests/platform/test_ci_budget.py` pins the limits and what the automatic run of `static` runs, `tests/platform/test_release_gate.py` pins the three jobs of `platform-web.yml`, the commands they run and the gate's `REQUIRED_JOBS`, and `tests/platform/test_develop_merge_gate.py` pins that no push runs the moved checks and a feature dispatch still does.

## Alternatives

- Raise the limit of `static` on `develop` and `staging` to 5 minutes: the budget of 10 runner-minutes per push would not hold, and the owner kept it.
- Give `static` a minute of `check`: `check` already reached 234 s of 300 s on `develop` and 229 s of 240 s on `staging`.
- Cache `npm ci`: `npm ci` and the web consistency tests together took about 12 s on GitHub's runner (run 50851134882), so a cache saves seconds, not the 30 s the limit lacked.

## Amendment of 2026-12-24: the check of the launcher leaves the push run of `check`

Changed by the amendment on runners of their own (below): no automatic job runs the check of the launcher or the guard of its build any more; the job `e2e static` of `platform-web.yml`, started by hand, runs both.

### Context

- Pull request #2230 added the check of the launcher of [ADR-2020](2020-a-runner-device-runs-only-a-minimal-vm-launcher-on-macos.md) (`make launcher-check`: `gofmt`, `go vet` for Linux and darwin, the Go tests and the darwin build) to the job `check` as a step of its own before the consistency tests, on every event.
- That step took 68 to 87 s, alone, before the parts that run side by side.
- The push run of `check` then ran into its limit without a red test: run 51534931486 on `main` was cancelled at 5 minutes with the platform consistency tests at 83 %, and run 51534817605 on `staging` at 4 minutes with them at 99 %.
- Decision 5 above had left the push run on `staging` a margin of about 35 s; the step used more than that.

### Owner decision of 2026-12-24

- In the owner's words: „die 10 minuten regel darf nicht verletzt werden“.
- In English: "the 10 minute rule must not be broken".
- So no limit is raised on any branch and no job is added to a push: the budget of 10 runner-minutes per push is fully used (decision 6).
  Changed by the amendment on the job limits (below): the push run of `check` got a minute that `static` gave up, and the budget stays.

### Decision

1. No push run of `check` on `develop`, `staging` or `main` runs the check of the launcher any more, as it runs no web part.
   The job needs no setup step for it either way: `scripts/launcher/go.sh` fetches the pinned Go itself.
2. A feature pull request and the merge queue of `develop` keep the check in the job `check`, with the same command, as a part of the step that runs the parts side by side: its result is required there, its output has a group of its own, and a part that fails, is cancelled or never started fails the step.
   The part decides as the release build part does.
   A dispatch on a feature branch runs the check only when the head differs from the tip of `develop` in what the check reads; otherwise the part says so in one line and passes.
   Changed by the amendment of [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md): the part compares with the merge base, not with the tip.
   What the check reads: `launcher/`, `scripts/launcher/`, `images/launcher/` (a Go test reads the hub roots there), `tests/platform/launcher/` (the guard of decision 3), `scripts/light_consistency.py` (it runs that guard), the `Makefile` and the workflow file.
   It fails closed: a fetch or a comparison that does not succeed runs the check.
   The merge queue of `develop` always runs it on the merge result, and so does a dispatch on `develop` or `main`, so no launcher change reaches `develop` unchecked.
   Corrected on 2026-12-24: no merge queue of `develop` is applied (the owner's correction of [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md)), so no run starts in a queue while none is applied.
   What holds: a pull request that changes what the check reads gets the check in its own run, at its own head.
   The merge result of two launcher changes on `develop` is checked in the release suites at the latest (decision 4).
   Earlier it is checked by the next pull request that changes what the check reads, whose head holds `develop` up to its merge base, and by a dispatch on `develop`.
   When it runs, it runs in the lane beside the platform tests, after the web part and before the release build part, in the copy of the checkout the web parts use, so its build never appears in the checkout while the platform tests run there.
   It never runs beside the web part: in a lane of its own at the normal priority it took the processor from the web and UI tests, and a hook of `web/tests/ui/setup.ts` ran into its 10 s.
   That was run 51547383463 on `cf1ec199`: the web part red after 68 s, the launcher check 120 s, the release build part 111 s, the platform tests 357 s, and the job 402 s of its 420 s.
   So a lane of its own repaired neither the time nor the load, and the comparison with `develop` takes the check out of every run that does not need it.
   It keeps the normal priority, since its Go tests bound their calls by a second or two; the platform tests step back behind it.
   Changed by the amendment on runners of their own (below): no automatic job runs the check any more, a feature pull request and the merge queue neither; the job `e2e static` of `platform-web.yml`, started by hand, runs it.
3. One guard of `tests/platform/launcher` reads the build of the launcher.
   The platform tests of the job never run it: the step tells them in every run that it is skipped, so no run fetches the Go toolchain and builds inside the platform tests, and nothing waits for a build.
   The launcher part runs that guard itself, right after the check wrote the build and on that build (`python3 -I scripts/light_consistency.py launcher`).
   Changed by the amendment on runners of their own (below): the job `e2e static` runs that guard right after the check.
4. The release head gets the check in the release suites: the job `e2e static` of `platform-web.yml` runs `make launcher-check`, and the release gate requires that job by name (`REQUIRED_JOBS`) at exactly the release head before `main`.
   Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the ordered run on `develop` gets it, and the release into `main` needs the row of that job.
   The suites start by hand only, so the step costs no second of a push.
   The platform suite (`platform-runner`) runs every test of `tests/platform/launcher` on the release head as before, the guard of the built binary included.
5. The limits and the budget sums stay as decision 6 names them.
   The next amendment changes the limits of the push runs and keeps the sums.
6. The cause of the red hook is repaired where it lies, in the setup of the UI tests, and no hook or test limit changes.
   `web/src/ui/router.tsx` imports every `routes.tsx`, and each registers its lazy screens, 125 in all.
   `web/tests/ui/setup.ts` loaded every registered screen before the tests of every UI test file, so a file that imports the router loaded the whole client in its own worker before its first test, also when it renders no route.
   Measured on one idle core (test run `tr-4e827057fbb1`): that hook took 2479 ms in the first of the two files of the light check and 336 to 603 ms once the transforms were cached.
   Beside the platform tests and the launcher check on the runner it ran over its 10 s.
   A test file that renders no lazy screen now says so with `withoutLazyScreens()` of `web/tests/ui/lazy-screens.ts`, and the setup loads none for it.
   Both UI test files of the light check (`tests/ui/open-pulls.test.tsx`, `tests/ui/release-keys.test.tsx`) do; every other file keeps the default.
   No check is lost: a lazy screen such a file renders after all shows the frame `screen.loading`, so a test that expects the screen fails.
7. The platform consistency tests of the push run are sped up where a measurement names the work, with every assertion kept.
   Measured on one idle core (the same test run): the whole list is 180 s of processor time, and `test_hygiene.py::test_new_paths_are_clean` is 30.11 s of it, the longest test by a factor of five.
   That scan now runs a pattern only on a text that holds a literal part of it, computes one name digest per candidate of a text instead of two per token, and remembers up to 400 000 candidates it showed to be no name.
   In the test run of the merged head (`tr-3e4a799c56f2`, one idle core) it took 17.80 s instead of the 30.11 s above.
   Corrected on 2026-12-24: this decision named 15.8 s instead of 27.9 s, figures of no named measurement.
   Its findings equal those of the scan without these steps on each of the 27 419 scanned files; `reference_findings` keeps that scan in the test, which compares the two.
   `test_prerequisites.py` parses the hub and the runner once for its three tests instead of three times (3 to 4 s each).

### Consequences

- The push run of `check` is again what decision 5 describes: the JSON and Markdown checks and the platform consistency tests, without the 68 to 87 s of the launcher step.
- A launcher that is not formatted, fails `go vet` or a Go test, or does not build shows on `develop` no earlier than in the release suites on `staging`, where the release gate holds the merge into `main`; each pull request still gets the check before its merge, in the merge queue and, when it changes what the check reads, in its own run.
  Corrected on 2026-12-24: no run starts in a merge queue while none is applied, so a pull request gets the check only in its own run at its own head, when it changes what the check reads.
  What two launcher changes break together on `develop` shows at the latest in the job `e2e static` of `platform-web` in the release suites, which the release gate requires at the release head.
  It shows earlier at the next pull request that changes what the check reads, or at a dispatch on `develop`.
  Changed by the amendment on runners of their own (below): no pull request gets the check any more, and a broken launcher shows only in the job `e2e static` of a suite a person starts.
- A feature run that changes nothing the launcher check reads spends a fetch and a comparison on it instead of the check.
- A feature run that does change it runs the web part, the launcher check and the release build part one after the other beside the platform tests; whether that fits the 7 minutes of the job on GitHub's runner is not measured.
  Measured since, on 2026-12-24: a person read the seconds of the parts from the pages of three green runs on GitHub.
  Per run: the static web part / the launcher check / the release build part / the whole step / the whole job, and beside them the platform tests.
  - run 51591654929 (head `a79d5475`): 302 / 82 / 25 / 410 / 457, platform tests 262;
  - run 51586591460 (head `19730dea`): 298 / 83 / 25 / 408 / 453, platform tests 266;
  - run 51598592910 (head `50ea1a7f`): 268 / 79 / 25 / 377 / 419, platform tests 233.

  The three parts of the lane add up to 409, 406 and 372 s of a step of 410, 408 and 377 s, so they run one after the other and decide the time of the step; the platform tests took 142 to 148 s less than the step.
  Two of the three jobs took more than 420 s by these figures (457 and 453 s).
  The limit of the job is 7 minutes, or 8 with `extended`; which of the two these runs had, and whether the time the page shows for a job counts more than the limit does, was not read, so the figures show no margin and no breach.
  Run 51598592910 is of the head of #2571, which changes the workflow file, a path of all three parts.
  Since #2571 (merged, the amendment of [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md)) the three parts compare with the merge base.
  A pull request that changes nothing they read runs no launcher check and no release build check, and its web part runs only the Python checks of the E2E harness (`make platform-static-e2e-py`).
  One that changes only `web/` runs no launcher check.
  A run shortened that way is not measured here.
- The release suites cost 68 to 87 s more in the job `e2e static`, whose limit is 9 minutes.
- The push run on `develop` (run 51547106779, head `f73f4c87`) was cancelled at its 5 minutes with the platform tests at 87 %, after the launcher step.
  Counted from that: the tests had 183 to 202 s for 87 %, which is 210 to 232 s for all of them in proportion, and 240 to 262 s for the job without the launcher step.
  That fits the 300 s of `develop` and `main` with 38 to 60 s to spare, and it does not fit the 240 s of `staging` on a runner that slow.
  The speed-up of decision 7 saves about 12 s in the hygiene scan and two parses of `test_prerequisites.py` of the 180 s of processor time of the list on one core; what it saves on GitHub's runner with four workers is not measured.
  So the limit of `staging` is not shown to hold on a slow runner, and no limit is changed for it.
- `tests/platform/test_ci_start_rule.py` and `tests/platform/test_light_consistency.py` pin that no push runs the launcher check and that a feature run requires its part.
  The first derives the compared paths from the check script, the Makefile and the launcher's Go files and runs the part in a real clone for every case: a change of each path, no such change, a fetch or a comparison that fails, the merge queue, and a dispatch on `develop`, `staging` and `main`.
  `tests/platform/test_develop_merge_gate.py` pins that a dispatch and a queue run still run it, `tests/platform/test_release_gate.py` pins the step of `e2e static`, and `tests/platform/test_ci_budget.py` pins the unchanged sums.

### Alternatives

- A lane of its own for the launcher check beside the web lane: tried first, and the web and UI tests lost the processor to it (run 51547383463).
- The launcher check first in the lane, before the web part, with the guard of decision 3 waiting for its result: the web part would start later in every feature run, and the guard would depend on a wait.
- The launcher check with `nice -n 19` beside the web part: no measurement proves that this priority is enough for the web and UI tests, and its Go tests bound their calls by a second or two.
- The pins of the step in `tests/platform/test_ci_start_rule.py` and `tests/platform/test_light_consistency.py` among the compared paths: they describe the workflow file, which is compared, and they change with every pull request that touches another part of the job, which would run the check for nothing.
- Run the launcher check beside the platform tests on a push as well: it needs the processor the tests use, and a push that is already near its limit gains nothing certain.
- A job of its own for the launcher check on a push: one more automatic job, which the budget of 10 runner-minutes has no room for.
- A higher limit of `check` on `staging` or `main`: the budget would not hold, and the owner kept it.
  The next amendment takes the minute from `static`, so the budget holds.

## Amendment of 2026-12-24: the push run of `check` gets one minute of `static`

Changed by the amendment on runners of their own (below): every light job has a time limit of 10 minutes on every event as a safety net against a hung job, and the budget is held by the measured running time of the jobs, no longer by their limits.

### Context

- The push run of `check` was still cancelled at its limit without a red test after the launcher check had left it: run 51558794158 on `staging` (head `33adae05`) ended at 4 minutes with the platform consistency tests at 88 %.
- Counted from that in proportion, with about 35 s of setup, that job needed about 270 s.
- The complete push runs without the launcher check took 225 s on `develop` (run 51555578349) and 231 s on `staging` (run 51555144266).
- `static` runs the same work on every event since decision 1.
  Its feature runs have a limit of 2 minutes: the last run of each of ten feature pull requests of 2026-12-24 (#2472, #2507, #2509, #2511, #2516, #2520, #2521, #2523, #2525 and #2529) passed within it.
- Its push runs held a third minute, which dates from the time when they also ran the web part.
- The three short jobs of a push took at most 12 s (opening release pull requests), 25 s (release source) and 17 s (release gate on a pull request event) in the samples of `tests/platform/ci_workflows.py`; a limit is a whole minute, so none of them has a minute to give.

### Decision

1. `static` has 2 minutes on every event, 9 for a manual `extended` dispatch as before.
2. The push run of `check` has 5 minutes on `staging` and 6 on `develop` and `main`.
3. Every budget sum stays: 600, 600, 600, 480 and 540 seconds for a feature pull request, `develop`, `staging`, `main` and the merge queue.
4. No check, job, trigger or required result changes, and the limits of a feature run, the merge queue and an `extended` dispatch stay.

### Consequences

- The slow run counted above fits the 5 minutes of `staging` with about 30 s to spare, and the 6 minutes of `develop` and `main` with about 90 s.
- A manual dispatch of `static` on a long-lived branch without `extended` has 2 minutes instead of 3.
- The feature run of `check` is not helped: its sum is 1, 7 and 2 minutes, and no job of it has a minute to give.
  Run 51560514332 was cancelled at 7 minutes on a slow runner after every part had passed (platform tests 344 s, web part 356 s, release build part 24 s).
  Only less work in that job helps there.

### Alternatives

- One job for the release source and the release gate on `staging`: it would free a minute, but the rulesets of `staging` and `main` require both results by name.
- No release gate run on the update of the release pull request: the new head would have no `release gate` status until a person re-runs the check.

## Amendment of 2026-12-24: a manual run of `check` on `staging` runs what its push run runs

Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the parts left out are covered by the required fresh results of the jobs of `platform-web`, no longer by a run at the same head.

### Context

- A person starts `platform-pr-check` by hand on `staging` for a head whose push run did not end green, with `extended` and its limit of 8 minutes.
- Such a run ran every part, like a feature run: the platform consistency tests, the web part, the release build part and the check of the launcher.
- Run 51540054670 on `staging` (head `31ec77be`) was cancelled at 8 minutes with the platform consistency tests at 99 %, the web part at `tsc` and the release build part not started; two complete manual runs took 408 and 427 s of the 480 s.
- The rule that a dispatch on `develop`, `staging` or `main` always runs the release build checks is from [ADR-902](902-no-ci-before-review-1.md) (the addendum of #1268).
- Its reason there: on `develop` the comparison with the tip of `develop` would compare the tip with itself, and at that time every push run of the three branches ran these checks too, so nothing else checked such a head.
- The release gate counts, for each light workflow, the newest run of event `push` or `workflow_dispatch` at the release head, which is the head of `staging`.
- It requires the jobs `web` and `e2e static` and every other job of `platform-web.yml` green at exactly that head before `main`.
- The gate judges only the release pull request `staging` -> `main`: no gate requires a run of the release suites at a head of `develop` or of `main`.

### Decision

1. A dispatch of `platform-pr-check` on exactly `refs/heads/staging` runs what the push run of `staging` runs: the JSON and Markdown checks and the platform consistency tests alone.
   The reason of the old rule fell away for `staging` with decisions 2 and 3 above: each part left out has to pass in the release suites at the same head before `main`.
2. The parts left out and the jobs of `platform-web.yml` that run their commands at the release head:
   - the web consistency and UI tests: the job `vitest` (`npm run test:coverage`), which must be green like every job of the run;
   - ESLint, Prettier and tsc of `web/`: the job `web` (`npm run lint`, `npm run typecheck`), required by name;
   - the static checks of `e2e/platform`: the job `e2e static` (`make platform-static-e2e-js platform-static-e2e-py`), required by name;
   - the release build checks: the job `web` (`npm ci`, `npm run build:check`), required by name;
   - the check of the launcher: the job `e2e static` (`make launcher-check`), required by name.
3. A dispatch on `develop` or `main` keeps every part: no gate requires the release suites at such a head, so the condition of decision 1 does not hold there.
4. A dispatch of a feature pull request and the merge queue of `develop` keep every part, unchanged.
5. No limit, no job and no budget sum changes; the job still sets up Node for a dispatch on `staging`, which costs a few seconds.

### Consequences

- A manual run on `staging` takes about what a push run takes and fits its limit of 7 minutes, or 8 with `extended`.
- A web, E2E static, release build or launcher finding on a `staging` head shows in the release suites and no longer in a manual run of `check`; the release gate holds the merge into `main` on it either way.
- `tests/platform/test_light_consistency.py` runs the step for a dispatch on each of the three branches, on a feature branch and for the merge queue, with mutations of the rule.
  `tests/platform/test_ci_start_rule.py` pins the lines of the rule, and `tests/platform/test_develop_merge_gate.py` compares what a dispatch and a push run on each branch.

### Alternatives

- The same for a dispatch on `develop` and `main`: the parts left out would be required at no head of these branches, so the condition does not hold.
- A higher `extended` limit: the owner kept the limits.

## Amendment of 2026-12-24: the platform consistency tests of the push run do less work

### Context

- After the launcher check left the push run, the job `check` took 225 s on `develop` (run 51555578349, limit 300 s) and 231 s on `staging` (run 51555144266, limit 240 s), of which the tests took 178 and 176 s.
- A push run has no step it does not need: it sets up no Node, runs no `npm ci` and copies no tree; what it runs beside the tests is the checkout, the JSON and Markdown checks, the Python setup with its package cache and the install.
- The tests run in four processes on the four processors of the runner (`-n 4 --dist=loadfile`), the longest files first.
  A test takes about 2.7 times as long there as alone on one idle processor (76.23 s against 30.95 s for the hygiene scan), so the run is bound by the work, not by its distribution.
- Measured on one idle processor (test runs `tr-308d2ca8a1f7` and `tr-8e6e9ccf8f42`): the list takes 233 s, 192 s of it in the tests and their fixtures and the rest in collecting and reporting 18 821 tests, 13 190 of them in `guest/test_schema.py`.

### Decision

1. The work of the longest tests is reduced where a measurement names it, with every assertion kept and no test removed, skipped or split.
2. The hygiene scan and `test_prerequisites.py` are decision 7 of the first amendment above.
3. `test_agent_person_parity.py` parses and walks a module once for its two rules instead of twice.
4. `test_guide_source.py` walks the tree once for its two scans instead of twice and splits only a text that holds the name of a former copy into lines; a test shows that every pattern of a former path ends with that name.
5. `hub/outbox/test_cut_transition_schema.py` no longer discovers the handler chains before and after each of its 690 tests: they compare a body model with a contract schema and read no chain.
6. `test_fixed_limits.py` and `migrations/test_positions.py` stay as they are: four fifths of their time is parsing the modules of the hub, the runner and the guest once, and no shortcut around a parse is exact.
7. The table `tests/platform/shard_seconds` gets the measured proportions of the files of the light list, so the four processes start the files that are longest now first.
   The table held `launcher/test_script_scenarios.py`, now the longest file of the list, at 1 s, so it started among the last.
   The sum of the seconds of these files in the table stays about what it was (295 s before, 300 s now), so the plan of the heavy suites keeps its weights.
8. No limit, no job, no trigger, no worker count and no budget sum changes, and the workflow file is unchanged.

### Consequences

- The push run does less work in its tests; by how much on GitHub's runner is read from the first push runs after the merge.
- The goal of 180 s for the job is not reached by these steps alone.
- What is left is spread over many tests: on one idle processor no single test but the hygiene scan takes more than 7 s.

### Alternatives

- Fewer, larger tests in `guest/test_schema.py`, whose 13 190 tests cost more in collecting and reporting than in checking: not done, because it changes the number of tests, which the owner's order excludes.
- Another worker count or distribution mode: not done, because its effect cannot be measured outside GitHub's runner.
- A package cache of the whole environment instead of the install: not done without the step times of a push run, which are not measured.

## Amendment of 2026-12-24: the parts of the light check run on runners of their own, within the 10-runner-minute budget

### Context

- Green runs of `platform-pr-check` took 237 to 457 s, and at least three healthy runs were cut off at the limit: run 51580358544 at 430 s, the run for `c590b7b4` at 431 s, and run 51592347768 on #2581 at 490 s with `extended`, where the 19063 platform tests had passed in 286 s, the web part in 334 s and the launcher check in 88 s, and only the release build of the web client was unfinished.
- The limits were 7 minutes, 8 with `extended`, and 6 and 5 on a push; the parts competed for the processor of one runner.
- The longest parts measured: the platform tests 321 s (run 51580358544), the web part 334 s (run 51592347768), the launcher check 120 s and the release build checks 111 s (run 51547383463).
- The job limits were the allocations of the default CI budget, so a job limit was at once the budget and the point where a healthy run was cut off.

### Owner decision

- In the owner's words: "kein zeitlimit risiko erlaubt!!!" (no risk from a time limit is allowed).
- The default CI budget stays as it is: all automatic CI of one push or one pull request update uses at most 10 runner-minutes in total, the running time of every job of every workflow summed (CONTRIBUTING.md, "Default CI budget").
- So the budget is held by the measured running time of the jobs, and the time limit of a job is no longer an allocation of the budget.
- With three parts on three runners, a pull request update summed 590 s of the 600 s; with the step `scripts/due_tests.py check` that develop added to the platform part, the platform tests took 252 s (run 51644832146), and the sum would have passed the budget.
- The owner then chose to take the check of the launcher out of every automatic job into the suites started by hand, and to run the web checks and the release build checks on one runner; the budget stays as it is.

### Decision

1. The parts of `platform-pr-check` are jobs of the same workflow, each on its own runner: `platform` (`platform tests`: the JSON and Markdown checks and the platform consistency tests) and `web` (`web checks and release build`: the web and E2E static checks and the web consistency and UI tests, then the release build checks of the web client).
   Changed by the amendment of 2027-01-02 (below): the platform consistency tests run in the parts `tests1` and `tests2`.
   The part `web` sets up once: one checkout, one Python, one Node and one `npm ci`; the release build checks run `npm run build:check` in `web/` on the `node_modules` the web checks installed, and `make platform-web-check` only where no `npm ci` ran before them.
   Each of its two checks keeps its own decision over its own paths: the comparison with the merge base of [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md), which fails closed, with one merge base the step asks for before the first check.
   The paths of the release build checks all lie among those of the web checks, so wherever the release build checks run, the web checks ran `npm ci`.
   Both checks run, also when the first fails, each in a group of its own, and the step fails unless both passed.
   The rule stays that a push and a dispatch on exactly `refs/heads/staging` have the work of the platform part alone.
   No part stands skipped: every part runs on every run the light gate admits, and `web` decides in its second step, right after the head check and with case in bash, whether the run needs its work.
   On a push and a dispatch on exactly `refs/heads/staging` it says so in one line, skips every later step by its condition and ends green within seconds.
   No automatic job runs the check of the launcher (`make launcher-check`) or the guard of its build any more: not the light check of a pull request, not the merge queue, not a push.
   The job `e2e static` of `platform-web.yml`, a heavy suite a person starts by hand or with a run of all heavy suites (`heavy-results.yml`), runs the check and right after it the guard (`python3 -I scripts/light_consistency.py launcher`).
   `tests/platform/heavy-suites.json` lists both commands for that job, and its run `web/static checks of the end-to-end tests` has the row of `docs/platform/test-results.csv` that documents the last result ([ADR-2663](2663-one-row-per-heavy-test-run.md)).
   The platform tests skip the guard in every light run (`LAUNCHER_CHECK=skipped`), since no light job builds the launcher.
   No cache of `npm` is added: a push installs nothing, and a cache that a feature branch saves serves only that branch, so it would cost its save and restore on runs that mostly use it once.
2. The job `check` starts after the two parts (`needs`, `if: always()`) and is the required check under its unchanged name: it is green only when every part is green, and red when a part is missing, skipped, failed or cancelled.
   Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): it starts after the job `begin` as well and needs it green in the same way.
   The release gate judges every job of a light run's latest attempt, not only the job `check`, and fails on the first job that did not succeed, so a skipped part would fail every release head; this is why no part stands skipped.
   `.github/pr-guard.json`, the rulesets of `staging` and `main`, the hub and the gate `ci-after-review-1.yml` read the job `check` as before; the names of the parts are no required check and start neither with `check` nor with `static` ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md) decision 6).
   `tests/platform/test_develop_merge_gate.py` holds that no job of a light workflow stands skipped on a push to `develop`, `staging` or `main` or on a dispatch on `staging`.
3. The commit status of a dispatched run stays one, `platform-pr-check / check (workflow_dispatch)`: the job `begin` posts `pending` over an earlier result, and the job `check` posts the result last (ADR-2111, amendment below).
   Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): the run posts `pending` only over an earlier result of the same head; the results stay, and the hub shows the run while it goes.
   Changed by [ADR-2775](2775-caches-of-the-light-checks-and-the-budget-of-the-event.md): the run also posts the status `platform-static / static (workflow_dispatch)` of the static checks of the part `platform`, their result, from its job `check`.
4. Every light job, `begin`, the two parts, `check` and `static` of `platform-static.yml`, has `timeout-minutes: 10` on every event.
   This limit is a safety net against a hung job and never the budget: it is set so far above the longest measured healthy run of every job that no healthy run is cancelled by it.
   The input `extended` stays accepted and has no effect.
5. The budget is held by measurement: `tests/platform/test_ci_budget.py` names every automatic job of every automatic workflow per event with its longest measured running time and its run, sums each event and fails above 600 s; a second test checks that the list names exactly the automatic jobs the workflow files run for that event.
   A figure no run has measured is an estimate with its basis in that file, until the first run after the merge measures it.
   The sums: a pull request update 579 s (the dispatch of the gate 13 s in run 51537943037, `platform tests` 252 s and `check` 6 s in run 51644832146, `web checks and release build` 202 s estimated, `static` 106 s in run 51635833622).
   The estimate of the part `web`: the longest `web checks` job on a runner of its own, 169 s (run 51618189195), and the longest `release build` job, 153 s (run 51644832146).
   It takes off the launcher check at its smaller measurement, 88 s (run 51592347768), and the setup of the second runner, 32 s (run 51644832146: start, set up, checkout, Python, pip and Node).
   The guard of the launcher's build and the second `npm ci` count 0 s, since no run measured them alone, so the estimate errs on the long side.
   A push to `develop` 432 s (`platform tests` 265 s with the step `scripts/due_tests.py check`, run 51646842928), to `staging` 449 s and to `main` 279 s (their `platform tests` measured before the release that brings them that step); on a push the part `web` counts 15 s, an estimate until a push run after the merge measures it.
   Measured since: the dispatched runs of #2602 replaced the figures of a pull request update with their longer measurements, `platform tests` 273 s, `web checks and release build` 194 s and `check` 9 s (run 51677963302) and `static` 111 s (run 51677967827), so the estimate of the part `web` is gone and the sum is 600 s, the whole budget.
   Changed by [ADR-2775](2775-caches-of-the-light-checks-and-the-budget-of-the-event.md): `platform tests` runs the static checks with its one setup, so the sums of a push are estimates of a cold run until the first push runs measure them, and a pull request update counts 526 s, each job at its longest measured run.
6. The job `check` sums the running time of every job of its attempt so far and warns when the sum exceeds the run's share of the budget: 600 s less the longest measured other automatic work of its event and a margin of 60 s, 420 s for a dispatch and the merge queue and 360 s for a push; `tests/platform/test_ci_budget.py` derives both figures from its measurements.
   Changed by [ADR-2775](2775-caches-of-the-light-checks-and-the-budget-of-the-event.md): the share warned on every normal run, so `check` now compares the whole event, its own jobs, the run of `platform-static` of the same head and the measured rest, and warns above 540 s.
   Measured since (decision 5): `static` at 111 s leaves a dispatch and the merge queue 360 s (600 - 13 - 111 - 60 = 416 s, rounded down to a whole minute), the same as a push.
   Each part also says its time in its last step and warns above 7 minutes, long before its safety net.
7. The concurrency group of the workflow stays, so a newer commit cancels every job of the run; a run holds at most three runners at once, in the first seconds while `begin` runs, and then two, of the organization's 20 concurrent jobs.
   Changed by the amendment of 2027-01-02 (below): at most five, and then four.
8. A total above the budget is no reason to raise a figure or to lower an estimate: work beyond it moves to the manual suites, as CONTRIBUTING.md says.

### Consequences

- The longest part, the web part, took 334 s on a runner it shared; on its own runner its safety net of 600 s lies far above it, so a healthy head no longer ends at the limit.
  With the release build checks after the web checks, it is estimated at 202 s, and the measured jobs it replaces summed 322 s with the launcher check and the second setup still in them.
- A dispatched run costs up to three jobs instead of one: each part sets up Python, and `web` sets up Node; the runner time per run grows, the wall time shrinks.
  The sum of all automatic jobs of a pull request update, 579 s with the estimate of the part `web`, stays within the 600 s of the budget, with little room: a part that grows shows in the warning of the job `check` and in `tests/platform/test_ci_budget.py`, and the first runs after the merge measure the estimate.
  Measured since (decision 5): the sum is 600 s and leaves no room, so the next longer measurement passes the budget and its work moves to the manual suites (decision 8).
- A push run costs one more job of a few seconds: `web` starts, decides that the run does not need its work and ends without a checkout or a setup.
- A part that fails no longer hides the other: each job shows its own result, and the status names the part that failed (`failed: web checks and release build`).
- A broken launcher is no longer seen on a pull request: a pull request that breaks its format, `go vet`, a Go test or its darwin build stays green.
  It shows in the job `e2e static` of `platform-web` when a person starts that suite or a run of all heavy suites, and in the row of that run in `docs/platform/test-results.csv`, which a release reads ([ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md)); no release starts that suite by itself.
- `tests/platform/test_ci_start_rule.py` pins that no automatic job of any workflow runs the check of the launcher or the guard of its build, and that the job `e2e static` runs both; `tests/platform/test_release_gate.py` pins the two steps of that job.

### Alternatives

- Raise the limit of the one job: the parts would still compete for one runner, and a healthy run could still reach the limit.
- A budget per job instead of the total: not done; the default CI budget counts the runner time of all automatic jobs of an event, and a limit per job says nothing about that sum.
- Three parts, with the launcher check and the release build checks on a runner of their own: with the step `scripts/due_tests.py check` the pull request update would sum more than 600 s.
- The launcher check in the part `web`: it adds 88 to 120 s to the longest part of the run and passes the budget as well.
- A cache of `npm` for the part `web`: no measurement shows that its restore and save cost less than the `npm ci` it saves on the runs that use it, so it is left out.
- A matrix job: its check runs would carry `check (...)` names that the hub's `check_matches` does not take for `check`, and a skipped entry would not show which part it is.

## Amendment of 2026-12-28: the samples of the workflow table hold no run

This corrects a fact of the amendment of 2026-12-24 on the push run of `check`; no decision, limit or figure of the budget changes.

- That amendment takes 12 s, 25 s and 17 s for the three short jobs of a push from the samples of `tests/platform/ci_workflows.py`.
  Those samples were measured on 2026-12-17, and the module records them no longer: their `created_at` was not recorded, and each of their files runs other jobs or steps since.
- The longest measured run of each of these jobs stands in `docs/ci-runner-budget.md`, which is the budget evidence.
- The runtimes of the workflow table (`docs/ci-workflows.md`) are means and no budget evidence, and a cell reads `not measured` until a run was measured ([ADR-3816](3816-every-a38-repository-has-a-ci-workflow-table.md)).

## Amendment of 2027-01-02: the platform consistency tests run in two jobs of their own

### Context

- The job `platform tests` had become the one job that could reach its safety net of 10 minutes with nothing red in it.
- Ten completed runs of 2027-01-02 took 315 to 564 s, and run 53222242515 was cancelled at 603 s in its last step, the two lists of the release gate.
- In that run the consistency tests took 380 s, the static checks 134 s and the lists 56 s until the net cancelled them.
- The runners of GitHub differ by a factor of about two for the same work, so a healthy pull request failed on a slow one.
- Before every test of the list, `tests/platform/heap.py` collects the whole garbage, so that no pause falls into a statement of a hub; no test of the list times one.
  Over the 24,377 tests of the list this took 48 s of worker time on four cores in test run `tr-f378c4e860fb`.

### Decision

1. The fast consistency tests of the platform run in two jobs beside the part `platform`: `tests1` (`platform consistency tests 1 of 2`) and `tests2` (`platform consistency tests 2 of 2`).
   `scripts/light_consistency.py platform 1/2` and `2/2` deal the list out by file and by the measured seconds of `tests/platform/shard_seconds`, as the shards of a heavy suite are dealt out.
   The pieces follow from the committed list and table alone, so every run has the same ones.
2. The part `platform` keeps its name, the JSON and Markdown checks, the static checks, the guards of what the change touches and the two lists of the release gate.
   The hub reads the annotation `heavy test rows` of the job of this name, and the lists read the history of `develop` that the guards fetch.
   `platform guards` also runs the one listed test file that reads this history (`HISTORY_TESTS`), since the two other jobs check out one commit.
   In the light check that test fails where the history is missing, so it can never pass there unseen by a skip.
3. `platform guards`, `1/2` and `2/2` together run what `platform` runs, each listed test exactly once; `tests/platform/test_light_consistency.py` holds it, and that every piece has its job.
   No check is dropped, weakened or run less often, and no heavy suite joins the CI.
4. The job `check` needs every one of the four parts green, and a part that is missing, skipped, failed or cancelled makes it red, as before.
5. The two jobs restore the Python environment the part `platform` saves ([ADR-2775](2775-caches-of-the-light-checks-and-the-budget-of-the-event.md)) and save nothing; they hold a token that only reads.
6. The run of the list leaves the collection before every test out (`-p no:heap`).
7. The safety net stays 10 minutes for every job, and the budget of the event stays.

### Consequences

- On the slowest runner measured, half of the consistency tests and the rest of the former job each stay under 5 minutes, half of the safety net.
- A run holds at most five runners at once, in the first seconds while `begin` runs, and then four.
- Each run costs two setups more, and each cache that misses costs them in full; `docs/ci-runner-budget.md` counts them in every sum.
- The sum of a pull request update passes the warning of `check`, and with the steps added since the measured runs, or on a slow runner, the budget itself.
  That was so on a slow runner before the split too; the split shortens the wait and does not lower the sum.
  `docs/ci-runner-budget.md` says so beside the sums, and no estimate is lowered and no limit raised for it.
- A failure of the static checks no longer hides the result of the consistency tests, which run beside them.

### Alternatives

- Raise the limit of the one job: a longer wait for every pull request, and the next slow runner reaches the new limit too.
- A matrix job: refused for the same reason as in the amendment of 2026-12-24, its names `check (...)` and a skipped entry would not show which part it is.
- One job for all consistency tests: on the slowest runner it takes about seven minutes with its setup, which leaves too little room to its net.
- One job that prepares the environment for the others: they would wait for it, and the cache already hands the environment on.

## Amendment of 2027-01-02: the parts repeat less work

### Context

- A run of `platform-pr-check` must end within 3 minutes, from its start to its end.
- Before the split into four parts a pull request run took 5.1 minutes on average, a push to `develop` 4.1 and a push to `staging` 5.5.
- Test runs tr-d630f5bca3ca and tr-46573ac28d32 measured the parts on four cores.
  The check of the subscription kinds took 31 s and the two lists of the release gate 23 s, both on one of the four cores.
  The consistency tests took 146 s, and each full collection of garbage in a test walked every loaded test file again.

### Decision

1. `scripts/subscription_kinds.py` and `scripts/list_checks.py` share their scan among as many processes as the runner has cores.
   The output stays the same, also when one of the processes breaks.
2. A test run without the plugin of `tests/platform/heap.py` freezes the heap once, when every test file is loaded.
3. Tests that worked out the same value again for each case work it out once per file.
   The collection of the tests, which each of the four workers does for itself, no longer walks the folder of the contract fixtures.
4. Every listed test and every check stays, and no limit and no figure of the budget changes.

### Consequences

- On four cores the lists take 11 s instead of 23 s, and the consistency tests 128 s instead of 146 s with decision 2 alone.
- With every decision the two halves of the consistency tests take 46 s and 49 s there (test run tr-489723fa6a43).
- On GitHub's runner the tests of the first half took 162 s at a commit that had only a part of decision 3 (run 53289482767), beside a setup of about 31 s.
  The time of a whole run with every decision is not measured there yet, and a runner at the slow end takes about twice as long as another one.

### Alternatives

- More jobs for the consistency tests: each costs a setup of about 31 s, for which the budget of the event has no room.
- A cache of the scan of the subscription kinds: a wrong hit would hide a finding, and the scan follows constants through all files.
- ESLint and Prettier on the changed files of the web client alone: a file that already fails on `develop` would no longer show in a pull request that leaves it unchanged.
  Both run beside the slower type checks, so the static web checks take 74 s with them and 62 s without them (test run tr-43fbdcd07dcb).
- Several threads for ESLint: alone it takes 34 s instead of 52 s, but beside the other static web checks they take 75 s with two threads and 104 s with four instead of 74 s.
