# ADR-889: One CI start rule: nothing on an unlabelled draft, only light checks automatically, heavy suites only by hand, a newer commit cancels the older CI

Status: Accepted (2026-12-10); supersedes [ADR-823](823-heavy-ci-only-with-the-label-ci-or-ready-for-review.md);
amends [ADR-854](854-only-lean-checks-run-automatically.md), [ADR-863](863-heavy-suites-only-by-manual-start.md),
[ADR-655](655-full-suite-after-review-1.md) and [ADR-817](817-ci-never-queues-for-hours.md); its start parts (rules 1 to
3, the label and draft conditions of the light checks, the exemption of the control workflows) are superseded by
[ADR-902](902-no-ci-before-review-1.md) (2026-12-10): no run that takes a runner and no platform check starts on a pull
request before a Review 1 comment names its current head; the label `ci` no longer starts anything by itself.
Amended by [ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md) (the owner's decision of 2026-12-21) for rule 4: the platform CI controller starts every heavy check by itself, once per head, on the release pull request `staging` -> `main`.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): that rule never serves `DFXswiss/agent`, where a heavy suite starts only on a person's order.
Since [ADR-2852](2852-the-hub-measures-develop-every-night.md) the hub's measuring run starts the heavy test runs of `develop` every night by itself, in test VMs and not on GitHub; no check of a pull request starts one.
Rule 4 is amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): on a pull request a heavy suite starts by hand only once every light check of the head is green.
Amended by [ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md) (2026-12-30) for the platform command: an admin of the organization starts checks in every workgroup and past a missing Review 1, and a pull request outside the core repositories gets them too.
Changed by [ADR-4552](4552-no-heavy-check-runs-in-the-ci.md) (the owner's decision of 2026-12-30): the platform CI controller starts no heavy check, on no command, start or rerun either, and the merge gate counts none; every part of this record that starts, repeats or requires a heavy check of the platform no longer applies.

- [KONZEPT](../KONZEPT.md): [E-59](../KONZEPT.md#e-59)
- Deviates from DESIGN.md: no
- Summary: One start rule for the GitHub workflows of this repository and the platform CI controller of agent.dfx.swiss: a draft without the label `ci` starts no CI job and no platform check; the label `ci` or a pull request that is no draft starts only the light checks; a heavy suite starts only by hand (`workflow_dispatch`, or the platform command `/agent-ci run <head sha> [<check> ...]`);
  a newer commit cancels the CI of the older one at once.
  Every check of `.agent/ci.json` names its kind (`light` or `heavy`, default `heavy`); the merge gate requires every light check and a heavy check only when it ran for the head.
  `platform-web` (4 to 7 minutes) is heavy now.

(Numbered after its pull request, `adr/README.md`.)

## Context

The owner, 2026-12-10, binding for the repositories of the organization, without partial implementation:

1. A draft pull request without the label `ci` starts no CI job that takes a runner (build, lint, format, types, tests,
   analysis, CodeQL, review bot, E2E, platform checks on agent.dfx.swiss such as `agent/checks`, `agent/test`,
   `agent/format`).
   A run whose jobs are all skipped by a job condition is acceptable.
   Pure control workflows (the A38
   signal, the guard, the pull request lifecycle, the release steps) are exempt: they build and test nothing (section 1,
   "Control workflows are exempt from rule 1").
2. The label `ci` (draft or not) starts only the light checks.
   No label ever starts a heavy suite.
3. A pull request that is not a draft (the release pull requests of the bots included) starts only light checks
   automatically.
   Ready for review never starts a heavy suite.
4. Heavy suites never start automatically - no push, pull request event, label, ready for review, `workflow_run`,
   schedule, A38 guard or platform CI controller.
   Only a manual start: `workflow_dispatch` or the documented platform
   command, by a person or on a person's explicit order.
   No test or suite is deleted; each stays runnable by hand.
5. A new commit cancels the CI of the older commit at once.

Light is format, lint, types, build and unit tests without a service container, database, browser, Docker build or
other service, normally under about five minutes on the runner; everything else is heavy, and borderline is heavy.

ADR-823, ADR-854 and ADR-863 had made the heavy GitHub suites manual-only, but three things still broke the rule:
`platform-static`, `platform-web` and the required `platform-pr-check` ran on every push of a draft (rule 1), and
`ready_for_review` was missing from their triggers (rule 3; a first version of this ADR added it, and section 1,
"Leaving draft starts nothing", removed it again); and the platform CI controller started every check of
`.agent/ci.json` (`platform`, `legacy`, `static`, `web`) by itself once the head's Review 1 comment existed, and at once
on a release rule's head (rule 4), also on drafts (rule 1), with no manual start at all.

The open pull request #862 (its ADR-862, 2026-12-09) first stated that a release pull request runs no heavy suite and
only light checks; ADR-863 made that true for every pull request on GitHub, and this ADR carries it over to the platform
CI controller, where a release rule's head now gets its light checks only (section 2, point 3).

## Decision

### 1. GitHub Actions

- Workflow: `platform-static.yml` (job `static`: ruff, mypy, migration series)
  - Kind: light
  - Starts: pull request (not draft, or label `ci`), push to develop/staging/main, by hand
  - Measured: median 77 s over its 25 newest green runs (for example 48535725879, 48511871022, 48511719533); 9 minutes at most
- Workflow: `platform-pr-check.yml` (job `check`: the JSON files parse; required by `.github/pr-guard.json`)
  - Kind: light
  - Starts: as `platform-static`, every base branch
  - Measured: median 13 s (25 runs, for example 48535725558)
- Workflow: `platform-web.yml` (job `web`: release checks, lint, types, Vitest with coverage, build)
  - Kind: heavy
  - Starts: only `workflow_dispatch`
  - Measured: median 351 s, 254 to 428 s over its 25 newest green runs (for example 48535725696, 48533648751, 48533175804; 345 s average over 40 runs such as 48530917599): above five minutes
- Workflow: `test.yml`, `platform-runner.yml` (+ `platform-guest-linux.yml` through `workflow_call`), `platform-web-e2e.yml`
  - Kind: heavy
  - Starts: only `workflow_dispatch` (unchanged, ADR-863)
  - Measured: services, PostgreSQL, browsers, coverage suites
- Workflow: `a38-pr-event.yml`, `a38-guard.yml`, `platform-release-source.yml`, `auto-release-pr.yaml`
  - Kind: control (no build, no test)
  - Starts: unchanged
  - Measured: medians 6 s, 28 s, 7 s, 28 s (25 runs each, for example 48536759416, 48536788415, 48533175499, 48533166196)
- Workflow: `agent-core-dev.yaml`, `agent-core-prd.yaml`
  - Kind: deploy
  - Starts: unchanged
  - Measured: -

The times are the run durations GitHub's Actions pages list for the newest successful runs on 2026-12-10 (queue time
included, so single runs that waited for a runner or an approval are far longer than the median).

Every light workflow has the pull request types `opened, synchronize, reopened, labeled` - no `ready_for_review`
(below, "Leaving draft starts nothing") -, a push
trigger for develop, staging and main (path filters kept), `workflow_dispatch`, and on every job the condition

```yaml
if: github.event_name != 'pull_request' || !github.event.pull_request.draft || contains(github.event.pull_request.labels.*.name, 'ci')
```

with the concurrency group `${{ github.workflow }}-${{ github.event.pull_request.number || github.ref }}` and
`cancel-in-progress: true`.
GitHub compares the label without case, so `CI` counts as `ci`; the documents name it
`ci`.

**No label clause, no group of its own for a label event.**
GitHub's required status checks count only the newest check
suite of each workflow on a commit, and a job skipped by `if:` reports success (GitHub Docs, "Troubleshooting required
status checks").
A condition that skipped the job for a foreign label (the pattern of ADR-863 decision 2) let any label
on a pull request that is no draft start a newer, skipped suite that hid an earlier red run of the same head from branch
protection; a group of its own for that run did not help.
So every `labeled` event runs the light checks again on a
pull request that is not a draft or carries `ci` - light, and allowed by rule 3 - and never skips them there: no skipped
suite can hide a red one on a pull request that carries `ci`.
A skipped run arises only on a draft without `ci`.
`tests/platform/test_ci_start_rule.py` requires exactly this condition, group and type set.

**Leaving draft starts nothing** (decision of 2026-12-10, after Review 2 of a pull request of a private product repository).
No light workflow
has the type `ready_for_review`; the control signal `a38-pr-event.yml` keeps it (it builds and tests nothing).
The
reason is the shared CI start rule of the organization's repositories: leaving draft must not start CI, and the light
checks of a draft come from the label `ci`, not from the transition.
In this repository the guard (`a38-guard.yml`)
marks a pull request ready with the workflow's `GITHUB_TOKEN`, and an event caused by that token starts no workflow
run, so here its own Ready would not start one anyway.
Where a guard acts with a GitHub App token (Review 2 of
that pull request), its Ready event did start a light run: at the guard's next pass the newest run of the required
workflow was queued or in progress, the guard (which holds no write for Triage or fork authors,
`src/agent_cli/pr_lifecycle.py`) returned the pull request to draft, and once the run was green it marked it ready
again - without end.
The rule is the same in every repository so that switching the guard's token cannot bring that
back.
The flow (reversed by ADR-902: the label `ci` comes first, then the Review 1 comment): Review 1 -> label `ci` -> light checks -> the guard marks the pull request ready, and it stays ready.
A person who marks a draft without `ci` ready gets no run: its newest light run stays the skipped draft run, which is
not green for the lifecycle (`pr_lifecycle.ci_state`).
This narrows rule 3 of the owner for that one case: a pull
request that leaves draft without `ci` gets its light checks with the label, or with a commit pushed while it is still
not a draft (`synchronize` runs them on a pull request that is no draft), not with the transition itself.
Once it is
back in draft, a pushed commit gives one more skipped run, which the guard does not accept (it accepts only
`success`), so only the label `ci` gets it out of draft.

**The write hold keeps such a pull request ready.**
What the guard does with it depends on who marked it ready.
For an
author without write (Triage, a fork) the guard returns it to draft while its CI is not green.
But the guard holds
Ready through red or missing CI when the author has write, or a write collaborator (a GitHub `User` with `write`,
`maintain` or `admin`) was the latest to mark it ready (`write_ready_reason` "author has write" or "ready by write
collaborator", `src/agent_cli/pr_lifecycle.py` and `a38_guard.py`); only merge conflicts, a missing or invalid review
completion, a missing second review comment and blocking review defects return it to draft then.
Such a pull request
stays ready with a skipped run as the newest suite of its light workflows, and GitHub's branch protection counts a
skipped job as passed.
Therefore:

- Before a pull request is merged, someone sets the label `ci` (or pushes a commit while it is not a draft; in draft a
  push gives only another skipped run), so that its light checks have a real `success` run on the head.
- A pull request whose newest light checks are skipped is not merged, also when it is ready and GitHub shows it
  mergeable.
- A release pull request gets the label `ci`, not just Ready: the guard does not act on it at all (`.github/pr-guard.json`
  excludes `staging` and `main`), so nothing would return it to draft.
- Set `ci` before marking a draft ready by hand.

The heavy workflows have `on: workflow_dispatch` only (and `workflow_call` for the guest tests called by the manual
platform run), with a group per ref that cancels the older manual run.
Start one with
`gh workflow run <workflow>.yml --ref <branch>`, or on GitHub Actions -> the workflow -> Run workflow.
Changed by [ADR-3794](3794-a-run-that-is-running-shows-as-running.md) point 9: only on the branch of an open pull request, `develop`, `staging` or `main`.

The control workflows keep their triggers: `a38-pr-event` cancelled per pull request until ADR-871 phase 3 removed
it, and `platform-release-source` did so until #2001, since which it has no concurrency group, so GitHub cancels none
of its runs ([ADR-902](902-no-ci-before-review-1.md) section 1 point 3); `a38-guard` (one guard run must finish, ADR-863) and `auto-release-pr` (one release step at a time per branch, [ADR-943](943-release-pull-request-within-seconds.md)) are
serialized on purpose (`cancel-in-progress: false`).
The deploy workflows keep their own serialization; nothing of them
changes.

**Control workflows are exempt from rule 1** (the owner's decision; named by Review 2 of #889).
The pure control
workflows - the A38 signal `a38-pr-event.yml`, through it the guard `a38-guard.yml` (`workflow_run` of the signal), the
release source check `platform-release-source.yml` and the release step `auto-release-pr.yaml` - run also on a draft
without the label `ci` and take a runner for a few seconds there (medians 6 s, 28 s, 7 s, 28 s above).
They are not CI
in the sense of rule 1: they build, lint and test nothing, start no service, container or browser, and start no other
workflow but the one start named at the end of this paragraph; they carry the lifecycle of a pull request (its draft and ready state, its review gate, the release branches),
which has to work on a draft too.
The exemption is closed: only the workflows of the list `CONTROL` of
`tests/platform/test_ci_start_rule.py` have it, and that test pins their triggers and their jobs (runner, steps,
commands and actions), so a build or test step added to a control workflow, or a new trigger of the guard, fails it.
A
new control workflow needs the owner's decision and an entry there.
A job that builds or tests anything is light or
heavy and follows rules 1 to 5.
One control workflow starts another since the addendum of [ADR-943](943-release-pull-request-within-seconds.md): the release step dispatches the release source check of each release pull request it opens, and nothing else (`SOURCE_DISPATCH` of the same test).
Since 2026-12-28 it also dispatches the release gate of the one into `main` ([ADR-1821](1821-one-step-production-release-of-dfxswiss-agent.md) section 15, `GATE_DISPATCH`).

**No deadlock of the lifecycle.**
`platform-pr-check` is the required workflow of `.github/pr-guard.json`.
On a draft
without the label its job is skipped, and the lifecycle does not mark a pull request ready on a skipped required run
(`pr_lifecycle.ci_state`).
The flow was (ADR-902 reverses the order of the label and the comment): draft -> defect-free Review 1 comment -> the author sets the label `ci` ->
the light checks run (the `labeled` event) -> the guard marks the pull request ready, and that transition starts
nothing.
A draft that a person marks ready without `ci` gets no run (above).

**Release pull requests.**
`auto-release-pr.yaml` opens them as drafts (#880 `staging` -> `main` and #881 `develop` ->
`staging` were both drafts of `github-actions[bot]` on 2026-12-10).
Since 2026-12-28 `staging` -> `main` opens ready (ADR-1821 section 15); `develop` -> `staging` stays a draft.
Their `pull_request` runs were not held as "Action
required": on the head of #880 (`staging`, c03af7d8) the pull request runs `check`, `release source branch` and `event`
and the push runs `static` and `web` all completed `success` (before this change the light workflows ran on drafts).
Under this rule the light jobs of their `pull_request` runs run when the release pull request is no draft or a draft
with `ci`, and are skipped otherwise.
The push run of the head branch (`platform-static` and, newly, `platform-pr-check`
run on every push to develop, staging and main) still checks the same commit, but while the release pull request is a
draft its `pull_request` run that ends `skipped` comes after that push run, so for GitHub's required checks it is the
newest suite of the workflow on that commit and is the check that counts - and a skip is no evidence that anything
passed.
The guard's lifecycle does not mark such a draft ready: `.github/pr-guard.json` excludes the bases `staging`
and `main`, so the lifecycle does not act on release pull requests at all (`pr_lifecycle`, `scope_decision ==
"exclude"`).
A person sets the label `ci`, which starts the real run of the light checks that becomes the newest suite
and decides the merge; marking it ready alone starts no run.

**Required checks.**
No heavy GitHub job is required: `.github/pr-guard.json` names only `platform-pr-check`, and
`platform-web` left `workflow_approval`.
The branch protection and rulesets of GitHub are settings outside this
repository: if they name `web` (platform-web) or any job of a heavy suite as required, a person removes it there.
Changed by [ADR-1921](1921-the-develop-merge-gate-requires-the-release-gates-light-jobs.md): `.github/pr-guard.json` requires `static` of `platform-static` beside `check` of `platform-pr-check`, and the gate dispatches both for every change.

### 2. The platform CI controller

1. **Kinds.**
   Every check of `.agent/ci.json` has `kind` `light` or `heavy`; a check without `kind` is `heavy`, the safe
   choice (`definition.Check.kind`).
   This repository: `static` light; `platform`, `legacy` and `web` heavy (`web` runs
   what `platform-web.yml` runs, 4 to 7 minutes).
2. **Drafts.**
   A pull request that is a draft without the label `ci` is not even attributed: no audit row, no status,
   no archive, no VM (`controller.light_allowed`).
   Amended on 2026-12-26: where records decide, a Review 1 record of its head without a merge blocker takes the place of the label (`Controller._recorded`).
   Nobody sets the label there and Ready waits for the light checks, so such a draft stood without a check after both of its reviews.
   Neither the record nor the label lifts the attribution (D-12, spec 16 section 18.6): a pull request no session of the platform created stays refused as `pull_request_not_from_agent`, as DFXswiss/backend#6068, which a person opened before the platform existed.
   The head of a release rule keeps the label as its condition.
   A check the record queued and that has not started yet needs the label once the comments decide again (`Head.paused`).
3. **Light checks** of a head start while its pull request is not a draft or carries the label `ci`, also on a release
   rule's head.
   Setting the label starts them on the next poll; a light check still queued when the pull request
   becomes an unlabelled draft again waits ("waiting for the label ci or ready for review").
   They run once per head: a
   label event (any label) and leaving draft never end, restart or hide a check of the head, so a head that ran them
   under `ci` keeps its runs when the guard marks it ready; only a new head starts them anew (the manual command of
   point 5 starts a check that has no run on the head yet).
   A head that never ran them starts them once its pull
   request is no draft.
   This is the controller's own run, which adds no GitHub workflow run, and it happens once per
   head: its `pending` statuses can hold the guard's Ready once, but no later Ready starts it again, so no loop arises
   from it.
4. **Heavy checks never start by themselves**: no Review 1 comment, release rule, label or ready for review starts one.
5. **The manual platform command.**
   A comment on the pull request with a line

   ```text
   /agent-ci run <40-hex head sha> [<check> ...]
   ```

   by a person's GitHub account (`user.type` `User`) with write access to the repository (GitHub's collaborator
   permission `admin`, `maintain` or `write`, the set of the A38 guard's `collaborator_has_write`) starts, for exactly
   that head of an open pull request,
   the named checks of the base's `.agent/ci.json` - without names, every heavy check.
   The controller reads the newest
   100 comments of each repository once per poll with the app's token (one request, answered from the response cache
   while nothing changed) and the permission of each commenting account once per read.
   A command for another head
   starts nothing (`ci.order_dropped reason=not_the_head`, logged once) but is read again on every poll, so a command
   for a head pushed after the poll's list of pull requests applies once that head is listed; a check that already
   has a run on the head is not started twice (push a new commit to run it again) - except one whose run ended
   `error`, a fault of the platform (amendment of #1061, contracts/changes/CI-RETRY.md): a new command that names it
   replaces that run by a new one under its next key; never a light check's run that ended `failure` or `success`,
   also after a restart of the controller, and within one run of the controller no heavy one that ended `success`
   (a heavy one that ended `failure` runs again since the addendum of 2026-12-29, point 7).
   After a restart of the controller a new command runs a heavy check again whatever its end
   (the escape hatch of #889: its red status otherwise keeps blocking the merge), under its next key (the ledger keeps
   the key and end of such a run, `ended`, so the runner never joins the old end).
   A handled command starts nothing again, and nothing runs again by itself except below.
   A light check of that kind also runs again by itself when the hub's retry schedule (`ci_retry` of
   the device state) lists its reason, visibly (`pending` "retry 2/3 after vm_lost") and at most as often as the
   schedule says; a heavy check does so only after a restart of the runner cut it, and such a cut counts as no run ([ADR-1929, amendments](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md)), otherwise only by a new command (ADR-902).
   A light check the command names runs
   also on a draft without the label `ci`, also one that already waits there (queued, or stopped as below): the command
   queues it to start again; an unordered light check that runs when its pull request becomes such a draft again is
   stopped in the runner and waits for the label or ready for review, and then starts under a new key
   (`.../<name>#<n>`), also after a restart of the controller, whose ledger keeps the count while the draft waits.
   The runner never joins a check the controller stopped (`area.NOT_JOINED`): a restarted controller that no longer
   knows the count of a check that ended asks for its first key again, and that check runs anew instead of answering
   the stopped attempt's `cancelled` (post-merge Review 1 of #895).
   A check that ended under a later key than its
   first (a run again after an infrastructure fault, or by a new command) is kept with that key in
   the ledger (`ended`), with its end and status: a restarted controller restores such a check that ended for good -
   `success`, `failure` (`failed`, `timed_out`), or an `error` judged for good (the retry schedule's bound reached,
   its reason not listed, no schedule, a heavy check) - as ended with its status, and it starts nothing until a new
   command names it, also when the runner no longer keeps its key (it is never joined under the old key);
   every ended run of a heavy or ordered check is kept too, so a new command after a restart takes its next key
   (amendment of #1061).
   Every heavy check that has a run on a head gets
   its own status `agent/<name>`, in every setting of the repository's `statuses`, also `aggregate`
   (`controller.posts_check`).
   **Restart:** a replay never starts a check again; only a new comment does.
   The controller's restart ledger
   (`open-heads.json` of #888) keeps every handled command, by comment ID with its head and names (`orders`), for as
   long as the read of the newest 100 comments returns it - also while its pull request is closed or its head is pushed
   over, because a reopen or a push back makes that head current again; a failed read forgets nothing - and every
   command not applied yet (`pending`); a ledger without `orders` (written before #895) makes the first successful
   and complete read of each repository's comments mark the commands it returns handled without applying them, so the deploy replays none.
   A comment the read cannot judge (`ci.order_unjudged`) makes the read incomplete: its other commands apply, but it
   forgets no handled command, and a repository still seeding applies nothing and stays seeding.
   A restarted controller skips every comment the ledger names, so a heavy check that had ended is not
   started again - also when the runner no longer joins its key (it keeps a key for `KEEP_S`, one hour, and forgets it
   when it restarts), so a flaky failure never comes back `success`.
   A heavy check that was queued or running at the
   restart comes back from the ledger's head (`Controller._resume`), also on a draft without the label `ci` (the
   controller follows such a head again for exactly that), and ends with its result instead of staying `pending`.
   For
   one that had ended, the restarted controller starts the light checks alone and posts an `agent/ci` of them alone
   (`success` "1 of 1 passed") under the same digest.
   The heavy check's own `agent/<name>` from before the restart
   stays on the commit, so the merge gate (point 9) still finds that it ran, and a `failure`, `error` or `pending`
   there refuses the merge whatever `agent/ci` says (`test_start_rule.py`
   `test_a_restart_never_starts_a_heavy_check_that_ended_again`, `test_merge.py`
   `test_a_green_aggregate_does_not_hide_a_failed_heavy_check`); a person who wants it run again posts a new command.
   GitHub's branch protection, where it requires only `agent/ci`, does not see that status; there the merge gate of
   `github.merge` is what holds.
   A session posts such a comment only on a person's explicit order, with its
   `github.comment`; the comment is content of the pull request, as the comment rules of the harness ask.
   Alternatives: a hub or runner operation would need a new operation type, its schema, rights and an executor on
   every device; a command line of `agent-ci` would need a shell on the pool device.
   The comment needs neither, uses
   the reads the controller already does, and leaves the record of who ordered what on the pull request.
6. **Review 1 hold** (ADR-655): it stays for heavy checks only.
   A heavy check started by the command waits for the
   defect-free Review 1 comment of its head, as the full suite always did ("Full suite after Review 1" of
   `docs/a38.md`); the head of a release rule's pull request is not held.
   Light checks are not held: the owner's rule
   is that the label `ci` (or a pull request that is no draft) starts them, and the harness order runs the quick
   checks before Review 1 (superseded by ADR-902: light checks wait for Review 1, and `ci` is set before the comment).
   With the label `ci` set after the defect-free Review 1 comment, as the flow of section 1 has
   it, both orders agree.
7. **A newer head** ends the checks of the older head in the same poll, also the running ones (`superseded`; existed,
   now proven by `test_start_rule.py`).
8. **Order when room is short** (ADR-817): within a rank the head the controller accepted first goes first (before:
   the head whose Review 1 comment came first, which light checks no longer wait for).
9. **Merge gate** (`github/merge.py`): it requires the status of every light check of the base's definition, and of a
   heavy check only when the app posted any status of it under the base's digest for the head (it ran or was
   started).
   A heavy suite that did not run is no missing check; one that ran and failed blocks, also behind an
   `agent/ci` `success` (the state of the head's checks counts every context's newest status).
   A base whose checks
   are all heavy and none ran requires nothing from agent CI.
   The gate takes an `agent/ci` `success` for every required
   check, so the controller posts it only once every light check of the definition has a run that passed: while one
   has none - a draft without the label `ci` where a command ran only a heavy check - the aggregate stays `pending`
   ("light not started", `controller.Head.summary`), also in the moment after the draft is marked ready and before the
   next poll queues its light checks (post-merge Review 2 of #889).

### 3. Other repositories with `.agent/ci.json`

- **A private product repository** (`format`, `checks`, `test`): with the default `heavy` all three become
  manual-only until its file names kinds; a pull request of it adds them and depends on this change (a definition with
  `kind` is refused by a controller without this change): merge and deploy this one first, then that pull request.
- **A private tools repository**: its checks name no kind, so after this change every check of it is heavy - nothing starts by
  itself, the merge gate (if switched on for it) requires nothing until a check ran, and a person starts them with the
  command.
  It keeps that state until a pull request of it names `kind` for its light checks.

## Consequences

- A session never sets a label to start a heavy suite and never starts one by itself; it sets the label `ci` on its draft
  only after a defect-free Review 1 comment names the current head - since [ADR-983](983-label-ci-only-after-a-defect-free-review-1.md)
  the hub refuses it before then, and before then only a person sets `ci` -, which since
  [ADR-902](902-no-ci-before-review-1.md) starts nothing by itself: the light checks start once the Review 1 comment of the
  head exists, and on a draft whose label came after that comment the platform starts the gate once per pull request and
  head - when it adds `ci` itself, and through its CI controller when a person set it - while a second review comment of
  the same kind for the same head with the same result is refused
  ([ADR-1145](1145-one-review-comment-per-head.md), `images/harness/RULES.md`).
- A heavy suite that did not run is no failure of a change; it runs when a person orders it, before a release or when a
  change needs it.
- `platform-web` no longer runs on a push to develop: a web change is checked by hand (or by the platform command
  for the check `web`) when a person asks for it.
- The guard turns a draft ready only after the label `ci` and its green light run; marking ready starts no run, so the
  pull request stays ready.
  A draft a person marks ready without `ci` keeps its skipped draft run; the guard returns
  it to draft only when no write hold applies (section 1).
  Before any merge, the light checks need a real `success` run
  on the head (`ci`, or a commit pushed while it is not a draft); a pull request whose newest light checks are skipped
  is not merged.
- Enforcement: `tests/platform/test_ci_start_rule.py` fails for any workflow or job outside the explicit allowlists that
  can start automatically; a light or control job with a service, container, Docker build or `docker://` image, a
  started service (`systemctl start`, `service <x> start`, `pg_ctl`, `initdb`) or a browser; a control step that calls a
  build or test tool or an action not pinned for it; an automatic job that starts another workflow run or a heavy
  suite's command; a missing gate or pull request types other than exactly `opened, synchronize, reopened, labeled`
  (also `ready_for_review` added back); a light workflow whose triggers
  are not exactly `pull_request`, `push` to exactly develop, staging and main, `workflow_dispatch` (and optionally
  `workflow_call`); a concurrency group other than the shared one, or a serialized or deploy workflow that would
  cancel; a schedule, `workflow_run` or `pull_request_target` outside the control workflows; or a label other than
  `ci` in a job condition; it also checks the kinds of `.agent/ci.json`.
  `tests/platform/runner/ci/test_start_rule.py` and the gate cases of `tests/platform/runner/github/test_merge.py`
  prove the controller and the merge gate.

## Addendum: the release gate starts the heavy suites of the newest staging head

Decision point 4 no longer holds for the newest head of `staging` in `DFXswiss/agent`: by the owner's words quoted in [ADR-1065](1065-a38-test-and-review-protocol.md) section 8, the release gate dispatches each heavy suite that has no run at that head, once per head, in every judging run (`workflow_run`, comment, pull request, dispatch on main and schedule events).
Since [ADR-1065](1065-a38-test-and-review-protocol.md) section 11 (the default CI budget) neither a push nor the release gate starts a heavy suite.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): point 4 holds for every head again, and no release needs a heavy run on its head; a whole suite starts only when a person orders it.
Every other branch keeps point 4.

## Addendum of 2026-12-29: a member runs ended checks of a head again

The owner's rule [E-102](../KONZEPT.md#e-102) asks for what "Re-run jobs" does on github.com.
Until now a check that failed or passed never ran again on its head: only an `error` did, by a new command, and a push was the only other way.

1. A member with write rights in the workgroup names ended checks of the current head of an open pull request, and each runs again whatever its end was, light or heavy (`rerun` of `POST /v1/workgroups/{wg}/ci-starts`, `task ci-rerun`, `pr ci-start --rerun`).
   GitHub asks for write access as well.
2. It takes the way of a member's start: the hub stores it and answers at once, and the CI controller takes it once and queues the check under a new key in the same run.
   A check that is still open goes on.
3. The hub refuses no rerun for a missing Review 1, because a check that ended had started under the rule already.
   The controller's own hold stays, so nothing runs on a head without its Review 1 ([ADR-902](902-no-ci-before-review-1.md)).
4. A release pull request a task leads takes a rerun only from a workgroup of its tasks, like every other pull request.
   One no task leads has no workgroup at the hub, so the hub takes its rerun from any workgroup of the organization, and the controller decides.
   The controller takes a rerun only for the workgroup that bears the head's run, which is the repository's for a release rule and else that of the task the head is attributed to, and refuses every other one (`other_workgroup`, since [ADR-4463](4463-an-admin-starts-the-platforms-checks-and-a-pull-request-outside-the-core-repositories-gets-them.md)).
   It also refuses a rerun that names a heavy check without a run on the head under its current definition, whoever asks (`unknown_check`): it knows the runs from its own ledger, never from a status of the head, so a rerun never starts a heavy suite for the first time.
   A member starts such a check with a plain start.
   So a rerun of a pull request with tasks of two workgroups counts only from the one whose task bears the run.
   An open rerun blocks a second one of the same check only within its workgroup, and the members' starts of the workgroups of a device take turns on its page, so no workgroup holds up another one's.
5. A session asks for the same with the operation `ci.rerun`.
   It acts for the owner of its task, whose write rights the hub checks as for the member's own rerun, because a session has the rights of the person it works for.
   It names the checks itself after it read with `get_task` how each ended, so the device decides nothing (E-76).
   A session never starts a heavy suite itself, so the hub refuses its rerun at once (`not_ended`) unless it keeps a final result of every named check, `agent/<name>`, on the head, and the controller judges the run itself (point 4).
   The device reads a session's rerun in a list of its own (`session_reruns`), so a controller from before that rule takes none.
   A light check has no result of its own where the repository's `statuses` are `aggregate`, so only a member runs it again there.
6. A heavy check the restart of a runner cut runs again by itself, each time ([ADR-1929](1929-heavy-checks-start-by-themselves-on-the-staging-to-main-release-pull-request.md), amendments of 2026-12-28 and 2026-12-30); this addendum changes nothing there.
7. A plain start or the comment command that orders a heavy check whose run ended `failure` runs it again under its next key, in the same run of the controller too.
   Before, that worked only after a restart of the controller; until then the hub showed the start as `taken` and nothing ran, as for the check `test` of DFXswiss/backend#7169 on 2026-12-29.
   It gives nobody a new right, because the same member may start every heavy check of the head by a plain start.
   Unlike a rerun (point 4), a plain start counts from every workgroup with a task of the pull request, so a member of a second one may repeat such a check too.
   A check that passed and a light check that failed still run again only by a rerun.
8. A run that ended `cancelled` while its head is still the followed one, such as by used-up credit, shows the status `error`, and a plain start or the comment command treats it like an `error`: the check, light or heavy, runs again under its next key, also after a restart of the controller, whose ledger keeps such an end.
   Nothing runs it again by itself, because the hub's retry schedule names faults only.
9. A check a start or a command names may have ended without the controller having seen it yet.
   So the controller asks the runner for the state of every running check it names before it judges the order, for a plain start and the comment command as for a rerun.
   Without an answer the order stays pending and is asked again on the next poll, so none is shown as `taken` and then lost.
   It is then judged by the end the runner answers, so a heavy check that fails in that time runs once more.
   A check whose start got no answer waits in the same way, because the runner may have run it to its end already; the ledger keeps that, so a restart of the controller changes nothing.
   When a run of the check begins before the order is judged, because the hub's retry schedule queues it again or because it was queued and now starts, that run is the one the order waited for, and no other follows.
   The same holds for a start of the hub whose end the hub has not confirmed yet, because its answer was lost.
   Such a start never changes the key of the run, because another controller may have taken it: a run that may join an earlier end which the start runs again fulfils nothing, and the start counts once it is confirmed.
   When the runner refuses that run, nothing began, so the order stays open.
   A newer order of the check asks for it anew; one without names does so only for the checks of its kind.
   Only when the base's definition changes before the order is judged does the order still start the check under the new one.
   An order without names keeps its kind meanwhile: the hub's own starts light checks alone and a member's heavy ones alone, so a check whose kind the base changes does not start by it.
10. A head that is pushed back, or a definition of the base that comes back, brings the checks back that ran under it.
    The runner joins an ended check of the same key for a while, so the controller remembers the keys of the runs it left for longer than that, in its ledger too.
    A check goes on there under the key of its last run, so a later success never turns back into an earlier failure.
    A new order of a check that ended red there, or was still open when the head or definition was left, runs it under a key none of them used, instead of showing the old failure again.
    That holds also when the check already waits there for room and the order comes later.
    A rerun knows such an earlier run too, so it is not refused for a heavy check after the pull request was closed and reopened.
    A check that passed keeps its end, as in point 7, and a light one that ended `failure` as well.
