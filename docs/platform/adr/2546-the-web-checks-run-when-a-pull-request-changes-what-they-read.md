# ADR-2546: The web checks run when a pull request changes what they read

Status: Proposed (2026-12-24).
It amends [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (a feature pull request keeps the web part of the job `check` only when it changes something that part reads).
It amends [ADR-902](902-no-ci-before-review-1.md) (the addendum of #1489: the static checks of the web client and the TypeScript checks of the E2E harness no longer run for every pull request).
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) decision 3 (the dispatch runs the web checks only for a pull request that changes what they read).
Its amendment of 2026-12-24 (below) applies the same comparison to the launcher check and the release build checks.
Its amendment of 2027-01-02 (below) has ESLint and Prettier read only the changed files of the web client.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: On a feature pull request that changes nothing the web checks read, the web part of `check` runs only the Python checks of the E2E harness.
  The comparison is with the merge base, and one that fails runs every check.
  The limit of 7 minutes and the default CI budget of 10 runner-minutes stay unchanged.

(Numbered after its pull request, `adr/README.md`.)

## Context

- `check` still reached its limit of 7 minutes on feature pull requests although no part failed.
- Run 51560514332 (#2523) was cancelled at 420 s: the platform tests took 344 s, the web part 356 s, the launcher part 0 s and the release build part 24 s, each with exit code 0.
- That pull request changes two Python test files and nothing the web checks read.
- The web part runs beside the platform tests on the same four cores, so each slows the other.
- #2521 and #2528 take work out of the platform tests; from their own figures they save an estimated 40 s on a runner as slow as that one, which leaves a margin of about 40 s.
- The launcher part and the release build part already run only when the head differs from the tip of develop in what they read.
  Changed by the amendment of 2026-12-24 (below): both compare with the merge base.
- Develop moves in `web/` while a branch is open, so the branch then differs from the tip there, whatever it changes itself: the release build part of run 51560514332 ran although its pull request changes nothing that part reads.

## Decision

1. The web part of `check` on a feature dispatch compares the head with its merge base with develop over these paths:
   - `web/` and `e2e/platform/`;
   - `contracts/`, `src/agent_platform/guide.md` and `docs/platform/calm-pages-work-packages.md`, which their files import or read;
   - `tests/platform/light-consistency.json`, `scripts/light_consistency.py`, the `Makefile` and `platform-pr-check.yml`, which say what runs and how.
2. When the branch changed none of them, the part says so in one line and runs only `make platform-static-e2e-py`.
   These checks stay for every pull request because mypy follows the imports of the harness into `src/`; they need no `npm ci`.
3. A fetch or a comparison that fails, or a branch without a merge base, runs every web check.
   The merge queue and a dispatch on `develop` or `main` always run every web check.
4. The merge base needs develop's history, so the part fetches it without file contents, as `scripts/runner_raises.py` does for the platform tests.
   Changed by the amendment of 2026-12-24 (below): one fetch before the first part serves the three parts.
   It names develop by its full ref `refs/remotes/origin/develop`: git reads the short `origin/develop` as a tag or a local branch of that name first, so a head branch named `origin/develop` would be compared with itself and skip every web check.
5. What a feature run leaves out still runs before the release: the jobs `web`, `vitest` and `e2e static` of `platform-web.yml` hold all of it.
   Today the release gate requires the three on the release head; this decision needs only that their results are required before the release, not where they run.
   Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the release into `main` needs their fresh results.
6. No limit changes.

## Consequences

- A pull request that changes none of the paths no longer installs the web client's packages for the web part and runs no ESLint, Prettier, tsc or Vitest.
- At every path the branch did not change, the merge result has develop's bytes, which were checked with the pull request that brought them.
- Two pull requests that each pass and break the web checks together show at the next pull request that changes a listed path or before the release, as already today without a merge queue.
  Changed by the amendment of 2027-01-02 (below) for ESLint and Prettier.
- A pull request that changes a listed path runs as much as before; on the slowest runner seen it is estimated at about 380 s of the 420 s.
  Changed by the amendment of 2027-01-02 (below): ESLint and Prettier read only the changed files.
- The time of a shortened run on GitHub's runner is not measured yet; the estimate is 290 to 340 s on a runner as slow as that of run 51560514332.
- `tests/platform/test_ci_start_rule.py` runs the part in a real shallow clone for each path, each failure and each misleading name of a branch or tag.
- `tests/platform/test_light_consistency.py`, a light test every pull request runs, derives the paths from the files of `web/` and `e2e/platform`, so a new read outside the list fails `check` of the pull request that adds it.
  It knows a path written as a string, as strings joined to a base, as a template that starts at `REPO_DIR` or `WEB_DIR`, and as the first argument of a file call; a path a program computes in another way is not seen.

## Alternatives

- A higher limit: the budget of 10 runner-minutes has no minute to give, and the work would stay.
- A comparison with the tip of develop, as the launcher part does: it would have run every web check in run 51560514332.
  Changed by the amendment of 2026-12-24 (below): the launcher part compares with the merge base as well.
- To leave the Python checks of the E2E harness out as well: a change in `src/` can break their types.
- A job of its own for the web part: one more automatic job, for which the budget has no room.

## Amendment of 2026-12-24: the launcher check and the release build compare with the merge base

### Context

- Two feature runs reached the limit of 7 minutes: run 51579094277 on `c590b7b4` (#2496) and run 51580358544 on `0df721d1` (#2555).
- Both ran the workflow from before this ADR, so both ran the whole web part.
- In both the platform tests ended after 320 and 321 s and the web part after 331 and 328 s; then the launcher check started, and the limit ended the job in it, before the release build part.
- #2555 changes two Python files and nothing the launcher check or the release build reads.
- The launcher part ran because it compared with the tip of `develop`: #2540 and #2546 had just changed `platform-pr-check.yml` there, one of its paths.
- So every change of the workflow or the `Makefile` on `develop` cost each open branch the launcher check (68 to 120 s in earlier runs) and the release build (24 to 111 s), until the branch took `develop` in.
- The minute of the gate `ci after review 1` stays allotted.
  While review records decide, the hub starts the light checks itself and no Review 1 comment is posted, so nothing starts the gate.
  The workflow still has a job with a runner for a Review 1 comment and for a dispatch, and what keeps it unused is a switch of the hub, not the workflow.

### Decision

1. The web part, the launcher part and the release build part decide with one function, `unchanged`: decisions 1, 3 and 4 above hold for each, over its own paths.
   The paths of the launcher check and of the release build stay as they were.
2. The merge base is determined once, before the first of the three parts, and they share it.
   The one fetch of develop's history has a limit of 60 s; when it fails or the limit is over, all three parts run their checks.
   A part then compares two commits and needs no history, so a later fetch that makes the clone shallow again, as the UI tests do, changes no decision.
   Changed by the amendment on runners of their own of [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md): no automatic job runs the launcher check any more, and the web checks and then the release build checks run in the part `web` on one runner, with one merge base for both.
3. The web part also compares `.editorconfig` and `e2e/.editorconfig`, which Prettier would read from the parent directories; neither file exists today.
4. A light test keeps the planned platform tests of `check` below a bound: the seconds of the listed files in `tests/platform/shard_seconds` are 304 today and at most 320.
5. No limit changes: a feature pull request keeps 1, 7 and 2 minutes.
6. Nothing retries a run the limit ended: a retry on the same head stays with a person ([ADR-1467](1467-coordinator-triage-of-red-checks.md) section 2) and would spend a second budget.

### Consequences

- A pull request that changes nothing the three parts read runs the platform tests beside the Python checks of the E2E harness alone, close to a push run, whose job took 225 to 231 s.
  That is an estimate; no such run on GitHub is measured yet.
- A pull request that changes `web/`, the `Makefile` or the workflow runs as much as before and can still come near the limit on a slow runner.
- The bound of decision 4 counts seconds of the table, which are measured apart from GitHub's runner; it notices more planned work, not a slower runner.

### Alternatives

- 8 minutes for `check` with the minute of the gate: a Review 1 comment would then start an eleventh minute.
  It needs the gate without its comment trigger first, and no way back to comments in this repository.
- A comparison with the tip for the launcher check and the release build alone: it checks a stale branch for a change that is not its own.
- A fetch per part: on a network that hangs, three limits of 60 s would take 180 of the 420 s.

## Amendment of 2027-01-02: ESLint and Prettier read the changed files of the web client

### Context

- A run of `platform-pr-check` must end within 3 minutes, and the part `web` is one of its longest jobs.
- In test run tr-d630f5bca3ca on four cores ESLint took 60 s and Prettier 29 s, both over every file of `web/`.
- Both judge each file by its own text, the configuration and their version: no rule in `web/eslint.config.js` reads types or another file.
- So a file the branch did not change gives the result it gave at the merge base.

### Decision

1. In the part `web`, ESLint and Prettier read only the files of `web/` that the branch changed since its merge base (`scripts/web_lint.py`).
   tsc, the web tests and the release build stay as they are, because there one file can break another.
2. They read every file when there is no merge base, when the comparison fails, and when the branch changed something that decides for other files.
   That is a configuration or an ignore file of the two programs, the packages of the web client, the own rules in `web/eslint/`, the script, the `Makefile` or the workflow.
3. A dispatch on `develop` and a call by hand without `WEB_BASE` read every file.
4. The script joins the paths of decision 1 of this ADR.
5. A light test fails when the configuration of ESLint gets a plugin it does not know or a rule that reads types.

### Consequences

- No check is dropped: each file is read in the pull request that changes it, and the heavy run `web/build lint and types` reads all of them before a release into `main`.
- Two pull requests can each pass and break the lint of one file together, for example when each removes one of the last two uses of an import.
  The next pull request that changes another web file no longer shows it.
  A pull request that changes this file or a setting does, and so does the heavy run before `main`.
- A branch that stands on another one is compared with `develop`, so the files of both are read.
- A pull request that changes a setting takes as long as before.

### Alternatives

- The caches of the two programs: a push runs no web checks, so `develop` has none to give, and a cache of the branch misses its first run.
- Two jobs for the web part: another setup and another `npm ci`, for which the budget of 10 runner-minutes has no room.
