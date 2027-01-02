# ADR-2775: Caches of the light checks and the budget of the event

Status: Proposed.
It amends [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) decision 6 of the amendment on runners of their own (the job `check` compares the whole event with the budget, no longer its own run with a share) and its decision 3 (the run of the part `platform` also gives the status of the static checks).
It amends [ADR-902](902-no-ci-before-review-1.md) (the pinned actions of the light jobs include `actions/cache/restore` and `actions/cache/save`, and the job `static` uses none).
It amends [ADR-2111](2111-dispatched-runs-report-a-commit-status.md) (`platform-pr-check` posts the status `platform-static / static (workflow_dispatch)`, whose `pending` names no usual time, since the usual time of the script is that of whole runs of the workflow).
Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): that status is `pending` only over an earlier result of the same head, while a run repeats it; a first run posts only its result.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early) point 3: the parts run code of the branch and hold no token that writes, so the job `begin` takes an earlier result off and the job `check` posts the result.
Changed by the [amendment of ADR-1998 of 2027-01-02](1998-only-light-checks-run-automatically-on-a-push.md#amendment-of-2027-01-02-the-platform-consistency-tests-run-in-two-jobs-of-their-own): the platform consistency tests run in the parts `tests1` and `tests2` beside the static checks.
These two parts install the same extras and read the environment the part `platform` saves, as the part `web` does (points 4 and 5), and the figures of `platform tests` below are from when it ran these tests itself.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The static checks of `platform-static` run in the part `platform tests` of `platform-pr-check` with its one setup, on the same events, and `platform-static` keeps its triggers and its job `static`, which ends within seconds.
  The light jobs that install the platform's Python packages keep that environment in a cache, and `platform tests` also keeps mypy's results, so the automatic checks of one event need less runner time.
  A run reads only caches its own ref wrote and, on a branch other than `develop`, `staging` and `main`, those of `develop`, so no cache a pull request's branch wrote reaches those three branches.
  A cache that does not fit costs time and never hides an error.
  The job `check` warns when the whole event passes 540 s of its 600 s.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner's order for the default CI budget: more than 10 minutes must not be needed, counted as the runner time of all automatic checks of one event, and the cold case, with no cache at all, counts as the worst case.
- The longest measured pull request update takes exactly 600 s: 13 s for the dispatch, 273 s for `platform tests`, 194 s for `web checks and release build`, 9 s for `check` and 111 s for `static` (`tests/platform/test_ci_budget.py`).
- Three light jobs install the same Python packages anew on every run, `platform tests`, `web checks and release build` and `static`; `setup-python` keeps only pip's downloads.
- `static` sets up a runner of its own for about 80 s of checks: job start, checkout, Python and pip take about 31 s of its 111 s (run 51644832146 measured that setup for a job of `platform-pr-check`).
- `static` runs mypy over the whole platform without its cache, although most modules are the same as in the last run of `develop`.
- Caches do not help the cold case, so they alone cannot bring it to 540 s or less.
- The job `check` compared the jobs of its own run with a share of 360 s, while a normal run of its jobs takes about 476 s, so the warning fired on every run and told nothing.
- Many readers find `platform-static` by its file, its workflow name or its job `static`.
  The gate `ci-after-review-1.yml` dispatches it, and the hub's coordinator and the CI controller of the runner dispatch it or expect a run of it on each head.
  Auto-merge reads `lifecycle.required_workflows` and `required_checks` of `.github/pr-guard.json`, the rulesets of `staging` and `main` require the check `static`, and the release gate judges every job of its newest run.

## Decision

1. The part `platform` of `platform-pr-check` runs the static checks of `platform-static`, `make -j2 --output-sync=target PYTHON=python3 MYPY_WORKERS=2 platform-types platform-lint`, as its step `static`, on every event that part runs for, which are the events `platform-static` runs for: a push to `develop`, `staging` or `main`, a dispatch and the merge queue of `develop`.
   It installs the extras `platform`, `platform-test` and `login` once, runs the static checks right after the install and the platform consistency tests after them.
   A failure of the static checks fails the part and so the required check `check`; the steps after it do not run, as after every failed step of a light job.
2. On a dispatch the job `check` posts the commit status `platform-static / static (workflow_dispatch)` for the part, with the script, the context and the link to the run that `platform-static` used.
   The outcome of the step `static` reaches it as an output of the part, also when a later step failed or the part was cancelled after it; its time counts until `check` posts, a few seconds after the last part.
   The result is `success` when the step `static` passed, also when a later step fails or the part is cancelled after it; `cancelled` when the part was cancelled before it passed; else `failure`, also when a step before it failed.
3. `platform-static.yml` keeps its triggers, its concurrency, its condition, its fail-closed first step and its job `static`, and that job then runs one shell step that names where its checks run: no checkout, no setup, no action, no status.
   Its file names no context any more, so the gate's `reports` is false for it and the gate posts no `pending` for its dispatch; the job `check` of `platform-pr-check` posts that context instead.
   So every reader keeps finding a passed run of `platform-static` with its job `static` on each head, at the cost of a few seconds of a runner: the gate, the hub, the CI controller, auto-merge, the rulesets of `staging` and `main` and the release gate.
   The result of the static checks reaches each of them through the required check `check` of the same head, which each of them reads as well, and on a dispatch through the status of point 2.
   No code of the hub or the runner changes.
4. The part `web` installs the same extras and reads the environment the part `platform` saves; it saves nothing.
5. Each light job that installs the platform's Python packages, the parts `platform` and `web` of `platform-pr-check`, keeps the installed environment in a virtual environment at `~/light-venv`.
   A step names the keys, `actions/cache/restore` brings the environment back when a key fits, the next step uses it only when it fits this Python, and the unchanged install command then runs on every run.
6. The key of the environment names everything that defines it: the extras of the install command, the runner's system and architecture, the runner image (`ImageOS`), the location and version of the Python that `setup-python` installed, the hash of `pyproject.toml`, the ref that wrote it and the ISO week.
   The project installs no other requirements or lock file; `pyproject.toml` holds every dependency and the build backend.
   The environment is restored only by its exact key of the current week, never by a prefix, so it is never older than the week and never holds what an older `pyproject.toml` declared.
7. The part `platform` also keeps mypy's cache `.mypy_cache`, under a key that names the same system, image, Python and `pyproject.toml` (which pins mypy and its options), the ref and the head.
   It is restored by prefix, the newest cache of its own ref first, then that of `develop`.
8. The rule of the scope:
   - A run reads only keys its own ref wrote and, on a branch other than `develop`, `staging` and `main`, also those of `develop`; a run on one of those three reads only its own.
   - Every key names the ref that wrote it, ended by `~`, which no ref name may hold, so the prefix of `develop` matches no key of a branch `develop-next`.
   - A ref that holds only `A-Z`, `a-z`, `0-9`, `.`, `_`, `/` and `-` and fits is named as it is, as `develop`, `staging` and `main` are; every other ref is named by those of its characters, the rest replaced by `_`, cut, and followed by `+` and the SHA-256 of the ref.
   - No plain ref holds `+`, so two refs never share a key, and every key holds no comma and at most 512 characters, the limits of `actions/cache`; a base of the key over 200 characters is shortened the same way.
   - GitHub scopes every cache to the ref that wrote it as well: a run reads only caches of its own ref and of the default branch, `develop`, never those of another branch.
   - A run saves only under its own ref, only with `actions/cache/save` after every check of its job passed, and never on a failed run.
   - A push saves when its exact key missed; a dispatch saves only when it restored nothing at all; the merge queue never saves.
   - So `develop`, `staging` and `main` never read a cache that a pull request's branch wrote, by the scope of GitHub and by the key alike.
9. Why a cache cannot hide an error:
   - The environment is used only when its `pyvenv.cfg` names the Python of this run and its interpreter starts; otherwise the step removes it and makes a new one.
   - The install command runs on every run, cached or not: pip checks every requirement against `pyproject.toml`, installs what is missing or does not satisfy it, and installs the project itself anew.
   - What the key names cannot differ from a fresh install of the same week; what a fresh install would take newer within the ranges of `pyproject.toml` is at most a week old.
   - mypy reads a cached result of a module only when the module's bytes, the interfaces of the modules it depends on, mypy's version and its options are those of the run that wrote it, and it still reports the errors of a module it takes from the cache.
   - Test run `tr-f2092a062831` showed this for mypy 2.4.1 with and without `--num-workers 2`: a warm cache reported the cached error, also after new mtimes of every file and in another directory, and a new error in a module the cache knew as clean.
   - A restore or a save that fails only warns; the job then installs and checks without the cache.
10. The actions are `actions/cache/restore` and `actions/cache/save` of `actions/cache` v6.1.0, the commit the heavy workflows pin for `actions/cache`.
    Each runs `main` alone, with no `pre` and no `post` hook, so nothing runs before the first step and nothing saves at the end of a job by itself.
11. The job `check` compares the whole event with the budget: the running time of the jobs of its run so far, the static checks of the part `platform` included, the jobs of the newest run of `platform-static` for the same head and event, read from the API with the job's `actions: read`, and the longest measured other automatic work of the event.
    The other work is 13 s for a dispatch and the merge queue (the gate's dispatch) and 71 s for a push (the release pull request, the release source check and the release gate on `staging`).
    Since 2026-12-29 it is 79 s for a push, because a run of the release gate took 40 s instead of 32 s.
    Where the run of `platform-static` cannot be read, its figure counts: 2 s for a dispatch, measured, and for the merge queue, which is off and so unmeasured, the same figure of a dispatch; an estimate of 5 s for a push.
    It warns when that total passes 540 s, the budget less a margin of 60 s; it never fails or cancels a job, and a failed read of its own run's jobs leaves the comparison out.
12. No check is dropped or added, and no limit changes: the `timeout-minutes` of every light job stays 10, a safety net against a hung job.

## Figures

- A pull request update, cold, measured on two dispatches of the hub on the branch of this pull request with no cache from before, each job at its longest run.
  - The part `platform` with the static checks: 308 s (run 51930691708) and 278 s (run 51934542603), under 480 s and under the warning of 7 minutes, far under its safety net of 600 s.
  - The part `web` with the extra `login`: 166 s (run 51930691708) and 152 s (run 51934542603), so its longest run before, 194 s (run 51677963302), stays, since a shorter measurement never lowers a figure.
  - The job `check`: 4 s and 6 s, so its longest run before, 9 s (run 51677963302), stays.
  - The job `static`: 2 s (runs 51930693701 and 51934544641).
  - The sum: 13 + 308 + 194 + 9 + 2 = 526 s, within the warning limit of 540 s; the two cold runs themselves took 438 s and 480 s of their own jobs and static.
- The part `platform` of run 51930691708 ended red at its last step, `scripts/due_tests.py check` (a stale row), after every test had run, so it saved no cache and the run 51934542603 was cold too.
- A pull request update, warm: the dispatch at 4a30657d, the next head of the branch, restored the caches the run 51934542603 at 1cab3c27 had saved.
  - The part `platform` 193 s, the part `web` 150 s and the job `check` 6 s (run 51945072520), the job `static` 2 s (run 51945074512).
  - The sum: 351 s of jobs, 364 s with the 13 s of the dispatch.
  - `INVENTORY` keeps the longest measurement of each job, the cold ones, so the warm run is named beside it and changes no figure.
- Why `static` went from 111 s to 2 s and `platform tests` got a new basis, although a shorter measurement never lowers a figure of `INVENTORY`: both jobs changed in kind with this decision.
  - The job `static` no longer runs the static checks, only its head check and one shell step; the 111 s measured the checks it no longer runs, so its figure is that of the new job, not a shorter run of the old one.
  - The part `platform` runs the static checks since this decision, so its runs before it measured a smaller job; its figure is the longest run of the new part, 308 s, longer than every run before (273 s).
  - The rule that a shorter measurement never lowers a figure holds for runs of the same job; a job that does other work since a decision starts with the measurements of that work.
- A push to `develop` 426 s, to `staging` 443 s and to `main` 273 s, each an estimate of a cold run, since no push has run yet: 265 s, 250 s and 151 s measured for `platform tests` and 109 s for `static` before this decision, less the setup of 31 s the static checks no longer make, plus 20 s for saving both caches; `static` 5 s.
  A push writes mypy's cache of its head on every run.
  Changed by the [amendment of 2026-12-27 in ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md#amendment-of-2026-12-27-both-lists-are-judged-early): a push to `develop` also judges the two lists of the release gate, about 10 s, so 436 s.

## Measurement

- The first two light runs at heads of this pull request were cold: its branch had no cache and `develop` had none yet.
  They measured what a miss costs and the work of today.
- The first, 51930691708 at 7e93b781, ended red and saved nothing; the second, 51934542603 at 1cab3c27, passed and measured the saves of both caches.
- A dispatch that restored nothing saves under its branch's own ref, which only that branch reads, so the next run on the branch is warm.
  That next run was the run of the next head of the branch, 51945072520 at 4a30657d; no run was started again for it.
- The figures go into `tests/platform/test_ci_budget.py`: the cold runs replaced the estimates of each job of a pull request update in `INVENTORY`, and the warm run is named with its run beside it.
- The first push runs after the merge measure the figures of a push and replace their estimates.
- After the merge, a pull request's run reads the caches of `develop`, so a run is cold only after a change of `pyproject.toml`, of the Python or of the runner image, and for the environment once a week.

## Consequences

- One runner and one setup fewer per event; the static checks and the platform consistency tests share a runner, so the part `platform` takes longer in wall time and the event less in runner time.
- A failure of the static checks hides the result of the platform consistency tests of that head, which then do not run; both are fixed before `check` is green, as before.
- The gate prints for each dispatch of `platform-static` that its file posts no commit status itself and that the part `platform` of `platform-pr-check` posts its context; that line is no status and no annotation.
  It names the part whose checks the context reports; the job `check` sends it, and the pinned script of the gate stays as it is.
- The pending status of that context says since when the part runs and names no usual time: the usual time the script reads is that of whole runs of `platform-pr-check`, which only the context `platform-pr-check / check (workflow_dispatch)` names.
- A warm run installs nothing new and checks only the modules mypy cannot take from its cache; the seconds it saves are measured as above, not assumed.
- A cold run costs the saves on top of today's work, a few seconds each.
- The warning of `check` fires only when the whole event nears the budget; it does not fire for an event that stays within 540 s, as the measured cold update does.
- The caches take room in the repository's cache storage of GitHub, which drops the least recently used caches first; the caches of `develop` are read by every pull request and stay.
- `tests/platform/test_ci_budget.py` pins the steps of the caches, runs the key step for each event and branch and the step that uses the environment for each restored state, runs the warning with a stub of the API and holds the measured figures with their runs and the estimates of a push with their basis.
  `tests/platform/test_ci_start_rule.py` pins the actions of each light job, and `tests/platform/test_dispatch_status.py` and `tests/platform/dispatch_status.py` pin the status of the static checks and that `platform-static` posts none.

## Alternatives

- Caches alone: they cannot shorten the cold case, which counts as the worst case.
- Dropping `platform-static.yml`, or its job: the gate, the hub, the CI controller, auto-merge, the rulesets and the release gate read it, some of them in code of the hub and the runner.
- A job of `platform-static` that waits for the run of `platform-pr-check` and copies its result: it would hold a runner for the whole wait.
- A cache that a pull request writes and `develop` reads: a branch could then change what `develop` checks with; GitHub's scope and the keys forbid it.
- Restoring the environment by a prefix of an older week or an older `pyproject.toml`: pip keeps a satisfied older version, so the environment would drift without bound.
- Caching the whole Python of `setup-python` instead of a virtual environment: a restore that does not fit could not be undone within the job.
- Saving a pull request's copy of the caches on every run: it would upload what it restored from `develop` on most runs.
- A budget step that counts its own run alone against a share: it warned on every run.
