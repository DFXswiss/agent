# ADR-957: Fewer CI runs per head: the release pull requests take the push results, the guard follows only the runs it reads, one canceller run per push

Status: Accepted (2026-12-11; the addendum on the light runs of older heads of develop 2026-12-28); amends [ADR-902](902-no-ci-before-review-1.md) (section 1 points 1, 3 and 4: the light
workflows' release trigger, the cancellers and the guard's `workflow_run`)
Amended by [ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md): `platform-pr-check` also runs on the merge queue of develop (`merge_group`), and the canceller leaves out the merge queue's `gh-readonly-queue/**`.
Amended by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `platform-static` also runs on the merge queue of develop (`merge_group`).
By the owner's correction of ADR-1921 the merge queue of develop is not applied, so no `merge_group` run starts.
Amended by the addendum "A push to develop, staging or main starts no canceller run" below: the canceller's push trigger also leaves out exactly `develop`, `staging` and `main`.
Amended by the addendum "No canceller run on a release commit" below: the push trigger runs only for a push that changes a file, and the close of a pull request into `staging` or `main` starts no run.
Amended by the addendum "Every head of develop gets its light result" below: the commit status `light checks of develop` shows whether the light run of a head of `develop` ended.
Amended by the addendum "A newer head of develop cancels the light runs of older heads" below (a decision of the owner), which supersedes the concurrency group per head of the addendum before it.
Amended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md): the links of the heavy suites are removed from the canceller's chain.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: The light workflows `platform-static` and `platform-pr-check` have no `pull_request` trigger any more: a release pull request (`develop` -> `staging`, `staging` -> `main`) takes the result of the push run of its head's commit, the tip of `develop` or `staging`, which runs anyway;
  its required check `check` is that run's. The guard's `workflow_run` takes a successful light push run of `develop` or `staging` as a release head's run and ignores every completed run of `main` (`branches-ignore`; a back-merge pull request from `main` is reconciled by its comments and the schedule).
  The six canceller workflows become one, `ci-cancel.yml`, with one job per target in the target's concurrency group; each job only calls `ci-cancel-nothing.yml`, whose one job is skipped, so a push or a close starts one run without a runner instead of four or six.
  No gate becomes weaker, and no check name changes.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, on the runs of one head: "ja räume das auf" (reduce the runs without weakening any gate).
Measured on the release pull request #941 (head `8195e159`, the tip of `develop`): 20 workflow runs, of which two do a
real check.

- `platform-static` and `platform-pr-check` ran twice for the identical commit: on `push` of `develop` and on
  `pull_request` of #941.
- `dfx pr guard` ran nine times on `workflow_run`: six skipped (the push runs of the light workflows and the completions
  of the older head's cancelled runs), two successful and one cancelled (a waiting run replaced in the pull request's
  group).
- `ci cancel platform-runner`, `ci cancel platform-web`, `ci cancel platform-web-e2e` and `ci cancel test`: four runs,
  all skipped, only to enter the groups of the heavy suites on `develop`.

Measured on the feature pull request #911 (branch `telegram-forwarded-messages`): every push started six skipped
canceller runs, and each reviewed head added two dispatched light runs, the gate's run, the guard's run of the Review 1
comment and two guard runs of the light completions.

## Decision

1. **The release pull requests take the push results.**
   `platform-static.yml` and `platform-pr-check.yml` run on
   `push` to `develop`, `staging` and `main` and on the gate's dispatch, nothing else; both also run on the merge queue of develop (`merge_group`, ADR-1458; `platform-static.yml` since ADR-1921).
   That trigger is dormant: by the owner's correction of ADR-1921 no merge queue of develop is applied.
   A release pull request's head is
   the tip of `develop` or `staging`, and every commit there is pushed, so the push run of exactly that commit exists;
   its check runs (`static`, `check`) belong to the commit, which is the head the pull request shows.
   The job condition
   and the fail-closed first step drop their `pull_request` branch, and `pull_request` is no trigger any more; the tests
   pin the triggers, because an added trigger would skip the job, not fail it.
2. **The guard follows only the runs it reads.**
   Its `workflow_run` keeps the workflows `a38 pr event`,
   `platform-pr-check` and `platform-static`, now with `branches-ignore: [main]`: `main` is the head of no release pull
   request, so a completed run of `main` starts no guard run at all.
   The job condition already skipped the push runs of
   `main` and the `pull_request` runs whose head is `main`; only a light run dispatched by hand on `main` started the
   guard before and no longer does, so a back-merge pull request from `main` (`CONTRIBUTING.md`) is reconciled by its
   comments and the schedule.
   Its job condition and concurrency expression take a
   successful run of event `pull_request` (the signal) or `push` (a light push run) whose head is `develop` or
   `staging` of this repository as a release head's run, and a completed run of event `workflow_dispatch` (the light
   runs after Review 1), as before; a cancelled or skipped run and a failed release head's run start no guard job.
3. **One canceller run per push.**
   `ci-cancel.yml` runs on a push to every branch but exactly `develop`, `staging`, `main` and the merge queue's `gh-readonly-queue/**` (ADR-1458; addendum "A push to develop, staging or main starts no canceller run" below), on no tag, and on the close of a pull request.
   It has no workflow-level group; its job `<target>` (`platform-static`, `platform-pr-check`, `test`,
   `platform-runner`, `platform-web`, `platform-web-e2e`) has the job-level group of its target, exactly the group the
   six canceller workflows had, with `cancel-in-progress: true`, and only calls `ci-cancel-nothing.yml`.
   A job-level
   group shares its names with the workflow-level groups, so the job cancels the target's running or waiting run on that
   branch.
   A job that calls a workflow runs on no runner itself, and the one job of `ci-cancel-nothing.yml` is skipped
   by `if: false`.
   A push to `develop`, `staging` or `main` starts no canceller run (addendum of that name below), so no job cancels the push
   runs of these branches, which are the light checks and the release pull requests' results, and a heavy suite a
   person started on one of these branches runs to its end and reports on the commit it started on.
4. **Why not `concurrency` inside the targets.**
   A target workflow with its own `push` and `closed` triggers would
   create a run with skipped jobs on every push, and a skipped job's check run carries the job's name (`static`,
   `check`, `pytest`) and counts as passed: a feature branch's push would report the required `check` as green without
   any check.
   The canceller's jobs carry only the names `cancel older runs (<target>)` and
   `cancel older runs (<target>) / nothing to run`.

- Runs per head: Release pull request (a push to `develop` that moves #941's head)
  - Before: 16 (push: 2 light, `Auto Release PR`, 4 cancellers; pull request: 2 light, `a38 pr event`, `release source branch`; guard: 5, 2 of them skipped)
  - After: 9 (push: 2 light, `Auto Release PR`, 1 canceller; pull request: `a38 pr event`, `release source branch`; guard: 3)
- Runs per head: Ordinary pull request, one head reviewed (push, Review 1 comment, dispatched light checks)
  - Before: 12 (6 cancellers, gate, guard of the comment, 2 light, 2 guard)
  - After: 7 (1 canceller, gate, guard of the comment, 2 light, 2 guard)
- Runs per head: A push to a feature branch before Review 1
  - Before: 6 cancellers
  - After: 1 canceller

The measured 20 on #941 also hold the guard runs of the older head's cancelled push runs; those completions stay (a
`workflow_run` filter cannot see a conclusion), each with a skipped guard job.

## Why no gate becomes weaker

- **The required check of a release pull request reports on its head.**
  The lifecycle reads every run of the head's
  commit, whatever its event (`ci_state`: `_runs(..., event=None)`, in the guard revision this repository pins as well),
  and branch protection matches a required check by its name on the head commit.
  The push run of `develop` or
  `staging` produces `check` and `static` on exactly that commit.
- **No skipped light job.**
  A light job runs for every event it has (a push of a long-lived branch, a dispatch, a run of the merge queue of develop, ADR-1458; `platform-static` since ADR-1921); a push
  of a case variant (`Develop`) fails in the first step.
  No other event is a trigger, and the tests pin the triggers:
  an added trigger would skip the job, not fail it.
  A skipped job counts as passed, so nothing here relies on a skip.
- **Stricter for a pull request into `staging` or `main` that is no release pull request.**
  Before, the light workflows
  started a `pull_request` run for it whose job was skipped, which reported `check` as passed.
  Now such a pull request
  gets no light run of its own (its head carries a `check` only when that commit was once pushed as the tip of
  `develop`, `staging` or `main`, and then a real one); `release source branch` fails it and blocks it, unchanged.

One limit is decided, not avoided: **the merged tree of a release pull request is light-checked only after the merge.**
A `pull_request` run checked GitHub's merge commit of head and base; the push run checks the head.
In the release path
the base holds nothing the head lacks (`scripts/release-ancestry.sh` refuses it into `main`; into `staging` only a
reviewed repair adds such a commit), so both trees are the same.
Only after such a repair of `staging` does the merged
tree differ from the head, and then lint, types and the JSON check run on it with the push run of `staging` right after
the merge, before the next release pull request `staging` -> `main` can pass.
- **The cancel rule stays.**
  Each target keeps exactly its group, one per target: a heavy suite a person started is cancelled only by a newer
  commit of its feature branch or the close of that branch's pull request, or by a newer manual run of the same suite
  on that branch, never by the start of another suite or of a light check.

## Consequences

- A release pull request with a merge conflict still gets its light checks: they are the push runs of its head.
  `a38 pr event` and `release source branch` keep the conflict limit of ADR-902 section 1 point 3.
- The guard runs once per successful light push run of `develop` or `staging`, also while no release pull request is
  open; such a run finds no open pull request and ends in seconds (`_reconcile_workflow_run`).
- A branch created before this change carries the six old cancellers until it takes `develop`; their groups are the
  same, so they keep cancelling.
  The close of its pull request runs the canceller of the merge commit.
  Their six paths
  stay in `ignored_workflows` of `.github/pr-guard.json` until no such branch is left, so a run of them on such a
  branch's head never counts as its CI.
  A deleted canceller may leave the list at once: the hub leaves out a skipped run of a workflow the base no longer has ([ADR-695](695-auto-merge-per-task-and-pull-request.md), its addendum on such runs).
  A repository that still runs the guard itself keeps the paths listed, since the guard reads only the list.
- Verified on GitHub in the pull request of this ADR: the gate dispatched `platform-static` (run 48825246002) for its
  head, and the push of the next commit started one canceller run (48825388287), which cancelled that running
  `platform-static` run after 50 seconds: the job-level group of a job that calls a workflow cancels the workflow-level
  run of the same group name.
  The push runs of a feature branch before that each started one canceller run of six
  skipped caller jobs, in one or two seconds and without a runner (48822352982).

## Addendum: this repository's guard workflow is gone (ADR-871 phase 3)

[ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) phase 3 deletes `.github/workflows/a38-guard.yml` and
`.github/workflows/a38-pr-event.yml` from this repository; the approval gate of agent.dfx.swiss judges A38 for it.
The
guard's rule in the Summary, point 2 above, the guard runs in the table and the guard sentences of the Consequences
described that workflow and no longer apply here: no completed run of this repository starts a guard run, and on a
release pull request `release source branch` is the only `pull_request` run that takes a runner.
The first reason of
"Why no gate becomes weaker" named the guard's lifecycle, which this repository no longer runs or pins; here the push
run of the head's commit is read by branch protection, which matches the required check by its name on that commit,
and by the approval gate; auto-merge merges no release pull request (ADR-695).
In the Consequences, the conflict limit
of `a38 pr event` and the reason for keeping the six old canceller paths in `ignored_workflows` (a guard that no
longer runs here) no longer apply either.
Points 1, 3 and 4 stand unchanged.
The consumer example
`examples/a38-guard.yml`, which the other repositories of the rule install, keeps taking the signal's `pull_request`
run alone and has no `branches-ignore`; an adopter that wants point 2 adapts its own copy.

## Addendum: a push to develop, staging or main spares the heavy suites

The heavy suites' canceller jobs (`test`, `platform-runner`, `platform-web`, `platform-web-e2e`) take the key of the
light jobs: a push to `develop`, `staging` or `main` joins no group of a target (since the addendum "A push to develop, staging or main starts no canceller run" such a push
starts no canceller run at all).
A heavy suite a person started by hand on one of these branches was cancelled by the next commit of that branch, since
the canceller of that push joined the suite's workflow-level group `<suite>-<ref>`.
On `develop` the hand-started `test`, `platform-runner`, `platform-web` and `platform-web-e2e` of `3acbeaef` ended
cancelled when `b6033432` was pushed minutes later, while `platform-guest-linux`, which has no canceller job, passed.
Many tasks merge into `develop`, so a suite there rarely outlived the next merge.
Now such a run goes on to its end and reports on the commit it started on; the push made it stale, and the new head
needs its own run.
A push of a feature branch and the close of a pull request cancel as before, and a newer manual run of the same suite
on the same branch still cancels the older one through the suite's own group with `cancel-in-progress: true`.
No gate becomes weaker: the release gate reads only the runs of the head's commit (`head_sha`), so a stale run never
counts for a newer head.

## Addendum: a push to develop, staging or main starts no canceller run

The push trigger of `ci-cancel.yml` is `branches: ["**", "!develop", "!staging", "!main", "!gh-readonly-queue/**"]`.
Before, a push to `develop`, `staging` or `main` started one canceller run whose six jobs each took a group of their own, keyed by the run's ID, so they cancelled nothing.
That run still put six `cancel older runs (<target>)` checks with a skipped `nothing to run` job on every release push, next to the light checks of the commit the release pull requests read.
Now such a push starts no canceller run, so the commit shows no cancel check.
The exclusion names the three branches exactly: a branch such as `develop/x`, `fix/main` or `main-hotfix` is a feature branch and its push still cancels.
`**` takes nested names (`fix/a/b`); the merge queue's branches stay out as ADR-1458 decided.
A filter of branches alone starts no run for a tag push, as before.
The push-only guard in each job's group is gone, since no push it guarded reaches the canceller any more: every job's group is `<target>-` plus the key of the close, which is the pushed ref for a push.
Nothing else changes.
The close of a pull request cancels as before: a feature branch of this repository by `refs/heads/<head_ref>`, a release, fork or back-merge pull request by its own `refs/pull/<n>/merge`, so a close never joins the push group of develop, staging or main.
The six groups stay one per target, a heavy suite a person started on develop, staging or main runs to its end, and a newer manual run of the same suite still replaces the older one through the suite's own group.
New pushes on develop, staging and main cancel the older light runs of their branch through the light workflow's own group (for develop: addendum "A newer head of develop cancels the light runs of older heads").
No job name is a required check, and the merge queue keeps its run of `check`.
No merge queue of develop is applied by the owner's correction of ADR-1921, so that run does not start.
The release pull request's light checks remain the push runs of its head, which no canceller touched before either.
`tests/platform/test_ci_start_rule.py` pins the trigger, models GitHub's push filter (the last matching pattern decides, `*` stops at `/`, a filter of branches alone takes no tag) and checks which refs start a canceller run.

## Addendum: no canceller run on a release commit

### Context

The exclusion above still let the six cancel checks onto release pull requests.
A workflow run's check runs land on the commit the run ran for (its `head_sha`), and a job skipped by `if` is still a check run there, so no job condition hides them.
Release pull request #1537 (`develop -> staging`, head `5518400`, the squash commit of #1530) carried four sets of the six skipped `cancel older runs (<target>) / nothing to run` checks, for example run 50164700882 of a push to `fix/agent-parity-github-pull-screen`.
Each came from the creation of a feature branch at the tip of `develop`: GitHub runs the push workflows of a new branch on the commit it points at, and `ci-cancel.yml` matched every feature branch.
The same happened at `33315c9` and `191b1ac`, the tips of `develop` before it.
It does not matter who creates the branch: the platform's `github.create_branch`, `git push origin develop:<branch>` or the branch button of GitHub's web page.

What else puts a canceller run on a commit (observed on GitHub in the runs named here):

- The close of a pull request runs on the pull request's head commit, also when it was merged, not on the merge commit on its base: the close of #1498 (merged as `33315c9`) ran on its head `8c75672` (run 50168044018).
  For a feature pull request that commit is the branch's own; for a release pull request it is the tip of `develop` or `staging`, the head of the release pull request itself.
- A push of new commits runs on its newest commit, which no release pull request has as its head.

### Options considered

1. `pull_request` (`opened`, `synchronize`, `reopened`) instead of `push`.
   Its runs also land on the pull request's head commit, not on the synthetic merge commit.
   GitHub starts no `pull_request` run while a pull request has a merge conflict (`RELEASE_CONFLICT_RULE` in `tests/platform/test_ci_start_rule.py`), and none before a pull request exists, so a newer commit of a branch in conflict or without a pull request would cancel nothing.
   The `branches` filter of `pull_request` names the base only, so a back-merge pull request whose head is `main` would get the checks on each new commit.
   Rejected: it loses coverage and adds a new place for the checks.
2. `pull_request_target`: the rule of this repository forbids it (`FORBIDDEN_EVENTS`; `docs/a38-guard.md`, "Installation without pull_request_target"), since allowing it on a public repository allows a write token for every such workflow.
   Rejected.
3. A schedule, `workflow_run`, `create` or `delete` canceller: such runs land on the tip of the default branch, `develop`, which is the head of the release pull request.
   Rejected.
4. A path filter on the push trigger (chosen).

### Decision

- The push trigger keeps its branches and gets `paths: ["**", ".*", ".*/**", "**/.*", "**/.*/**"]`, which matches every file, dot files included.
  With a path filter GitHub starts a push run only when the push changes at least one file.
  The creation of a branch at an existing commit changes none, so it starts no run, whoever creates the branch and at whatever commit.
  A push with new commits changes files and runs on its newest commit, as before: the six groups, their keys and the cancellation of a branch's older runs are unchanged, also before a pull request exists, while it has a merge conflict, and for a branch whose pull request comes from a fork.
- The close trigger gets `branches-ignore: [staging, main]`, so the close of a pull request into a release base starts no run.
  Every pull request into `staging` or `main` so far was a release pull request of the bot (heads `develop` or `staging`).
  Its close keyed its own `refs/pull/<n>/merge`, and no light workflow or heavy suite runs in such a group (they run on `push` of the long-lived branches, `workflow_dispatch`, `merge_group` and, for a heavy suite, `workflow_call` of the release suites on the push to `staging` only), so that close cancelled nothing.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): `release suites` is removed, and `heavy-results.yml` calls the suites instead, also in no such group.
  The close of every other pull request, feature, fork or back-merge, cancels as before.

### What a push without a changed file no longer does

A push that changes no file - an empty commit pushed onto an existing branch, or a forced push to a commit with the same tree - starts no canceller run, so it no longer cancels the older runs of its branch at once.
Such a push changes nothing a run tests.
The older run continues until it ends or a cancellation event applies to its group.
The guard reads only the checks of the current head.
The signed empty initial commit of a new task branch is one of these pushes; nothing runs on a new branch yet, so nothing is lost there.

### What stays

A push that moves an existing feature branch to a commit that is or becomes a release head - a fast-forward of a branch without commits of its own to the tip of `develop`, or a forced reset to it - changes files and runs on that commit.
No trigger of GitHub can tell such a push apart; it is rare and needs a person to move a branch onto `develop` on purpose.
The checks already on a commit stay there; the change prevents new ones.
GitHub documents that a workflow with a path filter does not run when a push changes no file; that the creation of a branch without a new commit is such a push is GitHub's observed behaviour (confirmed on this repository by the pull request of this addendum, below), not a sentence of the documentation, so `tests/platform/test_ci_start_rule.py` pins the filter and models it.

### Verification

The pull request of this addendum checked it on GitHub (its text names the runs, commits and probe branches):

- The push of its commit that changed files started a canceller run.
- The push of an empty commit on top started none.
- A probe branch created at that empty commit started none; that alone proves little, since the commit changes no file against its parent.
- The decisive probe: a branch created at an existing commit of the pull request that changes six files against its parent and carries the filter started no run either, while the pushes of other branches kept starting theirs.
  So GitHub compares a new branch without a new commit as no change at all, not the commit with its parent.
`tests/platform/test_ci_start_rule.py` pins both triggers, models GitHub's path filter (a run only when a changed file matches; a new branch without a new commit and an empty commit change none) and checks which pushes and closes start a canceller run.

## Addendum: one canceller row

### Context

The owner saw on #2501 that a running test run was only the word `pending` with a cut-off name, buried above six skipped rows `ci cancel / cancel older runs (<target>) / nothing to run`.
Each of the six jobs of `ci-cancel.yml` called `ci-cancel-nothing.yml`, and GitHub lists every called job, also a skipped one, as a check of the head.

### Options considered

- The hub cancels the older runs itself: it already plans `ci_cancel` intents, but only in shadow, its writer for this organization is not set up, and its operation scope for DFXswiss/agent may only dispatch; the cancellation would also depend on the reader's polling and miss a branch without a pull request.
- One job that cancels through the API (`gh run cancel`): one row, but it takes a runner on every push of a feature branch, which ADR-902 forbids before Review 1.
- One chain of called workflows, each holding one target's group: one row, no runner and the same groups.

### Decision

`ci-cancel.yml` keeps its triggers and starts one chain: its one job `cancel older runs` calls `ci-cancel-test.yml`.
Each link `ci-cancel-<target>.yml` holds the concurrency group of its target with the same key and `cancel-in-progress: true` and calls the next link, in the order test, platform-runner, platform-web, platform-web-e2e, platform-static, platform-pr-check, then `ci-cancel-nothing.yml`.
A job that calls a workflow lists no check of its own, so a head shows one skipped row: `cancel older runs / test / platform-runner / platform-web / platform-web-e2e / platform-static / platform-pr-check / nothing to run`.
GitHub nests at most ten workflows; the chain uses eight.
The heavy suites come first: a light run the hub dispatches in the seconds the chain runs cancels the link that holds its group and the links after it, and its own group cancels the older light run.
The groups, their keys and what a push or a close cancels are unchanged.

### Verification

- The push of #2526 at 1bc6fda0 listed exactly the one skipped row above as the head's only check run.
- No push of #2526 met a running light check before the merge, by the owner's decision; the first real case after the merge proved the cancelling on #2481.
  The push of 19730dea1 started the canceller run 51585717987, which listed the one skipped row above as its head's only check run.
  Both dispatched runs of the older head a80f9723b, platform-static 51585450999 and platform-pr-check 51585447430, ended `cancelled`, and their commit statuses turned to `error`.
  The workflow files of that older head came from before #2526, so its statuses read the fixed word `cancelled`; the new texts show only on a head that contains #2526.
- A light run dispatched for a head is not cancelled by the chain of that head's push when the chain has ended before the dispatch.
  The chain takes seconds: the canceller run of #2775 at 4a30657d and the six canceller runs of #2908 took between 1 s and 9 s from start to end, most of them 1 s or 2 s.
  Those runs went through the chain of eight links described above; since [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) it holds the two light workflows alone and has fewer links to pass.
  A session cannot dispatch the light runs: the hub refuses it (`light_not_coordinated`) while the switch `coordinator_light_on_push` is off, as it is in every environment.
  For a head that needs a new Review 1 the light runs start only after that record, so minutes lie between the push and the dispatch.
  The push of #2775 at 4a30657d started the canceller run 51940174443, which took 3 s and listed the one skipped row above; the light run of that head, platform-pr-check 51945072520, was dispatched later and ended `success`.
- Two cases start the light runs seconds after the push also with that switch off, through the hub's own dispatch pass (`agent_hub.prflow`):
  - A head whose own commits only take the base branch in, or only add, change or remove CSV files such as the rows of the heavy runs, keeps its reviews ([ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md), [ADR-3588](3588-csv-files-are-no-change-and-a-markdown-conflict-keeps-the-reviews.md)), and the hub's reader carries the record within seconds.
  - A later push of a pull request that no task leads gets its light runs without a Review 1 (`agent_hub.prflow.unled`); it counts as unled only some minutes after its opening (`SETTLE`).
  The dispatch pass runs every 30 s and the chain takes 1 s to 9 s, so the two meet rarely, but they can: a dispatch that comes before the link of its group has started is cancelled by that link, as the limit below says.
  No second start follows by itself in this repository: the hub counts such a run as red, gives it no re-run because a newer run cancelled it and because it retries no red light run here (`agent_hub.coordinator.light.manual_retry`, ADR-1467), and drops the fix for a pull request no task leads.
  Such a head then has no green light result, and the hub does not merge it until a new start: a new head, which the job `fix_checks` asks of the task that leads the pull request, or a person who re-runs or dispatches the cancelled runs on GitHub.
  Not checked: a link that cancels the run before GitHub has created its jobs leaves the head without a light check run, and then the one recovery of a start that brought no run (`agent_hub.prflow.plan.NO_RUN`) may follow.
  That the two cases above can meet the chain in this way stays open and is no part of this verification.
- Limit: with the switch `coordinator_light_on_push` on, a session dispatches on push, and a run dispatched before the link of its group has started is cancelled by that link, because the newer entry of a group with `cancel-in-progress: true` cancels the older one.
  Only a dispatch after that link has started cancels the link instead.
  So the dispatch on push must wait for the end of the chain of its push before that switch goes on.

## Addendum: every head of develop gets its light result

Superseded in part by the addendum "A newer head of develop cancels the light runs of older heads" below: point 1 of the decision and the section "Cost" no longer apply.
The commit status `light checks of develop` (points 2 to 5) stays.

### Context

The owner's rule: develop applies the same quick checks, and red shows there and not only in staging.
The release pull request `develop` -> `staging` takes the push run of its head (point 1).
The light workflows kept one group for all pushes to `develop`, and GitHub keeps one waiting run per group.
So in a burst of merges each push cancelled the waiting run of the head before it.
The runs of 49f24532 and 946bb687 ended that way within 16 seconds of each other.
A run cancelled while it waits lists no check on its commit, so the release pull request read "All checks have passed" with only `static`, `release source branch` and `Create Release PR`.

### Options considered

- Keep the replaced run and only show it as open: cheaper, but while merges go on no head ever gets a result.
- `queue: max` for the group: every head gets a run, but one after the other, so in a burst the newest head waits for all older ones.
- A light run started from the release pull request: a second run of the same commit, which point 1 removed.
- One group per head (chosen), together with a status that is open until the run ended.

### Decision

1. Superseded by the addendum below.
   A run on `develop` is in the group `<workflow name>-head-of-develop-<head>`, in `platform-pr-check` and `platform-static` alike.
   No later merge replaces or cancels it, and no other branch leads into that group, since the group of every other branch begins with its ref.
   GitHub compares names without case, so a start by hand on a branch named `Develop` at the same commit joins it; it cancels no run in progress.
   A re-run and a start by hand for the same head are in the same group and wait for the run before them, so the results of one head come one after the other.
   Every other run keeps the group of its ref: a feature branch, `staging` and `main`.
2. `auto-release-pr.yaml` posts the commit status `light checks of develop` as `pending` on every pushed head of `develop`.
   Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): only on a head for which no light run goes, since a run that goes shows as its own check runs.
   A status of a light run stays on top: the step posts nothing where one is there, reads again after its post, and posts a result again that came in between.
   Such a repeated status carries `#shown-again` at the end of its link, so the step knows it as its own also when GitHub's answer to the post was lost.
   It opens the tip of `develop` in the same way, since a re-run for an older commit can replace the waiting run of the tip in the group of that workflow.
3. The job `begin` of `platform-pr-check` posts `pending` when a run repeats an earlier one, and the job `check` posts the result over it: `success`, `failure`, or `error` for a cancelled part.
   Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): the job `begin`, and in a repeat of the run also the job `check`, posts `pending` when the run starts only over an earlier result of the same head; the job `check` posts the result.
   The run of a push shows by its own check runs while it goes, and a run that GitHub kills without its last step leaves the `pending` or, where no result stood before, nothing.
   The status is always the last one GitHub stored.
   So a run that is cut off after GitHub stored its `pending` and before it stored its result never leaves the result of the run before it.
   Each post is tried up to three times; when `pending` cannot be posted, the run warns and goes on.
   A dispatch by hand on `develop` counts as well when its input `head` is the commit it ran on.
4. So a head without a finished run shows on the release pull request as not passed, with the exceptions under "Limits".
5. No ruleset requires the status, and GitHub never holds the owner's merge by hand for it.
   A merge through agent.dfx.swiss waits for it like for every open status of a head.

### Cost

The default CI budget of `CONTRIBUTING.md` counts the running time per push, so its sum for a push to `develop` stays.
A burst starts more runs than before: one runner for about six minutes per head, and a second one for seconds.
With one merge a minute that is about seven of the 20 concurrent jobs of the organization.

### Limits

Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): a run posts `pending` only over an earlier result, so a run that is cut off on a head without one leaves no status, and only its check runs say that it was cut off.

- An older head whose release automation was replaced while it waited has no `pending` status until its light run starts; the tip of `develop` gets one from every run of that workflow on `develop`.
- A run counts once GitHub stored its `pending` or its result.
  Until then the result of the run before it stays: for a re-run that is cancelled while it waits or force-cancelled before that, and for one whose `pending` could not be posted.
  A re-run of the job `check`, alone or after a failed part, takes the earlier result off itself when it begins ([ADR-3794](3794-a-run-that-is-running-shows-as-running.md) point 6).
- A head whose commit message holds a skip instruction (`[skip ci]`, `skip-checks: true`) starts neither that workflow nor the light run, so it shows no status at all until a person starts the light checks on it by hand.
- A run whose `pending` GitHub stored, and that is force-cancelled before its result or cannot post it, leaves the status `pending`.
- A run that is cancelled after GitHub stored its result keeps that result.
- Heads pushed before this addendum carry no such status.

## Addendum: a newer head of develop cancels the light runs of older heads

### Owner decision

The owner, about the exception of the addendum above: «werden veraltete stände nicht vollautomatisch abgebrochen? ist das nicht eine harte vorgabe von mir?»
And, after reading its reason: «das macht 0 sinn, warum soll es für develop eine ausnahme geben»
In English: "are outdated heads not cancelled fully automatically? is that not a hard requirement of mine?" and "that makes no sense at all, why should there be an exception for develop".

### Context

On the day of the decision about 100 merges into `develop` within two hours each queued light runs of their own.
At 21:57 local time 174 runs were queued and 15 ran; at 22:31 222 were queued.
From 21:30 to 22:57 not one run of `develop` finished, so the exception that was to give every head a result gave none to any head.
The runs of older heads were cancelled by hand from 22:40 on.

The exception never helped the release either: the release pull request `develop` -> `staging` always carries the newest head of `develop`, and no gate reads the result of an older one.

### Decision

1. Outdated heads are cancelled automatically on every branch, `develop` included.
   `platform-pr-check` and `platform-static` have the one group `<workflow name>-${{ github.ref }}` with `cancel-in-progress: true` on every branch.
   A push to `develop` cancels the queued and running light runs of its older heads through that group; `ci-cancel.yml` still starts no run for it.
2. The heavy suites are unchanged: a newer commit of `develop`, `staging` or `main` cancels none.
3. The commit status `light checks of develop` stays as points 2 to 5 of the addendum above describe it.

### What the release path reads

- The release pull request `develop` -> `staging` shows the check runs `check` and `static` and the status `light checks of develop` of its head, the newest head of `develop`.
- The hub's own merge of it judges the checks of exactly that head.
  When `develop` moved since the request, it refuses with `stale_head`; while a check of the head is red, cancelled, missing or still running, the head is not green and it merges nothing (`checks_not_green`).
  This needed no change of the hub's code, since it never read the result of an older head.
  What a person merges past open conditions stays as [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md) says.
- A cancelled run is no success anywhere.
  GitHub ends its check runs `cancelled`, which the hub counts as a failure.
  A run cancelled while it waits lists no check run at all, and then the status `light checks of develop` stays `pending`; for a run cancelled later the job `check` posts `error`.
  Only a run cancelled after GitHub stored its result keeps that result ("Limits" of the addendum above): every part of it had ended by then.

### Consequences

- While merges into `develop` follow each other faster than a light run takes (about six minutes and the wait for a runner), no head of `develop` gets a finished result.
  The newest head gets it once no merge follows for that long, and until then the hub does not merge `develop` -> `staging` by itself.
- An older head whose run was cancelled has no result of its own, so a red newest head does not say which merge made it red.
- A re-run or a start by hand on `develop` is in the same group and cancels the run in progress.
  So only the run of the newest head is re-run: the re-run of an older head would cancel the run of the newest one, whose own re-run then renews its result.
- GitHub compares group names without case, so a run on a branch named `Develop` would cancel the runs of `develop`, as for `staging` and `main`; [ADR-902](902-no-ci-before-review-1.md) forbids such names.
- A light run saves mypy's cache only after its checks passed ([ADR-2775](2775-caches-of-the-light-checks-and-the-budget-of-the-event.md)), so a run of `develop` cancelled before that saves none, and later runs read the last one saved.

### Options considered

- `queue: max`, or a group per head with a cap: runs of outdated heads would still take runners, which the owner's requirement forbids.
- The hub or a job cancels older runs through the API: a second mechanism for what the group does by itself, and a job would take a runner.

`tests/platform/test_ci_start_rule.py` pins the group and `cancel-in-progress` of both light workflows on `develop`, refuses the group per head and holds the documents free of the superseded rule.
