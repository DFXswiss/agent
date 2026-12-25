# ADR-2775: Caches of the light checks and the budget of the event

Status: Proposed.
It amends [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) decision 6 of the amendment on runners of their own (the job `check` compares the whole event with the budget, no longer its own run with a share).
It amends [ADR-902](902-no-ci-before-review-1.md) (the pinned actions of the light jobs include `actions/cache/restore` and `actions/cache/save`).

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54), [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The light jobs that install the platform's Python packages keep that environment in a cache, and `static` also keeps mypy's results, so the automatic checks of one event need less runner time.
  A run reads only caches its own ref wrote and, on a branch other than `develop`, `staging` and `main`, those of `develop`, so no cache a pull request's branch wrote reaches those three branches.
  A cache that does not fit costs time and never hides an error.
  The job `check` warns when the whole event passes 540 s of its 600 s.

(Numbered after its pull request, `adr/README.md`.)

## Context

- The owner's order for the default CI budget: more than 10 minutes must not be needed, counted as the runner time of all automatic checks of one event.
- The longest measured pull request update takes exactly 600 s: 13 s for the dispatch, 273 s for `platform tests`, 194 s for `web checks and release build`, 9 s for `check` and 111 s for `static` (`tests/platform/test_ci_budget.py`).
- Three light jobs install the same Python packages anew on every run, `platform tests`, `web checks and release build` and `static`; `setup-python` keeps only pip's downloads.
- `static` runs mypy over the whole platform without its cache, although most modules are the same as in the last run of `develop`.
- The job `check` compared the jobs of its own run with a share of 360 s, while a normal run of its jobs takes about 476 s, so the warning fired on every run and told nothing.

## Decision

1. Each light job that installs the platform's Python packages, the parts `platform` and `web` of `platform-pr-check` and `static`, keeps the installed environment in a virtual environment at `~/light-venv`.
   A step names the keys, `actions/cache/restore` brings the environment back when a key fits, the next step uses it only when it fits this Python, and the unchanged install command then runs on every run.
2. The key of the environment names everything that defines it: the extras of the install command, the runner's system and architecture, the runner image (`ImageOS`), the location and version of the Python that `setup-python` installed, the hash of `pyproject.toml`, the ref that wrote it and the ISO week.
   The project installs no other requirements or lock file; `pyproject.toml` holds every dependency and the build backend.
   The environment is restored only by its exact key of the current week, never by a prefix, so it is never older than the week and never holds what an older `pyproject.toml` declared.
3. `static` also keeps mypy's cache `.mypy_cache`, under a key that names the same system, image, Python and `pyproject.toml` (which pins mypy and its options), the ref and the head.
   It is restored by prefix, the newest cache of its own ref first, then that of `develop`.
4. The rule of the scope:
   - A run reads only keys its own ref wrote and, on a branch other than `develop`, `staging` and `main`, also those of `develop`; a run on one of those three reads only its own.
   - Every key names the ref that wrote it, ended by `~`, which no ref name may hold, so the prefix of `develop` matches no key of a branch `develop-next`.
   - GitHub scopes every cache to the ref that wrote it as well: a run reads only caches of its own ref and of the default branch, `develop`, never those of another branch.
   - A run saves only under its own ref, only with `actions/cache/save` after every check of its job passed, and never on a failed run.
   - A push saves when its exact key missed; a dispatch saves only when it restored nothing at all; the merge queue never saves.
   - So `develop`, `staging` and `main` never read a cache that a pull request's branch wrote, by the scope of GitHub and by the key alike.
5. Why a cache cannot hide an error:
   - The environment is used only when its `pyvenv.cfg` names the Python of this run and its interpreter starts; otherwise the step removes it and makes a new one.
   - The install command runs on every run, cached or not: pip checks every requirement against `pyproject.toml`, installs what is missing or does not satisfy it, and installs the project itself anew.
   - What the key names cannot differ from a fresh install of the same week; what a fresh install would take newer within the ranges of `pyproject.toml` is at most a week old.
   - mypy reads a cached result of a module only when the module's bytes, the interfaces of the modules it depends on, mypy's version and its options are those of the run that wrote it, and it still reports the errors of a module it takes from the cache.
   - Test run `tr-f2092a062831` showed this for mypy 2.4.1 with and without `--num-workers 2`: a warm cache reported the cached error, also after new mtimes of every file and in another directory, and a new error in a module the cache knew as clean.
   - A restore or a save that fails only warns; the job then installs and checks without the cache.
6. The actions are `actions/cache/restore` and `actions/cache/save` of `actions/cache` v6.1.0, the commit the heavy workflows pin for `actions/cache`.
   Each runs `main` alone, with no `pre` and no `post` hook, so nothing runs before the first step and nothing saves at the end of a job by itself.
7. The job `check` compares the whole event with the budget: the running time of the jobs of its run so far, the jobs of the newest run of `platform-static` for the same head and event, read from the API with the job's `actions: read`, and the longest measured other automatic work of the event.
   The other work is 13 s for a dispatch and the merge queue (the gate's dispatch) and 71 s for a push (the release pull request, the release source check and the release gate on `staging`).
   Where the run of `platform-static` cannot be read, its longest measured time counts, 111 s for a dispatch and 109 s for a push.
   It warns when that total passes 540 s, the budget less a margin of 60 s; it never fails or cancels a job, and a failed read of its own run's jobs leaves the comparison out.
8. No check is dropped, moved or added, and no limit changes: the `timeout-minutes` of every light job stays 10, a safety net against a hung job.
9. Running `static` inside the job `platform tests` with one setup is not done here; it is decided from the measurement below.

## Measurement

- The first light run at the head of this pull request is cold: its branch has no cache and `develop` has none yet.
  It measures what a miss costs, the work of today and the saves.
- A dispatch that restored nothing saves under its branch's own ref, which only that branch reads, so the next run on the branch is warm.
  That next run is the run of the next head of the branch, or a re-run of the first run on the same head.
- The figures go into `tests/platform/test_ci_budget.py`: the cold run as the longest measurement of each job of a pull request update in `INVENTORY`, and the warm run with its run beside it.
- After the merge, a pull request's run reads the caches of `develop`, so a run is cold only after a change of `pyproject.toml`, of the Python or of the runner image, and for the environment once a week.

## Consequences

- A warm run installs nothing new and checks only the modules mypy cannot take from its cache; the seconds it saves are measured as above, not assumed.
- A cold run costs the saves on top of today's work, a few seconds each.
- The warning of `check` fires only when the whole event nears the budget, which the longest measured update of 600 s does; it does not fire for an event that stays within 540 s.
- The caches take room in the repository's cache storage of GitHub, which drops the least recently used caches first; the caches of `develop` are read by every pull request and stay.
- `tests/platform/test_ci_budget.py` pins the steps of the caches, runs the key step for each event and branch and the step that uses the environment for each restored state, and runs the warning with a stub of the API.
  `tests/platform/test_ci_start_rule.py` pins the two actions of each light job.

## Alternatives

- A cache that a pull request writes and `develop` reads: a branch could then change what `develop` checks with; GitHub's scope and the keys forbid it.
- Restoring the environment by a prefix of an older week or an older `pyproject.toml`: pip keeps a satisfied older version, so the environment would drift without bound.
- Caching the whole Python of `setup-python` instead of a virtual environment: a restore that does not fit could not be undone within the job.
- Saving a pull request's copy of the caches on every run: it would upload what it restored from `develop` on most runs.
- A budget step that counts its own run alone against a share: it warned on every run.
