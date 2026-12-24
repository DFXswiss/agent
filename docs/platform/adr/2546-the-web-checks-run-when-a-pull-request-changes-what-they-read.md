# ADR-2546: The web checks run when a pull request changes what they read

Status: Proposed (2026-12-24).
It amends [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (a feature pull request keeps the web part of the job `check` only when it changes something that part reads).
It amends [ADR-902](902-no-ci-before-review-1.md) (the addendum of #1489: the static checks of the web client and the TypeScript checks of the E2E harness no longer run for every pull request).
It amends [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) decision 3 (the dispatch runs the web checks only for a pull request that changes what they read).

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
   It names develop by its full ref `refs/remotes/origin/develop`: git reads the short `origin/develop` as a tag or a local branch of that name first, so a head branch named `origin/develop` would be compared with itself and skip every web check.
5. What a feature run leaves out still runs before the release: the jobs `web`, `vitest` and `e2e static` of `platform-web.yml` hold all of it.
   Today the release gate requires the three on the release head; this decision needs only that their results are required before the release, not where they run.
   Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): both releases need their results of the last 72 hours, from an ordered run on `develop`.
6. No limit changes.

## Consequences

- A pull request that changes none of the paths no longer installs the web client's packages for the web part and runs no ESLint, Prettier, tsc or Vitest.
- At every path the branch did not change, the merge result has develop's bytes, which were checked with the pull request that brought them.
- Two pull requests that each pass and break the web checks together show at the next pull request that changes a listed path or before the release, as already today without a merge queue.
- A pull request that changes a listed path runs as much as before; on the slowest runner seen it is estimated at about 380 s of the 420 s.
- The time of a shortened run on GitHub's runner is not measured yet; the estimate is 290 to 340 s on a runner as slow as that of run 51560514332.
- `tests/platform/test_ci_start_rule.py` runs the part in a real shallow clone for each path, each failure and each misleading name of a branch or tag.
- `tests/platform/test_light_consistency.py`, a light test every pull request runs, derives the paths from the files of `web/` and `e2e/platform`, so a new read outside the list fails `check` of the pull request that adds it.

## Alternatives

- A higher limit: the budget of 10 runner-minutes has no minute to give, and the work would stay.
- A comparison with the tip of develop, as the launcher part does: it would have run every web check in run 51560514332.
- To leave the Python checks of the E2E harness out as well: a change in `src/` can break their types.
- A job of its own for the web part: one more automatic job, for which the budget has no room.
