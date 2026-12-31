# ADR-902: No CI before Review 1

Status: Accepted (2026-12-10; the addendum on repositories without the gate 2026-12-18); supersedes the start parts of [ADR-889](889-one-ci-start-rule.md) (rules 1 to 3: a pull
request that is no draft, or a draft with the label `ci`, starts its light checks; the control workflows' exemption),
of [ADR-863](863-heavy-suites-only-by-manual-start.md) (the light checks and the signal on every pull request event) and
of [ADR-692](692-pull-request-ci-of-this-repository-after-review-1.md) (a held run that fails on a runner while it waits),
and amends [ADR-655](655-full-suite-after-review-1.md) (the CI controller holds the light checks of a head for its Review 1
comment again, like the heavy ones)
where they conflict with it; everything else of them stays.
Amended by [ADR-957](957-fewer-ci-runs-per-head.md) (section
1 points 1, 3 and 4: the release pull requests take the light results of their head's push run, the guard follows only
the runs it reads, one canceller run per push).
Amended by [ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md): `platform-pr-check` alone names the event `merge_group` of the merge queue of develop, which checks a pull request on its merge result after both reviews, and the canceller leaves the queue's branches alone.
Amended by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `platform-static` names the same `merge_group` trigger, and the gate dispatches it for every pull request.
By the owner's correction of ADR-1921 the merge queue of develop is not applied, so the `merge_group` trigger stays dormant.
By the [ADR-1921, amendment on the merges into develop](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md) the light checks of a pull request no task leads start without a Review 1, and no ruleset of `develop` requires a check.
Amended by [ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md) for the platform CI controller: an admin of the organization starts exactly the checks they order of a head without its Review 1, by an explicit, audited start.
Every other check of that head, everything that starts by itself, and every start of anybody else still wait for Review 1.
Extended by [ADR-1065](1065-a38-test-and-review-protocol.md), which changes none of its rules: the light checks after
Review 1 cover the light tests a change touches, and the merge of the release pull request `staging` -> `main` has
conditions of its own.
Amended by [ADR-1065](1065-a38-test-and-review-protocol.md) section 8 for the newest staging head: the release gate starts the heavy suites there (see the addendum at the end).
Since [ADR-1065](1065-a38-test-and-review-protocol.md) section 11 (the default CI budget) neither a push nor the release gate starts a heavy suite.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): no release of `DFXswiss/agent` needs a heavy run on its head.
In every core repository the release into `main` needs fresh results of the heavy tests, as [What a pull request tests and measures](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/tests.md) says.
Amended narrowly by [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md) (the owner's decision it records with its date): the platform CI controller starts every heavy check by itself, once per head, on the release pull request `staging` -> `main`.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): that rule never serves `DFXswiss/agent`.
Two later amendments of ADR-1929 let the controller repeat a heavy check a restart of the runner cut; its amendment "no heavy check runs again by itself" withdraws that.
Changed by [ADR-4552](4552-no-heavy-check-runs-in-the-ci.md) (the owner's decision it records with its date): the platform CI controller starts no heavy check at all, neither by itself nor on a person's command; what this record says of such starts no longer applies.
Amended narrowly by [ADR-1478](1478-coordinator-light-checks-on-push.md) (the owner's decision it records with its date): the light checks of a task in the working mode `coordinator` start on push, in parallel with Review 1, behind the switch `coordinator_light_on_push`; section "Addendum: light checks on push for tasks in the working mode coordinator".
That amendment is withdrawn by the amendment "the light checks start only after Review 1" of ADR-1478: the light checks of such a task start only after a Review 1 without a defect as well, and the code of the start on push runs only while that switch is on.
Amended by [ADR-2111](2111-dispatched-runs-report-a-commit-status.md): the gate posts a commit status `pending` right before each dispatch, and each light job posts one after its first step and its result in a last step pinned whole, the one later step that runs after a failure.
Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md): the gate posts only `error` for a refused dispatch, and each light job its result in its last step.
A light job posts `pending` only over an earlier result of the same head, when a run repeats it (point 6 there).
Amended by [ADR-2559, amendment "both lists are judged early"](2559-releases-need-fresh-results-of-the-heavy-tests.md): the step of the two lists in `platform tests` runs after a failed consistency test too, only when the static checks passed, which never run after a failed head check.
Amended by [ADR-2930](2930-a-review-stays-valid-when-the-head-only-takes-develop-in.md): a Review 1 record the hub carried over to a new head names that head, so its light checks start without a new Review 1.
Amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): a heavy run of a pull request starts only once every light check of its current head is green, and no start by hand goes around that order.
Amended by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md): no heavy suite runs in the CI, neither by itself nor on an order, and the canceller holds the two light workflows alone.
Every sentence below that lets a person start a heavy suite on GitHub Actions, or says what cancels such a run, has no case left.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: On a pull request no run that takes a runner starts before a Review 1 comment names its current head: no light check, no control or signal workflow, no check of the platform CI controller.
  The label `ci` does not lift that gate, and a new commit voids it.
  Then only the light checks start automatically (a draft only with the label `ci`); no heavy suite runs in the CI, neither by itself nor on an order (ADR-4554).
  A newer commit cancels everything of the older one at once without a runner, apart from the five cases of section 1 point 3 (a conflicted close, a newer commit of a release pull request, a skip instruction, a push to a branch created before this rule, a push that changes no file);
  the deploy workflows keep their serialization.
  On feature branches `ci-cancel.yml` cancels older checks immediately; on `develop`, `staging` and `main` the newer light run cancels the older one itself.
  Only the bot-opened release pull requests keep their light checks without a Review 1 comment, and the head a measuring run wrote gets them from the hub without a review ([ADR-2852](2852-the-hub-measures-develop-every-night.md) point 17).
  A pull request no task leads gets them from the hub without a review as well ([ADR-1921, amendment](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), point 7).
  A task in the working mode `coordinator` is no exception (ADR-1478, amendment "the light checks start only after Review 1").
  In GitHub Actions the gate is the workflow `ci after review 1`, which dispatches only the missing light workflows for the verified head; in the CI controller every check of a head is held until that head's Review 1 comment exists.
  Two limits hold for every claim of this rule.
  First, a pull request's own changes to workflow files take effect before Review 1.
  A commit that adds or changes a workflow with a `pull_request` or `push` trigger starts that workflow on a runner before any review, and a run dispatched in the race between the gate's check and its dispatch runs the workflow file of the new tip,
  so the race costs only seconds of a runner while that tip keeps the fail-closed first step.
  Changes to workflow files therefore need a person's review, as ADR-692 said; the tests of this rule check the workflow files of a head, not what an unreviewed head runs.
  Second, the stale merge commit of an older branch: the `pull_request` runs of a pull request use the workflow files of the merge commit GitHub computed for it, which can still hold the old workflow files for a while after this rule reached `develop`,
  so an event of a pull request from a branch created before this rule can start the old workflows on a runner before any review until GitHub recomputes the merge commit (a new push to the branch, or `develop` taken in); remedy: take `develop` into such a branch once.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, binding, top priority, without partial implementation: **No CI before Review 1.**
On a pull
request no run that takes a runner may start before a Review 1 comment for the current head exists on it: no light
check, no control or signal workflow (`a38 pr event` ran twice per commit on #900 at 10ca76f1 without a Review 1
comment), `dfx pr guard`, `release source branch`, review bots, notices, and nothing on agent.dfx.swiss (the CI
controller).
The label `ci` does not lift the gate.
A new commit voids it until a Review 1 comment names the new head.
Apart from the release pull requests, the only runs before Review 1 are the jobs of the gate and of the guard for A38
review and local-report comments (`<!-- A38-REVIEW:v1 -->`, `<!-- DFX-LOCAL-CI:v1 -->`): they are part of the review process, read the comment and the
pull request through the API, check out no code of it and build or test nothing.
The first exception to the Review 1 hold: the bot-opened release pull requests (`develop` -> `staging`, `staging` -> `main`, head repository
= the repository), which by the repository's rule get no review comments; they keep only light checks automatically.
The pull request of a measuring run is the second exception: the hub dispatches the light checks of exactly the head it wrote itself, without any review ([ADR-2852](2852-the-hub-measures-develop-every-night.md) points 16 and 17).
That head changes values of the two lists alone, and no model may take part in it.
A pull request no task leads is the third exception: nobody orders its review, so the hub dispatches the light checks of its head without one ([ADR-1921, amendment on the merges into develop](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md), point 7).
A task in the working mode `coordinator` is no exception (ADR-1478, amendment "the light checks start only after Review 1").

Combined with ADR-889: draft or not, no CI until the Review 1 comment for the head; then only light checks
automatically (a draft additionally needs the label `ci`); heavy suites only by manual start; a newer commit cancels
everything of the older one at once (apart from the five cases of section 1 point 3; a heavy suite a person started by
hand on develop, staging or main runs to its end); the deploy workflows keep their serialization.
For light checks `develop` is no exception: a newer head cancels the runs of older heads ([ADR-957](957-fewer-ci-runs-per-head.md), addendum "A newer head of develop cancels the light runs of older heads").

Before this change, a pull request that was no draft started `platform-static` and `platform-pr-check` on every push,
`a38 pr event` ran on every pull request event of every pull request, and each of its completions started a guard job;
every comment on any pull request (also a person's "thanks") started a guard job too.
The CI controller started the
light checks of `.agent/ci.json` at once on a pull request that was no draft.

**A Review 1 comment for the head** is an issue comment on the pull request whose poster is no bot (`user.type` is not `Bot`), whose author association is `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` (organization members with a private membership appear as `CONTRIBUTOR`) and whose poster has `write`, `maintain` or `admin` permission,
checked through `GET /repos/{repo}/collaborators/{login}/permission`, or whose poster is the platform App on the allowlist `dfx-agent[bot]` (`user.type` Bot, without the permission check), which holds `<!-- A38-REVIEW:v1 -->` with one JSON fence whose `"head"` is the pull
request's current head SHA and whose `"defects"` is 0, and whose visible text, before the review block, has a line starting with `First review with ` or `Erster Review mit ` followed by any reviewer (a correction of the owner's specification): the review session's model when the platform posted it ([KONZEPT E-80](../KONZEPT.md#e-80);
before it `Review session <ID>`), the reviewer's name in a local review run - every first-run comment the A38 guard counts.
The gate reads the block exactly as the guard's `a38_review.parse_review_block` does (each marker once and in order, one JSON fence, strict JSON without duplicate keys); its parser is inline because it checks out nothing, and `tests/platform/test_ci_start_rule.py` holds it equal to the guard's on every case it names.
The CI controller and the platform hold use the stricter
definition the A38 guard already has for "the Review 1 comment of this head" (`first_review_on_head_at`: a first run of
the pull request's author, well-formed, counted by the guard), unchanged, and in addition require that the comment's
machine block names exactly the head (`ci.github._block_ok`, `full_suite.reviewed`): the guard's own count still takes
a Review 1 of an ancestor when only markdown changed after it, or nothing (an empty commit), and such a comment never
releases a new head, so a new commit voids Review 1 here as well.

## Decision

### 1. GitHub Actions of this repository

The shared pattern (deviations below, each with its reason; no required check name changes).
Apart from the release
pull requests, the only runs before Review 1 are the jobs of the gate and of the guard for A38 review and local-report
comments (`<!-- A38-REVIEW:v1 -->`, `<!-- DFX-LOCAL-CI:v1 -->`): they are part of the review process, read the comment
and the pull request through the API, check out no code of it and build or test nothing.

1. **Light workflows** (`platform-static.yml` job `static`, `platform-pr-check.yml` job `check`) have no
   `pull_request` trigger at all and no `labeled` trigger.
   Their triggers: `workflow_dispatch` with the inputs `pr` and
   `head` (required) and `push` to exactly develop, staging and main.
   `platform-pr-check.yml` alone also runs on `merge_group` (`types: [checks_requested]`, `branches: [develop]`), the merge queue of develop, which a pull request enters only at its merge, after both reviews ([ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md)).
   That trigger is dormant: by the owner's correction of ADR-1921 no merge queue of develop is applied.
   A release pull request takes the result of the
   push run of its head's commit, the tip of `develop` or `staging` ([ADR-957](957-fewer-ci-runs-per-head.md)).
   The job
   condition is exactly (the same in both light workflows; the `merge_group` part never fires in `platform-static.yml`, which does not name the event)

   ```yaml
   if: >-
     (github.event_name == 'push' && (github.ref == 'refs/heads/develop' || github.ref == 'refs/heads/staging' ||
     github.ref == 'refs/heads/main')) ||
     github.event_name == 'workflow_dispatch' ||
     (github.event_name == 'merge_group' && startsWith(github.ref, 'refs/heads/gh-readonly-queue/develop/'))
   ```

   and a first step, before the checkout, that fails a dispatch whose `inputs.head != github.sha`.
   A dispatch whose head is no longer the branch's tip (a push between the gate's check and the dispatch) runs and fails in its first step, without checkout ("the branch moved after the gate's check; the new head needs its own dispatch"): a skipped job would count as passed, so it fails closed, which costs seconds of a runner only in that race.
   The first step's failure cannot be bypassed: it has exactly the keys `name`, `if`, `env` and `run`, the light jobs carry no `continue-on-error`, the light workflows and jobs carry no `defaults` (no default `shell` or `working-directory`) and exactly the pinned `env`,
   and the `if:` of a later step either names no status function (GitHub's implicit `success() &&` then holds) or is exactly `success()` or a top-level conjunction starting with `success() &&` (function names compared without case, one `${{ }}` unwrapped only when it is exactly the whole value, nothing trimmed);
   a condition that then still contains `${{` or `}}` anywhere, also inside a string or because a space or a block scalar's newline stands before or after the template, is refused, since GitHub splits such a template into `format(...)` and drops the implicit `success() &&`, a condition with unbalanced parentheses is refused, and so is every other condition, whatever the event.
   Nothing around the first step may neutralise it either: the light workflows have no `defaults` at the workflow or job level (a default shell such as `true {0}` would replace bash, a default `working-directory` would move or fail it before its `run`), and their workflow- and job-level `env` is exactly a pinned map, today empty (`BASH_ENV`, `ENV`, `SHELLOPTS`, `BASHOPTS`,
   `BASH_FUNC_*` or `PATH` would change what its bash runs).
   No action may run before it either: an action's `pre` hook (`runs.pre` of a JavaScript action, `pre-entrypoint` of a container action) runs before the first step and could write `BASH_ENV` or `PATH` through `$GITHUB_ENV` and `$GITHUB_PATH` or start a container, so each light job may use only the actions it uses today, pinned by exact name and commit (`actions/checkout` and
   `actions/setup-python` in the parts of platform-pr-check, `actions/setup-node` in its part for web checks, and `actions/cache/restore` and `actions/cache/save` for the caches of ADR-2775, while the job `static` of platform-static uses none since ADR-2775; none has a `pre` hook),
   and every other `uses:` - another action or ref, a local `./` action, a `docker://` image or a called workflow - is refused.
   The first step is compared whole, its `run` text included, so no line may be added, removed or changed (an early `exit 0` on GitHub or a replaced `exit 1` would make it green), and each light job runs on exactly `runs-on: ubuntu-latest` (no self-hosted runner, label list, group or expression).
   Beside the step of the two lists ([ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md), amendment "both lists are judged early"), the rule on later steps has two exceptions, each pinned whole and allowed only at its place.
   The step of the job `check` that posts the light result of a head of `develop` is one ([ADR-957](957-fewer-ci-runs-per-head.md), addendum "Every head of develop gets its light result").
   The other is the last step of each light job ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md)): it posts the result of a dispatched run as a commit status with `if: always() && github.event_name == 'workflow_dispatch'`, runs no code of the head, and is allowed only compared whole and as the last step.
   The second step, before the checkout, posts that status `pending` for a dispatched run; it names no status function, so it runs only after the first step passed.
   Since ADR-2775 platform-pr-check also posts the status of the static checks of its part `platform`, and platform-static posts none.
   Its job `check` posts that result, the light result of a head of develop and the verdicts on the two lists before its last step, each pinned in its one place; the parts run code of the branch, so they post nothing and their token only reads ([ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md), "both lists are judged early", point 3).

   GitHub compares expressions and concurrency group names without case.
   So the light jobs' first step runs for every event they run for and compares in bash, with case, before the checkout: a `push` run passes only for `develop`, `staging` or `main`, a dispatch only for the head the gate checked,
   a `merge_group` run only for a branch `gh-readonly-queue/develop/...` (ADR-1458); no other event is a trigger (an added one would skip the job, so the tests pin the triggers).
   The guard's `head_branch` check compares without case as well (its job only reads the pull request).
   Branch names must therefore not be a case variant of `develop`, `staging` or `main` (such as `Develop`), and no two branches may differ only in case (such as `fix/A` and `fix/a`): their runs would share concurrency groups and cancel each other.
   A pull request from a case variant of a release branch of this repository (such as `Develop` into `staging`) passes the job condition of `a38 pr event`, which GitHub compares without case, but its first step compares in bash, with case, and fails before anything else, and `release source branch` fails it in its first step as well;
   the guard's `workflow_run` branch takes a release head's run only when it ended `success`, so such a head costs only the seconds of the failing first steps and starts no guard job.
   A failed `pull_request` run of a real release pull request reaches the guard through its schedule instead.
   Two limits hold for every claim of this rule.
   First, a pull request's own changes to workflow files take effect before Review 1.
   A commit that adds or changes a workflow with a `pull_request` or `push` trigger starts that workflow on a runner before any review, and a run dispatched in the race between the gate's check and its dispatch runs the workflow file of the new tip,
   so the race costs only seconds of a runner while that tip keeps the fail-closed first step.
   Changes to workflow files therefore need a person's review, as ADR-692 said; the tests of this rule check the workflow files of a head, not what an unreviewed head runs.
   Second, the stale merge commit of an older branch: the `pull_request` runs of a pull request use the workflow files of the merge commit GitHub computed for it, which can still hold the old workflow files for a while after this rule reached `develop`,
   so an event of a pull request from a branch created before this rule can start the old workflows on a runner before any review until GitHub recomputes the merge commit (a new push to the branch, or `develop` taken in); remedy: take `develop` into such a branch once.

   The concurrency group of each light workflow is `<workflow name>-${{ github.ref }}` with `cancel-in-progress: true`, on `develop` as on every other branch.
   So a newer head cancels the queued or running light run of the older one; the feature branch canceller of point 3 has `cancel-in-progress: true` as well.
2. **The gate** `ci-after-review-1.yml` (name `ci after review 1`, job `dispatch light checks`) runs on
   `issue_comment` (`created`) and by hand (`workflow_dispatch` with `pr`).
   Its job condition is true only for a
   comment on a pull request that holds the review marker, a first-review title (`First review with ` or `Erster Review mit `, any reviewer) and `"defects":0` (written without spaces, as the review comments are), and whose poster is no bot (`user.type` is not `Bot`) with the author association `OWNER`, `MEMBER`,
   `COLLABORATOR` or `CONTRIBUTOR` (write access checked in the job) or is the allowlisted platform App `dfx-agent[bot]` (`user.type` Bot, no permission check); every other comment gives a skipped job, which takes no runner.
   It checks out
   nothing and runs no code of the pull request: with the workflow token (`actions: write`; contents, issues and pull
   requests read) it reads the pull request and the comment through the API and requires that the comment's JSON head
   is the current head, `defects` is 0, the pull request is open, its head is a branch of this repository, and a draft
   carries the label `ci` (without case).
   For each applicable light workflow the gate checks for an existing dispatch of the same repository, workflow, branch and head.
   Both the requested commit in the run title and the actual commit must match.
   It runs `gh workflow run <file> --ref <head branch> -f pr=<n> -f head=<sha>` only for a missing workflow (`platform-static.yml` only for the paths the script lists).
   An incomplete dispatch history fails the gate and a failed check requires a manual retry.
   Right before each dispatch the gate posts the commit status `<workflow> / <job> (workflow_dispatch)` `pending` on the head with `statuses: write`, and `error` when GitHub refuses the dispatch ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md)); a failed post fails the gate.
   It posts neither for a head whose copy of the workflow posts no such status itself (a branch from before ADR-2111), which it dispatches without a status.
   A light
   job of a dispatch whose head moved fails in its first step (point 1).
   Before each dispatch the gate reads the light workflow's file at the head SHA and dispatches only a file that declares the input `head`, with `head` and, where declared, `pr`: its first step then checks the head, and its run is in the group a newer commit's canceller joins.
   Any other file - one without inputs (a branch created before this rule carries the old light workflows, which would run without head check, and no newer commit of that branch cancels them), one without `workflow_dispatch`, or a missing one - is skipped with the notice "take develop once; the new head needs its own dispatch".
   There is no dispatch without inputs and no second try: any dispatch or read error fails the gate.
   **Order on a draft (binding):** a draft without `ci` gets nothing, and the label alone starts nothing later - no `labeled` trigger (it would take a runner when the label comes before Review 1) and no schedule sweep (it would run all day).
   The label `ci` is set only once Review 1 of the head ended without a defect, right before its comment, and never earlier ([the order of the runs](https://github.com/DFXswiss/agent/blob/develop/images/harness/topics/run-order.md)).
   On a draft, a person sets the label `ci` first, then the Review 1 comment is posted.
   If the label comes after the comment, GitHub starts nothing by itself: the platform starts the gate once per pull request and head - when it adds `ci` itself, and through its CI controller when it finds `ci` on a draft whose current head has a Review 1 comment the A38 guard counts, whoever set the label (ADR-1145).
   The Review 1 comment is never posted again for this: the platform refuses a second review comment of the same kind for the same head with the same result (`review_duplicate`, ADR-1145).
   The CI controller polls, so for the checks of `.agent/ci.json` either order works.
   Before a defect-free Review 1 comment names the current head, only a person sets the label `ci`: the platform refuses every operation of an agent, task, subagent or bot that would add `ci` (any case, with surrounding whitespace) to a pull request before then, and to an issue at all (`label_forbidden`, ADR-983); removing `ci` is always allowed.
   The one exception is the platform's own Review 1: when it posts a defect-free Review 1 comment the A38 guard counts on a draft without `ci`, it sets `ci` right before the comment, so the gate finds the label (ADR-1145).
   So an agent sets `ci` on a draft only after that comment, and the platform then dispatches the gate for the head (ADR-1145).
   The gate dispatches only for a pull request whose base is `develop`; a pull request into any other base gets the notice that it targets another base and nothing is dispatched, since the close of such a pull request would not cancel a dispatched run.
   The gate dispatches nothing for a pull request whose head is a long-lived branch (`develop`, `staging` or `main`, compared without case); such a back-merge pull request gets a notice and nothing, since its dispatch would run on that branch's ref, join the group of its push runs and outlive the pull request's close.
   The gate's step is pinned exactly: its name, shell and env by equality and its whole script by the SHA-256 of its exact text in `tests/platform/test_ci_start_rule.py`, so no line of it - its light-workflow list, its one dispatch, its checks of the review, the draft, the state and the head - changes without the owner's review and a new pin;
   tests run the pinned script with a fake `gh` for its behaviour.
   The script holds no `${{` at all: every value of the event reaches it through the step's `env`, so no text of a comment, a title or a branch name ever becomes code.
   The gate has no concurrency group, so an ordinary comment that skips the job cannot replace a waiting gate run.
   A later gate run reuses a matching dispatch once it appears in the workflow history.
   Two gate runs can both dispatch the same check if both read the history before either dispatch appears, in which case the light workflow's concurrency group keeps the newer run.
3. **Cancel on a new commit without a runner.**
   `ci-cancel.yml` ([ADR-957](957-fewer-ci-runs-per-head.md): one run
   per push instead of one per target) runs on a push to every branch but exactly `develop`, `staging`, `main` and the merge queue's `gh-readonly-queue/**` ([ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md)), on no tag, and on the close of a pull request.
   It has one
   job per light workflow and per heavy suite (`test.yml`, `platform-runner.yml`, `platform-web.yml`,
   `platform-web-e2e.yml`, which a person may start on a branch), each with exactly the target's group on that branch
   as its job-level group and `cancel-in-progress: true`, keyed by the pushed ref or, for a close, by the head branch of
   a pull request from a branch of this repository other than develop, staging and main (the close of a release, fork
   or other pull request whose head is develop, staging or main is keyed by its own `refs/pull/<n>/merge`, built from its
   number, since `github.ref` of a pull request closed by its merge is its base branch).
   Each job is named `cancel older runs
   (<target>)`, never a required check name, and only calls `ci-cancel-nothing.yml`, whose one job is skipped by
   `if: false`.
   A job-level group shares its names with the workflow-level groups of the targets, and a job enters it
   when it is queued, so it cancels the older commit's running or waiting run at once; a job that calls a workflow runs
   on no runner itself, so the canceller takes no runner.
   A concurrency group holds one running and one pending run: a newly queued run of the group
   replaces the pending one, and `cancel-in-progress: false` protects only the run in progress.
   So in the groups with
   `cancel-in-progress: false` (the guard, `auto-release-pr`) a run in progress is never cancelled, a newer run
   replaces a waiting one of the same group, and the newest run decides; the deploy workflows (`agent-core-dev`,
   `agent-core-prd`) keep their serialization as it is, which today is no concurrency group at all.
   A newer commit or the
   close of a pull request cancels nothing in five cases, each stated below: the close of a pull request that GitHub
   reports as conflicting, a newer commit of a release pull request (the `pull_request` runs of `release source
   branch` and the release gate have no concurrency group and are never cancelled; with a merge conflict no newer run
   starts at all), a commit with a skip instruction (`[skip ci]` and the like, or the trailer `skip-checks: true`), a newer commit pushed to a branch created before this rule, until `develop` is merged into it once, and a push that changes no file (an empty commit, or a forced push to a commit with the same tree).
   A push that changes no file starts no canceller run (the path filter of ADR-957, addendum "No canceller run on a
   release commit"), so the creation of a branch at the tip of `develop` puts no cancel check on the release pull
   request whose head is that commit; the runs of the older commit go on until the next push with a change, the close
   of the pull request or a newer run of the same target cancels them.
   A commit message with
   `[skip ci]`, `[ci skip]`, `[no ci]`, `[skip actions]` or `[actions skip]`, or with the trailer `skip-checks: true`
   or `skip-checks:true`, starts no `push` and no `pull_request` workflow for that commit (a dispatch and the gate are not skipped): in a push it skips that push's cancellers, so the runs
   of the older commit go on, and in the head commit of a pull request it also skips the pull request's
   `pull_request` runs, the canceller of its close included, so closing such a pull request cancels nothing.
   Such
   markers must not be used on a branch of this repository.
   A push to develop, staging or main starts no canceller run (its trigger leaves out exactly these three branches
   and `gh-readonly-queue/**`), so it shows no cancel check and cancels nothing
   through a canceller, because the push runs of these branches are the light checks themselves and a heavy suite a
   person started there runs to its end and reports on the commit it started on.
   New pushes to `develop`, `staging` and `main` cancel the older light runs of their branch, queued or running, through the light workflow's own group.
   Only the release head's own results count, and a cancelled run is no success.
   Since [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md) no heavy suite runs on GitHub Actions, so the canceller has a job for each of the two light workflows alone.
   On a release
   pull request no canceller fires for a newer commit, so every workflow that runs for it has no `paths` or
   `paths-ignore` filter on its `pull_request` trigger and runs on `synchronize`: each newer commit that leaves the
   pull request without a merge conflict starts a newer run, also when the newer commit drops every change such a
   filter would match.
   Neither `release source branch` nor the release gate has a concurrency group, so GitHub cancels none of their runs:
   a run of an older head ends by itself and reports on that older head only, and no cancelled check run of a second
   run for the same head turns the release pull request red.
   Closing a
   pull request that GitHub reports as conflicting cancels nothing: GitHub starts no `pull_request` run for a pull
   request with a merge conflict, the close included, so no canceller runs and the runs of its last head go on until
   they end or a person cancels them (`gh run cancel <run id>`).
   For the same reason a newer commit of `develop` or
   `staging` that leaves a release pull request with a merge conflict starts no `pull_request` run: the run of the older
   head goes on to its end, and its check runs stay on the older head.
   So the new head has no run of `release source branch`, and where the branch protection requires that check, the
   missing check blocks the merge until the conflict is resolved and a newer commit starts a run; a missing required
   check never passes.
   The light
   checks of a release pull request are the push runs of its head's commit (ADR-957): with or without a merge conflict, a push on `develop` or `staging` cancels the light run of the older head.
   A branch created before this rule carries no cancellers until `develop` is merged into it once, so until then a newer commit pushed to it cancels no run a person started by hand on it;
   the close of its pull request does cancel such a run, since the cancellers of the close run from the merge commit and join the same group (`<workflow name>-refs/heads/<branch>`), unless the pull request has a merge conflict or its merge commit still holds the old workflow files.
   The gate dispatches nothing for such a branch.
4. **Control workflows.**
   `a38 pr event` runs only for the release pull requests (trigger into `staging` and `main`,
   job condition the release branches and this repository).
   `dfx pr guard` runs its job on `issue_comment` only for a
   comment with `<!-- A38-REVIEW:v1 -->` or `<!-- DFX-LOCAL-CI:v1 -->` by an `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` who is no bot (`user.type` is not `Bot`) or by the allowlisted platform App `dfx-agent[bot]` (no
   write-access check here: the guard counts reviews by user ID); on `workflow_run` of `a38 pr event`,
   `platform-pr-check` and `platform-static` (no run at all for a completed run of `main`, `branches-ignore`, ADR-957; a back-merge pull request from `main` is
   reconciled by its comments and the schedule)
   only for a successful run of event `pull_request` or `push` whose head is `develop` or `staging` of this repository (a
   release head's: the signal of a release pull request or the light push run that is its light check; a release
   head's run that did not end `success` starts no guard job, and a failed release run reaches the guard through its
   schedule) or for a completed run of event `workflow_dispatch` (the light runs after Review 1), never for a cancelled
   or skipped run or a push run of another branch; a completed `pull_request` run of a fork or of any
   other head starts no guard job; its schedule and a manual run stay.
   Every other event gets a skipped job in a group of its own.
   The guard's pinned action needs no new revision: it resolves the open pull request of a completed run by its head
   repository, branch and SHA (`_reconcile_workflow_run`), which also finds the pull request of a dispatched run.
5. **Fork pull requests.**
   A pull request from a fork gets no CI from the gate: a dispatch runs only branches of this repository, and the fork's head is never pushed to a branch of this repository and dispatched there, because that would run the fork's workflow files with this repository's secrets.
   A person takes the change into a branch of this repository by a new commit only after a review confirmed that no change of `.github/`, a workflow or a script is taken over unreviewed; that branch's pull request then follows the gate like every other.

- Workflow: `platform-static.yml`
  - Before: light; every pull request (no draft or `ci`), push, dispatch
  - Now: light; dispatch by the gate with `head`, push to develop/staging/main, whose result is the release pull request's (ADR-957)
  - Reason: point 1
- Workflow: `platform-pr-check.yml`
  - Before: as `platform-static`, every base
  - Now: as `platform-static`, and a run on the merge queue of develop (`merge_group`, ADR-1458)
  - Reason: point 1; still the required workflow of `.github/pr-guard.json`
- Workflow: `ci-after-review-1.yml`
  - Before: -
  - Now: gate on a trusted first-review comment, or by hand
  - Reason: point 2
- Workflow: `ci-cancel.yml`, `ci-cancel-nothing.yml`
  - Before: -
  - Now: one run on every push but to the merge queue's `gh-readonly-queue/**` (ADR-1458) and on every close of a pull request, one chain of called links, one per target in its group, the last called job skipped (ADR-957 and its addendum "One canceller row"; six workflows before)
  - Reason: point 3
- Workflow: `a38-pr-event.yml`
  - Before: every pull request event
  - Now: release pull requests only
  - Reason: point 4
- Workflow: `a38-guard.yml`
  - Before: every comment, every signal
  - Now: A38 review and local-report comments of trusted authors or the platform App; successful release head runs (signal, light push of develop/staging) and completed dispatched light runs, never a run of main; schedule; by hand
  - Reason: point 4
- Workflow: `platform-release-source.yml`
  - Before: every pull request into staging or main
  - Now: every pull request into staging or main but on `ready_for_review`, and the dispatch of the release automation for each release pull request it opens, whose result stands as the commit status `release source branch` (addendum of ADR-943)
  - Reason: deviation 1
- Workflow: `auto-release-pr.yaml`
  - Before: push to develop/staging, by hand
  - Now: unchanged
  - Reason: no pull request event
- Workflow: `test.yml`, `platform-runner.yml`, `platform-web.yml`, `platform-web-e2e.yml`
  - Before: by hand
  - Now: removed ([ADR-4554](4554-no-workflow-runs-a-heavy-suite.md))
  - Reason: no heavy suite runs in the CI
- Workflow: `platform-guest-linux.yml`
  - Before: `workflow_call` of `platform-runner`, by hand
  - Now: removed ([ADR-4554](4554-no-workflow-runs-a-heavy-suite.md))
  - Reason: no heavy suite runs in the CI
- Workflow: `agent-core-dev.yaml`, `agent-core-prd.yaml`
  - Before: push to develop / main
  - Now: unchanged
  - Reason: deploy, its serialization as it is (no concurrency group); no pull request event

**Cancelled runs.**
A cancelled run starts no guard job: a dispatched light run that a new commit or the close of its pull request cancelled ends `cancelled`, and the guard's `workflow_run` branch requires a conclusion other than `cancelled` (and `skipped`), in its job condition and in its concurrency expression alike, so the new head, which has no Review 1 comment yet, starts nothing.
The failed run of that race is no cancelled run: it completes as `failure`, so the guard's `workflow_run` branch starts one guard job for it (a standard runner, at most 4 minutes, the guard's timeout for a pull request's run), which reads the pull request and builds or tests nothing; that job is part of the accepted cost of the race.

**Closed pull requests.**
Closing a pull request from a branch of this repository ends its light and heavy runs the same way: the cancellers also run on `pull_request` `closed`, keyed by the pull request's head branch, with their job skipped.
Closing a release pull request, a pull request from a fork or any other pull request whose head is `develop`, `staging` or `main` cancels only that pull request's own runs (the group of its `pull_request` runs, keyed by `refs/pull/<n>/merge` built from its number, also when it was merged and `github.ref` is its base branch), never the push runs of its head or its base.

**Old branches.**
A branch created before this rule carries the old workflow files until it takes `develop`.
The `pull_request` runs of its pull request (without a merge conflict; with one, GitHub starts no `pull_request` run at all) use the workflow files of the merge commit GitHub computed for the pull request, not those of the tip of `develop`.
That merge commit can still hold the old workflow files for a while after this rule reached `develop`, so an event of such a pull request into `develop` can start the old workflows on a runner, without the gate, until GitHub recomputes the merge commit (a new push to the branch, or `develop` taken in).
Once the merge commit carries `develop`'s new files, an event of such a pull request starts none of them, and its pull request starts no run of the required check `check` until the branch takes `develop` and gets a Review 1 comment for the new head.
Check runs belong to the commit, not to the pull request: only a run dispatched by the gate or started by a person for that head counts.
The cancellers of its close run as well, from the merge commit, once it carries the new files.
Only a push to such a branch fires no canceller, since a push runs the workflow files of the pushed commit, which has none, and the gate skips the branch's old light workflows, which declare no input `head`, with the notice "take develop once; the new head needs its own dispatch".
Remedy: take `develop` in once - merge it into the branch - so its next head and the merge commit GitHub computes for it follow this rule, and post a Review 1 comment for that head; nobody dispatches the branch's old light workflows by hand, which run without the head check.

**Comments that start a job.**
The gate's job runs only for a Review 1 comment of an `OWNER`, `MEMBER`, `COLLABORATOR` or `CONTRIBUTOR` who is no bot (`user.type` is not `Bot`), whose write access the gate then checks, or of an allowlisted platform App, and the guard's job for A38 review and local-report comments (`<!-- A38-REVIEW:v1 -->`, `<!-- DFX-LOCAL-CI:v1 -->`) of the same posters,
whose reviews the guard counts by user ID; both are part of the review process - they read the comment and the pull request through the API, check out no code of it and build or test nothing - and are no CI of the change.
The JSON of a Review 1 comment must be compact, as the review tools write it (`"defects":0`, no space): a spaced form (`"defects": 0`) does not start the gate, whose job condition looks for the compact text, while the CI controller, which uses the guard's parser, accepts it; the CI controller then starts the gate for that head, whose dispatch reads the comment with the guard's parser (ADR-1145).
Organization members with a private membership appear as `CONTRIBUTOR`, so the gate's and the guard's comment condition accept the author associations `OWNER`, `MEMBER`, `COLLABORATOR` and `CONTRIBUTOR` only for a comment whose `user.type` is not `Bot`;
before it dispatches, the gate checks the poster's permission (`GET /repos/{repo}/collaborators/{login}/permission`: its field `permission` is `write`, `maintain` or `admin`, so a custom role with write access counts), else it logs a notice and stops; the guard counts reviews by user ID itself.
A bot or App account has an author association too: GitHub gives it `CONTRIBUTOR` once one of its commits is on the default branch, so `github-actions[bot]`, `renovate[bot]` or `dependabot[bot]` can comment as `CONTRIBUTOR`, and the association of a comment whose `user.type` is `Bot` therefore never counts.
Such a comment counts only when its login is on the explicit allowlist `dfx-agent[bot]`, the App that opens the platform's pull requests and posts their Review 1 comments (the platform App's only current login: a login on the allowlist that no account holds could later be registered by anyone), and the gate skips the permission check for it, since the App is no collaborator;
any other bot is refused.
The CI controller uses the guard's count, which compares numeric user IDs, so it accepts the bot author's own comment.

**Deviations.**

1. `release source branch` (`platform-release-source.yml`) is a narrow fail-closed exception for the owner to confirm: it runs on every pull request into `staging` or `main`, which no ordinary pull request targets, and fails a pull request that is not the bot-opened release pull request in its first step, which reads the facts of the pull request fresh from GitHub and checks out nothing;
   gated or skipped, the required job would report success and let such a pull request pass into STG or production.
   Removing its runner would need a commit status posted by a schedule sweep instead, which this change does not build.
   GitHub holds the `pull_request` run of a pull request the workflow token opened until a person approves it, so the release automation starts the check right after it opened a release pull request, by a dispatch on the head branch with the pull request's number;
   a run whose head a newer one replaced is outdated, not failed: it posts the commit status `release source branch` as `pending` on its older head and ends without a red result, and only the run of the current head decides;
   a run whose pull request is merged at the head it checks judges nothing and ends the same way, with `pending` on that head, while a pull request closed without a merge fails.
   GitHub does not evaluate the check run of a dispatched run for a required check, so the dispatched run posts its result last as the commit status `release source branch` on the commit it checked, which the rulesets of `staging` and `main` evaluate.
   Marking a release pull request ready for review starts no run of the check: the result of its head stands already.
2. `platform-guest-linux.yml` has no group of its own: `platform-runner` calls it (a called workflow runs in the
   caller's group, which the canceller of `platform-runner` cancels); a direct manual run of it alone is a person's
   decision.

`tests/platform/test_ci_start_rule.py` enforces this: it fails when a workflow can take a runner on a pull request
event (`pull_request*`, a review, `issue_comment`, `workflow_run`) or on the push of a feature branch without the gate;
it pins the gate's condition, triggers and permissions and its whole step (the script by the SHA-256 of its exact text), the light condition and
inputs, the canceller's groups (equal to their targets'), its jobs that only call the skipped job, their names, the guard's condition and the
control workflows' triggers and jobs, and runs the gate's script with a fake `gh` (valid comment, older head, defects,
author association, second review, draft with and without `ci`, fork, closed, paths, manual run).
Every rule has a
mutation of the committed workflows that it catches (`BREACHES`).
The stable control workflow files - the gate, the canceller and the workflow it calls, the guard, `a38 pr event`, `release source branch` and the two consumer examples - are pinned whole by the SHA-256 of their normalised text (`CONTROL_FILE_PINS`), so every change of them shows as a visible pin update; the light workflows keep their structural checks.

### 2. The platform CI controller

A check of `.agent/ci.json`, light or heavy, is held until the defect-free Review 1 comment of its head exists
(`Head.held`; its status `pending` "waiting for the defect-free Review 1 comment of this head", the page shows `held`).
The controller reuses its Review 1 detection of ADR-655 unchanged: the runner's record of this device's `github.comment`
(`review`), else the A38 guard's own count at GitHub (`AppGitHub.first_review`, at most once per `poll_seconds`).
A
draft additionally needs the label `ci` (ADR-889, unchanged: it is not even attributed without it); the label does not
lift the hold.
A new head is a new `Head`, not reviewed.
A release rule's head counts as reviewed from its acceptance
(unchanged).
A light check a person's command names waits for Review 1 as well.
The merge gate (`github/merge.py`) needs
no change: it already requires every light check's `success` under the base's digest, which a held head does not have.

### 3. Consumer repositories of the A38 guard

The installation example (`examples/a38-guard.yml`, `examples/a38-pr-event.yml`, `docs/a38-guard.md`) follows section
1: the event signal runs only for the release pull requests, the guard's job only for A38 review and local-report
comments of trusted authors or the platform App, successful release runs and completed dispatched light runs, the
schedule and a manual run.
The composite action needs no
change: consumer repositories keep their pin (at least 3528240c62d72e8f50f8ec5ddda0c4d213f0f04a, which resolves a run's
open pull request by head repository, branch and SHA) and change only their two workflow files.

## Consequences

- No pull request takes a runner or a platform VM before its Review 1 comment, apart from skipped jobs, the release pull requests, a pull request's own changes to workflow files and the stale merge commit of an older branch's pull request (the limits below).
- Two limits hold for every claim of this rule.
  First, a pull request's own changes to workflow files take effect before Review 1.
  A commit that adds or changes a workflow with a `pull_request` or `push` trigger starts that workflow on a
  runner before any review, and a run dispatched in the race between the gate's check and its dispatch runs the
  workflow file of the new tip, so the race costs only seconds of a runner while that tip keeps the fail-closed first
  step.
  Changes to workflow files therefore need a person's review, as ADR-692 said; the tests of this rule check the
  workflow files of a head, not what an unreviewed head runs.
  Second, the stale merge commit of an older branch: the `pull_request` runs of a pull request use the workflow files of the merge commit GitHub computed for it, which can still hold the old workflow files for a while after this rule reached `develop`,
  so an event of a pull request from a branch created before this rule can start the old workflows on a runner before any review until GitHub recomputes the merge commit (a new push to the branch, or `develop` taken in); remedy: take `develop` into such a branch once.
- On a draft, a person sets the label `ci` first, then the Review 1 comment is posted.
  If the label comes after the comment, GitHub starts nothing by itself: the platform starts the gate once per pull request and head - when it adds `ci` itself, and through its CI controller when it finds `ci` on a draft whose current head has a Review 1 comment the A38 guard counts, whoever set the label (ADR-1145).
  The Review 1 comment is never posted again for this: the platform refuses a second review comment of the same kind for the same head with the same result (`review_duplicate`, ADR-1145).
  The CI controller polls, so for the checks of `.agent/ci.json` either order works.
  Before a defect-free Review 1 comment names the current head, only a person sets the label `ci`: the platform refuses every operation of an agent, task, subagent or bot that would add `ci` (any case, with surrounding whitespace) to a pull request before then, and to an issue at all (`label_forbidden`, ADR-983); removing `ci` is always allowed.
  The one exception is the platform's own Review 1: when it posts a defect-free Review 1 comment the A38 guard counts on a draft without `ci`, it sets `ci` right before the comment, so the gate finds the label (ADR-1145).
  So an agent sets `ci` on a draft only after that comment, and the platform then dispatches the gate for the head (ADR-1145).
  Posting the comment starts the light checks.
  A head pushed after Review 1 needs a new Review 1 comment before anything runs again.
- The guard learns of an ordinary pull request's pushes, edits and Ready only from review comments, its completed light
  runs the gate dispatched after Review 1 and its schedule (twice an hour), not from every pull request event.
- A head pushed in the race between the gate's check and its dispatch costs seconds of a runner for each failed light
  job and one guard job of at most 4 minutes for each failed completion; nothing else runs for it while the new tip
  keeps the fail-closed first step.
- Which files a workflow runs from decides when it acts: the gate (`issue_comment`) and the guard (`issue_comment`,
  `workflow_run`, `schedule`) run from the workflow files of the default branch, so they act once this change is on
  `develop`; the cancellers (`push`, `pull_request` `closed`) and the light workflows run from the files of the event's
  commit - the pushed commit, or the pull request's merge commit - so the close of a pull request runs the cancellers of the merge commit GitHub computed for it, which carries `develop`'s once GitHub computed it against `develop` with this rule, while a push fires a canceller only once the branch carries it, that is once it has taken `develop` (Old branches).
- Settings outside this repository (a person): branch protection or rulesets of `develop` that require `check` or
  `static` keep working (the dispatched run's check runs land on the head commit); a rule that requires a check of
  `a38 pr event` (`event`) must drop it, since an ordinary pull request has none.
  Corrected later: GitHub does not count the check runs of a dispatched run for a required check ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md)), so a rule that names `check` or `static` blocks every pull request.
  No ruleset of `develop` requires a check, so the commit statuses of the dispatched runs only show the result there ([ADR-1921, amendment on the merges into develop](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md)).
- Not verified on GitHub before the merge: that a completed run dispatched with `GITHUB_TOKEN` starts the guard's
  `workflow_run` (the schedule covers it if not).

## Addendum: this repository's guard workflows are gone (ADR-871 phase 3)

ADR-871 phase 3 removes `.github/workflows/a38-guard.yml` ("dfx pr guard") and `.github/workflows/a38-pr-event.yml`
("a38 pr event") from this repository: the platform's approval gate judges A38 for it and publishes `agent/approval`.
Since phase 3 of ADR-871 this repository has no guard workflow and no `a38 pr event`: the stable control workflow files
pinned whole are the gate, the canceller and the workflow it calls, `release source branch` and the two
consumer examples of the guard (`CONTROL_FILE_PINS`).
No workflow of this repository follows the runs of a pull request (`workflow_run`), and only the
gate runs on a comment; `tests/platform/test_ci_start_rule.py` fails on either workflow coming back.
The sections above
about the guard's job, its groups and the signal stay the rule for the repositories that still install them from
`examples/`, in the example's form: ADR-957's amendment of the guard's `workflow_run` (a light push run of `develop` or
`staging` as a release head's run, no run of `main`, the `a38-guard.yml` row of the table above) applied only to this
repository's removed guard, and the example keeps taking the signal's `pull_request` run alone.

## Addendum: the release build checks of the web client before a merge (#1268)

The release build checks of the web client (`make platform-web-check`, `web/scripts/build-check.mjs`: reproducible
build, CSP/SRI, the guide's bytes and the first-load budget of `web/build/budget.ts`) ran only in the heavy suites
`platform-web` and `platform-web-e2e`, so pull requests that crossed the budget stayed green and the release build of
every environment refused at `build-image`.
They take about a minute on a clean machine (`npm ci` and two builds, no service, database, browser or Docker), so they
are light and run in the required job `check` of `platform-pr-check`, after the pinned `actions/setup-node`, which has
no `pre` hook.
A dispatch of the gate skips them only when `web/`, `src/agent_platform/guide.md`, the `Makefile` and the workflow
itself are byte-identical to the tip of develop, where the gate's pull requests merge; a fetch or a comparison that
does not succeed runs them (fail closed).
A dispatch on develop, staging or main always runs them: on develop the comparison would compare the tip with itself
(the ref is compared with case, as in the job's first step, so a branch `Develop` is compared like any feature branch).
Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md), its amendment "a manual run of `check` on `staging` runs what its push run runs": a dispatch on exactly `refs/heads/staging` runs what the push run of staging runs, the platform consistency tests alone, with no web part, no release build part and no launcher part.
A dispatch on develop or main still always runs them.
Every push run of develop, staging and main runs them, because two pull requests that each fit the budget can exceed it
together.
Every run of the merge queue of develop runs them as well, on the merge result ([ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md)).
No such run starts while no merge queue of develop is applied (the owner's correction of ADR-1921).
Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (an owner decision): a push runs them no more; the release head gets the same `npm ci` and `npm run build:check` in the job `web` of `platform-web` of the release suites, which the release gate requires, and every release build runs `build-check.mjs` itself and refuses a failing build.
Changed by the amendment of [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md): a dispatch compares with the merge base, not with the tip of develop, so it skips them when the branch changes none of these paths.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the job `web` runs them in an ordered run of the heavy suites on `develop`, and the release into `main` needs its fresh result.
The gate, its path lists, the canceller, `.github/pr-guard.json` and `.agent/ci.json` stay as they are; the job's
limit grows from 2 to 5 minutes, and `tests/platform/test_ci_start_rule.py` pins the step, its paths, its fail-closed
branch and its push run.

## Addendum: the static checks of the web client and the E2E harness before a merge (#1489)

`npm run lint` (eslint and `prettier --check`) and `npm run typecheck` of `web/` ran only in the heavy suite `platform-web`.
eslint, prettier, tsc, ruff and mypy of `e2e/platform` ran in no workflow at all: only the local `make platform-e2e` and `make platform-ci` run them.
So prettier findings of two web tests reached develop unnoticed and turned release #1434 red (fixed by #1482).
The same gap had left two E2E specs unformatted and two with undefined names since #636; this change fixes them, so the new step starts green.
These checks build nothing and need no service, database, browser or Docker, so they are light.
The required job `check` runs them for every feature PR after `npm ci --prefix web` and the Python install.
On a push to develop, staging or main, `static` always runs and takes `platform-static-web` alongside its Python checks so the two runners share the work.
Both jobs use the same pinned setup actions and validate the head before setup.
One after the other they took 120 s on GitHub's runner and pushed the job to 326 s, over the five minutes of a light check.
So the target runs five independent checks with `make -j4` (lint, format and types of `web/`, the JavaScript and Python checks of `e2e/platform`).
The heavy suite `platform-web` keeps running the checks of `web/` as part of its whole run; for `e2e/platform` this step is the only CI run.
Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (an owner decision): a push to develop, staging or main runs none of these checks any more; the release head gets them in `platform-web` of the release suites (jobs `web`, `vitest` and the new `e2e static`), which the release gate requires before main.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): those jobs run in an ordered run of the heavy suites on `develop`, and the release into `main` needs their fresh results.
Changed by [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md): `check` runs them for a feature PR that changes what they read, and only the Python checks of `e2e/platform` for every other.
The gate's path lists stay the same and `tests/platform/test_ci_start_rule.py` checks the division of work and the Makefile recipe.

## Addendum: the release gate starts the heavy suites of the newest staging head

By the owner's words quoted in [ADR-1065](1065-a38-test-and-review-protocol.md) section 8, the release gate dispatches each heavy suite that has no run at the newest staging head, once per head, on GitHub Actions.
Since [ADR-1065](1065-a38-test-and-review-protocol.md) section 11 (the default CI budget) neither a push nor the release gate starts a heavy suite.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): no release of `DFXswiss/agent` needs a heavy run on its head; the release into `main` needs fresh results of the heavy tests.
So the rule "heavy suites only by hand" of the summary and the Decision holds for that head again; no pull request into `develop` gets a heavy suite without a person's start.
It also overrides section 1 point 3 and the summary ("a heavy suite a person started by hand on develop, staging or main runs to its end") for staging: a run of a suite a person started on a newer staging head replaces a run of an older staging head in the suite's group, also one a person started there, while develop and main keep the rule that a newer commit cancels no heavy suite.
Changed by [ADR-4554](4554-no-workflow-runs-a-heavy-suite.md): no heavy suite runs in the CI, on a staging head neither, and nobody starts one there; the points above have no case left.
The release gate has no concurrency group any more: a run that finds a newer judging run ends green as superseded, so no cancelled check run stays on the newest commit.

## Addendum: light checks on push for tasks in the working mode coordinator

Withdrawn by the amendment "the light checks start only after Review 1" of [ADR-1478](1478-coordinator-light-checks-on-push.md): the light checks of a task in the working mode `coordinator` start only after a Review 1 without a defect, like those of every other task.
The points below describe the code that runs only while the switch `coordinator_light_on_push` is on.

David May, an owner of this repository, decided it in the owner's words "macht das alles sinn? falls ja dann go" (the date is in ADR-1478).
The decision text, one sentence per line:

- "ADR-902 loosened, narrowly: light checks run on push, in parallel with Review 1, only for tasks in the mode coordinator and only for the task's own branches (no forks of strangers)."
- "When a light check goes red, the hub stops the running Review 1 and bundles the failure into the fix job."
- "Heavy suites stay after Review 1 (ADR-655)."

[ADR-1478](1478-coordinator-light-checks-on-push.md) carries it out:

- While the switch `coordinator_light_on_push` is on (`src/agent_hub/features.json`), the session of a task in the working mode `coordinator` starts the light workflows of its own pull request's branch with `github.workflow_dispatch` on the hub's Review 1 job, before any Review 1 comment.
- The hub admits such a dispatch only for a task in the mode and only on the head branch of an open pull request of the task in the repository itself (check H4c), so no pull request from a fork gets one, and every other session's light dispatch is refused.
- The light workflows' fail-closed first step stays: a dispatch runs only for the head that is the branch's tip.
- After the Review 1 comment the pinned gate script reuses matching dispatches, including running or finished coordinator checks, and dispatches only missing light workflows as described in section 1.
- Heavy runs happen outside the CI ([ADR-4554](4554-no-workflow-runs-a-heavy-suite.md)), after Review 1 and once every light check of the head is green (ADR-655, [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)).
- A task outside coordinator mode still waits for Review 1 before its light checks start.

## Addendum: the CI controller dispatches the light checks of repositories without the gate

The owner decided the hub-only merge (the date is in the status line) in the words "ich will das vollständig umgesetzt haben, nichts anderes, jetzt umsetzen! so wie ich es verlangt habe, nichts anderes!!!".
The A38 guard was retired in `DFXswiss/app`, `DFXswiss/backend`, `DFXswiss/front-api`, `DFXswiss/wallet-api`, `DFXswiss/packages` and `DFXswiss/docs` (their pull requests #2259, #7070, #96, #220, #382 and #171, merged by the owner).
`app`, `backend`, `front-api` and `wallet-api` lost `ci-after-review-1.yml` with it, so section 1's gate dispatches none of their light checks, and the controller's start of that gate (ADR-1145) answers `absent`.

- The key: a repository's trusted default branch's `.github/pr-guard.json` may name `lifecycle.light_workflows`, 1 to 16 unique paths `.github/workflows/<file>`, none of them in `ignored_workflows`.
  Both loaders of the file accept it (`agent_cli.pr_guard_config`, the hub's copy `agent_hub.automerge.rules.guard_config`).
  Before this addendum both refused any unknown key of `lifecycle`, so a repository adds the key only once this change is deployed.
- The start: for such a repository the CI controller does what the gate did, in step 1c of `agent_runner.ci.controller` (`agent_runner.ci.light`).
  It waits for the defect-free Review 1 comment of the current head that the A38 guard counts (`AppGitHub.first_review`: the pull request author's comment of the first run, judged by the guard's own check, whose block names exactly the head with `defects` 0).
  It serves only an open pull request of the repository itself into `develop` whose head branch is not `develop`, `staging` or `main` (compared without case) and that is no draft or carries the label `ci`.
  It reads each listed workflow at the head commit and dispatches it on the head branch only when its `workflow_dispatch` declares the input `head`, with exactly the inputs it declares among `pr`, `head` and `base`.
- Once: the head is kept in the controller's ledger (`gated`) once every listed workflow has been decided, and a workflow that already has a run on the head created since the head's oldest counted Review 1 comment (`AppGitHub.first_review_at`, `light_started` with `created=>=`) is not dispatched again.
  A run created before it, an earlier head's dispatch that landed on this commit and failed its head check, does not count.
  So neither a replay of the same comment, a restart nor a failed later dispatch starts a light check twice.
  A head pushed after the dispatch is refused by the light workflow's own first step (section 1, unchanged).
  Right before each dispatch the controller reads the pull request's head again (`AppGitHub.head_of`); when it moved, nothing more is started and nothing is marked (`ci.light_moved`).
- Failures: a read or dispatch GitHub does not answer (`5xx`, a rate limit, no answer) starts nothing else, marks nothing done and is asked again on a later poll.
  A file the guard's schema refuses starts nothing either and never falls back to the gate.
- Unchanged: a repository without the key, this one included, keeps its gate and ADR-1145's start of it; the label rule, the heavy suites (none in the CI, ADR-4554), the release pull requests and ADR-1478 stay as they are.
  The controller works in its background poll on the pool device; no request of the Agent API waits for it.
- Precondition outside this repository: the controller serves only the repositories of its configuration (`agent_runner.ci.repos`), so each of these repositories needs an entry there.
  That configuration lives on the pool device, not in this repository.
