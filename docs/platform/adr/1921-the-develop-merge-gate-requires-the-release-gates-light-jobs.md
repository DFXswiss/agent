# ADR-1921: The develop merge gate requires the release gate's light jobs

Status: Proposed (2026-12-21).
It amends [ADR-1153](1153-a-merge-never-waives-review-2-or-its-fixes.md) decision 10 (which light checks a merge requires) and [ADR-902](902-no-ci-before-review-1.md) (the gate dispatches `platform-static` for every pull request).
It amends [ADR-552](552-tests-of-public-repositories-run-on-github-actions.md), [ADR-863](863-heavy-suites-only-by-manual-start.md) and [ADR-889](889-one-ci-start-rule.md) (`platform-static` is a required workflow) and [ADR-1471](1471-a-merge-queue-on-develop.md) (its alternative "`static` as a second required check").
It amends [ADR-957](957-fewer-ci-runs-per-head.md) (`platform-static` also runs on the merge queue of develop).
It amends [ADR-1145](1145-one-review-comment-per-head.md) (the CI controller counts a head as started only when each light workflow has a run on it).
Status of 2026-12-21 ([ADR-1932](1932-the-minimum-runner-version-rises-for-vm-operation-only.md), WP-29c): the runner's pre-check of `github.merge` judges no light checks any more; the hub's merge executor judges them (`agent_hub.automerge.rules.light`) and refuses with its own reason (`checks`).
The device codes `checks_rule=<code>` of decision 1 remain only for the device's auto-merge attempt until #1938 (WP-29a) and for runners of version 6 or of version 7 before WP-29c.

- [KONZEPT](../KONZEPT.md): [E-60](../KONZEPT.md#e-60), [E-88](../KONZEPT.md#e-88)
- Deviates from DESIGN.md: no
- Summary: Every merge into `develop` requires both light jobs the release gate judges, `check` of `platform-pr-check` and `static` of `platform-static`, on exactly the merged head.
  The gate `ci after review 1` starts both for every pull request, a light test keeps the develop merge gate equal to the release gate's light set, and the branch rule of `develop` that a person applies requires both, without strict and without a bypass actor.
  Both run on the merge queue of `develop` too, whose ruleset a person applies once the hub enqueues.
  A second light test keeps every automatic CI run of `staging` automatic on `develop` too.
  By the owner's decision only the light checks are mandatory before `develop`; the heavy suites stay manual and are judged on `staging`.
  By the owner's rule no CI run starts automatically for `staging` that does not also start automatically for `develop`.

(Numbered after its pull request, `adr/README.md`.)

## Owner decisions of 2026-12-21

- The heavy suites (final): only the light checks are mandatory before `develop`, exactly the light workflows the release gate judges (`platform-static.yml` with `static`, `platform-pr-check.yml` with `check`).
  The heavy suites `test`, `platform-runner`, `platform-web`, `platform-web-e2e` and `release suites` stay as they are: started by hand and judged on `staging` by the release gate.
- The rule for `staging`, in the owner's words: „auf staging darf es keine automatischen ci läufe geben die nicht auch auf develop automatisch sind“.
  In English: no CI run may start automatically for `staging` unless it also starts automatically for `develop`.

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
   The budget of the merge queue event rises from 420 to 540 seconds, since `static` runs there beside `check`.
3. What a feature pull request's dispatch runs covers what a push to `develop`, `staging` or `main` runs: `check` runs the web consistency and UI tests and the static checks of the web client and the E2E harness on a dispatch, `static` runs them on a push.
4. `tests/platform/test_develop_merge_gate.py`, a light consistency test, fails as soon as the develop merge gate and the release gate diverge.
   It reads the release gate's table `LIGHT` from its script, the job names of those workflows, the trusted lifecycle, the gate's `LIGHT` table, the `merge_group` triggers and the two rulesets of `develop` (`docs/platform/runbooks/ci-rules/develop.json`, `develop-merge-queue.json`), and runs the light jobs' steps with stubbed commands for a push, a dispatch and a merge queue run.
   No heavy suite is part of the develop requirement, by the owner's decision above.
5. The branch rule of `develop` (`docs/platform/runbooks/ci-rules/develop.json`) requires `check` and `static` from GitHub Actions (app 15368), with `strict_required_status_checks_policy` false and no bypass actor, so no account, also not an owner's, merges a head without both green.
   A person applies it as a ruleset of its own after this change is merged.
   The same rule is advisable for `staging` and `main`; their files stay as they are until the owner decides.
   The merge result - two pull requests green alone and red together - is checked by the merge queue of `develop` ([ADR-1458](1458-a-merge-queue-checks-every-merge-into-develop.md), [ADR-1471](1471-a-merge-queue-on-develop.md)), the designed path, not by a strict rule.
   `platform-static.yml` names the same `merge_group` trigger as `platform-pr-check.yml`, and its first step accepts only `refs/heads/gh-readonly-queue/develop/...`, so both required checks run on the merge result.
   The queue's ruleset (`docs/platform/runbooks/ci-rules/develop-merge-queue.json`: `merge_queue` with the values of ADR-1471 section 5 and the required checks `check` and `static`) cannot be switched on today: GitHub refuses the direct merge call on a base that requires the queue, and the hub's merge path does not enqueue yet, so its merges would wait with `merge_method`.
   A person applies it once the hub enqueues (ADR-1471 section 5).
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
- A head behind `develop` may merge while both checks are green on it; until the queue is on, two pull requests green alone can still turn `develop` red together, and the push run of `develop` shows it.
- Once the queue is on, each queued pull request costs one more run of `check` and `static` on its merge result (at most 7 and 2 runner-minutes, `tests/platform/test_ci_budget.py`).
- The platform check `static` of `.agent/ci.json` keeps its paths (`STATIC_PATHS` of `scripts/agent_ci_check.py`); it is no check of the develop merge gate.

## Alternatives considered

- **Require the heavy suites before `develop`**: they would exceed the default CI budget of CONTRIBUTING.md and break the manual start of [ADR-863](863-heavy-suites-only-by-manual-start.md); the owner decided against it.
- **Require `static` only in the branch rule**: the hub's merges would still pass a head without `static`, and the rule and the hub would judge differently.
- **Keep the path prefixes and require `static` only for its paths**: a required check that a path filter skips can never pass, so every other pull request would wait forever.
- **A strict rule (head up to date with `develop`)**: every move of `develop` would void the checks and the reviews of every open head and need a merge of `develop`, a new Review 1 and new light runs; the merge queue checks the merge result instead, once per merge.
- **An up-to-date rule in the hub**: it would duplicate what the queue checks at GitHub for every merge, the hub's included, and could only diverge from it.
