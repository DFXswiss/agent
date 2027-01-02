# ADR-1921: The develop merge gate requires the release gate's light jobs

Status: Proposed (2026-12-21).
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 10 (which light checks a merge requires) and [ADR-902](902-no-ci-before-review-1.md) (the gate dispatches `platform-static` for every pull request).
It amends [ADR-552](552-tests-of-public-repositories-run-on-github-actions.md), [ADR-863](863-heavy-suites-only-by-manual-start.md) and [ADR-889](889-one-ci-start-rule.md) (`platform-static` is a required workflow) and [ADR-1471](1471-a-merge-queue-on-develop.md) (its alternative "`static` as a second required check").
It amends [ADR-957](957-fewer-ci-runs-per-head.md) (`platform-static` also runs on the merge queue of develop).
It amends [ADR-1145](1145-one-review-comment-per-head.md) (the CI controller counts a head as started only when each light workflow has a run on it).
Status of 2026-12-21 ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), WP-29c): the runner's pre-check of `github.merge` judges no light checks any more; the hub's merge executor judges them (`agent_hub.automerge.rules.light`) and refuses with its own reason (`checks`).
The device codes `checks_rule=<code>` of decision 1 remain only for the device's auto-merge attempt until #1938 (WP-29a) and for runners of version 6 or of version 7 before WP-29c.
Corrected on 2026-12-21 by the owner's order (section "Correction of 2026-12-21 (owner order)"): no ruleset or branch rule of `develop` requires a status check, and the rule files of `develop` are withdrawn.
Amended on 2026-12-27 by the owner's order ([amendment](#amendment-of-2026-12-27-red-light-checks-show-before-staging)): the light checks run and show on every feature pull request and on `develop`, also where no task leads the pull request; the correction of 2026-12-21 stands, GitHub holds nobody's merge by hand, and the rule file of `staging` is withdrawn as well.
Extended on 2027-01-01 ([amendment](#amendment-of-2027-01-01-the-platforms-own-checks-without-a-task)): the hub's CI controller does the same where the platform runs the light checks itself.
Point 6 of that amendment is amended by [ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md): a start by hand needs a Review 1 of the head without a defect, except on a pull request no task leads.
The merge queue stays withdrawn.
Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): the heavy suites are no longer judged on `staging`; the release into `main` needs fresh results of the heavy tests, and `release suites` is removed.
Amended on 2026-12-28 by [ADR-3726](3726-what-a-person-may-do-on-github-works-on-the-platform.md): the "merge by hand" of the amendment of 2026-12-27 works on the platform too.
A person merges there through their own GitHub account, light checks that are red or missing are a condition they name, and the hub's own merges keep needing them green.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: Every merge the platform makes into `develop` requires both light jobs the release gate judges, `check` of `platform-pr-check` and `static` of `platform-static`, on exactly the merged head.
  The gate `ci after review 1` starts both for every pull request, and a light test keeps the develop merge gate equal to the release gate's light set.
  No ruleset holds a person's merge by hand on a check, and no merge queue of `develop` is applied (correction of 2026-12-21, confirmed by the amendment of 2026-12-27).
  A second light test keeps every automatic CI run of `staging` automatic on `develop` too.
  By the owner's decision only the light checks are mandatory before `develop`; the heavy suites stay manual and are judged on `staging`.
  By the owner's rule no CI run starts automatically for `staging` that does not also start automatically for `develop`.

(Numbered after its pull request, `adr/README.md`.)

## Owner decisions of 2026-12-21

- The heavy suites (final): only the light checks are mandatory before `develop`, exactly the light workflows the release gate judges (`platform-static.yml` with `static`, `platform-pr-check.yml` with `check`).
  The heavy suites `test`, `platform-runner`, `platform-web`, `platform-web-e2e` and `release suites` stay as they are: started by hand and judged on `staging` by the release gate.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): they stay manual, and the release into `main` reads their results instead of a run on `staging`.
- The rule for `staging`, in the owner's words: „auf staging darf es keine automatischen ci läufe geben die nicht auch auf develop automatisch sind“.
  In English: no CI run may start automatically for `staging` unless it also starts automatically for `develop`.

## Correction of 2026-12-21 (owner order)

Confirmed by the amendment of 2026-12-27 below, which extends it to `staging`.

- On 2026-12-21 the owner could not merge pull request #1969 by hand: GitHub blocked the merge because the ruleset "develop CI on the current head", created that evening from decision 5 and `runbooks/ci-rules/develop.json`, required the status checks `check` and `static`, which had not run yet.
- His words, said twice: „das will ich nicht, ich habe diese pflicht prüfungen nie entschieden und nie gewollt, sofort entfernen“.
  In English: "I do not want this, I never decided on these mandatory checks and never wanted them, remove them at once".
- The ruleset was deleted on GitHub on this order on 2026-12-21 at about 22:14 CET.
- No ruleset or branch rule of `develop` requires a status check.
- Neither `runbooks/ci-rules/develop.json` nor `runbooks/ci-rules/develop-merge-queue.json` exists any more, and no session or person applies such a rule to `develop` again.
  Since 2026-12-27 a `develop.json` stands there again, disabled and without a rule (amendment below).
- A person can always merge a pull request into `develop` by hand, and GitHub does not block that merge on a check.
- This covers the `develop` rulesets of the other repositories that [ADR-871](871-agent-dfx-swiss-the-only-approval-authority.md) section 2 names as well (`app`, `wallet-api`, `front-api` and the API repository): no instruction applies a required status check, `agent/approval` included, to a `develop` branch; their `staging` and `main` rules stay as ADR-871 decided.
- The merge queue ruleset of `develop` ([ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md), [ADR-1471](1471-a-merge-queue-on-develop.md) section 5) is not applied: a required merge queue would also block a person's direct merge.
- Unchanged: what the hub requires before its own automatic merge (decision 1, `lifecycle` of `.github/pr-guard.json`), the gate `ci after review 1` (decision 2), the release gate of `staging` -> `main`, the rule for `staging` (decision 6) and the rules against deletion and forced pushes and the pull request rule of the existing rulesets.
- `tests/platform/test_develop_merge_gate.py` fails when a file under `docs/platform/runbooks/ci-rules/` that targets `develop` requires a status check or a merge queue.

## Amendment of 2026-12-27: red light checks show before staging

The owner's order of 2026-12-27, in the owner's words: «wir sollten als erstes sicherstellen dass wir die rote ci bei leichten tests schon im develop und feature branch erkennen und nicht erst im staging»; and, on its scope: «die regel gilt übrigens für alle A38 Repos!»

The occasion: on 2026-12-27 #3028 was merged into `develop` without one light run on its head, and #3408 was merged into `staging` while `check` of its head had failed.
A pull request no task leads never got the light checks: the hub starts them on a clean Review 1 record, and it orders reviews only for the pull request of a task.

The owner's correction of the same day, 19:52 UTC, in the owner's words: «github blockiert jetzt manuelle merges von mir, das ist ein fehler»
In English: "GitHub now blocks my merges by hand, that is a mistake".
The first form of this amendment had added a rule file for `develop` and had both rule files applied as rulesets without a bypass; both rulesets were deleted on GitHub again.

Decision:

1. GitHub never holds the owner's merge by hand.
   The correction of 2026-12-21 above stands in full, and it now covers `staging` as well.
2. `runbooks/ci-rules/develop.json` and `runbooks/ci-rules/staging.json` are withdrawn: each is disabled and holds no rule, so it holds no merge even if somebody applies it.
   No session or person writes, proposes or applies a ruleset that requires a check and has no bypass for the owner.
3. Open, for the owner: whether a ruleset with a bypass for the owner is wanted.
   Until the owner decides it, none is written, and nobody applies `runbooks/ci-rules/main.json` either, which has no such bypass; that file stays as the list of what the release into `main` needs.
4. The hub's own merges into `develop` and of `develop` -> `staging` need green light checks on exactly the merged head, as decision 1 below says.
5. Everyone else sees the result before the merge: the light checks run on the head of every feature pull request and on every push to `develop`, and show there as counted results.
   Whoever merges by hand reads them on the head; GitHub does not refuse the merge.
6. The result of a dispatched run shows on the pull request as the commit statuses `platform-pr-check / check (workflow_dispatch)` and `platform-static / static (workflow_dispatch)`, because GitHub does not count the check runs of a dispatched run ([ADR-2111](2111-dispatched-runs-report-a-commit-status.md)).
   When they did not start by themselves, anyone with write access starts the light checks of a head by hand, once its Review 1 has no defect or when no task leads the pull request ([ADR-3478](3478-review-1-then-the-light-checks-then-the-heavy-runs.md)):
   `gh workflow run platform-pr-check.yml --ref <branch> -f head=<head sha> -f pr=<number>`, and the same with `platform-static.yml`.
   For the head of `develop` a re-run of its push run renews the result.
   A pull request from a fork gets no dispatch; a person takes its change into a branch of this repository, as [ADR-902](902-no-ci-before-review-1.md) says already.
7. A pull request no task leads gets its light checks from the hub without a Review 1 (`agent_hub.prflow.unled`).
   That is a third narrow exception to "no CI before Review 1", because that rule is what kept them away; for every pull request of a task it stays as it is.
   - No task leads it when no open task is linked to it as the coordinator drives one and five minutes passed since it was opened, because the link of a task is stored a moment after the pull request.
   - The hub starts them on every new head while Review 1 of that head is missing, and starts red ones once more where it does so for every pull request.
   - It never does so for a fork, for a held pull request, for one with a merge conflict, and in a repository whose light checks the platform runs itself: there the hub's CI controller runs them (amendment of 2027-01-01 below).
   - It orders no review for it and neither marks it ready nor merges it on this ground.
   - When no start helped, it records the question `ci_lost` as for every other pull request (#3643).
   - It holds in every coordinated repository, not in this one alone.
8. The rule belongs to the standard and holds for every repository that adopts A38 ([docs/a38.md](https://github.com/DFXswiss/agent/blob/develop/docs/a38.md#start-and-budget-of-the-checks)).

## Amendment of 2027-01-01: the platform's own checks without a task

Point 7 of the amendment of 2026-12-27 left out a repository whose light checks the platform runs itself: its checks started on the review record alone, and a pull request no task leads has none.
The order of 2026-12-27 names every feature pull request and every repository that adopts A38, so the gap is closed.

1. The hub's own CI controller (`agent_hub.cicontrol`) runs the light checks of a pull request no task leads without a Review 1, by the rule of point 7 (`prflow.unled.IS_ONE`): no open task is linked to it, and five minutes passed since it was opened.
   As in point 7 a draft gets them too, and every new head does.
   A held pull request and one with a merge conflict get them as well, because these checks read the head alone and their result holds and merges nothing.
   Narrower than point 7, since the follow-up of #5134: an open task that is responsible for the pull request in another way, such as one that took it over, keeps the Review 1 hold, and the pull request has to go into the default branch.
2. Only a head that is proven to lie in the repository itself gets them, by the kept facts or by the hub's mirror of GitHub.
   A fork gets none, and neither does a head nobody has proven yet.
3. The task the pull request still has bears them, also a closed one; where there is none the fixed task of the organization does, as for a release.
   The audit row then has the basis `repository_task`, and every later row of the head keeps the basis it was taken on.
   An organization without a fixed task gets no such check.
4. That extends D-12 of [spec 16](../spec/16-ci-runners.md) a second time, after the release rule; its security review stands there in section 18.1c.
5. It changes nothing else: no review is ordered, nothing is marked ready or merged on this ground, and a start by hand still needs a task.
6. The controller of a device keeps its rule.
   While one still asks for its starts the hub takes no head, so the amendment takes effect by itself once none does.
   Nor does the hub then let a head it took before go without a Review 1.

## Context

- On 2026-12-21 `develop` turned red in `check` and in `static` after #1892 and #1913 were merged.
- The rulesets of `develop`, `staging` and `main` held only the rules against deletion and forced pushes and the pull request rule, and no required status check, so GitHub merged a pull request into `develop` with no check at all.
- #1892 and #1913 were marked ready and merged by a person's account within six seconds each (13:32:11 and 13:32:17, 14:01:55 and 14:02:01 UTC), outside the hub's auto-merge, so no merge rule of the platform judged them.
- No Review 1 comment named their heads, so the gate `ci after review 1` dispatched neither light workflow; the heads carried only the skipped jobs of the canceller, which GitHub rolls up as success.
- The trusted `.github/pr-guard.json` required only `check` of `platform-pr-check` in `lifecycle`; `static` of `platform-static` counted only once it ran, since the gate started it only for the paths of its script.
- The release gate of `staging` -> `main` (`.github/workflows/platform-release-gate.yml`) judges `platform-static` and `platform-pr-check` (its table `LIGHT`) and the heavy suites `test`, `platform-runner`, `platform-web` and `platform-web-e2e` (its table `HEAVY`), which a person starts through `release suites`.
- So a change could reach `develop` that the release gate later refuses, and nothing between the two gates noticed the difference.

## Decision

1. The trusted `.github/pr-guard.json` requires both light workflows in `lifecycle.required_workflows` and their jobs `check` and `static` in `lifecycle.required_checks`.
   Every merge of the platform (`github.merge`, auto-merge, the hub's merge executor) reads that file, so a head whose `static` is missing, skipped, cancelled or still running is refused like one whose `check` is (`checks_rule=light_missing`, `light_failed` or `light_pending`).
   The rule needed no code change: `agent_runner.github.checks_rule` and its hub copy `agent_hub.automerge.rules.light` already judge every required workflow and check this way; tests with this repository's own file prove it for both.
2. The gate `ci-after-review-1.yml` dispatches `platform-static` for every pull request after Review 1, as it does `platform-pr-check`: a required job must never wait for a run that nothing starts.
   Its script's table `LIGHT` keeps its form; both entries are `None` (every change), and its SHA-256 pin in `tests/platform/test_ci_start_rule.py` is renewed, which needs a person's review.
   The budget of a feature pull request is unchanged: its allocation already counted `static` at its two minutes (`tests/platform/test_ci_budget.py`).
   The budget of the merge queue event rises from 420 to 540 seconds, since `static` runs there beside `check`; since the correction of 2026-12-21 no queue of `develop` is applied, so that event does not start.
3. What a feature pull request's dispatch runs covers what a push to `develop`, `staging` or `main` runs: `check` runs the web consistency and UI tests and the static checks of the web client and the E2E harness on a dispatch, `static` runs them on a push.
   Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (owner decision of 2026-12-22): a push runs none of them; the dispatch still covers every check a push runs, and the release head gets them in `platform-web` of the release suites.
   Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): `platform-web` runs them in an ordered run on `develop`, and the release into `main` needs its fresh results.
   Changed by [ADR-2546](2546-the-web-checks-run-when-a-pull-request-changes-what-they-read.md): the dispatch runs them when the pull request changes what they read, and only the Python checks of `e2e/platform` otherwise.
4. `tests/platform/test_develop_merge_gate.py`, a light consistency test, fails as soon as the develop merge gate and the release gate diverge.
   It reads the release gate's table `LIGHT` from its script, the job names of those workflows, the trusted lifecycle, the gate's `LIGHT` table and the `merge_group` triggers, and runs the light jobs' steps with stubbed commands for a push, a dispatch and a merge queue run.
   ~~It also read the two rulesets of `develop` (`runbooks/ci-rules/develop.json`, `develop-merge-queue.json`).~~
   Corrected on 2026-12-21 (section "Correction of 2026-12-21 (owner order)"): both files are deleted, and the test now fails when a file under `docs/platform/runbooks/ci-rules/` that targets `develop` requires a status check or a merge queue.
   No heavy suite is part of the develop requirement, by the owner's decision above.
5. Withdrawn on 2026-12-21 by the owner's order (section "Correction of 2026-12-21 (owner order)").
   ~~The branch rule of `develop` (`runbooks/ci-rules/develop.json`) requires `check` and `static` from GitHub Actions (app 15368), with `strict_required_status_checks_policy` false and no bypass actor, so no account, also not an owner's, merges a head without both green.
   A person applies it as a ruleset of its own after this change is merged.~~
   No ruleset or branch rule of `develop` requires a status check, and none is applied; a person merges a pull request into `develop` by hand without GitHub blocking the merge on a check.
   ~~The rule files of `staging` and `main` stay as they are until the owner decides.~~
   Changed by the amendment of 2026-12-27: the file of `staging` holds no rule any more, and nobody applies that of `main` until the owner decides about a bypass.
   `platform-static.yml` names the same `merge_group` trigger as `platform-pr-check.yml`, and its first step accepts only `refs/heads/gh-readonly-queue/develop/...`; the trigger stays dormant, since GitHub sends `merge_group` only where a ruleset of the base requires a merge queue.
   ~~The queue's ruleset (`runbooks/ci-rules/develop-merge-queue.json`: `merge_queue` with the values of ADR-1471 section 5 and the required checks `check` and `static`) cannot be switched on today; a person applies it once the hub enqueues (ADR-1471 section 5).~~
   The merge queue ruleset of `develop` is not applied and its file is deleted: a required merge queue would also block a person's direct merge into `develop`.
6. `tests/platform/test_staging_ci_parity.py`, a light consistency test, enforces the owner's rule for `staging`.
   It reads the triggers of every workflow (`push`, `pull_request`, `pull_request_target` and `merge_group` with their branch filters in GitHub's pattern syntax, `workflow_run` with its branch filter, every other automatic event as not tied to a branch) and compares them trigger by trigger: every automatic event that starts a workflow for `staging` must start it for `develop` too.
   For the light workflows the gate dispatches after Review 1, that dispatch counts as their pull-request start for `develop`; a pattern the test cannot read fails it loudly.
   Allowed by name is only `platform-release-source.yml`, which fails a pull request into `staging` that the release bot did not open and runs no test; the test asserts that it really starts for `staging` alone, so the list holds no dead entry.
   `auto-release-pr.yaml` and `platform-release-gate.yml` need no entry, since every trigger of theirs that reaches `staging` reaches `develop` too.
   Today only `platform-static.yml` and `platform-pr-check.yml` run tests automatically for `staging`, and both run on `develop` as well; the heavy suites start only by hand or as called workflows.
7. The CI controller counts a head as started (`gate_started`, ADR-1145) only when each light workflow the repository has has a run on it, not when one has.
   A Review 1 comment from before `platform-static` became required dispatched only `platform-pr-check`; with one run counting, the controller never started the gate again for the missing `static`, so such a pull request stayed at `light_missing`.
   The gate dispatches only the workflows without a run on the head, so the restart costs only the missing one.
   A head the controller already recorded as gated in its ledger is not read again; for such an open pull request a person dispatches the gate once (`gh workflow run ci-after-review-1.yml -f pr=<n>`).

## Consequences

- A pull request into `develop` costs one more run of `static` (at most two minutes) when its change is outside the former paths of `platform-static`, for example a change of Markdown or of `web/` alone.
- A head behind `develop` may merge while both checks are green on it; since no merge queue of `develop` is applied (correction of 2026-12-21), two pull requests green alone can still turn `develop` red together, and the push run of `develop` shows it.
  Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (an owner decision): this holds for the checks a push still runs, the Python lint and types and the JSON, Markdown and platform consistency checks.
  A web or E2E static finding, a failing web consistency or UI test or a failing release build check of two pull requests together shows in `platform-web` of the release suites on `staging`.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): it shows in the next run of those jobs on `develop`.
  Changed on 2026-12-31 (#4680): a head behind `develop` in a file it changes itself is no longer merged by the hub on its old checks; the hub takes `develop` in first ([ADR-1660](1660-merge-requests-merge-grants-and-one-merge-executor.md) section 4, "The base is taken in").
  Changed on 2027-01-02 (#5748): that holds for every head behind its base, whatever files the base changed, and where the merge rule says so the light checks run on the merge result instead.
  A pull request of an author the hub does not write for is not merged by the hub while it is behind: its request ends with `base_unwritable`.
  Only a merge a person makes or asks for, or a push to `develop` the hub has not heard of yet, can still turn `develop` red this way.
- ~~Once the queue is on, each queued pull request costs one more run of `check` and `static` on its merge result.~~
  Withdrawn on 2026-12-21: the queue of `develop` is not applied; the budget of `tests/platform/test_ci_budget.py` keeps its allocation for a `merge_group` run, which no event starts.
- A pull request a person merges by hand into `develop` is not held by GitHub on a check; the person checks the light checks of its head as CONTRIBUTING.md says (correction of 2026-12-21).
- The platform check `static` of `.agent/ci.json` keeps its paths (`STATIC_PATHS` of `scripts/agent_ci_check.py`); it is no check of the develop merge gate.

## Alternatives considered

- **Require the heavy suites before `develop`**: they would exceed the default CI budget of CONTRIBUTING.md and break the manual start of [ADR-863](863-heavy-suites-only-by-manual-start.md); the owner decided against it.
- **Require `static` only in the branch rule**: the hub's merges would still pass a head without `static`, and the rule and the hub would judge differently.
  Since the correction of 2026-12-21 no branch rule of `develop` requires any check; only the hub's own merges require them.
- **Keep the path prefixes and require `static` only for its paths**: a required check that a path filter skips can never pass, so every other pull request would wait forever.
- **A strict rule (head up to date with `develop`)**: every move of `develop` would void the checks and the reviews of every open head and need a merge of `develop`, a new Review 1 and new light runs; the merge queue checks the merge result instead, once per merge.
  Since the correction of 2026-12-21 the merge queue of `develop` is not applied, so nothing checks the merge result before a merge; the push run of `develop` shows it afterwards.
  Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (an owner decision): the push run of `develop` shows a broken merge result only in the checks a push still runs; the web and E2E static checks, the web consistency and UI tests and the release build checks of the merge result run in `platform-web` of the release suites on `staging`.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): that run is the ordered run of the heavy suites on `develop`.
- **An up-to-date rule in the hub**: it would duplicate what the queue checks at GitHub for every merge, the hub's included, and could only diverge from it.
  Since the correction of 2026-12-21 the queue is not applied; this alternative stays rejected, and the push run of `develop` remains the check of the merge result.
  Changed by [ADR-1998](1998-only-light-checks-run-automatically-on-a-push.md) (an owner decision): the push run of `develop` checks the merge result only with the checks a push still runs; the web and E2E static checks, the web consistency and UI tests and the release build checks of the merge result run in `platform-web` of the release suites on `staging`.
  Changed by [ADR-2559](2559-releases-need-fresh-results-of-the-heavy-tests.md): that run is the ordered run of the heavy suites on `develop`.
