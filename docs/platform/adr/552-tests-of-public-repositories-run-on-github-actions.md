# ADR-552: Tests of public repositories run on GitHub Actions

Status: Accepted (2026-12-03)
Amended by the addendum of 2026-12-23: sections 1 and 2 are withdrawn, `test.run` serves public repositories too.
Superseded in part by [ADR-538](538-a-runner-is-only-hardware.md) (2026-12-03, rule E-62): with the last steps of P7 the session's guest makes both refusals and hands the runner the refusal code; the runner no longer reads the command or the working directory (§4a).
Until then this decision holds as written.
Extended by [ADR-817](817-ci-never-queues-for-hours.md) (2026-12-08): this repository's suites can be delegated to the platform CI (CI VMs of the CI controller, not work VMs); built switched off, switching on is the owner's decision.
Amended by [ADR-854](854-only-lean-checks-run-automatically.md) (2026-12-09): a push to `develop` no longer runs the platform shards, the guest tests or the legacy suite, and the Playwright suite of the web client no longer runs every night; the heavy suites run only on request (the label `CI` or a manual run).
Amended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) (2026-12-30): no workflow runs a heavy suite any more, so the shards, their jobs and the limits of these jobs in the section Consequences describe the state before it.

- [KONZEPT](../KONZEPT.md): [E-54](../KONZEPT.md#e-54)
- Deviates from DESIGN.md: no
- Summary: For a pull request in a public repository the platform starts no work VM for tests or A38.
  The runner refuses `test.run` (`repo_not_allowed`) and `workvm_exec` of `agent a38 run` (`params_invalid`) for a repository the task fetched as public, with one message that says what to do instead; the session rules say the same; the A38 guard of a public repository that opts in with `public_ci_on_github` needs no author local-CI report, while its GitHub checks stay required.
  Private repositories keep their tests in the work VMs.
  The rule holds for every organization.

The owner, 2026-12-03 (in the words of the person who passed it on): "Bei öffentlichen Repos laufen Tests und
CI-Prüfungen von PRs immer auf den Runnern von GitHub (GitHub Actions), nie auf Arbeits-VMs der Plattform.
Alles andere
wäre reine Verschwendung unserer Rechenleistung.
Für private Repos bleibt es bei den Arbeits-VMs, weil GitHub-Runner
dort Minuten kosten."
(Numbered after its pull request, `adr/README.md`.)

## Context

GitHub runs the workflows of a public repository on its own hosted runners without charge.
Sessions nevertheless ran the
tests of pull requests in public repositories in work VMs of the platform: `test.run`, and the A38 local CI report
(`agent a38 run`, ADR-080, `docs/a38.md`), which for a public repository repeats the same jobs its GitHub workflows run.
Every such run takes a work VM from the shared capacity (E-35, E-36) for a result GitHub delivers anyway.
For a private
repository GitHub's runners cost minutes, so there the work VM stays the place for tests.

## Decision

### 1. Where the rule is enforced

1. **`test.run`** (pre-check `workvm/op_prechecks.py`, `workvm/public_ci.py`): before any work VM is obtained, a run
   is refused `repo_not_allowed` when its command or working directory names `repos/<owner>/<name>` or
   `bundles/<owner>/<name>` (not inside a URL) of a repository the task fetched as public and none it fetched as
   private, or when it names none while every repository the task fetched is public (then it can only be for them,
   for example in a clone outside `/workspace`).
   A run that names a private repository is never refused, also when it
   installs a public one.
2. **A38 in the work VM** (`WorkVms.call`): a `workvm_exec` whose command runs the A38 local CI report
   (`agent a38 run`, also `python -m agent_cli.a38 run` and `python -m agent_cli[.main] a38 run`, as the command of
   any command of the shell line as a shell reads it, also behind assignments and wrappers such as `PYTHONPATH=src`,
   `timeout 1800`, `nohup`, `sudo` or `uv run`, and inside the command line of `bash -c`, `su -c` or `eval` - not a
   quoted argument of another command such as `grep -rn "agent a38 run" docs`) is the tool error `params_invalid` before any VM is used or started, by the same rule; its
   `--repository` alone decides, and `--public` is refused as well.
3. **Everything else in `workvm_exec` stays allowed**: building, trying things out and debugging a single test of a
   public repository.
   A command cannot be told apart reliably from a full suite (`pytest tests/x.py` is both), so a
   refusal of "the whole suite" would either miss suites or block the debugging this rule keeps allowed.
   The session
   rules forbid a full suite of a public repository in the work VM, and the tool description says the work VM's
   tests are for private repositories.
4. **Visibility**: the pre-checks of `github.checkout`, `github.bundle` and `github.merge_base` - every operation that
   fills `repos/` or `bundles/` - already read `GET /repos/{repo}`; they now keep `public` (GitHub's `private` is
   `false`) in the operation's pre-check data.
   The newest such operation of the task that succeeded decides.
   A
   repository the task never fetched through the platform, or fetched before this change, counts as not public: the
   rule never blocks a private repository by mistake.
5. **The message** of both refusals names the repository and tells the session to push the head, wait for the checks with `github.get_checks`, cite the result and read failed job logs with `github.get_job_logs`.
   The session may use `github.rerun` only where the repository permits it.
   In DFXswiss/agent a person starts any retry on the same head under the ten-minute automatic CI budget (ADR-1467 section 2).
   A38 needs no local CI report for a public repository.

The refusal reuses the existing codes (`repo_not_allowed` for the operation, `params_invalid` for the tool), so no
contract, hub or web change is needed: both already carry a message.

### 2. The session rules

`images/harness/RULES.md` gets the section "Tests of a public repository run on GitHub Actions": no `test.run` and no
`agent a38 run` for a public repository, the checks of the pull request are the evidence (a review verdict names the
check run as evidence of kind `url` or `note`), held runs of a pull request from a fork wait for the repository's
approval, and the work VM stays allowed for everything else.
The description of `test.run` and of the local CI report
say that they are for private repositories.

### 3. A38

A38 requires an author local-CI report also on a public repository (`docs/a38.md`); a session could no longer produce
one.
The trusted `.github/pr-guard.json` of a public repository therefore may set `"public_ci_on_github": true`; it
counts only together with an enabled `lifecycle` that names `required_workflows`
(`pr_guard_config.public_ci_on_github`), so the waiver never passes without a required GitHub check.
The guard then
waives the author-report gate of a public target with the reason `public repository`
(`a38_guard.PUBLIC_WAIVER`), like the markdown-only and guard-docs waivers:

- the repository's GitHub checks stay required for Ready (the waiver never holds Ready through red CI);
- the review gate is unchanged, and held runs of a fork pull request are approved only after it passed;
- a deployment environment is never released through this waiver (an environment may hold secrets);
- only the trusted default-branch file counts.
  Without the key, or for a private target, the gate is unchanged.

The key is opt-in, so every adopter that has not set it keeps its gate, and no existing configuration changes meaning.
A guard refuses a configuration key it does not know: an adopter can set the key only once its guard workflow is pinned
to a revision that contains this change, and the guard of the default branch checks a proposed `.github/pr-guard.json`
with its own loader.
This repository therefore does it in two reviewed changes after the merge, the pin first, then
the key: the first moves the pin of `.github/workflows/a38-guard.yml` to `4893350b5f6317a3f04a7a2607b44e03187acc10`
and passes `attribution_patterns` from the Actions variable `A38_ATTRIBUTION_PATTERNS`, which every revision with this
change requires. #935 (task 01a25f9c, 11 December) changed only the docs and tests; the workflow change followed on
12 December in its own pull request, which a maintainer with the workflows permission opened, and it needs the variable
set before its merge; the second sets `public_ci_on_github`.
Until the key is set, today's A38
rules apply here, and the author report keeps enforcing `platform-static`.
`platform-runner` (`combine`) is already
required for Ready of every pull request into `develop`
next to `test` (`pytest`), which every pull request requires: `test` in `lifecycle.required_workflows`,
`platform-runner` in `lifecycle.conditional_workflows` for the target branch `develop` (the only one it runs for), and
both checks in `required_checks` of `.github/pr-guard.json` (since 4 December, Consequences).
`platform-static` and `platform-web` run only for changes of their paths and so cannot be required workflows of
every pull request: a required workflow that a path filter skips would hold every other pull request in draft; they
stay GitHub checks of the pull requests they concern, and `develop` runs them on every push.
Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `platform-static` runs for every change now and is a required workflow of every pull request into `develop`.
It is required by the platform's merges (`lifecycle` of `.github/pr-guard.json`), not by GitHub: since the correction of ADR-1921 of 2026-12-21 (owner order) no ruleset of `develop` requires a status check.
The guard already
reconciles when any of these workflows completes (`workflow_run`).

After a reviewed change moved the pin of its guard workflow to `a38-guard@4893350b` (#1025, 12 December), this
repository sets `"public_ci_on_github": true` in its trusted `.github/pr-guard.json` (12 December, after #954 had
removed it until the pin moved); its pull requests need no author report, and their GitHub checks stay the Ready gate.

## Consequences

- No work VM runs tests or A38 for a public repository; the capacity stays for private repositories and sessions.
- A public repository needs GitHub workflows that cover its tests, run on GitHub-hosted runners and finish quickly; a
  repository whose Actions are off gets no test evidence until they are on.
- This repository runs its suites on pull requests to `develop` in parallel shards (`scripts/pytest_shard.py`): four
  legacy shards, the platform shards with the PostgreSQL server of the hub tests, the guest tests, the static gate and
  the quick web checks.
  A shard takes whole test files, dealt out by their measured seconds (the committed
  table, the directory `tests/platform/shard_seconds/` with one file `<test file without .py>.json` per test file,
  the longest file first to the shard with the fewest seconds; a hash of the
  path balanced only the number of files, and on 8 December six of twelve shards of a push ran out of time).
  Since the shards run two workers, a platform test file above `SHARD_SECONDS` goes in pieces of its tests to several
  shards instead (`PYTEST_SHARD_SPLIT`, below).
  Even
  balanced, twelve shards held about 445 s of tests each on GitHub's runners, more than the about 390 s the 9-minute
  job leaves after its setup.
  GitHub's runners also differ in speed: on 9 December they took between about 0.48 and
  0.745 s per measured worker-second, and nine of nineteen shards of 675 worker-seconds ran out.
  On 14 December they took about 0.87 to 1.0 s, and thirty-three of thirty-nine shards of 484 worker-seconds ran out
  (run 49291998056), most of them past 95 % of their tests, after 87 to 144 s of setup.
  The platform suite
  therefore runs in the fewest shards that keep each within 360 measured worker-seconds of four workers, about 360 s
  on the slowest runner seen, 504 s with the longest setup seen and 7 % below the 9 minutes (`SHARD_SECONDS` of
  `scripts/affected_tests.py`).
  Since the release suites of staging 43e2a805 (run 51277376431), where four workers beside the PostgreSQL service
  pushed hub statements past their 100 ms budget, a shard runs two workers (`SHARD_WORKERS`) and holds 180
  worker-seconds, the same 90 per worker, so it takes no longer.
  The job `plan` computes that count from the committed table on every run, for the whole suite as for a pull request's
  selection, a file the table lacks at the shard plugin's default of 12 s, so a new test file raises the count instead
  of crowding the shards (`whole_suite_shards`).
  A count pinned in the code goes stale as test files are added: on 14 December twenty-eight shards no longer held the
  suite, and all of them ran out of time.
  The count is capped at `MAX_SHARDS` (256, the jobs GitHub allows in one matrix; 128 while a shard ran four workers, then
  192 until the suite outgrew it); a suite that needs more runs in 256 shards, and the log of `plan` says so.
  A test file that alone holds more than `SHARD_SECONDS` runs in pieces of its tests: `ceil(seconds / SHARD_SECONDS)`
  pieces of equal seconds, placed like files, each shard of a piece keeping every n-th test of the file in collection
  order (`PYTEST_SHARD_SPLIT` of the job `runner`, `deal` of `scripts/pytest_shard.py`), so no shard holds more than
  `SHARD_SECONDS`, 90 per worker; the log of `plan` names the file, since each piece pays its module fixtures.
  So that the plan counts with every accepted value, the table and the reports hold at most 86,400 seconds per file
  (`MAX_SECONDS`), `PYTEST_SHARD_SPLIT` is at least 1 second and a file has at most 999 pieces, the most shards
  `PYTEST_SHARD` names.
  Until the shards ran two workers such a file ran whole in a shard of its own; with two workers it would have given
  each worker up to 151 worker-seconds (`hub/backup/test_restore.py`, 302.3).
  Every test
  job has at most 9 minutes (the legacy shards and `timing` at most 7), the
  `scope` jobs before the shards at most 3 and the jobs after them at most 2, so every job stays under ten minutes.
  Changed by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md): these jobs are removed, and their limits with them.
  Waiting for a runner is not bounded
  by a time limit: a full run of one head starts about 15 jobs besides the platform shards (2 `review 1` jobs, 2 scope
  jobs, `plan`, guest, combine, 4 legacy shards, timing, pytest, static, web), and GitHub runs at most as
  many jobs of an organization at the same time as its plan allows (GitHub's usage limits name, for standard runners,
  for example 20 on Free and 60 on Team).
  Several heads at once therefore queue on a small plan; the run then takes
  longer than ten minutes although no job does.
  The shard counts are the lever: fewer shards mean fewer parallel jobs
  and longer jobs.
  Since #621 a pull request that changes code runs only the platform shards its selection needs (job
  `plan`, `scripts/ci_plan.py`, at most 4 minutes) and the guest tests only when the selection names them; a manual run (ADR-854:
  a push to `develop` no longer starts the suite) runs every platform shard the whole suite needs and the guest tests.
  The Playwright suite of the web client takes far
  longer than ten minutes in one job, and its global
  teardown needs all of its browser coverage at once, so it runs every night on `develop` and by hand
  (`platform-web-e2e.yml`), never on a pull request or a push.
- On 4 December this repository took 18 of the organization's 20 concurrent jobs (Free plan) and blocked app and
  wallet-api.
  Since then a pull request starts only the jobs that decide something about it (07-testing.md section 8):
  path filters for the static and web gates; the platform suite for every pull request into `develop`, drafts included, because
  its `combine` is required for their Ready (the guard's own ready event would start no run), but for Markdown files alone only
  one job with the top-level tests of `tests/platform` and the test files that name a changed file (at most 15, and no
  product module, test helper or `conftest.py` naming it, else the code path, which since #621 runs the tests the change touches); the legacy suite only when a legacy file, `scripts/pytest_shard.py`, a
  platform file the legacy run loads (`tests/platform/conftest.py` and its imports) or a workflow file changed.
  `develop`
  runs everything, and in every test workflow a newer push to the same branch, `develop` included, cancels the older
  run, because only the newest state counts (on 5 December six legacy runs of `develop` ran at once).
  The guard keeps at most one waiting run per pull request at the level of its workflow.
  A fork's
  pull request runs the required workflows on GitHub-hosted runners with a read-only token and no secret; a run GitHub
  holds for approval is approved by the guard only after its review gate.
- A session whose task fetched only public repositories cannot use `test.run` for an unrelated scratch check; the
  message explains it, and `workvm_exec` stays available.
- The logs of a GitHub Actions job and the re-run of a run need a sign-in at GitHub, so at first a person had to read a
  failed job's log and re-run a run by hand (the owner, 2026-12-04).
  Two operations close that gap for every public
  repository (`contracts/changes/ADR-552-actions.md`, 03-api.md section 9): `github.get_job_logs` (class `read`) reads
  the failed jobs of one run, or of the newest runs of a pull request's head or of a ref, with the token of the task's
  GitHub identity and gives each with the excerpts of its log around the places of failure (`github.joblogs`: error
  annotations, tracebacks, failed tests, the lines before an exit code or a time limit), bounded per job and in all;
  `github.rerun` (class `write`) re-runs the failed jobs (or every job) of a finished run, only of a pull request the
  task opened or found with `github.create_pull_request`: the run's head repository is the pull request's and its head
  branch or head commit is the pull request's (so also an earlier run of that branch), each compared only when both
  sides name one - checked against the pull request at GitHub, never against the run's own list of pull requests -
  and is `rights_denied` otherwise or while the run still runs.
  [ADR-3800](3800-re-run-of-workflow-runs-in-every-repository.md) amends this: outside the repositories the hub coordinates a session re-runs a run of any branch of the repository itself that is no release, and the hub decides it.
  Both reuse the existing error codes; a GitHub App connection needs the repository permission Actions (read for the
  logs, read and write for a re-run), an OAuth connection (scope `repo`) has both.
  The session rules and the refusal
  message of section 1 name both operations.

## Addendum (2026-12-12): this repository runs no guard workflow any more (ADR-871 phase 3)

[ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) phase 3 removes `.github/workflows/a38-guard.yml` and
`.github/workflows/a38-pr-event.yml` from this repository; the approval gate of agent.dfx.swiss judges A38 for it with
the guard's own code in-process.
The first of the two steps above, moving the pin of that workflow to `4893350b`, was
done on 12 December and ends with that workflow: no pinned guard revision of this repository is left.
The guard code that reads this repository's
trusted `.github/pr-guard.json` is the code of the gate's environment, read from the tip of `develop`, so a reviewed
change of `.github/pr-guard.json` that sets `public_ci_on_github` takes effect once the code of that environment knows
the key; nothing else waits for it.
The adopters that still run the guard keep the two steps above.
The sentences
above about `test` and `platform-runner` among the required workflows of `.github/pr-guard.json` were stale before
this addendum: its `lifecycle` names `platform-pr-check` alone, which auto-merge (ADR-695) requires.
Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `lifecycle` names `platform-pr-check` and `platform-static`, and the gate dispatches `platform-static` for every change, so it is a required workflow of every pull request into `develop`.
Since the correction of ADR-1921 of 2026-12-21 (owner order) that holds for the platform's merges only: no ruleset of `develop` requires a status check, and GitHub does not block a person's merge by hand on it.

## Addendum 2026-12-12: the excerpts reach the session only

The owner's decision of 2026-12-12, verbatim: "agent hub soll keine code kopieren speichern, das macht git" (ADR-111 addendum 2026-12-12).
Log excerpts hold source lines.
The `operation.result` event of `github.get_job_logs` keeps the runs and each failed job's steps, conclusion, `log`,
`cut` and `excerpt_count` - never the excerpts, which the session gets with its answer from the device that ran the
operation.

## Addendum 2026-12-23: test.run serves public repositories too

A session's own tests, lint and formatting checks of a public repository run in a test VM of `test.run`, never in the work VM.

The ban left a session no place for its own checks of a public repository but its work VM or a run on GitHub that starts only after Review 1.
A formatting error in this repository therefore showed late, and its correction needed another round.

- Section 1 is withdrawn: the runner refuses neither `test.run` nor `agent a38 run` because a repository is public, and the pre-checks of `github.checkout`, `github.bundle` and `github.merge_base` no longer record `public`.
- The exception of [ADR-1594](1594-agent-tests-run-in-test-vms.md) for public repositories is withdrawn with it: a `workvm_exec` of a test program is refused and names `test.run`, whatever the repository's visibility.
- `agent a38 run` belongs in a test VM of `test.run` like every other test run.
- Section 2 is replaced: the harness rules send every test, lint and formatting check of a session to `test.run`.
- Unchanged: the required checks of a public repository's pull request run on GitHub Actions and stay the evidence, section 3 (the waiver of the local CI report), and the hold of the full suite before Review 1 ([ADR-655](655-full-suite-after-review-1.md)).
- A test run of a public repository may execute code of a pull request from a fork.
  It runs in the same fresh VM as every other test run: the VM is deleted after it and holds no platform credential, except the vault items a run names.
- An older runner keeps the old behaviour until its device is updated (`runner_raises/PR-2265.json`).
